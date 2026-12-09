"""supplies

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-09 15:15:31.973975
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.alter_column("water_source", new_column_name="supply", existing_type=sa.String(length=64))

    op.create_table(
        "supplies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("farm_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("unit", sa.String(length=4), nullable=False),
        sa.Column("capacity", sa.Float(), nullable=False),
        sa.Column("low_mark", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["farm_id"], ["farms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("farm_id", "code"),
    )
    op.create_table(
        "supply_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("supply_id", sa.Integer(), nullable=False),
        sa.Column("at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("by", sa.String(length=160), nullable=False),
        sa.ForeignKeyConstraint(["supply_id"], ["supplies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("supply_events", schema=None) as batch_op:
        batch_op.create_index("ix_supply_events_time", ["supply_id", "at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.alter_column("supply", new_column_name="water_source", existing_type=sa.String(length=64))

    with op.batch_alter_table("supply_events", schema=None) as batch_op:
        batch_op.drop_index("ix_supply_events_time")

    op.drop_table("supply_events")
    op.drop_table("supplies")
