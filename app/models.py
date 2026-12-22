from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="fan", nullable=False)
    avatar_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bio: Mapped[str | None] = mapped_column(String(240), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    predictions: Mapped[list["Prediction"]] = relationship("Prediction", back_populates="user", cascade="all, delete-orphan")
    chat_messages: Mapped[list["ChatMessage"]] = relationship("ChatMessage", back_populates="user", cascade="all, delete-orphan")
    favourites: Mapped[list["MatchFavourite"]] = relationship("MatchFavourite", back_populates="user", cascade="all, delete-orphan")


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    format: Mapped[str] = mapped_column(String(20), default="T20", nullable=False)
    venue: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="live", nullable=False)
    team_a: Mapped[str] = mapped_column(String(80), nullable=False)
    team_a_short: Mapped[str] = mapped_column(String(10), nullable=False)
    team_b: Mapped[str] = mapped_column(String(80), nullable=False)
    team_b_short: Mapped[str] = mapped_column(String(10), nullable=False)
    batting_team: Mapped[str] = mapped_column(String(80), nullable=False)
    bowling_team: Mapped[str] = mapped_column(String(80), nullable=False)
    total_overs: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    current_innings: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    target: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    balls: Mapped[list["Ball"]] = relationship("Ball", back_populates="match", cascade="all, delete-orphan")
    predictions: Mapped[list["Prediction"]] = relationship("Prediction", back_populates="match", cascade="all, delete-orphan")
    chat_messages: Mapped[list["ChatMessage"]] = relationship("ChatMessage", back_populates="match", cascade="all, delete-orphan")


class Ball(Base):
    __tablename__ = "balls"
    __table_args__ = (
        UniqueConstraint("match_id", "seq", name="uq_ball_match_seq"),
        Index("ix_balls_match_seq", "match_id", "seq"),
        Index("ix_balls_match_innings_over", "match_id", "innings", "over_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    match_id: Mapped[str] = mapped_column(String(50), ForeignKey("matches.id", ondelete="CASCADE"), index=True, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    innings: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    ball_in_over: Mapped[int] = mapped_column(Integer, nullable=False)
    over_display: Mapped[str] = mapped_column(String(10), nullable=False)
    striker: Mapped[str] = mapped_column(String(80), nullable=False)
    non_striker: Mapped[str] = mapped_column(String(80), nullable=False)
    bowler: Mapped[str] = mapped_column(String(80), nullable=False)
    runs_off_bat: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extras: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_legal: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_wicket: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    wicket_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dismissed_player: Mapped[str | None] = mapped_column(String(80), nullable=True)
    commentary: Mapped[str] = mapped_column(Text, nullable=False)
    ai_commentary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    match: Mapped["Match"] = relationship("Match", back_populates="balls")


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (
        UniqueConstraint("match_id", "user_id", "innings", "over_number", name="uq_prediction_match_user_innings_over"),
        Index("ix_predictions_match_over", "match_id", "innings", "over_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    match_id: Mapped[str] = mapped_column(String(50), ForeignKey("matches.id", ondelete="CASCADE"), index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    innings: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    over_number: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(String(20), nullable=False)
    points_awarded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    match: Mapped["Match"] = relationship("Match", back_populates="predictions")
    user: Mapped["User"] = relationship("User", back_populates="predictions")


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_match_created", "match_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    match_id: Mapped[str] = mapped_column(String(50), ForeignKey("matches.id", ondelete="CASCADE"), index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    match: Mapped["Match"] = relationship("Match", back_populates="chat_messages")
    user: Mapped["User"] = relationship("User", back_populates="chat_messages")


class MatchFavourite(Base):
    __tablename__ = "match_favourites"
    __table_args__ = (
        UniqueConstraint("user_id", "match_id", name="uq_favourite_user_match"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    match_id: Mapped[str] = mapped_column(String(50), ForeignKey("matches.id", ondelete="CASCADE"), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="favourites")
    match: Mapped["Match"] = relationship("Match")


class PlayerMatchStat(Base):
    __tablename__ = "player_match_stats"
    __table_args__ = (
        UniqueConstraint("match_id", "innings", "player_name", name="uq_player_match_innings_stat"),
        Index("ix_pms_player_name", "player_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    match_id: Mapped[str] = mapped_column(String(50), ForeignKey("matches.id", ondelete="CASCADE"), index=True, nullable=False)
    innings: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    player_name: Mapped[str] = mapped_column(String(80), nullable=False)
    bat_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bat_balls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bat_fours: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bat_sixes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bat_is_out: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bat_strike_rate: Mapped[float] = mapped_column(default=0.0, nullable=False)
    bowl_legal_balls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bowl_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bowl_wickets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bowl_economy: Mapped[float] = mapped_column(default=0.0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    match: Mapped["Match"] = relationship("Match")
