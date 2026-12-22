"""Add innings to predictions and scope uniqueness per innings

Revision ID: 0004_prediction_innings
Revises: 0003_player_match_stats
Create Date: 2026-12-22 19:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_prediction_innings"
down_revision: Union[str, None] = "0003_player_match_stats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("predictions")}

    with op.batch_alter_table("predictions") as batch_op:
        if "innings" not in cols:
            batch_op.add_column(sa.Column("innings", sa.Integer(), nullable=False, server_default="1"))

    uqs = {uq["name"] for uq in insp.get_unique_constraints("predictions") if uq.get("name")}
    ixs = {ix["name"] for ix in insp.get_indexes("predictions") if ix.get("name")}
    with op.batch_alter_table("predictions") as batch_op:
        if "uq_prediction_match_user_over" in uqs:
            batch_op.drop_constraint("uq_prediction_match_user_over", type_="unique")
        if "ix_predictions_match_over" in ixs:
            batch_op.drop_index("ix_predictions_match_over")
        if "uq_prediction_match_user_innings_over" not in uqs:
            batch_op.create_unique_constraint(
                "uq_prediction_match_user_innings_over",
                ["match_id", "user_id", "innings", "over_number"],
            )
        batch_op.create_index("ix_predictions_match_over", ["match_id", "innings", "over_number"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    uqs = {uq["name"] for uq in insp.get_unique_constraints("predictions") if uq.get("name")}
    ixs = {ix["name"] for ix in insp.get_indexes("predictions") if ix.get("name")}
    cols = {c["name"] for c in insp.get_columns("predictions")}

    with op.batch_alter_table("predictions") as batch_op:
        if "uq_prediction_match_user_innings_over" in uqs:
            batch_op.drop_constraint("uq_prediction_match_user_innings_over", type_="unique")
        if "ix_predictions_match_over" in ixs:
            batch_op.drop_index("ix_predictions_match_over")
        batch_op.create_unique_constraint(
            "uq_prediction_match_user_over",
            ["match_id", "user_id", "over_number"],
        )
        batch_op.create_index("ix_predictions_match_over", ["match_id", "over_number"], unique=False)
        if "innings" in cols:
            batch_op.drop_column("innings")
