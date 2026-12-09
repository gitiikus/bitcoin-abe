"""damage samples

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-09 15:44:47.750550
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "damage_samples",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("block_id", sa.Integer(), nullable=False),
        sa.Column("night_of", sa.Date(), nullable=False),
        sa.Column("sampled_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("buds_cut", sa.Integer(), nullable=False),
        sa.Column("buds_dead", sa.Integer(), nullable=False),
        sa.Column("observer", sa.String(length=160), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["block_id"], ["blocks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("damage_samples", schema=None) as batch_op:
        batch_op.create_index("ix_damage_block_night", ["block_id", "night_of"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("damage_samples", schema=None) as batch_op:
        batch_op.drop_index("ix_damage_block_night")

    op.drop_table("damage_samples")
