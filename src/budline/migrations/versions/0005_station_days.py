"""station days

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09 14:14:31.042112
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "station_days",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("station_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("tmin_c", sa.Float(), nullable=True),
        sa.Column("tmax_c", sa.Float(), nullable=True),
        sa.Column("tmean_c", sa.Float(), nullable=True),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("coverage", sa.Float(), nullable=False),
        sa.Column("chill_hours", sa.Float(), nullable=False),
        sa.Column("utah_units", sa.Float(), nullable=False),
        sa.Column("computed_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["station_id"], ["stations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("station_id", "day"),
    )
    with op.batch_alter_table("station_days", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_station_days_station_id"), ["station_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("station_days", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_station_days_station_id"))

    op.drop_table("station_days")
