"""equipment commands

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-09 15:04:23.200582
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "equipment_commands",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("equipment_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("requested_by", sa.String(length=160), nullable=False),
        sa.Column("requested_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("expires_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("delivered_at", budline.db.models.base.UtcDateTime(), nullable=True),
        sa.Column("finished_at", budline.db.models.base.UtcDateTime(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["equipment_id"], ["equipment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("equipment_commands", schema=None) as batch_op:
        batch_op.create_index("ix_commands_pending", ["equipment_id", "status"], unique=False)

    with op.batch_alter_table("farms", schema=None) as batch_op:
        batch_op.add_column(sa.Column("auto_control", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("farms", schema=None) as batch_op:
        batch_op.drop_column("auto_control")

    with op.batch_alter_table("equipment_commands", schema=None) as batch_op:
        batch_op.drop_index("ix_commands_pending")

    op.drop_table("equipment_commands")
