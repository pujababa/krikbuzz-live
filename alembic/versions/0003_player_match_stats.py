"""Add player_match_stats normalized historical table

Revision ID: 0003_player_match_stats
Revises: 0002_indexes_profiles_favourites
Create Date: 2026-12-22 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_player_match_stats"
down_revision: Union[str, None] = "0002_indexes_profiles_favourites"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "player_match_stats" not in set(insp.get_table_names()):
        op.create_table(
            "player_match_stats",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("match_id", sa.String(length=50), nullable=False),
            sa.Column("innings", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("player_name", sa.String(length=80), nullable=False),
            sa.Column("bat_runs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bat_balls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bat_fours", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bat_sixes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bat_is_out", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("bat_strike_rate", sa.Float(), nullable=False, server_default="0"),
            sa.Column("bowl_legal_balls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bowl_runs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bowl_wickets", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bowl_economy", sa.Float(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["match_id"], ["matches.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("match_id", "innings", "player_name", name="uq_player_match_innings_stat"),
        )
        op.create_index(op.f("ix_player_match_stats_id"), "player_match_stats", ["id"], unique=False)
        op.create_index(op.f("ix_player_match_stats_match_id"), "player_match_stats", ["match_id"], unique=False)
        op.create_index("ix_pms_player_name", "player_match_stats", ["player_name"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "player_match_stats" in set(insp.get_table_names()):
        ixs = {ix["name"] for ix in insp.get_indexes("player_match_stats")}
        for name in ("ix_pms_player_name", op.f("ix_player_match_stats_match_id"), op.f("ix_player_match_stats_id")):
            if name in ixs:
                op.drop_index(name, table_name="player_match_stats")
        op.drop_table("player_match_stats")
