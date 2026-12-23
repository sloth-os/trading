"""Backtests as background jobs: data loading in the API process, the run in a worker process."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Final

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError, NotFound, ValidationFailed
from app.db.models.quant import Backtest, BacktestArtifact
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.procpool import ProcessCanceled, ProcessCrashed, ProcessRunner, ProcessTimeout, RemoteError
from app.jobs.runner import JobCanceled, JobContext, JobRunner
from app.marketdata.api import MarketData
from app.quant import BacktestConfig, SpecError, StrategyRunner, luck_of_run
from app.quant.compiler import require_spec
from app.sim.accounts import validate_settings
from app.workbench.common import ACTIVE_RUN_STATUSES, check_spec_in_thread, reconcile_with_job, spec_error
from app.workbench.data import check_window, load_run_data
from app.workbench.strategies import StrategyService
from app.workbench.tries import Tries, count_tries, fork_note
from app.workbench.workers import backtest_worker

__all__ = [
    "ARTIFACT_PARTS",
    "JOB_KIND",
    "BacktestService",
    "ProgressWriter",
    "RunFailed",
    "describe_remote_error",
    "resolve_run_spec",
    "run_budget",
]

log = logging.getLogger(__name__)

JOB_KIND: Final = "backtest"
#: Parts of a finished backtest that are loaded on demand.
ARTIFACT_PARTS: Final[tuple[str, ...]] = (
    "equity",
    "trades",
    "orders",
    "fills",
    "per_symbol",
    "monthly_returns",
    "series",
    "warnings",
    "logs",
)
EQUITY_COLUMNS: Final[tuple[str, ...]] = ("t", "equity", "cash", "exposure", "drawdown", "benchmark")
_EXTRA_PARTS: Final = ("fills", "per_symbol", "monthly_returns", "warnings")
_EXTRA_FIELDS: Final = ("orders_total", "fills_total", "final_state", "mode", "symbols", "params", "start", "end")
#: Remote exception types whose message is written for the user.
_USER_ERRORS: Final = frozenset({"BacktestError", "OptimizationError", "SpecError"})
_PROGRESS_WRITE_SECONDS: Final = 1.0
#: Share of the progress bar given to loading market data.
DATA_SHARE: Final = 0.05
_BUDGET_MARGIN_SECONDS: Final = 15.0


def run_budget(settings: Settings) -> float:
    """Wall-time budget of one run: a little less than the job limit, so that the run ends itself with
    a clear message before the job runner stops the handler."""
    return max(5.0, float(settings.job_timeout_seconds) - _BUDGET_MARGIN_SECONDS)


class RunFailed(AppError):
    """A run ended without a result; the message is shown to the user and stored on the job."""

    status_code = 422
    code = "run_failed"


def describe_remote_error(exc: RemoteError) -> str:
    """The user-facing reason for an exception raised inside a worker process."""
    if exc.type_name in _USER_ERRORS and exc.message:
        return exc.message
    log.error("worker failed: %s\n%s", exc, exc.traceback_text)
    return "The run failed because of an internal error."


async def resolve_run_spec(
    strategies: StrategyService,
    user_id: int,
    *,
    spec: Mapping[str, Any] | None,
    strategy_id: int | None,
    version: int | None,
) -> tuple[dict[str, Any], int | None, int | None]:
    """The spec a run uses: an inline document, or a version of an owned strategy.

    Returns ``(spec, strategy_id, strategy_version)``.
    """
    if (spec is None) == (strategy_id is None):
        raise ValidationFailed("Give either a strategy_id or a spec.", code="invalid_run_source")
    if strategy_id is not None:
        row = await strategies.version(user_id, strategy_id, version)
        return dict(row.spec), strategy_id, row.version
    assert spec is not None
    return dict(spec), None, None


class ProgressWriter:
    """Mirrors job progress onto the run's own row, at most once per second."""

    def __init__(self, db: Database, model: type[Any], row_id: int, job: JobContext) -> None:
        self._db = db
        self._model = model
        self._row_id = row_id
        self._job = job
        self._last = 0.0

    async def __call__(self, fraction: float, message: str = "") -> None:
        fraction = min(1.0, max(0.0, fraction))
        await self._job.progress(fraction, message)
        now = asyncio.get_running_loop().time()
        if now - self._last < _PROGRESS_WRITE_SECONDS:
            return
        self._last = now
        with contextlib.suppress(DatabaseUnavailable):
            await self._write(fraction)

    async def _write(self, fraction: float) -> None:
        async with self._db.write_session() as session:
            await session.execute(
                update(self._model)
                .where(self._model.id == self._row_id, self._model.status == "running")
                .values(progress=fraction)
            )


class BacktestService:
    def __init__(
        self,
        db: Database,
        jobs: JobRunner,
        processes: ProcessRunner,
        market_data: MarketData,
        strategies: StrategyService,
        settings_provider: Callable[[], Settings],
        *,
        today: Callable[[], date] = lambda: utcnow().date(),
    ) -> None:
        self._db = db
        self._jobs = jobs
        self._processes = processes
        self._market_data = market_data
        self._strategies = strategies
        self._settings = settings_provider
        self._today = today

    # ------------------------------------------------------------------ create

    async def create(
        self,
        user_id: int,
        config: BacktestConfig,
        *,
        spec: Mapping[str, Any] | None = None,
        strategy_id: int | None = None,
        version: int | None = None,
        name: str = "",
    ) -> Backtest:
        """Check the request, store the backtest as ``queued`` and enqueue its job.

        At most ``max_concurrent_jobs_per_user`` jobs of a user run at a time; the rest wait.
        """
        document, strategy_id, strategy_version = await resolve_run_spec(
            self._strategies, user_id, spec=spec, strategy_id=strategy_id, version=version
        )
        parsed, _warnings = await check_spec_in_thread(document)
        try:
            StrategyRunner(parsed, config.params, symbols=config.symbols)
        except SpecError as exc:
            raise spec_error(exc) from None
        check_window(config, self._today())
        validate_settings(config.settings, kind=config.account_kind, limits=self._settings())
        async with self._db.write_session() as session:
            row = Backtest(
                user_id=user_id,
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                name=(name.strip() or parsed.name)[:150],
                spec=parsed.model_dump(mode="json", exclude_none=True),
                config=config.model_dump(mode="json"),
                status="queued",
            )
            session.add(row)
            await session.flush()
            backtest_id = row.id
        try:
            job = await self._jobs.enqueue(JOB_KIND, user_id, ref_type="backtest", ref_id=backtest_id)
        except BaseException:
            async with self._db.write_session() as session:
                await session.execute(delete(Backtest).where(Backtest.id == backtest_id))
            raise
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, backtest_id)
            row.job_id = job.id
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    # ------------------------------------------------------------------ reads

    @staticmethod
    async def _owned(session: AsyncSession, user_id: int, backtest_id: int) -> Backtest:
        row = await session.get(Backtest, backtest_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Backtest not found.", code="backtest_not_found")
        return row

    async def get(self, user_id: int, backtest_id: int) -> Backtest:
        async with self._db.read_session() as session:
            row = await self._owned(session, user_id, backtest_id)
        if row.status in ACTIVE_RUN_STATUSES:
            row = await self._reconciled(user_id, backtest_id)
        return row

    async def tries(self, row: Backtest) -> Tries | None:
        """How often the strategy had been tried when this backtest was done (``None`` before)."""
        if row.status != "done":
            return None
        own, earlier = 1, row.earlier_tries
        async with self._db.read_session() as session:
            origin = await fork_note(session, row.strategy_id)
        return Tries(own, earlier, luck_of_run(row.metrics, own + (earlier or 0)), origin)

    async def _reconciled(self, user_id: int, backtest_id: int) -> Backtest:
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, backtest_id)
            await reconcile_with_job(session, row)
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    async def list_backtests(
        self,
        user_id: int,
        *,
        strategy_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[Backtest], int | None]:
        """The user's backtests, newest first."""
        statement = select(Backtest).where(Backtest.user_id == user_id)
        if strategy_id is not None:
            statement = statement.where(Backtest.strategy_id == strategy_id)
        if status is not None:
            statement = statement.where(Backtest.status == status)
        if before_id is not None:
            statement = statement.where(Backtest.id < before_id)
        async with self._db.read_session() as session:
            rows = list(await session.scalars(statement.order_by(Backtest.id.desc()).limit(limit + 1)))
        page: list[Backtest] = []
        for row in rows[:limit]:
            if row.status not in ACTIVE_RUN_STATUSES:
                page.append(row)
                continue
            with contextlib.suppress(NotFound):  # deleted in the meantime
                page.append(await self._reconciled(user_id, row.id))
        return page, rows[limit - 1].id if len(rows) > limit else None

    async def artifacts(self, user_id: int, backtest_id: int, parts: Sequence[str]) -> dict[str, Any]:
        """The requested parts of a backtest's result (see :data:`ARTIFACT_PARTS`).

        A backtest that has not finished has no artifacts yet: every part is empty.
        """
        unknown = [part for part in parts if part not in ARTIFACT_PARTS]
        if unknown:
            raise ValidationFailed(
                "Unknown artifact parts: " + ", ".join(unknown),
                code="invalid_parts",
                details={"allowed": list(ARTIFACT_PARTS)},
            )
        async with self._db.read_session() as session:
            await self._owned(session, user_id, backtest_id)
            artifact = await session.get(BacktestArtifact, backtest_id)
        out: dict[str, Any] = {}
        for part in parts:
            if part == "equity":
                rows = [] if artifact is None else artifact.equity
                columns = list(zip(*rows, strict=True)) if rows else [()] * len(EQUITY_COLUMNS)
                out[part] = {name: list(column) for name, column in zip(EQUITY_COLUMNS, columns, strict=True)}
            elif part in _EXTRA_PARTS:
                out[part] = [] if artifact is None else artifact.extras.get(part, [])
            elif part == "series":
                out[part] = {} if artifact is None else artifact.series
            else:
                out[part] = [] if artifact is None else getattr(artifact, part)
        return out

    # ------------------------------------------------------------------ cancel and delete

    async def cancel(self, user_id: int, backtest_id: int) -> Backtest:
        """Ask a queued or running backtest to stop; a finished one is returned unchanged."""
        row = await self.get(user_id, backtest_id)
        if row.status not in ACTIVE_RUN_STATUSES or row.job_id is None:
            return row
        await self._jobs.cancel(row.job_id, user_id)
        return await self._reconciled(user_id, backtest_id)

    async def delete(self, user_id: int, backtest_id: int) -> None:
        """Delete a backtest and its artifacts, stopping its job first when it is still at work."""
        row = await self.get(user_id, backtest_id)
        if row.status in ACTIVE_RUN_STATUSES and row.job_id is not None:
            await self._jobs.cancel(row.job_id, user_id)
        async with self._db.write_session() as session:
            await session.delete(await self._owned(session, user_id, backtest_id))

    # ------------------------------------------------------------------ the job

    async def run_job(self, job: JobContext) -> dict[str, Any] | None:
        """Job handler of kind ``backtest``: load the data, run in a worker process, store the result."""
        backtest_id = job.ref_id
        if backtest_id is None:
            return None
        async with self._db.write_session() as session:
            row = await session.get(Backtest, backtest_id)
            if row is None or row.status not in ACTIVE_RUN_STATUSES:
                return None
            row.status, row.started_at, row.progress, row.error = "running", utcnow(), 0.0, ""
            spec, config = dict(row.spec), BacktestConfig.model_validate(row.config)
        budget = run_budget(self._settings())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        report = ProgressWriter(self._db, Backtest, backtest_id, job)

        async def on_progress(fraction: float, message: str) -> None:
            await report(DATA_SHARE + (1.0 - DATA_SHARE) * fraction, message)

        try:
            try:
                async with asyncio.timeout_at(deadline):
                    data = await load_run_data(self._market_data, require_spec(spec), config)
                job.raise_if_canceled()
                await report(DATA_SHARE, "Market data loaded.")
                result = await self._processes.run(
                    backtest_worker,
                    spec,
                    config.model_dump(mode="json"),
                    data,
                    on_progress=on_progress,
                    cancel=job.cancel_event,
                    timeout_seconds=max(1.0, deadline - loop.time()),
                )
            except SpecError as exc:
                raise RunFailed(spec_error(exc).message) from None
            except RemoteError as exc:
                raise RunFailed(describe_remote_error(exc)) from None
            except (TimeoutError, ProcessTimeout):
                raise RunFailed(f"The backtest exceeded its time budget of {int(budget)} seconds.") from None
            except ProcessCrashed:
                raise RunFailed("The worker process ended unexpectedly (possibly out of memory).") from None
        except (JobCanceled, ProcessCanceled):
            await self._close(backtest_id, "canceled", "")
            raise JobCanceled() from None
        except asyncio.CancelledError:
            if job.cancel_requested:
                await asyncio.shield(self._close(backtest_id, "canceled", ""))
            raise
        except DatabaseUnavailable:
            raise  # the job starts again
        except AppError as exc:
            await self._close(backtest_id, "failed", exc.message)
            raise
        except Exception:
            await self._close(backtest_id, "failed", "The backtest failed because of an internal error.")
            raise
        await self._store(backtest_id, result, data.notes)
        return {"backtest_id": backtest_id}

    async def _close(self, backtest_id: int, status: str, error: str) -> None:
        async with self._db.write_session() as session:
            await session.execute(
                update(Backtest)
                .where(Backtest.id == backtest_id, Backtest.status.in_(ACTIVE_RUN_STATUSES))
                .values(status=status, error=error[:2000], finished_at=utcnow())
            )

    async def _store(self, backtest_id: int, result: dict[str, Any], notes: Sequence[str]) -> None:
        equity = result.get("equity") or {}
        columns = [equity.get(name) for name in EQUITY_COLUMNS]
        length = len(columns[0] or [])
        rows = [[None if column is None else column[i] for column in columns] for i in range(length)]
        extras = {name: result.get(name, []) for name in _EXTRA_PARTS}
        extras["warnings"] = [*extras["warnings"], *notes]
        extras.update({name: result.get(name) for name in _EXTRA_FIELDS})
        async with self._db.write_session() as session:
            row = await session.get(Backtest, backtest_id)
            if row is None or row.status != "running":
                return  # deleted or cancelled while the result was on its way
            await session.merge(
                BacktestArtifact(
                    backtest_id=backtest_id,
                    equity=rows,
                    trades=result.get("trades", []),
                    orders=result.get("orders", []),
                    series=result.get("series", {}),
                    extras=extras,
                    logs=list(notes),
                )
            )
            row.metrics = result.get("metrics", {})
            row.earlier_tries = await count_tries(session, row.strategy_id, 1)
            row.status, row.progress, row.finished_at = "done", 1.0, utcnow()
