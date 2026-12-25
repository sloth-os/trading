"""how many records of an account have begun on the leaderboard

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-25 06:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """An account that is there, or was put there once, has begun one. If it began others, nobody has counted them."""
    accounts = sa.table(
        "accounts", sa.column("id", sa.Integer), sa.column("is_public", sa.Boolean), sa.column("settings", sa.JSON)
    )
    connection = op.get_bind()
    for account in connection.execute(sa.select(accounts)).all():
        if "public_records" not in account.settings and (account.is_public or "public_since" in account.settings):
            counted = {**account.settings, "public_records": 1}
            connection.execute(accounts.update().where(accounts.c.id == account.id).values(settings=counted))


def downgrade() -> None:
    """The number stays: the revision before stored it already, for accounts that were put there since."""
