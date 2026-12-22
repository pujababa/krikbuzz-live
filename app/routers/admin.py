from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.database import get_db
from app.models import Ball, ChatMessage, Match, Prediction, User
from app.schemas import (
    AdminStatsResponse,
    AdminUserUpdateRequest,
    ChatMessageResponse,
    UserResponse,
)
from app.services.simulator import is_simulator_running
from app.services.ws_manager import ws_manager

router = APIRouter(prefix="/api/admin", tags=["admin"])

_MODERATION_LOG: list[dict] = []


@router.get("/users", response_model=list[UserResponse])
def admin_list_users(
    q: str | None = Query(default=None, max_length=100),
    role: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(User)
    if q and q.strip():
        pat = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.username.ilike(pat), User.email.ilike(pat)))
    if role in ("fan", "admin"):
        stmt = stmt.where(User.role == role)
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    users = list(db.scalars(stmt.order_by(User.created_at.desc())))
    return [UserResponse.model_validate(u) for u in users]


@router.patch("/users/{user_id}", response_model=UserResponse)
def admin_update_user(
    user_id: int,
    payload: AdminUserUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    new_role = payload.role if payload.role is not None else target.role
    new_active = payload.is_active if payload.is_active is not None else target.is_active

    # Prevent deactivating or demoting the last active admin
    if target.role == "admin" and target.is_active and (new_role != "admin" or not new_active):
        active_admins = db.scalar(
            select(func.count(User.id)).where(User.role == "admin", User.is_active.is_(True))
        ) or 0
        if active_admins <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate or demote the last active admin.",
            )

    target.role = new_role
    target.is_active = new_active
    db.commit()
    db.refresh(target)
    return UserResponse.model_validate(target)


@router.get("/chat", response_model=list[ChatMessageResponse])
def admin_list_chat(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    msgs = list(
        db.scalars(
            select(ChatMessage)
            .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
            .limit(limit)
        )
    )
    return [ChatMessageResponse.model_validate(m) for m in msgs]


@router.delete("/chat/{msg_id}")
async def admin_delete_chat(
    msg_id: int,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    msg = db.get(ChatMessage, msg_id)
    if msg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat message not found")

    match_id = msg.match_id
    _MODERATION_LOG.append(
        {
            "msg_id": msg.id,
            "match_id": match_id,
            "username": msg.username,
            "deleted_by": admin_user.username,
            "deleted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    db.delete(msg)
    db.commit()

    await ws_manager.broadcast(
        match_id,
        {"type": "chat_deleted", "id": msg_id, "match_id": match_id},
    )
    return {"status": "deleted", "id": msg_id}


@router.get("/stats", response_model=AdminStatsResponse)
def admin_stats(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    total_users = db.scalar(select(func.count(User.id))) or 0
    active_users = db.scalar(select(func.count(User.id)).where(User.is_active.is_(True))) or 0
    total_matches = db.scalar(select(func.count(Match.id))) or 0
    total_balls = db.scalar(select(func.count(Ball.id))) or 0
    total_predictions = db.scalar(select(func.count(Prediction.id))) or 0
    total_chat_messages = db.scalar(select(func.count(ChatMessage.id))) or 0

    settled = db.scalar(select(func.count(Prediction.id)).where(Prediction.points_awarded.is_not(None))) or 0
    accurate = db.scalar(select(func.count(Prediction.id)).where(Prediction.points_awarded > 0)) or 0
    accuracy_pct = round((accurate / settled) * 100.0, 1) if settled > 0 else 0.0

    match_ids = list(db.scalars(select(Match.id)))
    running = [mid for mid in match_ids if is_simulator_running(mid)]

    ws_perf = ws_manager.performance_metrics()
    return AdminStatsResponse(
        active_ws_connections=ws_perf["active_connections"],
        ws_total_broadcasts=ws_perf["total_broadcasts"],
        ws_dropped_events=ws_perf["dropped_events"],
        ws_avg_broadcast_ms=ws_perf["avg_broadcast_ms"],
        total_users=int(total_users),
        active_users=int(active_users),
        total_matches=int(total_matches),
        total_balls=int(total_balls),
        total_predictions=int(total_predictions),
        total_chat_messages=int(total_chat_messages),
        running_simulators=running,
        prediction_accuracy_pct=accuracy_pct,
        moderation_actions_count=len(_MODERATION_LOG),
    )
