"""competitions: own market seed, closing prices, final standings, withdrawn members

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22 21:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("worlds", sa.Column("market_seed", sa.String(length=64), nullable=True))
    op.add_column("competitions", sa.Column("closing_prices", _JSON, nullable=True))
    op.add_column("competitions", sa.Column("final_standings", _JSON, nullable=True))
    op.add_column("competitions", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("competition_members", sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("competition_members", sa.Column("withdrawn_equity", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("competition_members", "withdrawn_equity")
    op.drop_column("competition_members", "withdrawn_at")
    op.drop_column("competitions", "finished_at")
    op.drop_column("competitions", "final_standings")
    op.drop_column("competitions", "closing_prices")
    op.drop_column("worlds", "market_seed")
