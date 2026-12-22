import asyncio
import logging
import random
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Ball, Match, Prediction
from app.schemas import BallEvent, MatchSummary, SimulateRequest
from app.services.ai import generate_ai_commentary_task
from app.services.cricket import (
    TEAM_A_LINEUP,
    TEAM_B_BOWLERS,
    ball_to_event,
    compute_match_state,
    settle_completed_over_predictions,
)
from app.services.intelligence_lab import sync_player_match_stats
from app.services.ws_manager import ws_manager

_SIMULATOR_TASKS: dict[str, asyncio.Task] = {}
_LAST_SEQ_BY_MATCH: dict[str, int] = {}
_MATCH_DELIVERY_LOCKS: dict[str, asyncio.Lock] = {}
_SIM_LOCK_TTL_SECONDS = 10
logger = logging.getLogger(__name__)


def _get_delivery_lock(match_id: str) -> asyncio.Lock:
    lock = _MATCH_DELIVERY_LOCKS.get(match_id)
    if lock is None:
        lock = asyncio.Lock()
        _MATCH_DELIVERY_LOCKS[match_id] = lock
    return lock


def is_simulator_running(match_id: str) -> bool:
    task = _SIMULATOR_TASKS.get(match_id)
    return task is not None and not task.done()


async def _acquire_or_renew_sim_lock(match_id: str) -> bool:
    if not ws_manager.redis_connected or ws_manager._redis_client is None:
        return True
    lock_key = f"krikbuzz:sim_lock:{match_id}"
    try:
        current = await ws_manager._redis_client.get(lock_key)
        if current is None:
            acquired = await ws_manager._redis_client.set(
                lock_key, ws_manager.instance_id, ex=_SIM_LOCK_TTL_SECONDS, nx=True
            )
            return bool(acquired)
        if current == ws_manager.instance_id:
            await ws_manager._redis_client.expire(lock_key, _SIM_LOCK_TTL_SECONDS)
            return True
        return False
    except Exception:
        return True


def _pick_random_delivery(striker: str, bowler: str) -> dict:
    roll = random.random()
    if roll < 0.06:
        return {
            "runs_off_bat": 0,
            "extras": 1,
            "extra_type": "wide",
            "is_legal": False,
            "is_wicket": False,
            "wicket_type": None,
            "commentary": f"Wide! {bowler} pushes it down the leg side past {striker}.",
        }
    if roll < 0.09:
        runs = random.choice([0, 1, 4])
        return {
            "runs_off_bat": runs,
            "extras": 1,
            "extra_type": "noball",
            "is_legal": False,
            "is_wicket": False,
            "wicket_type": None,
            "commentary": f"No ball! {bowler} oversteps; {striker} scores {runs} off the bat.",
        }
    if roll < 0.14:
        wtype = random.choice(["caught", "bowled", "lbw"])
        return {
            "runs_off_bat": 0,
            "extras": 0,
            "extra_type": None,
            "is_legal": True,
            "is_wicket": True,
            "wicket_type": wtype,
            "commentary": f"OUT! {striker} is {wtype} by {bowler}! Big celebration from the bowling side.",
        }
    if roll < 0.24:
        return {
            "runs_off_bat": 6,
            "extras": 0,
            "extra_type": None,
            "is_legal": True,
            "is_wicket": False,
            "wicket_type": None,
            "commentary": f"SIX! {striker} launches {bowler} high over deep mid-wicket!",
        }
    if roll < 0.42:
        return {
            "runs_off_bat": 4,
            "extras": 0,
            "extra_type": None,
            "is_legal": True,
            "is_wicket": False,
            "wicket_type": None,
            "commentary": f"FOUR! Crisp stroke from {striker}, racing to the boundary!",
        }
    if roll < 0.65:
        runs = random.choice([1, 2])
        return {
            "runs_off_bat": runs,
            "extras": 0,
            "extra_type": None,
            "is_legal": True,
            "is_wicket": False,
            "wicket_type": None,
            "commentary": f"{striker} works {bowler} into the gap for {runs} run(s).",
        }
    return {
        "runs_off_bat": 0,
        "extras": 0,
        "extra_type": None,
        "is_legal": True,
        "is_wicket": False,
        "wicket_type": None,
        "commentary": f"Dot ball. {bowler} hits a disciplined length, {striker} defends.",
    }


async def deliver_next_ball(db: Session, match_id: str, custom: SimulateRequest | None = None) -> tuple[BallEvent | None, MatchSummary]:
    async with _get_delivery_lock(match_id):
        return await _deliver_next_ball_locked(db, match_id, custom=custom)


async def _deliver_next_ball_locked(db: Session, match_id: str, custom: SimulateRequest | None = None) -> tuple[BallEvent | None, MatchSummary]:
    match = db.get(Match, match_id)
    if match is None:
        raise ValueError("Match not found")

    balls = list(db.scalars(select(Ball).where(Ball.match_id == match_id).order_by(Ball.seq.asc())))
    state = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))

    if state.wickets >= 10 or state.legal_balls >= match.total_overs * 6 or match.status == "completed":
        if match.status != "completed":
            match.status = "completed"
            db.commit()
        state = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
        return None, MatchSummary(**state.model_dump(exclude={"batters", "bowlers", "recent_balls"}))

    # Determine striker, non-striker, bowler
    active_batters = [b.name for b in state.batters if not b.is_out]
    striker = next((b.name for b in state.batters if b.on_strike and not b.is_out), None)
    if not striker:
        striker = active_batters[0] if active_batters else TEAM_A_LINEUP[0]
    non_striker = next((name for name in active_batters if name != striker), TEAM_A_LINEUP[1])

    completed_overs = state.legal_balls // 6
    over_number = completed_overs + 1
    bowler = TEAM_B_BOWLERS[(over_number - 1) % len(TEAM_B_BOWLERS)]

    if custom and custom.action == "custom":
        is_legal = custom.extra_type not in ("wide", "noball")
        extras = custom.extras
        if custom.extra_type in ("wide", "noball") and extras == 0:
            extras = 1
        d = {
            "runs_off_bat": custom.runs_off_bat,
            "extras": extras,
            "extra_type": custom.extra_type,
            "is_legal": is_legal,
            "is_wicket": custom.is_wicket,
            "wicket_type": custom.wicket_type or ("caught" if custom.is_wicket else None),
            "commentary": custom.commentary or f"{bowler} to {striker}, {custom.runs_off_bat + extras} run(s).",
        }
    else:
        d = _pick_random_delivery(striker, bowler)

    new_legal_total = state.legal_balls + (1 if d["is_legal"] else 0)
    ball_in_over = (state.legal_balls % 6) + 1 if d["is_legal"] else min((state.legal_balls % 6) + 1, 6)
    over_display = f"{new_legal_total // 6}.{new_legal_total % 6}"

    db_max_seq = db.scalar(select(func.max(Ball.seq)).where(Ball.match_id == match_id)) or 0
    floor_seq = _LAST_SEQ_BY_MATCH.get(match_id, 0)
    next_seq = max(db_max_seq, floor_seq) + 1
    _LAST_SEQ_BY_MATCH[match_id] = next_seq

    ball = Ball(
        match_id=match_id,
        seq=next_seq,
        innings=match.current_innings,
        over_number=over_number,
        ball_in_over=ball_in_over,
        over_display=over_display,
        striker=striker,
        non_striker=non_striker,
        bowler=bowler,
        runs_off_bat=d["runs_off_bat"],
        extras=d["extras"],
        extra_type=d["extra_type"],
        is_legal=d["is_legal"],
        is_wicket=d["is_wicket"],
        wicket_type=d["wicket_type"],
        dismissed_player=striker if d["is_wicket"] else None,
        commentary=d["commentary"],
    )
    db.add(ball)
    db.commit()
    db.refresh(ball)

    # Settle predictions if an over just completed
    if d["is_legal"] and new_legal_total % 6 == 0:
        settle_completed_over_predictions(db, match_id, over_number, innings=match.current_innings)

    # Keep normalized PlayerMatchStat table up to date
    sync_player_match_stats(db, match_id)

    balls.append(ball)
    updated_state = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    if updated_state.wickets >= 10 or updated_state.legal_balls >= match.total_overs * 6:
        match.status = "completed"
        db.commit()
        updated_state.status = "completed"

    event = ball_to_event(ball)
    summary = MatchSummary(**updated_state.model_dump(exclude={"batters", "bowlers", "recent_balls"}))

    # Broadcast ball event & scoreboard update over WebSocket
    await ws_manager.broadcast(match_id, event.model_dump(mode="json"))
    await ws_manager.broadcast(
        match_id,
        {
            "type": "scoreboard",
            "match": updated_state.model_dump(mode="json"),
        },
    )

    # Generate AI commentary asynchronously so it never blocks ball delivery
    asyncio.create_task(generate_ai_commentary_task(ball.id, match_id))

    return event, summary


def rollover_match_cycle(db: Session, match_id: str) -> None:
    """Start a fresh match cycle while preserving monotonic seq numbers across cycles."""
    db_max_seq = db.scalar(select(func.max(Ball.seq)).where(Ball.match_id == match_id)) or 0
    _LAST_SEQ_BY_MATCH[match_id] = max(_LAST_SEQ_BY_MATCH.get(match_id, 0), db_max_seq)
    match = db.get(Match, match_id)
    if match:
        match.status = "live"
        db.execute(delete(Ball).where(Ball.match_id == match_id))
        db.execute(delete(Prediction).where(Prediction.match_id == match_id))
        db.commit()


async def _simulator_loop(match_id: str, interval_seconds: float, loop_forever: bool = False) -> None:
    try:
        while True:
            await asyncio.sleep(interval_seconds)
            if not await _acquire_or_renew_sim_lock(match_id):
                continue
            db = SessionLocal()
            try:
                event, summary = await deliver_next_ball(db, match_id)
                if event is None or summary.status == "completed":
                    if loop_forever:
                        await asyncio.sleep(interval_seconds)
                        rollover_match_cycle(db, match_id)
                        match = db.get(Match, match_id)
                        if match:
                            state = compute_match_state(match, [], simulator_running=True)
                            await ws_manager.broadcast(
                                match_id,
                                {"type": "scoreboard", "match": state.model_dump(mode="json")},
                            )
                        continue
                    break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Simulator error for match %s: %s", match_id, exc)
                ws_manager.record_error(f"Simulator error ({match_id}): {exc}")
                if not loop_forever:
                    break
            finally:
                db.close()
    except asyncio.CancelledError:
        return


def start_simulator(match_id: str, interval_seconds: float = 3.0, loop_forever: bool = False) -> None:
    stop_simulator(match_id)
    _SIMULATOR_TASKS[match_id] = asyncio.create_task(_simulator_loop(match_id, interval_seconds, loop_forever=loop_forever))


def stop_simulator(match_id: str) -> None:
    task = _SIMULATOR_TASKS.pop(match_id, None)
    if task and not task.done():
        task.cancel()


def reset_match(db: Session, match_id: str) -> None:
    stop_simulator(match_id)
    match = db.get(Match, match_id)
    if match:
        match.status = "live"
        db.execute(delete(Ball).where(Ball.match_id == match_id))
        db.execute(delete(Prediction).where(Prediction.match_id == match_id))
        db.commit()
