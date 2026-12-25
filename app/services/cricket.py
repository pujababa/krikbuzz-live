from collections import defaultdict
import hashlib
import logging
import re
from sqlalchemy import Column, String, Table, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Ball, Match, Prediction, User
from app.auth import hash_password, verify_password
from app.config import get_settings
from app.schemas import (
    BallEvent,
    BatterStat,
    BowlerStat,
    ChasePressureIndex,
    FallOfWicket,
    InningsScorecard,
    MatchAnalytics,
    MatchDetail,
    MatchSummary,
    MomentumAnalysis,
    MomentumPoint,
    OverProgressionPoint,
    PartnershipStat,
    RunDistribution,
    TurningPoint,
    WicketImpact,
    WinProbPoint,
    WinProbability,
)

PREDICTION_BUCKETS = ["0-5", "6-10", "11-15", "16+"]
logger = logging.getLogger(__name__)
_RESET_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,256}$")

_BOOTSTRAP_RESET_MARKERS = Table(
    "admin_bootstrap_resets",
    Base.metadata,
    Column("token_hash", String(64), primary_key=True),
    extend_existing=True,
)

TEAM_A_LINEUP = [
    "Rohit Sharma",
    "Virat Kohli",
    "Suryakumar Yadav",
    "Rishabh Pant",
    "Hardik Pandya",
    "Ravindra Jadeja",
    "Axar Patel",
    "Kuldeep Yadav",
    "Jasprit Bumrah",
    "Arshdeep Singh",
    "Mohammed Siraj",
]

TEAM_B_BOWLERS = [
    "Mitchell Starc",
    "Josh Hazlewood",
    "Pat Cummins",
    "Adam Zampa",
    "Glenn Maxwell",
]


def format_overs(legal_balls: int) -> str:
    return f"{legal_balls // 6}.{legal_balls % 6}"


def get_bucket_for_runs(runs: int) -> str:
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    if runs <= 15:
        return "11-15"
    return "16+"


def score_prediction(predicted_bucket: str, actual_runs: int) -> int:
    if predicted_bucket == "11+":
        if actual_runs >= 11:
            return 10
        if 6 <= actual_runs <= 10:
            return 3
        return 0
    actual_bucket = get_bucket_for_runs(actual_runs)
    idx_pred = PREDICTION_BUCKETS.index(predicted_bucket)
    idx_actual = PREDICTION_BUCKETS.index(actual_bucket)
    diff = abs(idx_pred - idx_actual)
    if diff == 0:
        return 10
    if diff == 1:
        return 3
    return 0


def ball_to_event(ball: Ball) -> BallEvent:
    return BallEvent(
        type="ball",
        id=ball.id,
        match_id=ball.match_id,
        seq=ball.seq,
        innings=ball.innings,
        over_number=ball.over_number,
        ball_in_over=ball.ball_in_over,
        over_display=ball.over_display,
        striker=ball.striker,
        non_striker=ball.non_striker,
        bowler=ball.bowler,
        runs_off_bat=ball.runs_off_bat,
        extras=ball.extras,
        extra_type=ball.extra_type,
        total_runs_on_ball=ball.runs_off_bat + ball.extras,
        is_legal=ball.is_legal,
        is_wicket=ball.is_wicket,
        wicket_type=ball.wicket_type,
        dismissed_player=ball.dismissed_player,
        commentary=ball.commentary,
        ai_commentary=ball.ai_commentary,
        created_at=ball.created_at,
    )


def compute_match_state(match: Match, balls: list[Ball], simulator_running: bool = False) -> MatchDetail:
    last_seq = max((b.seq for b in balls), default=0)
    innings_balls = [b for b in balls if b.innings == match.current_innings]
    return _compute_state_for_balls(
        match=match,
        balls=innings_balls,
        all_balls_last_seq=last_seq,
        innings_num=match.current_innings,
        simulator_running=simulator_running,
    )


def _compute_state_for_balls(
    match: Match,
    balls: list[Ball],
    all_balls_last_seq: int,
    innings_num: int,
    simulator_running: bool = False,
) -> MatchDetail:
    total_runs = 0
    wickets = 0
    legal_balls = 0
    extras_total = 0
    last_seq = all_balls_last_seq

    batters_map: dict[str, dict] = {}
    bowlers_map: dict[str, dict] = {}
    bowler_over_runs: dict[tuple[str, int], dict] = defaultdict(lambda: {"legal": 0, "runs": 0})

    def ensure_batter(name: str) -> dict:
        if name not in batters_map:
            batters_map[name] = {
                "name": name,
                "runs": 0,
                "balls": 0,
                "fours": 0,
                "sixes": 0,
                "is_out": False,
                "dismissal": None,
                "on_strike": False,
            }
        return batters_map[name]

    def ensure_bowler(name: str) -> dict:
        if name not in bowlers_map:
            bowlers_map[name] = {
                "name": name,
                "legal_balls": 0,
                "maidens": 0,
                "runs": 0,
                "wickets": 0,
                "wides": 0,
                "noballs": 0,
            }
        return bowlers_map[name]

    current_striker = TEAM_A_LINEUP[0]
    current_non_striker = TEAM_A_LINEUP[1]
    max_over_seen = 0

    for b in balls:
        last_seq = max(last_seq, b.seq)
        max_over_seen = max(max_over_seen, b.over_number)
        total_runs += b.runs_off_bat + b.extras
        extras_total += b.extras
        if b.is_legal:
            legal_balls += 1
        if b.is_wicket:
            wickets += 1

        batter = ensure_batter(b.striker)
        ensure_batter(b.non_striker)
        batter["runs"] += b.runs_off_bat
        if b.extra_type != "wide":
            batter["balls"] += 1
        if b.runs_off_bat == 4:
            batter["fours"] += 1
        elif b.runs_off_bat == 6:
            batter["sixes"] += 1

        if b.is_wicket:
            out_name = b.dismissed_player or b.striker
            out_batter = ensure_batter(out_name)
            out_batter["is_out"] = True
            out_batter["dismissal"] = f"{b.wicket_type or 'out'} b {b.bowler}"

        bowler = ensure_bowler(b.bowler)
        bowler_conceded = b.runs_off_bat + (b.extras if b.extra_type in ("wide", "noball", None) else 0)
        bowler["runs"] += bowler_conceded
        if b.is_legal:
            bowler["legal_balls"] += 1
            bowler_over_runs[(b.bowler, b.over_number)]["legal"] += 1
        bowler_over_runs[(b.bowler, b.over_number)]["runs"] += bowler_conceded
        if b.extra_type == "wide":
            bowler["wides"] += 1
        elif b.extra_type == "noball":
            bowler["noballs"] += 1
        if b.is_wicket and b.wicket_type != "run out":
            bowler["wickets"] += 1

        current_striker = b.striker
        current_non_striker = b.non_striker

    # Calculate maidens
    for (bowler_name, _over_num), stats in bowler_over_runs.items():
        if stats["legal"] == 6 and stats["runs"] == 0:
            bowlers_map[bowler_name]["maidens"] += 1

    # Determine next striker / non-striker state for display
    if balls:
        last_b = balls[-1]
        # Swap ends on odd runs off bat (or byes/legbyes), and swap at end of over
        runs_for_swap = last_b.runs_off_bat + (last_b.extras if last_b.extra_type in ("bye", "legbye") else 0)
        s, ns = last_b.striker, last_b.non_striker
        if last_b.is_wicket:
            # Find next available batter
            out_players = {name for name, st in batters_map.items() if st["is_out"]}
            next_batter = next((p for p in TEAM_A_LINEUP if p not in out_players and p not in (s, ns)), None)
            if next_batter:
                if (last_b.dismissed_player or s) == s:
                    s = next_batter
                else:
                    ns = next_batter
        if runs_for_swap % 2 == 1:
            s, ns = ns, s
        if last_b.is_legal and legal_balls % 6 == 0:
            s, ns = ns, s
        current_striker, current_non_striker = s, ns
        ensure_batter(current_striker)
        ensure_batter(current_non_striker)
    else:
        ensure_batter(current_striker)
        ensure_batter(current_non_striker)

    if current_striker in batters_map and not batters_map[current_striker]["is_out"]:
        batters_map[current_striker]["on_strike"] = True

    batters = [
        BatterStat(
            name=st["name"],
            runs=st["runs"],
            balls=st["balls"],
            fours=st["fours"],
            sixes=st["sixes"],
            strike_rate=round((st["runs"] / st["balls"] * 100.0), 1) if st["balls"] > 0 else 0.0,
            is_out=st["is_out"],
            dismissal=st["dismissal"],
            on_strike=st["on_strike"],
        )
        for st in batters_map.values()
    ]

    bowlers = [
        BowlerStat(
            name=st["name"],
            overs=format_overs(st["legal_balls"]),
            maidens=st["maidens"],
            runs=st["runs"],
            wickets=st["wickets"],
            economy=round((st["runs"] / (st["legal_balls"] / 6.0)), 2) if st["legal_balls"] > 0 else 0.0,
            wides=st["wides"],
            noballs=st["noballs"],
        )
        for st in bowlers_map.values()
    ]

    completed_overs = legal_balls // 6
    current_over_number = min(completed_overs + 1, match.total_overs)
    current_over_started = (legal_balls % 6 > 0) or (max_over_seen >= current_over_number and legal_balls < match.total_overs * 6)
    overs_float = legal_balls / 6.0
    run_rate = round(total_runs / overs_float, 2) if overs_float > 0 else 0.0

    req_rr = None
    if match.target is not None:
        balls_remaining = max(match.total_overs * 6 - legal_balls, 0)
        runs_needed = max(match.target - total_runs, 0)
        if balls_remaining > 0:
            req_rr = round(runs_needed / (balls_remaining / 6.0), 2)

    recent_balls = [ball_to_event(b) for b in reversed(balls[-30:])]

    return MatchDetail(
        id=match.id,
        title=match.title,
        format=match.format,
        venue=match.venue,
        status=match.status,
        team_a=match.team_a,
        team_a_short=match.team_a_short,
        team_b=match.team_b,
        team_b_short=match.team_b_short,
        batting_team=match.batting_team,
        bowling_team=match.bowling_team,
        total_overs=match.total_overs,
        current_innings=match.current_innings,
        target=match.target,
        runs=total_runs,
        wickets=wickets,
        overs=format_overs(legal_balls),
        legal_balls=legal_balls,
        current_over_number=current_over_number,
        current_over_started=current_over_started,
        run_rate=run_rate,
        required_run_rate=req_rr,
        extras_total=extras_total,
        last_seq=last_seq,
        simulator_running=simulator_running,
        batters=batters,
        bowlers=bowlers,
        recent_balls=recent_balls,
    )


def compute_match_analytics(match: Match, all_balls: list[Ball], innings: int | None = None) -> MatchAnalytics:
    innings_present = sorted({b.innings for b in all_balls})
    available_innings = innings_present if innings_present else [1]
    selected_innings = innings if innings in available_innings else (
        match.current_innings if match.current_innings in available_innings else available_innings[-1]
    )

    innings_balls = [b for b in all_balls if b.innings == selected_innings]
    state = _compute_state_for_balls(
        match=match,
        balls=innings_balls,
        all_balls_last_seq=max((b.seq for b in all_balls), default=0),
        innings_num=selected_innings,
        simulator_running=False,
    )

    batting_team = match.batting_team if selected_innings == match.current_innings else (
        match.team_b if match.batting_team == match.team_a else match.team_a
    )
    bowling_team = match.bowling_team if selected_innings == match.current_innings else (
        match.team_a if match.batting_team == match.team_a else match.team_b
    )

    # Over-by-over progression
    over_map: dict[int, dict] = defaultdict(lambda: {"runs": 0, "wickets": 0, "legal": 0})
    for b in innings_balls:
        over_map[b.over_number]["runs"] += b.runs_off_bat + b.extras
        if b.is_wicket:
            over_map[b.over_number]["wickets"] += 1
        if b.is_legal:
            over_map[b.over_number]["legal"] += 1

    over_progression: list[OverProgressionPoint] = []
    cum_runs = 0
    cum_wickets = 0
    cum_legal = 0
    target_for_innings = match.target if selected_innings == 2 else None

    for over_num in sorted(over_map.keys()):
        data = over_map[over_num]
        cum_runs += data["runs"]
        cum_wickets += data["wickets"]
        cum_legal += data["legal"]
        overs_done = cum_legal / 6.0
        crr = round(cum_runs / overs_done, 2) if overs_done > 0 else 0.0
        rrr = None
        if target_for_innings is not None:
            rem_balls = max(match.total_overs * 6 - cum_legal, 0)
            runs_needed = max(target_for_innings - cum_runs, 0)
            if rem_balls > 0:
                rrr = round(runs_needed / (rem_balls / 6.0), 2)
        over_progression.append(
            OverProgressionPoint(
                over_number=over_num,
                runs=data["runs"],
                cumulative_runs=cum_runs,
                wickets=data["wickets"],
                cumulative_wickets=cum_wickets,
                crr=crr,
                rrr=rrr,
            )
        )

    # Partnerships & Fall of Wickets
    partnerships: list[PartnershipStat] = []
    fall_of_wickets: list[FallOfWicket] = []
    if innings_balls:
        p_runs = 0
        p_balls = 0
        p_wicket_num = 1
        p_start_over = innings_balls[0].over_display
        p_end_over = innings_balls[0].over_display
        p_batters: list[str] = [innings_balls[0].striker, innings_balls[0].non_striker]
        running_score = 0
        running_wickets = 0

        for idx, b in enumerate(innings_balls):
            for name in (b.striker, b.non_striker):
                if name not in p_batters:
                    p_batters.append(name)
            ball_runs = b.runs_off_bat + b.extras
            running_score += ball_runs
            p_runs += ball_runs
            if b.extra_type != "wide":
                p_balls += 1
            p_end_over = b.over_display

            if b.is_wicket:
                running_wickets += 1
                dismissed = b.dismissed_player or b.striker
                dismissal_text = f"{b.wicket_type or 'out'} b {b.bowler}"
                fall_of_wickets.append(
                    FallOfWicket(
                        wicket_number=running_wickets,
                        score=f"{running_score}/{running_wickets}",
                        runs=running_score,
                        over=b.over_display,
                        player=dismissed,
                        dismissal=dismissal_text,
                    )
                )
                partnerships.append(
                    PartnershipStat(
                        wicket_number=p_wicket_num,
                        batters=p_batters[:2],
                        runs=p_runs,
                        balls=p_balls,
                        start_over=p_start_over,
                        end_over=p_end_over,
                        active=False,
                    )
                )
                p_wicket_num += 1
                p_runs = 0
                p_balls = 0
                p_batters = []
                if idx + 1 < len(innings_balls):
                    nxt = innings_balls[idx + 1]
                    p_start_over = nxt.over_display
                    p_batters = [nxt.striker, nxt.non_striker]
                else:
                    p_start_over = b.over_display

        if p_batters or p_runs > 0 or p_balls > 0:
            partnerships.append(
                PartnershipStat(
                    wicket_number=p_wicket_num,
                    batters=p_batters[:2] if p_batters else [state.batters[0].name] if state.batters else [],
                    runs=p_runs,
                    balls=p_balls,
                    start_over=p_start_over,
                    end_over=p_end_over,
                    active=True,
                )
            )

    # Win Probability from actual match state
    if target_for_innings is not None:
        if state.runs >= target_for_innings:
            bat_pct = 100.0
            basis = f"{batting_team} reached target {target_for_innings}"
        elif state.wickets >= 10 or state.legal_balls >= match.total_overs * 6:
            bat_pct = 0.0
            basis = f"Innings ended at {state.runs}/{state.wickets} short of {target_for_innings}"
        else:
            rrr = state.required_run_rate or 0.0
            rate_diff = state.run_rate - rrr
            wicket_factor = (10 - state.wickets - 3) * 3.5
            bat_pct = round(max(5.0, min(95.0, 50.0 + rate_diff * 7.5 + wicket_factor)), 1)
            basis = f"Chasing {target_for_innings} · CRR {state.run_rate} vs RRR {rrr} · {10 - state.wickets} wkts in hand"
    else:
        par_score = round(match.total_overs * 8.25, 0)
        projected = round(state.run_rate * match.total_overs, 0) if state.legal_balls > 0 else par_score
        bat_pct = round(max(10.0, min(90.0, 50.0 + (projected - par_score) * 0.45 - state.wickets * 3.2)), 1)
        basis = f"1st innings projected {int(projected)} vs par {int(par_score)} · {state.wickets} wkt(s) lost"

    bowl_pct = round(100.0 - bat_pct, 1)

    # Worm comparison across all available innings
    worm_innings: dict[int, list[OverProgressionPoint]] = {}
    for inn_num in available_innings:
        inn_b = [b for b in all_balls if b.innings == inn_num]
        inn_over_map: dict[int, dict] = defaultdict(lambda: {"runs": 0, "wickets": 0, "legal": 0})
        for b in inn_b:
            inn_over_map[b.over_number]["runs"] += b.runs_off_bat + b.extras
            if b.is_wicket:
                inn_over_map[b.over_number]["wickets"] += 1
            if b.is_legal:
                inn_over_map[b.over_number]["legal"] += 1
        pts: list[OverProgressionPoint] = []
        cr = cw = cl = 0
        for onum in sorted(inn_over_map.keys()):
            d = inn_over_map[onum]
            cr += d["runs"]
            cw += d["wickets"]
            cl += d["legal"]
            ov_f = cl / 6.0
            pts.append(
                OverProgressionPoint(
                    over_number=onum,
                    runs=d["runs"],
                    cumulative_runs=cr,
                    wickets=d["wickets"],
                    cumulative_wickets=cw,
                    crr=round(cr / ov_f, 2) if ov_f > 0 else 0.0,
                    rrr=None,
                )
            )
        worm_innings[inn_num] = pts

    # Win probability timeline per over
    win_prob_timeline: list[WinProbPoint] = []
    for pt in over_progression:
        if target_for_innings is not None:
            if pt.cumulative_runs >= target_for_innings:
                p_bat = 100.0
            else:
                p_rrr = pt.rrr or 0.0
                p_bat = round(max(5.0, min(95.0, 50.0 + (pt.crr - p_rrr) * 7.5 + (10 - pt.cumulative_wickets - 3) * 3.5)), 1)
        else:
            proj = pt.crr * match.total_overs
            par = match.total_overs * 8.25
            p_bat = round(max(10.0, min(90.0, 50.0 + (proj - par) * 0.45 - pt.cumulative_wickets * 3.2)), 1)
        win_prob_timeline.append(
            WinProbPoint(over_number=pt.over_number, batting_win_pct=p_bat, bowling_win_pct=round(100.0 - p_bat, 1))
        )

    # Momentum detection (last 12 balls vs innings baseline)
    recent_slice = innings_balls[-12:]
    recent_runs = sum(b.runs_off_bat + b.extras for b in recent_slice)
    recent_legal = sum(1 for b in recent_slice if b.is_legal)
    recent_rr = round(recent_runs / (recent_legal / 6.0), 2) if recent_legal > 0 else 0.0
    baseline_rr = state.run_rate
    momentum_score = round(recent_rr - baseline_rr, 2)
    trend: str = "steady"
    if momentum_score >= 1.5:
        trend = "surging"
    elif momentum_score <= -1.5:
        trend = "stalling"
    momentum_series = [
        MomentumPoint(
            over_number=pt.over_number,
            runs=pt.runs,
            wickets=pt.wickets,
            momentum_delta=round(pt.runs - baseline_rr - (pt.wickets * 2.5), 2),
        )
        for pt in over_progression
    ]
    momentum = MomentumAnalysis(
        recent_balls_count=len(recent_slice),
        recent_runs=recent_runs,
        recent_run_rate=recent_rr,
        baseline_run_rate=baseline_rr,
        momentum_score=momentum_score,
        trend=trend,
        series=momentum_series,
    )

    # Chase Pressure Index (when target is set)
    chase_pressure: ChasePressureIndex | None = None
    if target_for_innings is not None:
        runs_needed = max(target_for_innings - state.runs, 0)
        balls_rem = max(match.total_overs * 6 - state.legal_balls, 0)
        rrr_val = state.required_run_rate or 0.0
        rate_gap = max(0.0, rrr_val - state.run_rate)
        raw_pressure = min(100.0, max(0.0, (rrr_val * 4.5) + (rate_gap * 6.0) + (state.wickets * 4.5)))
        if runs_needed == 0:
            raw_pressure = 0.0
        p_level = "Low"
        if raw_pressure >= 75:
            p_level = "Extreme"
        elif raw_pressure >= 50:
            p_level = "High"
        elif raw_pressure >= 25:
            p_level = "Moderate"
        chase_pressure = ChasePressureIndex(
            target=target_for_innings,
            runs_needed=runs_needed,
            balls_remaining=balls_rem,
            required_run_rate=rrr_val,
            current_run_rate=state.run_rate,
            pressure_index=round(raw_pressure, 1),
            pressure_level=p_level,
            explanation=f"Needs {runs_needed} off {balls_rem} balls (RRR {rrr_val} vs CRR {state.run_rate}, {10 - state.wickets} wkts in hand)",
        )

    # Wicket impact scoring & Turning points
    batter_lookup = {b.name: b for b in state.batters}
    wicket_impacts: list[WicketImpact] = []
    for fow in fall_of_wickets:
        bat_stat = batter_lookup.get(fow.player)
        r_scored = bat_stat.runs if bat_stat else 0
        b_faced = bat_stat.balls if bat_stat else 0
        impact = round(min(100.0, 35.0 + (r_scored * 1.2) + (fow.wicket_number * 4.5)), 1)
        wicket_impacts.append(
            WicketImpact(
                wicket_number=fow.wicket_number,
                player=fow.player,
                runs_scored=r_scored,
                balls_faced=b_faced,
                over=fow.over,
                impact_score=impact,
                dismissal=fow.dismissal,
            )
        )

    turning_points: list[TurningPoint] = []
    for b in innings_balls:
        if b.is_wicket:
            turning_points.append(
                TurningPoint(
                    seq=b.seq,
                    over=b.over_display,
                    event_type="WICKET",
                    impact_score=85.0,
                    description=f"Wicket of {b.dismissed_player or b.striker} ({b.wicket_type or 'out'}) by {b.bowler} at {b.over_display}",
                )
            )
        elif b.runs_off_bat == 6:
            turning_points.append(
                TurningPoint(
                    seq=b.seq,
                    over=b.over_display,
                    event_type="SIX",
                    impact_score=65.0,
                    description=f"Momentum six by {b.striker} off {b.bowler} at {b.over_display}",
                )
            )
    for pt in over_progression:
        if pt.runs >= 14:
            turning_points.append(
                TurningPoint(
                    seq=pt.over_number * 1000,
                    over=f"{pt.over_number}.0",
                    event_type="BIG_OVER",
                    impact_score=min(95.0, 50.0 + pt.runs * 2.0),
                    description=f"High-scoring Over {pt.over_number}: {pt.runs} runs conceded",
                )
            )
    turning_points = sorted(turning_points, key=lambda t: t.impact_score, reverse=True)[:6]

    # Run distribution heatmap
    dist = RunDistribution()
    for b in innings_balls:
        dist.extras_runs += b.extras
        if b.is_legal and b.runs_off_bat == 0 and b.extras == 0:
            dist.dots += 1
        elif b.runs_off_bat == 1:
            dist.ones += 1
        elif b.runs_off_bat == 2:
            dist.twos += 1
        elif b.runs_off_bat == 3:
            dist.threes += 1
        elif b.runs_off_bat == 4:
            dist.fours += 1
        elif b.runs_off_bat == 6:
            dist.sixes += 1
    b_runs = dist.fours * 4 + dist.sixes * 6
    dist.boundary_pct = round((b_runs / state.runs * 100.0), 1) if state.runs > 0 else 0.0

    return MatchAnalytics(
        match_id=match.id,
        available_innings=available_innings,
        selected_innings=selected_innings,
        innings_scorecard=InningsScorecard(
            innings=selected_innings,
            batting_team=batting_team,
            bowling_team=bowling_team,
            runs=state.runs,
            wickets=state.wickets,
            overs=state.overs,
            legal_balls=state.legal_balls,
            run_rate=state.run_rate,
            required_run_rate=state.required_run_rate if target_for_innings is not None else None,
            extras_total=state.extras_total,
            batters=state.batters,
            bowlers=state.bowlers,
        ),
        over_progression=over_progression,
        worm_innings=worm_innings,
        partnerships=partnerships,
        fall_of_wickets=fall_of_wickets,
        win_probability=WinProbability(
            batting_team=batting_team,
            bowling_team=bowling_team,
            batting_win_pct=bat_pct,
            bowling_win_pct=bowl_pct,
            basis=basis,
        ),
        win_prob_timeline=win_prob_timeline,
        momentum=momentum,
        chase_pressure=chase_pressure,
        turning_points=turning_points,
        wicket_impacts=wicket_impacts,
        run_distribution=dist,
        shot_data_available=False,
    )


def settle_completed_over_predictions(db: Session, match_id: str, over_number: int, innings: int = 1) -> None:
    over_balls = list(
        db.scalars(
            select(Ball).where(
                Ball.match_id == match_id,
                Ball.innings == innings,
                Ball.over_number == over_number,
            )
        )
    )
    actual_runs = sum(b.runs_off_bat + b.extras for b in over_balls)
    preds = list(
        db.scalars(
            select(Prediction).where(
                Prediction.match_id == match_id,
                Prediction.innings == innings,
                Prediction.over_number == over_number,
                Prediction.points_awarded.is_(None),
            )
        )
    )
    for pred in preds:
        pred.actual_runs = actual_runs
        pred.points_awarded = score_prediction(pred.bucket, actual_runs)
    if preds:
        db.commit()


def ensure_demo_seed(db: Session) -> None:
    settings = get_settings()
    if not settings.is_production:
        # Seed default admin and fan accounts ONLY in non-production environments
        if not db.scalar(select(User).where(User.username == "admin")):
            db.add(
                User(
                    username="admin",
                    email="admin@krikbuzz.live",
                    password_hash=hash_password("admin123"),
                    role="admin",
                )
            )
        if not db.scalar(select(User).where(User.username == "fan_demo")):
            db.add(
                User(
                    username="fan_demo",
                    email="fan@krikbuzz.live",
                    password_hash=hash_password("fan123"),
                    role="fan",
                )
            )
    elif settings.admin_bootstrap_password:
        pw = settings.admin_bootstrap_password
        reset_token = settings.admin_bootstrap_reset_token.strip()
        if len(pw) < 8:
            logger.warning("ADMIN_BOOTSTRAP_PASSWORD ignored: must be at least 8 characters.")
        else:
            admins = list(
                db.scalars(select(User).where(User.role == "admin").order_by(User.id.asc()))
            )
            if len(admins) == 0:
                conflict = db.scalar(
                    select(User).where(
                        or_(User.username == "admin", User.email == "admin@krikbuzz.live")
                    )
                )
                if conflict is not None:
                    logger.warning(
                        "Bootstrap admin creation aborted: username 'admin' or email "
                        "'admin@krikbuzz.live' is already used by a non-admin account (id=%s).",
                        conflict.id,
                    )
                else:
                    try:
                        admin = User(
                            username="admin",
                            email="admin@krikbuzz.live",
                            password_hash=hash_password(pw),
                            role="admin",
                            is_active=True,
                        )
                        db.add(admin)
                        db.commit()
                        logger.info("Bootstrap admin created (id=%s, username=%s).", admin.id, admin.username)
                    except IntegrityError:
                        db.rollback()
                        if db.scalar(select(User.id).where(User.role == "admin").limit(1)) is not None:
                            logger.info("Bootstrap admin creation skipped due to concurrent insert.")
                        else:
                            raise
                    except Exception:
                        db.rollback()
                        raise
            elif len(admins) == 1 and reset_token:
                if not _RESET_TOKEN_PATTERN.match(reset_token):
                    logger.warning(
                        "ADMIN_BOOTSTRAP_RESET_TOKEN ignored: must be 32-256 URL-safe/hex characters."
                    )
                else:
                    token_hash = hashlib.sha256(reset_token.encode("utf-8")).hexdigest()
                    already_used = db.execute(
                        select(_BOOTSTRAP_RESET_MARKERS.c.token_hash).where(
                            _BOOTSTRAP_RESET_MARKERS.c.token_hash == token_hash
                        )
                    ).first()
                    if already_used is not None:
                        logger.info("ADMIN_BOOTSTRAP_RESET_TOKEN skipped: token already consumed.")
                    else:
                        admin = admins[0]
                        try:
                            if not verify_password(pw, admin.password_hash) or not admin.is_active:
                                admin.password_hash = hash_password(pw)
                                admin.is_active = True
                            db.execute(_BOOTSTRAP_RESET_MARKERS.insert().values(token_hash=token_hash))
                            db.commit()
                            logger.info("Bootstrap admin reset applied once (id=%s, username=%s).", admin.id, admin.username)
                        except IntegrityError:
                            db.rollback()
                            token_exists = db.execute(
                                select(_BOOTSTRAP_RESET_MARKERS.c.token_hash).where(
                                    _BOOTSTRAP_RESET_MARKERS.c.token_hash == token_hash
                                )
                            ).first()
                            if token_exists is not None:
                                logger.info("ADMIN_BOOTSTRAP_RESET_TOKEN skipped due to concurrent execution.")
                            else:
                                raise
                        except Exception:
                            db.rollback()
                            raise
            elif len(admins) > 1 and reset_token:
                logger.warning(
                    "ADMIN_BOOTSTRAP_RESET_TOKEN aborted: found %d admin accounts; manual review required.",
                    len(admins),
                )

    match = db.get(Match, "demo")
    if match is None:
        match = Match(
            id="demo",
            title="India vs Australia · 3rd T20I",
            format="T20",
            venue="Wankhede Stadium, Mumbai",
            status="live",
            team_a="India",
            team_a_short="IND",
            team_b="Australia",
            team_b_short="AUS",
            batting_team="India",
            bowling_team="Australia",
            total_overs=20,
            current_innings=1,
            target=None,
        )
        try:
            db.add(match)
            db.commit()
            db.refresh(match)
        except IntegrityError:
            db.rollback()
            if db.get(Match, "demo") is None:
                raise
            logger.info("Demo match creation skipped due to concurrent insert.")
        except Exception:
            db.rollback()
            raise

    existing_balls = db.scalar(select(Ball.id).where(Ball.match_id == "demo").limit(1))
    if existing_balls is None:
        seed_deliveries = [
            (1, 1, "0.1", "Rohit Sharma", "Virat Kohli", "Mitchell Starc", 0, 0, None, True, False, None, None, "Good length outside off, Rohit defends solidly toward cover."),
            (1, 2, "0.2", "Rohit Sharma", "Virat Kohli", "Mitchell Starc", 4, 0, None, True, False, None, None, "FOUR! Short and wide, Rohit slashes it past backward point!"),
            (1, 3, "0.3", "Rohit Sharma", "Virat Kohli", "Mitchell Starc", 1, 0, None, True, False, None, None, "Tucked off the pads to deep square leg for a single."),
            (1, 4, "0.4", "Virat Kohli", "Rohit Sharma", "Mitchell Starc", 0, 1, "wide", False, False, None, None, "Wide! Drifts down the leg side, called wide by the umpire."),
            (1, 4, "0.4", "Virat Kohli", "Rohit Sharma", "Mitchell Starc", 2, 0, None, True, False, None, None, "Crisp drive through extra cover, Kohli comes back for two."),
            (1, 5, "0.5", "Virat Kohli", "Rohit Sharma", "Mitchell Starc", 6, 0, None, True, False, None, None, "SIX! Picked up effortlessly over deep mid-wicket!"),
            (1, 6, "1.0", "Virat Kohli", "Rohit Sharma", "Mitchell Starc", 1, 0, None, True, False, None, None, "Pushed into the gap at mid-off for a quick single to end the over."),
        ]
        try:
            for idx, item in enumerate(seed_deliveries, start=1):
                over_num, ball_in_over, over_disp, striker, non_striker, bowler, r_bat, ext, ext_type, is_legal, is_wkt, w_type, dis_p, comm = item
                db.add(
                    Ball(
                        match_id="demo",
                        seq=idx,
                        innings=1,
                        over_number=over_num,
                        ball_in_over=ball_in_over,
                        over_display=over_disp,
                        striker=striker,
                        non_striker=non_striker,
                        bowler=bowler,
                        runs_off_bat=r_bat,
                        extras=ext,
                        extra_type=ext_type,
                        is_legal=is_legal,
                        is_wicket=is_wkt,
                        wicket_type=w_type,
                        dismissed_player=dis_p,
                        commentary=comm,
                    )
                )
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.scalar(select(Ball.id).where(Ball.match_id == "demo").limit(1)) is None:
                raise
            logger.info("Demo ball seeding skipped due to concurrent insert.")
        except Exception:
            db.rollback()
            raise
