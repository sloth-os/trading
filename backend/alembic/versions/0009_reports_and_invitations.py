"""the report of a walk-forward analysis in a column of its own, and who used an invitation

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-23 16:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Primary keys and what refers to them.
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
#: Where the summary held the report before.
_KEY: Final = "walk_forward_report"

_OPTIMIZATIONS = sa.table(
    "optimizations", sa.column("id", _ID), sa.column("summary", _JSON), sa.column("walk_forward", _JSON)
)


def upgrade() -> None:
    op.add_column("optimizations", sa.Column("walk_forward", _JSON, nullable=True))
    connection = op.get_bind()
    for optimization_id in _ids(connection):
        summary = _summary(connection, optimization_id)
        if _KEY in summary:
            report = summary.pop(_KEY)
            _store(connection, optimization_id, summary=summary, walk_forward=report)
    op.create_table(
        "invite_uses",
        sa.Column("id", _ID, nullable=False),
        sa.Column("invite_id", _ID, nullable=False),
        sa.Column("user_id", _ID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["invite_id"], ["invites.id"], name=op.f("fk_invite_uses_invite_id_invites"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_invite_uses_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invite_uses")),
        sa.UniqueConstraint("user_id", name=op.f("uq_invite_uses_user_id")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_invite_uses_invite_id"), "invite_uses", ["invite_id"])


def downgrade() -> None:
    op.drop_table("invite_uses")
    connection = op.get_bind()
    for optimization_id in _ids(connection):
        report = connection.scalar(
            sa.select(_OPTIMIZATIONS.c.walk_forward).where(_OPTIMIZATIONS.c.id == optimization_id)
        )
        if report is not None:
            _store(connection, optimization_id, summary={**_summary(connection, optimization_id), _KEY: report})
    op.drop_column("optimizations", "walk_forward")


def _ids(connection: sa.Connection) -> Sequence[int]:
    """The documents are read one at a time, because together they may be large."""
    return connection.scalars(sa.select(_OPTIMIZATIONS.c.id).order_by(_OPTIMIZATIONS.c.id)).all()


def _summary(connection: sa.Connection, optimization_id: int) -> dict[str, Any]:
    summary = connection.scalar(sa.select(_OPTIMIZATIONS.c.summary).where(_OPTIMIZATIONS.c.id == optimization_id))
    return dict(summary or {})


def _store(connection: sa.Connection, optimization_id: int, **values: Any) -> None:
    connection.execute(_OPTIMIZATIONS.update().where(_OPTIMIZATIONS.c.id == optimization_id).values(**values))
