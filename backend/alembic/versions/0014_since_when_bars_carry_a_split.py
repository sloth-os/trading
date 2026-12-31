"""since when the bars that are given out carry a split

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26 04:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Splits that are stored already count as carried since their ex-date began."""
    op.add_column("corporate_actions", sa.Column("carried_from", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("corporate_actions", "carried_from")
