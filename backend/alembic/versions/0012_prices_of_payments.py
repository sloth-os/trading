"""when the prices were made at which an account was valued at a payment

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-25 02:15:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("equity_snapshots", sa.Column("priced_at", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("equity_snapshots", "priced_at")
