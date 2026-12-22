"""Parameter searches as background jobs, with the trials fanned out to worker processes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError, Conflict, NotFound, ValidationFailed
from app.db.models.quant import Optimization
from app.db.session import Database
from app.jobs.runner import JobCanceled, JobContext, JobRunner
from app.marketdata.api import MarketData
from app.quant import (
    BacktestCancelled,
    BacktestError,
    OptimizationConfig,
    OptimizationError,
    SpecError,
    StrategyRunner,
    parameter_grid,
)
from app.quant.compiler import require_spec
from app.sim.accounts import validate_settings
from app.workbench.backtests import DATA_SHARE, ProgressWriter, RunFailed, resolve_run_spec, run_budget
from app.workbench.common import ACTIVE_RUN_STATUSES, check_spec_in_thread, reconcile_with_job, spec_error
from app.workbench.data import check_window, load_run_data
from app.workbench.strategies import SavedStrategy, StrategyService
from app.workbench.workers import SearchControl, run_search

__all__ = ["JOB_KIND", "MAX_POOL_WORKERS", "OptimizationService"]

log = logging.getLogger(__name__)

JOB_KIND: Final = "optimization"
#: Upper bound of worker processes one optimization uses.
MAX_POOL_WORKERS: Final = 8
_PROGRESS_POLL_SECONDS: Final = 0.25


class OptimizationService:
    def __init__(
        self,
        db: Database,
        jobs: JobRunner,
        market_data: MarketData,
        strategies: StrategyService,
        settings_provider: Callable[[], Settings],
        *,
        today: Callable[[], date] = lambda: utcnow().date(),
    ) -> None:
        self._db = db
        self._jobs = jobs
        self._market_data = market_data
        self._strategies = strategies
        self._settings = settings_provider
        self._today = today

    # ------------------------------------------------------------------ create

    async def create(
        self,
        user_id: int,
        config: OptimizationConfig,
        *,
        spec: Mapping[str, Any] | None = None,
        strategy_id: int | None = None,
        version: int | None = None,
        name: str = "",
    ) -> Optimization:
        """Check the request, store the optimization as ``queued`` and enqueue its job."""
        document, strategy_id, _version = await resolve_run_spec(
            self._strategies, user_id, spec=spec, strategy_id=strategy_id, version=version
        )
        parsed, _warnings = await check_spec_in_thread(document)
        if config.walk_forward is not None:
            raise ValidationFailed(
                "Walk-forward analysis is not available in this version; use oos_fraction to hold out the end "
                "of the window.",
                code="walk_forward_unavailable",
            )
        try:
            StrategyRunner(parsed, config.backtest.params, symbols=config.backtest.symbols)
            grid = parameter_grid(parsed, config.params)
        except SpecError as exc:
            raise spec_error(exc) from None
        except OptimizationError as exc:
            raise ValidationFailed(str(exc), code="invalid_optimization") from None
        check_window(config.backtest, self._today())
        validate_settings(config.backtest.settings, kind=config.backtest.account_kind, limits=self._settings())
        async with self._db.write_session() as session:
            row = Optimization(
                user_id=user_id,
                strategy_id=strategy_id,
                name=(name.strip() or parsed.name)[:150],
                spec=parsed.model_dump(mode="json", exclude_none=True),
                config=config.model_dump(mode="json"),
                status="queued",
                summary={"grid_size": math.prod(len(values) for values in grid.values())},
            )
            session.add(row)
            await session.flush()
            optimization_id = row.id
        try:
            job = await self._jobs.enqueue(JOB_KIND, user_id, ref_type="optimization", ref_id=optimization_id)
        except BaseException:
            async with self._db.write_session() as session:
                await session.execute(delete(Optimization).where(Optimization.id == optimization_id))
            raise
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, optimization_id)
            row.job_id = job.id
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    # ------------------------------------------------------------------ reads

    @staticmethod
    async def _owned(session: AsyncSession, user_id: int, optimization_id: int) -> Optimization:
        row = await session.get(Optimization, optimization_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Optimization not found.", code="optimization_not_found")
        return row

    async def get(self, user_id: int, optimization_id: int) -> Optimization:
        async with self._db.read_session() as session:
            row = await self._owned(session, user_id, optimization_id)
        if row.status in ACTIVE_RUN_STATUSES:
            row = await self._reconciled(user_id, optimization_id)
        return row

    async def _reconciled(self, user_id: int, optimization_id: int) -> Optimization:
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, optimization_id)
            await reconcile_with_job(session, row)
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    async def list_optimizations(
        self,
        user_id: int,
        *,
        strategy_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[Optimization], int | None]:
        """The user's optimizations, newest first."""
        statement = select(Optimization).where(Optimization.user_id == user_id)
        if strategy_id is not None:
            statement = statement.where(Optimization.strategy_id == strategy_id)
        if status is not None:
            statement = statement.where(Optimization.status == status)
        if before_id is not None:
            statement = statement.where(Optimization.id < before_id)
        async with self._db.read_session() as session:
            rows = list(await session.scalars(statement.order_by(Optimization.id.desc()).limit(limit + 1)))
        page: list[Optimization] = []
        for row in rows[:limit]:
            if row.status not in ACTIVE_RUN_STATUSES:
                page.append(row)
                continue
            with contextlib.suppress(NotFound):  # deleted in the meantime
                page.append(await self._reconciled(user_id, row.id))
        return page, rows[limit - 1].id if len(rows) > limit else None

    # ------------------------------------------------------------------ cancel, delete, apply

    async def cancel(self, user_id: int, optimization_id: int) -> Optimization:
        """Ask a queued or running optimization to stop; a finished one is returned unchanged."""
        row = await self.get(user_id, optimization_id)
        if row.status not in ACTIVE_RUN_STATUSES or row.job_id is None:
            return row
        await self._jobs.cancel(row.job_id, user_id)
        return await self._reconciled(user_id, optimization_id)

    async def delete(self, user_id: int, optimization_id: int) -> None:
        row = await self.get(user_id, optimization_id)
        if row.status in ACTIVE_RUN_STATUSES and row.job_id is not None:
            await self._jobs.cancel(row.job_id, user_id)
        async with self._db.write_session() as session:
            await session.delete(await self._owned(session, user_id, optimization_id))

    async def apply(
        self,
        user_id: int,
        optimization_id: int,
        *,
        params: Mapping[str, float] | None = None,
        rank: int | None = None,
        note: str = "",
    ) -> SavedStrategy:
        """Write a parameter set of a finished optimization back as a new strategy version.

        ``rank`` picks a trial (0 = best); ``params`` gives explicit values; with neither, the best
        parameters are used. The version is built from the spec the optimization ran on. When the
        optimization is not bound to a strategy of the user (inline spec, strategy deleted), a new
        strategy is created instead.
        """
        row = await self.get(user_id, optimization_id)
        if row.status != "done":
            raise Conflict("The optimization has not finished.", code="optimization_not_done")
        if params is not None and rank is not None:
            raise ValidationFailed("Give either params or rank, not both.", code="invalid_parameters")
        chosen: Mapping[str, Any] | None
        if params is not None:
            chosen = params
        elif rank is not None:
            if not 0 <= rank < len(row.trials):
                raise ValidationFailed("There is no trial with this rank.", code="invalid_rank")
            chosen = row.trials[rank].get("params")
        else:
            chosen = row.summary.get("best_params")
        if not chosen:
            raise Conflict("The optimization found no usable parameter set.", code="no_parameters")
        spec = _with_params(row.spec, chosen)
        note = note.strip() or f"Parameters from optimization {row.id}: " + ", ".join(
            f"{name}={value:g}" for name, value in sorted(chosen.items())
        )
        if row.strategy_id is not None:
            with contextlib.suppress(NotFound):
                return await self._strategies.add_version(user_id, row.strategy_id, spec, source="optimizer", note=note)
        return await self._strategies.create(user_id, spec, source="optimizer", note=note)

    # ------------------------------------------------------------------ the job

    async def run_job(self, job: JobContext) -> dict[str, Any] | None:
        """Job handler of kind ``optimization``."""
        optimization_id = job.ref_id
        if optimization_id is None:
            return None
        async with self._db.write_session() as session:
            row = await session.get(Optimization, optimization_id)
            if row is None or row.status not in ACTIVE_RUN_STATUSES:
                return None
            row.status, row.started_at, row.progress, row.error = "running", utcnow(), 0.0, ""
            spec, config = dict(row.spec), OptimizationConfig.model_validate(row.config)
        settings = self._settings()
        budget = run_budget(settings)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        report = ProgressWriter(self._db, Optimization, optimization_id, job)
        try:
            try:
                async with asyncio.timeout_at(deadline):
                    data = await load_run_data(self._market_data, require_spec(spec), config.backtest)
                job.raise_if_canceled()
                await report(DATA_SHARE, "Market data loaded.")
                control = SearchControl(max(1.0, deadline - loop.time()))
                workers = min(MAX_POOL_WORKERS, settings.resolved_worker_processes)
                result = await self._search(job, report, control, spec, config, data, workers)
            except SpecError as exc:
                raise RunFailed(spec_error(exc).message) from None
            except (OptimizationError, BacktestError) as exc:
                raise RunFailed(str(exc)) from None
            except TimeoutError:
                raise RunFailed(f"The optimization exceeded its time budget of {int(budget)} seconds.") from None
        except JobCanceled:
            await self._close(optimization_id, "canceled", "")
            raise
        except asyncio.CancelledError:
            if job.cancel_requested:
                await asyncio.shield(self._close(optimization_id, "canceled", ""))
            raise
        except AppError as exc:
            await self._close(optimization_id, "failed", exc.message)
            raise
        except Exception:
            await self._close(optimization_id, "failed", "The optimization failed because of an internal error.")
            raise
        trials = result.pop("trials", [])
        result["warnings"] = [*result.get("warnings", []), *data.notes]
        async with self._db.write_session() as session:
            row = await session.get(Optimization, optimization_id)
            if row is not None and row.status == "running":
                row.summary, row.trials = result, trials
                row.status, row.progress, row.finished_at = "done", 1.0, utcnow()
        return {"optimization_id": optimization_id, "trials": len(trials)}

    @staticmethod
    async def _search(
        job: JobContext,
        report: ProgressWriter,
        control: SearchControl,
        spec: dict[str, Any],
        config: OptimizationConfig,
        data: Any,
        workers: int,
    ) -> dict[str, Any]:
        """Run the search in a thread and relay its progress and the job's cancel request."""
        search = asyncio.ensure_future(
            asyncio.to_thread(run_search, spec, config.model_dump(mode="json"), data, workers, control)
        )
        try:
            while not search.done():
                await asyncio.wait({search}, timeout=_PROGRESS_POLL_SECONDS)
                if job.cancel_requested:
                    control.cancel()
                await report(DATA_SHARE + (1.0 - DATA_SHARE) * control.progress, "Running trials.")
            return search.result()
        except BacktestCancelled:
            if control.canceled:
                raise JobCanceled() from None
            raise TimeoutError from None
        finally:
            control.cancel()  # also stops the thread when this task itself is cancelled

    async def _close(self, optimization_id: int, status: str, error: str) -> None:
        async with self._db.write_session() as session:
            await session.execute(
                update(Optimization)
                .where(Optimization.id == optimization_id, Optimization.status.in_(ACTIVE_RUN_STATUSES))
                .values(status=status, error=error[:2000], finished_at=utcnow())
            )


def _with_params(spec: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """``spec`` with the given parameter values; declared ranges are widened to contain them."""
    out = dict(spec)
    declared = {name: dict(item) for name, item in dict(spec.get("params") or {}).items()}
    unknown = sorted(set(values) - set(declared))
    if unknown:
        raise ValidationFailed(
            "Unknown parameters: " + ", ".join(unknown), code="invalid_parameters", details={"unknown": unknown}
        )
    for name, raw in values.items():
        if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
            raise ValidationFailed(f"The value of {name} is not a number.", code="invalid_parameters")
        item = declared[name]
        value: float = int(raw) if item.get("type") == "int" and float(raw) == int(raw) else float(raw)
        item["value"] = value
        if item.get("min") is not None and value < item["min"]:
            item["min"] = value
        if item.get("max") is not None and value > item["max"]:
            item["max"] = value
        declared[name] = item
    out["params"] = declared
    return out
