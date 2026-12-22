"""outcomes of analyses and the count of tries of a strategy

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23 08:00:00.000000
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Primary keys and what refers to them.
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

_STRATEGIES = sa.table("strategies", sa.column("id", _ID), sa.column("tries", sa.Integer()))
_BACKTESTS = sa.table(
    "backtests",
    sa.column("id", _ID),
    sa.column("strategy_id", _ID),
    sa.column("status", sa.String()),
    sa.column("finished_at", sa.DateTime()),
    sa.column("created_at", sa.DateTime()),
    sa.column("earlier_tries", sa.Integer()),
)
_OPTIMIZATIONS = sa.table(
    "optimizations",
    sa.column("id", _ID),
    sa.column("strategy_id", _ID),
    sa.column("status", sa.String()),
    sa.column("finished_at", sa.DateTime()),
    sa.column("created_at", sa.DateTime()),
    sa.column("summary", _JSON),
    sa.column("trials", _JSON),
    sa.column("earlier_tries", sa.Integer()),
    sa.column("own_tries", sa.Integer()),
)


def upgrade() -> None:
    op.create_table(
        "analysis_outcomes",
        sa.Column("id", _ID, nullable=False),
        sa.Column("analysis_id", _ID, nullable=False),
        sa.Column("sessions", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("rating", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Double(), nullable=False),
        sa.Column("entry_day", sa.Date(), nullable=False),
        sa.Column("exit_day", sa.Date(), nullable=False),
        sa.Column("entry_price", sa.Double(), nullable=True),
        sa.Column("exit_price", sa.Double(), nullable=True),
        sa.Column("symbol_return", sa.Double(), nullable=True),
        sa.Column("benchmark_symbol", sa.String(length=32), nullable=False),
        sa.Column("benchmark_return", sa.Double(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["analysis_id"], ["analyses.id"], name=op.f("fk_analysis_outcomes_analysis_id_analyses"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_outcomes")),
        sa.UniqueConstraint("analysis_id", "sessions", name=op.f("uq_analysis_outcomes_analysis_id")),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_analyses_world_id_status", "analyses", ["world_id", "status"])
    op.add_column("strategies", sa.Column("tries", sa.Integer(), server_default="0", nullable=False))
    op.add_column("backtests", sa.Column("earlier_tries", sa.Integer(), nullable=True))
    op.add_column("optimizations", sa.Column("earlier_tries", sa.Integer(), nullable=True))
    op.add_column("optimizations", sa.Column("own_tries", sa.Integer(), server_default="0", nullable=False))
    _count_stored_reports(op.get_bind())


def _backtests_run(summary: dict[str, Any], trials: list[dict[str, Any]]) -> int:
    """The backtests a finished search ran. A walk-forward analysis keeps the parameter sets of its last window only,
    but every window evaluated the same ones."""
    windows = (summary.get("walk_forward") or {}).get("windows", 1)
    return int(windows) * sum(1 for trial in trials if not trial.get("error"))


def _count_stored_reports(connection: sa.Connection) -> None:
    """Number the reports that exist in the order in which they were finished."""
    search = _OPTIMIZATIONS.c
    own: dict[int, int] = {}
    for optimization_id in connection.scalars(sa.select(search.id).where(search.status == "done")).all():
        row = connection.execute(sa.select(search.summary, search.trials).where(search.id == optimization_id)).one()
        own[optimization_id] = _backtests_run(row.summary or {}, row.trials or [])
        connection.execute(
            _OPTIMIZATIONS.update().where(search.id == optimization_id).values(own_tries=own[optimization_id])
        )
    reports: list[tuple[Any, int, sa.TableClause, int, int]] = []
    for table in (_BACKTESTS, _OPTIMIZATIONS):
        finished = sa.func.coalesce(table.c.finished_at, table.c.created_at).label("finished")
        rows = connection.execute(
            sa.select(table.c.id, table.c.strategy_id, finished).where(
                table.c.status == "done", table.c.strategy_id.is_not(None)
            )
        )
        reports.extend(
            (row.finished, row.id, table, row.strategy_id, own[row.id] if table is _OPTIMIZATIONS else 1)
            for row in rows
        )
    tries: defaultdict[int, int] = defaultdict(int)
    for _finished, report_id, table, strategy_id, count in sorted(reports, key=lambda item: item[:2]):
        connection.execute(table.update().where(table.c.id == report_id).values(earlier_tries=tries[strategy_id]))
        tries[strategy_id] += count
    for strategy_id, count in tries.items():
        connection.execute(_STRATEGIES.update().where(_STRATEGIES.c.id == strategy_id).values(tries=count))


def downgrade() -> None:
    op.drop_column("optimizations", "own_tries")
    op.drop_column("optimizations", "earlier_tries")
    op.drop_column("backtests", "earlier_tries")
    op.drop_column("strategies", "tries")
    op.drop_index("ix_analyses_world_id_status", table_name="analyses")
    op.drop_table("analysis_outcomes")
