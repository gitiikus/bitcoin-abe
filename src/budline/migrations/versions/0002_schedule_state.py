"""schedule state

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09 13:53:40.956331
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schedule_state",
        sa.Column("task", sa.String(length=80), nullable=False),
        sa.Column("last_enqueued_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("last_job_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("task"),
    )


def downgrade() -> None:
    op.drop_table("schedule_state")
