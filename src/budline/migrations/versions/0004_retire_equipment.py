"""retire equipment

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09 14:03:07.316590
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.add_column(sa.Column("retired_at", budline.db.models.base.UtcDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.drop_column("retired_at")
