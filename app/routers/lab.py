import asyncio
import time
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import Ball, Match, User
from app.schemas import (
    AIMatchReportResponse,
    HistoricalPlayerIntelligenceResponse,
    PlayerBattlesResponse,
    ReplaySnapshotResponse,
    SystemCommandCenterResponse,
    WhatIfRequest,
    WhatIfResponse,
)
from app.services.ai import generate_structured_match_report, render_match_report_pdf
from app.services.cricket import compute_match_analytics, compute_match_state
from app.services.intelligence_lab import (
    compute_historical_player_intelligence,
    compute_player_battles,
    compute_replay_snapshot,
    compute_what_if,
)
from app.services.simulator import is_simulator_running
from app.services.ws_manager import ws_manager

router = APIRouter(tags=["intelligence-lab"])


def _get_match_and_balls(db: Session, match_id: str) -> tuple[Match, list[Ball]]:
    match = db.get(Match, match_id)
    if match is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
    balls = list(db.scalars(select(Ball).where(Ball.match_id == match_id).order_by(Ball.seq.asc())))
    return match, balls


@router.get("/api/matches/{match_id}/lab/replay", response_model=ReplaySnapshotResponse)
def lab_match_replay(
    match_id: str,
    seq: int | None = Query(default=None, ge=0),
    innings: int | None = Query(default=None, ge=1, le=2),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match, balls = _get_match_and_balls(db, match_id)
    return compute_replay_snapshot(match, balls, seq=seq, innings=innings)


@router.post("/api/matches/{match_id}/lab/what-if", response_model=WhatIfResponse)
def lab_what_if(
    match_id: str,
    payload: WhatIfRequest,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match, balls = _get_match_and_balls(db, match_id)
    return compute_what_if(match, balls, payload)


@router.get("/api/matches/{match_id}/lab/battles", response_model=PlayerBattlesResponse)
def lab_player_battles(
    match_id: str,
    innings: int | None = Query(default=None, ge=1, le=2),
    batter: str | None = Query(default=None, max_length=80),
    bowler: str | None = Query(default=None, max_length=80),
    scope: str = Query(default="match"),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match, balls = _get_match_and_balls(db, match_id)
    return compute_player_battles(
        match,
        balls,
        innings=innings,
        batter_filter=batter,
        bowler_filter=bowler,
        scope=scope,
        db=db,
    )


@router.get("/api/players/{player_name}/intelligence", response_model=HistoricalPlayerIntelligenceResponse)
def player_historical_intelligence(
    player_name: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return compute_historical_player_intelligence(db, player_name)


@router.post("/api/matches/{match_id}/lab/report", response_model=AIMatchReportResponse)
async def lab_ai_report(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match, balls = _get_match_and_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    analytics = compute_match_analytics(match, balls)
    return await generate_structured_match_report(detail, analytics, balls)


@router.post("/api/matches/{match_id}/lab/report/pdf")
async def lab_ai_report_pdf(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match, balls = _get_match_and_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    analytics = compute_match_analytics(match, balls)
    report = await generate_structured_match_report(detail, analytics, balls)
    pdf_bytes = render_match_report_pdf(report)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="krikbuzz-{match_id}-report.pdf"'},
    )


@router.get("/api/admin/command-center", response_model=SystemCommandCenterResponse)
async def admin_command_center(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    db_ok = False
    db_ms = 0.0
    t0 = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
        db_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception as exc:
        ws_manager.record_error(f"DB health check failed: {exc}")

    ws_perf = ws_manager.performance_metrics()
    match_ids = list(db.scalars(select(Match.id)))
    running = [mid for mid in match_ids if is_simulator_running(mid)]

    try:
        bg_tasks = len(asyncio.all_tasks())
    except RuntimeError:
        bg_tasks = 0

    redis_mode = (
        "redis_pubsub"
        if ws_manager.redis_connected
        else ("local_fallback" if ws_manager.redis_enabled else "single_instance_local")
    )

    return SystemCommandCenterResponse(
        api_health="ok",
        database_connected=db_ok,
        database_latency_ms=db_ms,
        redis_configured=ws_manager.redis_enabled,
        redis_connected=ws_manager.redis_connected,
        redis_mode=redis_mode,
        redis_reconnect_attempts=ws_perf["redis_reconnect_attempts"],
        redis_last_error=ws_perf["redis_last_error"],
        active_ws_connections=ws_perf["active_connections"],
        ws_total_broadcasts=ws_perf["total_broadcasts"],
        ws_dropped_events=ws_perf["dropped_events"],
        ws_avg_broadcast_ms=ws_perf["avg_broadcast_ms"],
        running_simulators=running,
        background_tasks_count=bg_tasks,
        recent_errors=ws_manager.get_recent_errors(),
    )
