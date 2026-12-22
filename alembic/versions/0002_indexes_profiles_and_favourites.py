"""Add composite indexes, user profile columns, and match_favourites

Revision ID: 0002_indexes_profiles_favourites
Revises: 0001_initial
Create Date: 2026-12-21 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_indexes_profiles_favourites"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    user_cols = {c["name"] for c in insp.get_columns("users")}
    if "avatar_url" not in user_cols:
        op.add_column("users", sa.Column("avatar_url", sa.String(length=255), nullable=True))
    if "bio" not in user_cols:
        op.add_column("users", sa.Column("bio", sa.String(length=240), nullable=True))
    if "is_active" not in user_cols:
        op.add_column(
            "users",
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        )

    balls_indexes = {ix["name"] for ix in insp.get_indexes("balls")}
    if "ix_balls_match_seq" not in balls_indexes:
        op.create_index("ix_balls_match_seq", "balls", ["match_id", "seq"], unique=False)
    if "ix_balls_match_innings_over" not in balls_indexes:
        op.create_index(
            "ix_balls_match_innings_over",
            "balls",
            ["match_id", "innings", "over_number"],
            unique=False,
        )

    pred_indexes = {ix["name"] for ix in insp.get_indexes("predictions")}
    if "ix_predictions_match_over" not in pred_indexes:
        op.create_index("ix_predictions_match_over", "predictions", ["match_id", "over_number"], unique=False)

    chat_indexes = {ix["name"] for ix in insp.get_indexes("chat_messages")}
    if "ix_chat_match_created" not in chat_indexes:
        op.create_index("ix_chat_match_created", "chat_messages", ["match_id", "created_at"], unique=False)

    tables = set(insp.get_table_names())
    if "match_favourites" not in tables:
        op.create_table(
            "match_favourites",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("match_id", sa.String(length=50), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["match_id"], ["matches.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "match_id", name="uq_favourite_user_match"),
        )
        op.create_index(op.f("ix_match_favourites_id"), "match_favourites", ["id"], unique=False)
        op.create_index(op.f("ix_match_favourites_user_id"), "match_favourites", ["user_id"], unique=False)
        op.create_index(op.f("ix_match_favourites_match_id"), "match_favourites", ["match_id"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    if "match_favourites" in set(insp.get_table_names()):
        fav_indexes = {ix["name"] for ix in insp.get_indexes("match_favourites")}
        for ix_name in (
            op.f("ix_match_favourites_match_id"),
            op.f("ix_match_favourites_user_id"),
            op.f("ix_match_favourites_id"),
        ):
            if ix_name in fav_indexes:
                op.drop_index(ix_name, table_name="match_favourites")
        op.drop_table("match_favourites")

    chat_indexes = {ix["name"] for ix in insp.get_indexes("chat_messages")}
    if "ix_chat_match_created" in chat_indexes:
        op.drop_index("ix_chat_match_created", table_name="chat_messages")

    pred_indexes = {ix["name"] for ix in insp.get_indexes("predictions")}
    if "ix_predictions_match_over" in pred_indexes:
        op.drop_index("ix_predictions_match_over", table_name="predictions")

    balls_indexes = {ix["name"] for ix in insp.get_indexes("balls")}
    if "ix_balls_match_innings_over" in balls_indexes:
        op.drop_index("ix_balls_match_innings_over", table_name="balls")
    if "ix_balls_match_seq" in balls_indexes:
        op.drop_index("ix_balls_match_seq", table_name="balls")

    user_cols = {c["name"] for c in insp.get_columns("users")}
    for col_name in ("is_active", "bio", "avatar_url"):
        if col_name in user_cols:
            op.drop_column("users", col_name)
