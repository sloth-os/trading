"""Helpers shared by the workbench services: spec checks, JSON hygiene and job bookkeeping."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.errors import AppError, ValidationFailed
from app.db.models import Job
from app.db.models.ai import AgentTrial, Analysis
from app.db.models.quant import Backtest, Optimization
from app.db.session import Database
from app.marketdata.api import MarketData
from app.quant import Issue, SpecError, StrategySpec, has_errors, validate_spec
from app.quant.compiler import require_spec

__all__ = [
    "ACTIVE_RUN_STATUSES",
    "InvalidStrategy",
    "check_spec",
    "check_spec_in_thread",
    "find_jobs",
    "issue_dicts",
    "json_safe",
    "known_symbols",
    "reconcile_with_job",
    "spec_error",
]

#: Statuses of a backtest or optimization that still has a job working for it.
ACTIVE_RUN_STATUSES: Final = ("queued", "running")
_JOB_FINAL: Final = ("done", "failed", "canceled")


def issue_dicts(issues: Sequence[Issue]) -> list[dict[str, str]]:
    return [issue.to_dict() for issue in issues]


class InvalidStrategy(ValidationFailed):
    """A strategy spec with validation errors: 422 with the issues and their JSON paths."""

    def __init__(self, issues: Sequence[Issue], message: str | None = None) -> None:
        self.issues = list(issues)
        errors = [issue for issue in issues if issue.level == "error"]
        first = errors[0] if errors else None
        text = message or (
            f"The strategy is not valid: {first.path}: {first.message}" if first else "The strategy is not valid."
        )
        super().__init__(
            text,
            code="invalid_strategy",
            details={
                "issues": issue_dicts(issues),
                "fields": [{"field": issue.path, "message": issue.message, "type": "strategy"} for issue in errors],
            },
        )


def spec_error(exc: SpecError) -> InvalidStrategy:
    """The API error for a :class:`~app.quant.SpecError` raised while compiling a spec for a run."""
    return InvalidStrategy(list(exc.issues))


async def known_symbols(market_data: MarketData, spec: Mapping[str, Any]) -> set[str] | None:
    """The symbols of ``spec`` the platform has data for; ``None`` when that cannot be determined
    (malformed spec, market data unavailable), in which case symbols are not checked."""
    try:
        symbols = require_spec(spec).data_symbols()
    except SpecError:
        return None
    try:
        return set(await market_data.resolve_many(symbols))
    except AppError:
        return None


def check_spec(spec: Mapping[str, Any], known: Collection[str] | None = None) -> tuple[StrategySpec, list[Issue]]:
    """Validate ``spec``; returns the parsed spec and its warnings, raises :class:`InvalidStrategy`."""
    issues = validate_spec(spec, known_symbols=known)
    if has_errors(issues):
        raise InvalidStrategy(issues)
    return require_spec(spec), issues


async def check_spec_in_thread(
    spec: Mapping[str, Any], known: Collection[str] | None = None
) -> tuple[StrategySpec, list[Issue]]:
    """:func:`check_spec` outside the event loop: trying the rules on sample data can take a second or two."""
    return await asyncio.to_thread(check_spec, spec, known)


def json_safe(value: Any) -> Any:
    """``value`` with non-finite floats replaced by ``None`` (JSON has no NaN or infinity)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_safe(item) for item in value]
    return value


async def find_jobs[Run: (Backtest, Optimization, Analysis, AgentTrial)](
    db: Database, model: type[Run], job_kind: str
) -> None:
    """Before the first request after a start: complete what an interrupted request left behind.

    A run is stored first and its job queued afterwards. A process that ends in between leaves a run without the
    number of its job, or without a job: that one would wait for ever.
    """
    async with db.write_session() as session:
        rows = await session.scalars(select(model).where(model.status.in_(ACTIVE_RUN_STATUSES), model.job_id.is_(None)))
        for row in list(rows):
            row.job_id = await session.scalar(
                select(func.max(Job.id)).where(Job.kind == job_kind, Job.ref_id == row.id)
            )
            if row.job_id is None:
                row.status, row.finished_at = "failed", utcnow()
                row.error = "The server was restarted before the work began. Start it again."


async def reconcile_with_job(session: AsyncSession, row: Backtest | Optimization | AgentTrial) -> bool:
    """Close a run whose job ended without its handler recording the outcome.

    That happens when a queued job is cancelled before it starts, or when the job runner stops a
    handler the hard way. Returns True when the row was changed. Call inside a write transaction.
    """
    if row.status not in ACTIVE_RUN_STATUSES or row.job_id is None:
        return False
    job = await session.get(Job, row.job_id)
    if job is not None and job.status not in _JOB_FINAL:
        return False
    if job is None:
        row.status, row.error = "failed", "The job of this run no longer exists."
    elif job.status == "canceled":
        row.status = "canceled"
    else:
        row.status = "failed"
        row.error = job.error or "The job ended without a result."
    row.finished_at = (job.finished_at if job is not None else None) or utcnow()
    return True
