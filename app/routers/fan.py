from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import Match, MatchFavourite, Prediction, User
from app.schemas import GlobalLeaderboardResponse, LeaderboardEntry, MatchSummary
from app.services.cricket import compute_match_state
from app.services.simulator import is_simulator_running

router = APIRouter(tags=["fan"])


@router.get("/api/leaderboard/global", response_model=GlobalLeaderboardResponse)
def get_global_leaderboard(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    base_query = (
        select(
            User.id,
            User.username,
            func.coalesce(func.sum(Prediction.points_awarded), 0).label("total_points"),
            func.count(Prediction.id).label("predictions_count"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 10, 1), else_=0)), 0).label("exact_hits"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 3, 1), else_=0)), 0).label("adjacent_hits"),
        )
        .join(Prediction, Prediction.user_id == User.id)
        .where(User.is_active.is_(True))
        .group_by(User.id, User.username)
        .order_by(func.coalesce(func.sum(Prediction.points_awarded), 0).desc(), User.username.asc())
    )

    all_rows = db.execute(base_query).all()
    total = len(all_rows)
    sliced = all_rows[offset : offset + limit]

    items = [
        LeaderboardEntry(
            rank=offset + idx,
            user_id=row.id,
            username=row.username,
            total_points=int(row.total_points or 0),
            predictions_count=int(row.predictions_count or 0),
            exact_hits=int(row.exact_hits or 0),
            adjacent_hits=int(row.adjacent_hits or 0),
        )
        for idx, row in enumerate(sliced, start=1)
    ]
    return GlobalLeaderboardResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/api/favourites", response_model=list[MatchSummary])
def list_user_favourites(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.models import Ball

    fav_matches = list(
        db.scalars(
            select(Match)
            .join(MatchFavourite, MatchFavourite.match_id == Match.id)
            .where(MatchFavourite.user_id == current_user.id)
            .order_by(MatchFavourite.created_at.desc())
        )
    )
    summaries: list[MatchSummary] = []
    for m in fav_matches:
        balls = list(db.scalars(select(Ball).where(Ball.match_id == m.id).order_by(Ball.seq.asc())))
        detail = compute_match_state(m, balls, simulator_running=is_simulator_running(m.id))
        summaries.append(MatchSummary(**detail.model_dump(exclude={"batters", "bowlers", "recent_balls"})))
    return summaries
