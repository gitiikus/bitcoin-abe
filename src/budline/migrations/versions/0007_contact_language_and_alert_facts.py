"""contact language and alert facts

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09 14:35:03.951420
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("alerts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("facts", sa.JSON(), nullable=False, server_default="{}"))

    with op.batch_alter_table("contacts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("language", sa.String(length=8), nullable=False, server_default="en"))
        batch_op.add_column(sa.Column("units", sa.String(length=1), nullable=False, server_default="C"))
        batch_op.add_column(sa.Column("webhook_url", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("contacts", schema=None) as batch_op:
        batch_op.drop_column("webhook_url")
        batch_op.drop_column("units")
        batch_op.drop_column("language")

    with op.batch_alter_table("alerts", schema=None) as batch_op:
        batch_op.drop_column("facts")
