from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.auth import (
    SESSION_COOKIE_NAME,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.config import get_settings
from app.database import get_db
from app.models import ChatMessage, Prediction, User
from app.schemas import (
    AuthResponse,
    BadgeResponse,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    UserProfileResponse,
    UserResponse,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=settings.access_token_expire_minutes * 60,
        path="/",
    )


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, response: Response, db: Session = Depends(get_db)):
    existing = db.scalar(
        select(User).where(or_(User.username == payload.username, User.email == payload.email.lower()))
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email already registered",
        )

    user = User(
        username=payload.username,
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role="fan",
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, user.username, user.role)
    _set_session_cookie(response, token)
    return AuthResponse(token=token, access_token=token, user=UserResponse.model_validate(user))


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    identifier = (payload.username or payload.email or "").strip()
    user = db.scalar(
        select(User).where(
            or_(User.username == identifier, User.email == identifier.lower())
        )
    )
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )

    token = create_access_token(user.id, user.username, user.role)
    _set_session_cookie(response, token)
    return AuthResponse(token=token, access_token=token, user=UserResponse.model_validate(user))


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return UserResponse.model_validate(current_user)


def _build_user_profile(user: User, db: Session) -> UserProfileResponse:
    agg = db.execute(
        select(
            func.coalesce(func.sum(Prediction.points_awarded), 0).label("total_points"),
            func.count(Prediction.id).label("predictions_count"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 10, 1), else_=0)), 0).label("exact_hits"),
            func.coalesce(func.sum(case((Prediction.points_awarded == 3, 1), else_=0)), 0).label("adjacent_hits"),
        ).where(Prediction.user_id == user.id)
    ).one()

    chat_count = db.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.user_id == user.id)) or 0
    total_points = int(agg.total_points or 0)
    predictions_count = int(agg.predictions_count or 0)
    exact_hits = int(agg.exact_hits or 0)
    adjacent_hits = int(agg.adjacent_hits or 0)

    badges: list[BadgeResponse] = []
    if predictions_count >= 1:
        badges.append(BadgeResponse(code="first_prediction", name="First Prediction", description="Submitted your first over prediction"))
    if exact_hits >= 1:
        badges.append(BadgeResponse(code="accurate_predictor", name="Accurate Predictor", description="Hit an exact over-runs bucket (10 pts)"))
    if total_points >= 20 or exact_hits >= 2:
        badges.append(BadgeResponse(code="cricket_expert", name="Cricket Expert", description="Reached 20+ prediction points or 2+ exact hits"))
    if chat_count >= 3:
        badges.append(BadgeResponse(code="active_fan", name="Active Fan", description="Posted 3+ messages in live fan chat"))

    return UserProfileResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        avatar_url=user.avatar_url,
        bio=user.bio,
        is_active=user.is_active,
        created_at=user.created_at,
        total_points=total_points,
        predictions_count=predictions_count,
        exact_hits=exact_hits,
        adjacent_hits=adjacent_hits,
        badges=badges,
    )


@router.get("/profile", response_model=UserProfileResponse)
def get_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _build_user_profile(current_user, db)


@router.patch("/profile", response_model=UserProfileResponse)
def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.avatar_url is not None:
        cleaned_url = payload.avatar_url.strip()
        if cleaned_url and not (cleaned_url.startswith("http://") or cleaned_url.startswith("https://") or cleaned_url.startswith("/")):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Avatar URL must start with http://, https://, or /",
            )
        current_user.avatar_url = cleaned_url or None
    if payload.bio is not None:
        current_user.bio = payload.bio.strip() or None

    db.commit()
    db.refresh(current_user)
    return _build_user_profile(current_user, db)
