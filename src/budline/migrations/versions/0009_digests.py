"""digests

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-09 14:52:06.000817
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contacts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("wants_digest", sa.Boolean(), nullable=False, server_default=sa.false()))

    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("farm_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("kind", sa.String(length=12), nullable=False, server_default="alert"))
        batch_op.add_column(sa.Column("subject", sa.String(length=160), nullable=True))
        batch_op.alter_column("alert_id", existing_type=sa.INTEGER(), nullable=True)
        batch_op.create_foreign_key("fk_deliveries_farm_id", "farms", ["farm_id"], ["id"], ondelete="CASCADE")

    op.execute("UPDATE deliveries SET farm_id = (SELECT farm_id FROM alerts WHERE alerts.id = deliveries.alert_id)")


def downgrade() -> None:
    op.execute("DELETE FROM deliveries WHERE alert_id IS NULL")
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.drop_constraint("fk_deliveries_farm_id", type_="foreignkey")
        batch_op.alter_column("alert_id", existing_type=sa.INTEGER(), nullable=False)
        batch_op.drop_column("subject")
        batch_op.drop_column("kind")
        batch_op.drop_column("farm_id")

    with op.batch_alter_table("contacts", schema=None) as batch_op:
        batch_op.drop_column("wants_digest")
