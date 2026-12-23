"""when a bot was started

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-23 19:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Later starts of the existing bots were not recorded: their creation is the earliest possible one."""
    op.add_column("deployments", sa.Column("active_since", sa.DateTime(timezone=True), nullable=True))
    deployments = sa.table("deployments", sa.column("created_at"), sa.column("active_since"))
    op.execute(deployments.update().values(active_since=deployments.c.created_at))


def downgrade() -> None:
    op.drop_column("deployments", "active_since")
