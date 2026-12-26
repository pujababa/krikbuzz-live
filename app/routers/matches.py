from datetime import datetime, timezone
import math
import time
from collections import defaultdict, deque
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import Ball, ChatMessage, Match, MatchFavourite, Prediction, User
from app.schemas import (
    AIPlayerAnalysisRequest,
    AIPlayerAnalysisResponse,
    AIPlayerCompareRequest,
    AIPlayerCompareResponse,
    AISummaryResponse,
    AITacticalResponse,
    AskRequest,
    AskResponse,
    BallEvent,
    BallsResponse,
    ChatCreate,
    ChatMessageResponse,
    FavouriteResponse,
    LeaderboardEntry,
    MatchAnalytics,
    MatchCreateRequest,
    MatchDetail,
    MatchSummary,
    MatchUpdateRequest,
    PredictionCreate,
    PredictionResponse,
    SimulateRequest,
    SimulateResponse,
)
from app.services.ai import (
    analyze_player_performance,
    answer_match_question,
    compare_players,
    generate_match_summary,
    generate_tactical_brief,
    moderate_chat_message,
)
from app.services.cricket import (
    ball_to_event,
    compute_match_analytics,
    compute_match_state,
    ensure_demo_seed,
)
from app.services.simulator import (
    deliver_next_ball,
    is_simulator_running,
    reset_match,
    start_simulator,
    stop_simulator,
)
from app.services.ws_manager import ws_manager

router = APIRouter(prefix="/api/matches", tags=["matches"])

# Sliding window rate limiter: max 5 messages per 10 seconds per user
_CHAT_RATE_WINDOW: dict[int, deque[float]] = defaultdict(deque)
CHAT_MAX_MESSAGES = 5
CHAT_WINDOW_SECONDS = 10.0
_monotonic = time.monotonic


def _get_match_or_404(db: Session, match_id: str) -> Match:
    match = db.get(Match, match_id)
    if match is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
    return match


def _get_match_balls(db: Session, match_id: str) -> list[Ball]:
    return list(db.scalars(select(Ball).where(Ball.match_id == match_id).order_by(Ball.seq.asc())))


@router.get("", response_model=list[MatchSummary])
def list_matches(
    q: str | None = Query(default=None, max_length=100),
    status_filter: str | None = Query(default=None, alias="status"),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(Match)
    if status_filter and status_filter.strip().lower() in ("upcoming", "live", "completed"):
        stmt = stmt.where(Match.status == status_filter.strip().lower())
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Match.title.ilike(pattern),
                Match.team_a.ilike(pattern),
                Match.team_b.ilike(pattern),
                Match.team_a_short.ilike(pattern),
                Match.team_b_short.ilike(pattern),
                Match.venue.ilike(pattern),
            )
        )
    matches = list(db.scalars(stmt.order_by(Match.created_at.asc())))
    summaries: list[MatchSummary] = []
    for m in matches:
        balls = _get_match_balls(db, m.id)
        detail = compute_match_state(m, balls, simulator_running=is_simulator_running(m.id))
        summaries.append(MatchSummary(**detail.model_dump(exclude={"batters", "bowlers", "recent_balls"})))
    return summaries


@router.post("", response_model=MatchSummary, status_code=status.HTTP_201_CREATED)
def create_match(
    payload: MatchCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.get(Match, payload.id) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Match '{payload.id}' already exists")

    match = Match(
        id=payload.id,
        title=payload.title,
        format=payload.format,
        venue=payload.venue,
        status=payload.status,
        team_a=payload.team_a,
        team_a_short=payload.team_a_short.upper(),
        team_b=payload.team_b,
        team_b_short=payload.team_b_short.upper(),
        batting_team=payload.batting_team,
        bowling_team=payload.bowling_team,
        total_overs=payload.total_overs,
    )
    db.add(match)
    db.commit()
    db.refresh(match)
    detail = compute_match_state(match, [], simulator_running=False)
    return MatchSummary(**detail.model_dump(exclude={"batters", "bowlers", "recent_balls"}))


@router.patch("/{match_id}", response_model=MatchSummary)
def update_match(
    match_id: str,
    payload: MatchUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(match, field, value)
    db.commit()
    db.refresh(match)
    balls = _get_match_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    return MatchSummary(**detail.model_dump(exclude={"batters", "bowlers", "recent_balls"}))


@router.post("/{match_id}/favourite", response_model=FavouriteResponse, status_code=status.HTTP_201_CREATED)
def add_favourite(
    match_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)
    existing = db.scalar(
        select(MatchFavourite).where(
            MatchFavourite.user_id == current_user.id,
            MatchFavourite.match_id == match_id,
        )
    )
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Match is already in your favourites")

    fav = MatchFavourite(user_id=current_user.id, match_id=match_id)
    db.add(fav)
    db.commit()
    db.refresh(fav)
    return FavouriteResponse.model_validate(fav)


@router.delete("/{match_id}/favourite", status_code=status.HTTP_204_NO_CONTENT)
def remove_favourite(
    match_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    fav = db.scalar(
        select(MatchFavourite).where(
            MatchFavourite.user_id == current_user.id,
            MatchFavourite.match_id == match_id,
        )
    )
    if not fav:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Favourite not found")
    db.delete(fav)
    db.commit()
    return None


@router.get("/{match_id}", response_model=MatchDetail)
def get_match_detail(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    return compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))


@router.get("/{match_id}/analytics", response_model=MatchAnalytics)
def get_match_analytics(
    match_id: str,
    innings: int | None = Query(default=None, ge=1, le=2),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    return compute_match_analytics(match, balls, innings=innings)


@router.get("/{match_id}/balls", response_model=BallsResponse)
def get_match_balls(
    match_id: str,
    since: int = Query(default=0, ge=0),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)
    balls = list(
        db.scalars(
            select(Ball)
            .where(Ball.match_id == match_id, Ball.seq > since)
            .order_by(Ball.seq.asc())
        )
    )
    return BallsResponse(balls=[ball_to_event(b) for b in balls])


@router.post("/{match_id}/predictions", response_model=PredictionResponse, status_code=status.HTTP_201_CREATED)
def create_prediction(
    match_id: str,
    payload: PredictionCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    if match.status == "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Predictions are locked because the match has already completed.",
        )
    if payload.over_number > match.total_overs:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Over number cannot exceed {match.total_overs}",
        )

    target_innings = payload.innings or match.current_innings
    if target_innings < match.current_innings:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Predictions for innings {target_innings} are locked because the innings has already completed.",
        )

    balls = _get_match_balls(db, match_id)
    state = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    completed_overs = state.legal_balls // 6

    # Lock predictions once an over has started in the active innings
    if target_innings == match.current_innings and (
        payload.over_number <= completed_overs
        or (payload.over_number == state.current_over_number and state.current_over_started)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Predictions for over {payload.over_number} are locked because the over has already started or completed.",
        )

    existing = db.scalar(
        select(Prediction).where(
            Prediction.match_id == match_id,
            Prediction.user_id == current_user.id,
            Prediction.innings == target_innings,
            Prediction.over_number == payload.over_number,
        )
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You have already submitted a prediction for innings {target_innings}, over {payload.over_number}.",
        )

    pred = Prediction(
        match_id=match_id,
        user_id=current_user.id,
        innings=target_innings,
        over_number=payload.over_number,
        bucket=payload.bucket,
    )
    db.add(pred)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only one prediction per user per innings per over is allowed (innings {target_innings}, over {payload.over_number}).",
        ) from exc

    db.refresh(pred)
    return PredictionResponse.model_validate(pred)


@router.get("/{match_id}/predictions", response_model=list[PredictionResponse])
def list_my_predictions(
    match_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)
    preds = list(
        db.scalars(
            select(Prediction)
            .where(Prediction.match_id == match_id, Prediction.user_id == current_user.id)
            .order_by(Prediction.innings.desc(), Prediction.over_number.desc())
        )
    )
    return [PredictionResponse.model_validate(p) for p in preds]


@router.get("/{match_id}/leaderboard", response_model=list[LeaderboardEntry])
def get_leaderboard(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)
    rows = db.execute(
        select(
            User.id,
            User.username,
            func.coalesce(func.sum(Prediction.points_awarded), 0).label("total_points"),
            func.count(Prediction.id).label("predictions_count"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 10, 1), else_=0)), 0).label("exact_hits"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 3, 1), else_=0)), 0).label("adjacent_hits"),
        )
        .join(Prediction, Prediction.user_id == User.id)
        .where(Prediction.match_id == match_id, User.is_active.is_(True))
        .group_by(User.id, User.username)
        .order_by(func.coalesce(func.sum(Prediction.points_awarded), 0).desc(), User.username.asc())
    ).all()

    return [
        LeaderboardEntry(
            rank=idx,
            user_id=row.id,
            username=row.username,
            total_points=int(row.total_points or 0),
            predictions_count=int(row.predictions_count or 0),
            exact_hits=int(row.exact_hits or 0),
            adjacent_hits=int(row.adjacent_hits or 0),
        )
        for idx, row in enumerate(rows, start=1)
    ]


@router.get("/{match_id}/chat", response_model=list[ChatMessageResponse])
def list_chat_messages(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)
    msgs = list(
        db.scalars(
            select(ChatMessage)
            .where(ChatMessage.match_id == match_id)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(50)
        )
    )
    return [ChatMessageResponse.model_validate(m) for m in reversed(msgs)]


@router.post("/{match_id}/chat", response_model=ChatMessageResponse, status_code=status.HTTP_201_CREATED)
async def post_chat_message(
    match_id: str,
    payload: ChatCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_match_or_404(db, match_id)

    now = _monotonic()
    window = _CHAT_RATE_WINDOW[current_user.id]
    while window and (now - window[0]) > CHAT_WINDOW_SECONDS:
        window.popleft()
    if len(window) >= CHAT_MAX_MESSAGES:
        retry_after = max(1, math.ceil(CHAT_WINDOW_SECONDS - (now - window[0])))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded: maximum 5 messages per 10 seconds.",
            headers={"Retry-After": str(retry_after)},
        )

    # Atomically reserve a slot before awaiting moderation so concurrent requests
    # from the same user cannot bypass the 5-message rolling window.
    reserved_ts = now
    window.append(reserved_ts)
    try:
        allowed, reason = await moderate_chat_message(payload.message)
    except Exception:
        try:
            window.remove(reserved_ts)
        except ValueError:
            pass
        raise
    if not allowed:
        try:
            window.remove(reserved_ts)
        except ValueError:
            pass
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=reason,
        )

    msg = ChatMessage(
        match_id=match_id,
        user_id=current_user.id,
        username=current_user.username,
        message=payload.message.strip(),
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)

    resp = ChatMessageResponse.model_validate(msg)
    await ws_manager.broadcast(
        match_id,
        {
            "type": "chat",
            "message": resp.model_dump(mode="json"),
        },
    )
    return resp


@router.post("/{match_id}/ask", response_model=AskResponse)
async def ask_the_match(
    match_id: str,
    payload: AskRequest,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    snapshot_at = datetime.now(timezone.utc).isoformat()
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    analytics = compute_match_analytics(match, balls)
    resp = await answer_match_question(payload.question, detail, analytics, balls)
    return resp.model_copy(
        update={
            "snapshot_seq": detail.last_seq,
            "snapshot_at": snapshot_at,
        }
    )


@router.post("/{match_id}/ai-summary", response_model=AISummaryResponse)
async def ai_match_summary(
    match_id: str,
    innings: int | None = Query(default=None, ge=1, le=2),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    all_balls = _get_match_balls(db, match_id)
    target_innings = innings if innings is not None else match.current_innings
    inn_balls = [b for b in all_balls if b.innings == target_innings]
    detail = compute_match_state(
        match,
        all_balls if innings is None else inn_balls,
        simulator_running=is_simulator_running(match_id),
    )
    if innings is not None:
        detail = detail.model_copy(update={"current_innings": target_innings})
    analytics = compute_match_analytics(match, all_balls, innings=target_innings)
    summary = await generate_match_summary(detail, analytics, inn_balls if innings is not None else all_balls)
    return summary.model_copy(update={"innings": target_innings})


@router.post("/{match_id}/ai-player-analysis", response_model=AIPlayerAnalysisResponse)
async def ai_player_analysis(
    match_id: str,
    payload: AIPlayerAnalysisRequest,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    result = await analyze_player_performance(payload.player_name, payload.role, detail)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Player '{payload.player_name}' has no recorded statistics in this match.",
        )
    return result


@router.post("/{match_id}/ai-tactical", response_model=AITacticalResponse)
async def ai_tactical_brief(
    match_id: str,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    analytics = compute_match_analytics(match, balls)
    return await generate_tactical_brief(detail, analytics, balls)


@router.post("/{match_id}/ai-compare", response_model=AIPlayerCompareResponse)
async def ai_compare_players(
    match_id: str,
    payload: AIPlayerCompareRequest,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)
    balls = _get_match_balls(db, match_id)
    detail = compute_match_state(match, balls, simulator_running=is_simulator_running(match_id))
    result = await compare_players(payload.player_a, payload.player_b, detail)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or both selected players have no recorded statistics in this match.",
        )
    return result


@router.post("/{match_id}/simulate", response_model=SimulateResponse)
async def simulate_match(
    match_id: str,
    payload: SimulateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    match = _get_match_or_404(db, match_id)

    if payload.action == "start":
        start_simulator(match_id, payload.interval_seconds)
        balls = _get_match_balls(db, match_id)
        state = compute_match_state(match, balls, simulator_running=True)
        return SimulateResponse(
            status="simulator_started",
            simulator_running=True,
            match=MatchSummary(**state.model_dump(exclude={"batters", "bowlers", "recent_balls"})),
        )

    if payload.action == "stop":
        stop_simulator(match_id)
        balls = _get_match_balls(db, match_id)
        state = compute_match_state(match, balls, simulator_running=False)
        return SimulateResponse(
            status="simulator_stopped",
            simulator_running=False,
            match=MatchSummary(**state.model_dump(exclude={"batters", "bowlers", "recent_balls"})),
        )

    if payload.action == "reset":
        reset_match(db, match_id)
        ensure_demo_seed(db)
        balls = _get_match_balls(db, match_id)
        state = compute_match_state(match, balls, simulator_running=False)
        await ws_manager.broadcast(
            match_id,
            {"type": "scoreboard", "match": state.model_dump(mode="json")},
        )
        return SimulateResponse(
            status="match_reset",
            simulator_running=False,
            match=MatchSummary(**state.model_dump(exclude={"batters", "bowlers", "recent_balls"})),
        )

    # "step" or "custom"
    event, summary = await deliver_next_ball(db, match_id, custom=payload if payload.action == "custom" else None)
    return SimulateResponse(
        status="ball_delivered" if event else "match_completed",
        simulator_running=is_simulator_running(match_id),
        ball=event,
        match=summary,
    )
