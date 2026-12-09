"""controller telemetry

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-09 14:58:52.839380
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import budline.db.models.base

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "equipment_telemetry",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("equipment_id", sa.Integer(), nullable=False),
        sa.Column("reported_at", budline.db.models.base.UtcDateTime(), nullable=False),
        sa.Column("running", sa.Boolean(), nullable=False),
        sa.Column("rpm", sa.Float(), nullable=True),
        sa.Column("fuel_pct", sa.Float(), nullable=True),
        sa.Column("engine_temp_c", sa.Float(), nullable=True),
        sa.Column("pressure_kpa", sa.Float(), nullable=True),
        sa.Column("fault", sa.String(length=80), nullable=True),
        sa.ForeignKeyConstraint(["equipment_id"], ["equipment.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("equipment_telemetry", schema=None) as batch_op:
        batch_op.create_index("ix_telemetry_equipment_time", ["equipment_id", "reported_at"], unique=False)

    with op.batch_alter_table("api_tokens", schema=None) as batch_op:
        batch_op.add_column(sa.Column("equipment_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_api_tokens_equipment_id", "equipment", ["equipment_id"], ["id"], ondelete="CASCADE"
        )

    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.add_column(sa.Column("controller_id", sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint("uq_equipment_controller_id", ["controller_id"])


def downgrade() -> None:
    with op.batch_alter_table("equipment", schema=None) as batch_op:
        batch_op.drop_constraint("uq_equipment_controller_id", type_="unique")
        batch_op.drop_column("controller_id")

    with op.batch_alter_table("api_tokens", schema=None) as batch_op:
        batch_op.drop_constraint("fk_api_tokens_equipment_id", type_="foreignkey")
        batch_op.drop_column("equipment_id")

    with op.batch_alter_table("equipment_telemetry", schema=None) as batch_op:
        batch_op.drop_index("ix_telemetry_equipment_time")

    op.drop_table("equipment_telemetry")
