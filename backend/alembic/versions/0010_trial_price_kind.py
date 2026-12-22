"""the kind of prices of an agent trial

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Trials on a generated market are at generated prices. For the others it was not recorded."""
    op.add_column("agent_trials", sa.Column("price_kind", sa.String(16), nullable=True))
    trials = sa.table("agent_trials", sa.column("market", sa.String()), sa.column("price_kind", sa.String()))
    op.execute(trials.update().where(trials.c.market == "generated").values(price_kind="generated"))


def downgrade() -> None:
    op.drop_column("agent_trials", "price_kind")
