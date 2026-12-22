from collections import defaultdict
import statistics
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Ball, Match, PlayerMatchStat
from app.schemas import (
    HistoricalPlayerIntelligenceResponse,
    PlayerBattleStat,
    PlayerBattlesResponse,
    PlayerTrendMatchPoint,
    ReplaySnapshotResponse,
    ReplayTimelinePoint,
    WhatIfRequest,
    WhatIfResponse,
    WhatIfScenarioState,
)
from app.services.cricket import _compute_state_for_balls, format_overs


def compute_replay_snapshot(
    match: Match,
    all_balls: list[Ball],
    seq: int | None = None,
    innings: int | None = None,
) -> ReplaySnapshotResponse:
    available_innings = sorted({b.innings for b in all_balls}) or [1]
    selected_innings = (
        innings
        if innings in available_innings
        else (match.current_innings if match.current_innings in available_innings else available_innings[-1])
    )

    inn_balls = [b for b in all_balls if b.innings == selected_innings]
    if not inn_balls:
        empty_state = _compute_state_for_balls(
            match=match,
            balls=[],
            all_balls_last_seq=0,
            innings_num=selected_innings,
            simulator_running=False,
        )
        return ReplaySnapshotResponse(
            match_id=match.id,
            selected_innings=selected_innings,
            available_innings=available_innings,
            current_seq=0,
            min_seq=0,
            max_seq=0,
            total_deliveries_in_innings=0,
            is_replay=True,
            state=empty_state,
            timeline=[],
        )

    min_seq = inn_balls[0].seq
    max_seq = inn_balls[-1].seq
    target_seq = max_seq if seq is None else max(0, min(seq, max_seq))

    sliced = [b for b in inn_balls if b.seq <= target_seq]
    reconstructed = _compute_state_for_balls(
        match=match,
        balls=sliced,
        all_balls_last_seq=target_seq,
        innings_num=selected_innings,
        simulator_running=False,
    )

    timeline = [
        ReplayTimelinePoint(
            seq=b.seq,
            innings=b.innings,
            over_number=b.over_number,
            over_display=b.over_display,
            label=(
                "W"
                if b.is_wicket
                else (
                    f"{b.extras}WD"
                    if b.extra_type == "wide"
                    else (f"{b.runs_off_bat + b.extras}NB" if b.extra_type == "noball" else str(b.runs_off_bat + b.extras))
                )
            ),
            is_wicket=b.is_wicket,
            runs_on_ball=b.runs_off_bat + b.extras,
        )
        for b in inn_balls
    ]

    return ReplaySnapshotResponse(
        match_id=match.id,
        selected_innings=selected_innings,
        available_innings=available_innings,
        current_seq=target_seq,
        min_seq=min_seq,
        max_seq=max_seq,
        total_deliveries_in_innings=len(inn_balls),
        is_replay=True,
        state=reconstructed,
        timeline=timeline,
    )


def _estimate_win_pct(
    runs: int,
    wickets: int,
    legal_balls: int,
    total_overs: int,
    target: int | None,
) -> tuple[float, float]:
    overs_f = legal_balls / 6.0
    crr = (runs / overs_f) if overs_f > 0 else 0.0
    if target is not None:
        if runs >= target:
            return 100.0, 0.0
        if wickets >= 10 or legal_balls >= total_overs * 6:
            return 0.0, 100.0
        rem_balls = max(total_overs * 6 - legal_balls, 1)
        rrr = (target - runs) / (rem_balls / 6.0)
        bat_pct = round(max(5.0, min(95.0, 50.0 + (crr - rrr) * 7.5 + (10 - wickets - 3) * 3.5)), 1)
        return bat_pct, round(100.0 - bat_pct, 1)

    par = total_overs * 8.25
    projected = crr * total_overs if legal_balls > 0 else par
    bat_pct = round(max(10.0, min(90.0, 50.0 + (projected - par) * 0.45 - wickets * 3.2)), 1)
    return bat_pct, round(100.0 - bat_pct, 1)


def compute_what_if(
    match: Match,
    all_balls: list[Ball],
    req: WhatIfRequest,
) -> WhatIfResponse:
    inn_balls = [b for b in all_balls if b.innings == match.current_innings]
    max_seq = inn_balls[-1].seq if inn_balls else 0
    base_seq = max_seq if req.base_seq is None else min(req.base_seq, max_seq)
    base_balls = [b for b in inn_balls if b.seq <= base_seq]

    base_state = _compute_state_for_balls(
        match=match,
        balls=base_balls,
        all_balls_last_seq=base_seq,
        innings_num=match.current_innings,
        simulator_running=False,
    )

    act_bat_pct, act_bowl_pct = _estimate_win_pct(
        base_state.runs,
        base_state.wickets,
        base_state.legal_balls,
        match.total_overs,
        match.target,
    )
    act_needed = max(match.target - base_state.runs, 0) if match.target is not None else None

    if req.override_seq is not None and req.override_outcome is not None:
        target_ball = next((b for b in base_balls if b.seq == req.override_seq), None)
        if target_ball is None:
            target_ball = next((b for b in inn_balls if b.seq == req.override_seq), None)
        actual_ball_runs = (target_ball.runs_off_bat + target_ball.extras) if target_ball else 0
        actual_ball_wkt = (1 if target_ball.is_wicket else 0) if target_ball else 0
        hyp_ball_runs = 0 if req.override_outcome == "wicket" else int(req.override_outcome)
        hyp_ball_wkt = 1 if req.override_outcome == "wicket" else 0
        delta_runs = hyp_ball_runs - actual_ball_runs
        delta_wkts = hyp_ball_wkt - actual_ball_wkt

        sim_runs = max(0, base_state.runs + delta_runs)
        sim_wickets = max(0, min(10, base_state.wickets + delta_wkts))
        added_legal = 0
        sim_legal = base_state.legal_balls
        override_note = (
            f"Overrode historical delivery seq #{req.override_seq} "
            f"({target_ball.over_display if target_ball else '?'}: {actual_ball_runs}r"
            f"{', WKT' if actual_ball_wkt else ''}) -> hypothetical '{req.override_outcome}'."
        )
    else:
        sim_runs = max(0, base_state.runs + req.hypothetical_runs)
        sim_wickets = min(10, base_state.wickets + req.hypothetical_wickets)
        added_legal = int(round(req.hypothetical_overs * 6))
        sim_legal = min(match.total_overs * 6, base_state.legal_balls + added_legal)
        override_note = (
            f"Hypothetical delta applied: {req.hypothetical_runs:+d} runs, "
            f"+{req.hypothetical_wickets} wickets, +{req.hypothetical_overs:.1f} overs ({added_legal} legal balls)."
        )

    sim_crr = round(sim_runs / (sim_legal / 6.0), 2) if sim_legal > 0 else 0.0

    sim_needed = max(match.target - sim_runs, 0) if match.target is not None else None
    sim_rrr = None
    if match.target is not None:
        rem = max(match.total_overs * 6 - sim_legal, 0)
        if rem > 0 and sim_needed is not None:
            sim_rrr = round(sim_needed / (rem / 6.0), 2)

    sim_bat_pct, sim_bowl_pct = _estimate_win_pct(
        sim_runs,
        sim_wickets,
        sim_legal,
        match.total_overs,
        match.target,
    )

    assumptions = [
        f"Base state reconstructed read-only at seq #{base_seq} ({base_state.runs}/{base_state.wickets} in {base_state.overs} ov).",
        override_note,
        "Win probability is a deterministic estimate using CRR, RRR/par pace (8.25 RPO), and wickets in hand.",
        "Actual persisted match records remain completely unmodified.",
    ]

    return WhatIfResponse(
        match_id=match.id,
        base_seq=base_seq,
        is_simulated=True,
        actual=WhatIfScenarioState(
            runs=base_state.runs,
            wickets=base_state.wickets,
            overs=base_state.overs,
            run_rate=base_state.run_rate,
            runs_needed=act_needed,
            required_run_rate=base_state.required_run_rate,
            batting_win_pct=act_bat_pct,
            bowling_win_pct=act_bowl_pct,
        ),
        simulated=WhatIfScenarioState(
            runs=sim_runs,
            wickets=sim_wickets,
            overs=format_overs(sim_legal),
            run_rate=sim_crr,
            runs_needed=sim_needed,
            required_run_rate=sim_rrr,
            batting_win_pct=sim_bat_pct,
            bowling_win_pct=sim_bowl_pct,
        ),
        assumptions=assumptions,
    )


def sync_player_match_stats(db: Session, match_id: str) -> None:
    """Persist normalized per-match, per-innings player stats from stored deliveries."""
    match = db.get(Match, match_id)
    if match is None:
        return
    all_balls = list(db.scalars(select(Ball).where(Ball.match_id == match_id).order_by(Ball.seq.asc())))
    innings_nums = sorted({b.innings for b in all_balls})
    for inn in innings_nums:
        inn_balls = [b for b in all_balls if b.innings == inn]
        state = _compute_state_for_balls(
            match=match,
            balls=inn_balls,
            all_balls_last_seq=max((b.seq for b in all_balls), default=0),
            innings_num=inn,
            simulator_running=False,
        )
        bat_map = {b.name: b for b in state.batters}
        bowl_map = {bw.name: bw for bw in state.bowlers}
        all_names = sorted(set(bat_map.keys()) | set(bowl_map.keys()))

        for name in all_names:
            b = bat_map.get(name)
            bw = bowl_map.get(name)
            legal_balls = 0
            if bw:
                parts = bw.overs.split(".")
                legal_balls = int(parts[0]) * 6 + int(parts[1])

            existing = db.scalar(
                select(PlayerMatchStat).where(
                    PlayerMatchStat.match_id == match_id,
                    PlayerMatchStat.innings == inn,
                    PlayerMatchStat.player_name == name,
                )
            )
            if existing is None:
                existing = PlayerMatchStat(match_id=match_id, innings=inn, player_name=name)
                db.add(existing)

            existing.bat_runs = b.runs if b else 0
            existing.bat_balls = b.balls if b else 0
            existing.bat_fours = b.fours if b else 0
            existing.bat_sixes = b.sixes if b else 0
            existing.bat_is_out = b.is_out if b else False
            existing.bat_strike_rate = b.strike_rate if b else 0.0
            existing.bowl_legal_balls = legal_balls
            existing.bowl_runs = bw.runs if bw else 0
            existing.bowl_wickets = bw.wickets if bw else 0
            existing.bowl_economy = bw.economy if bw else 0.0

    if innings_nums:
        db.commit()


def compute_historical_player_intelligence(db: Session, player_name: str) -> HistoricalPlayerIntelligenceResponse:
    # Ensure all matches with balls are synced into PlayerMatchStat
    match_ids_with_balls = list(db.scalars(select(Ball.match_id).distinct()))
    for mid in match_ids_with_balls:
        sync_player_match_stats(db, mid)

    rows = db.execute(
        select(PlayerMatchStat, Match.title)
        .join(Match, Match.id == PlayerMatchStat.match_id)
        .where(PlayerMatchStat.player_name.ilike(player_name.strip()))
        .order_by(Match.created_at.asc(), PlayerMatchStat.innings.asc())
    ).all()

    if not rows:
        return HistoricalPlayerIntelligenceResponse(
            player_name=player_name.strip(),
            matches_played=0,
            innings_count=0,
            total_bat_runs=0,
            total_bat_balls=0,
            career_strike_rate=0.0,
            total_bowl_wickets=0,
            total_bowl_runs=0,
            career_economy=0.0,
            consistency_std_dev=None,
            consistency_label="No persisted match records for this player",
            sample_size_label="0 matches · 0 balls",
            data_coverage_label="No persisted history",
            match_trends=[],
        )

    trends: list[PlayerTrendMatchPoint] = []
    match_ids_seen: set[str] = set()
    bat_runs_list: list[int] = []
    tot_runs = tot_balls = tot_wkts = tot_bowl_runs = tot_legal = 0

    for stat, m_title in rows:
        match_ids_seen.add(stat.match_id)
        tot_runs += stat.bat_runs
        tot_balls += stat.bat_balls
        tot_wkts += stat.bowl_wickets
        tot_bowl_runs += stat.bowl_runs
        tot_legal += stat.bowl_legal_balls
        if stat.bat_balls > 0 or stat.bat_runs > 0:
            bat_runs_list.append(stat.bat_runs)
        trends.append(
            PlayerTrendMatchPoint(
                match_id=stat.match_id,
                match_title=m_title,
                innings=stat.innings,
                bat_runs=stat.bat_runs,
                bat_balls=stat.bat_balls,
                bat_strike_rate=stat.bat_strike_rate,
                bowl_overs=format_overs(stat.bowl_legal_balls),
                bowl_runs=stat.bowl_runs,
                bowl_wickets=stat.bowl_wickets,
                bowl_economy=stat.bowl_economy,
            )
        )

    matches_played = len(match_ids_seen)
    career_sr = round((tot_runs / tot_balls) * 100.0, 1) if tot_balls > 0 else 0.0
    career_econ = round(tot_bowl_runs / (tot_legal / 6.0), 2) if tot_legal > 0 else 0.0

    std_dev = None
    if len(bat_runs_list) >= 2:
        std_dev = round(statistics.pstdev(bat_runs_list), 2)
        consistency_label = "Consistent" if std_dev <= 12.0 else ("Moderate variance" if std_dev <= 25.0 else "High variance")
    elif matches_played == 1:
        consistency_label = "Insufficient sample (1 match)"
    else:
        consistency_label = "Bowling-only sample"

    coverage = "Multi-match persisted history" if matches_played >= 2 else "Single-match only (no prior matches stored)"
    sample_label = f"{matches_played} match(es) · {tot_balls} balls faced · {format_overs(tot_legal)} ov bowled"

    return HistoricalPlayerIntelligenceResponse(
        player_name=rows[0][0].player_name,
        matches_played=matches_played,
        innings_count=len(rows),
        total_bat_runs=tot_runs,
        total_bat_balls=tot_balls,
        career_strike_rate=career_sr,
        total_bowl_wickets=tot_wkts,
        total_bowl_runs=tot_bowl_runs,
        career_economy=career_econ,
        consistency_std_dev=std_dev,
        consistency_label=consistency_label,
        sample_size_label=sample_label,
        data_coverage_label=coverage,
        match_trends=trends,
    )


def compute_player_battles(
    match: Match,
    all_balls: list[Ball],
    innings: int | None = None,
    batter_filter: str | None = None,
    bowler_filter: str | None = None,
    scope: str = "match",
    db: Session | None = None,
) -> PlayerBattlesResponse:
    available_innings = sorted({b.innings for b in all_balls}) or [1]
    selected_innings = (
        innings
        if innings in available_innings
        else (match.current_innings if match.current_innings in available_innings else available_innings[-1])
    )

    sample_matches_count = 1
    historical_available = False
    historical_note = "Displaying persisted deliveries from this match only."

    if scope == "historical" and db is not None:
        all_db_balls = list(db.scalars(select(Ball).order_by(Ball.match_id.asc(), Ball.seq.asc())))
        sample_matches_count = len({b.match_id for b in all_db_balls})
        inn_balls = all_db_balls
        historical_available = sample_matches_count >= 2
        historical_note = (
            f"Aggregated across {sample_matches_count} persisted matches."
            if historical_available
            else "Only 1 match is stored in the database; showing available persisted deliveries."
        )
    else:
        inn_balls = [b for b in all_balls if b.innings == selected_innings]
        if db is not None:
            total_matches = len(set(db.scalars(select(Ball.match_id).distinct())))
            sample_matches_count = max(1, total_matches)
            historical_available = total_matches >= 2
            if not historical_available:
                historical_note = "Historical cross-match records are not stored yet (only 1 match in DB); displaying persisted deliveries from this match."

    batters_set = sorted({b.striker for b in inn_balls})
    bowlers_set = sorted({b.bowler for b in inn_balls})

    agg: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"balls": 0, "legal": 0, "runs": 0, "conceded": 0, "dots": 0, "fours": 0, "sixes": 0, "wickets": 0}
    )

    for b in inn_balls:
        key = (b.striker, b.bowler)
        row = agg[key]
        if b.extra_type != "wide":
            row["balls"] += 1
        if b.is_legal:
            row["legal"] += 1
        row["runs"] += b.runs_off_bat
        row["conceded"] += b.runs_off_bat + (b.extras if b.extra_type in ("wide", "noball", None) else 0)
        if b.is_legal and b.runs_off_bat == 0 and b.extras == 0:
            row["dots"] += 1
        if b.runs_off_bat == 4:
            row["fours"] += 1
        elif b.runs_off_bat == 6:
            row["sixes"] += 1
        if b.is_wicket and b.wicket_type != "run out":
            row["wickets"] += 1

    battles: list[PlayerBattleStat] = []
    for (bat, bowl), st in agg.items():
        if batter_filter and batter_filter.strip().lower() != bat.lower():
            continue
        if bowler_filter and bowler_filter.strip().lower() != bowl.lower():
            continue
        sr = round((st["runs"] / st["balls"]) * 100.0, 1) if st["balls"] > 0 else 0.0
        econ = round(st["conceded"] / (st["legal"] / 6.0), 2) if st["legal"] > 0 else 0.0
        battles.append(
            PlayerBattleStat(
                batter=bat,
                bowler=bowl,
                balls=st["balls"],
                runs=st["runs"],
                dots=st["dots"],
                fours=st["fours"],
                sixes=st["sixes"],
                wickets=st["wickets"],
                strike_rate=sr,
                bowler_economy=econ,
            )
        )

    battles.sort(key=lambda x: (-x.runs, -x.balls, x.batter))

    return PlayerBattlesResponse(
        match_id=match.id,
        selected_innings=selected_innings,
        available_innings=available_innings,
        battles=battles,
        batters=batters_set,
        bowlers=bowlers_set,
        scope="historical" if scope == "historical" else "match",
        sample_matches_count=sample_matches_count,
        historical_available=historical_available,
        historical_note=historical_note,
    )
