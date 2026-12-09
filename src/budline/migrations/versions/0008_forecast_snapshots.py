"""forecast snapshots

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09 14:44:05.275919
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "forecast_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("farm_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("fetched_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("source", sa.String(length=300), nullable=False),
        sa.Column("points", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["farm_id"], ["farms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("forecast_snapshots", schema=None) as batch_op:
        batch_op.create_index("ix_forecast_farm_time", ["farm_id", "fetched_at"], unique=False)

    with op.batch_alter_table("farms", schema=None) as batch_op:
        batch_op.add_column(sa.Column("forecast_url", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("farms", schema=None) as batch_op:
        batch_op.drop_column("forecast_url")

    with op.batch_alter_table("forecast_snapshots", schema=None) as batch_op:
        batch_op.drop_index("ix_forecast_farm_time")

    op.drop_table("forecast_snapshots")
