"""Plugs the workbench into the application: services, job handlers and the bot runner.

Listed in ``app.main.PLUGIN_MODULES`` after the simulator, which it needs. The services are reachable
as ``ctx.services["strategies" | "backtests" | "optimizations" | "bots" | "screener"]``.
"""

from __future__ import annotations

from typing import Any

from app.api.registry import Registry
from app.api.state import AppContext
from app.db.models.quant import Backtest, Optimization
from app.jobs.runner import JobContext
from app.marketdata.reference import MAIN_CRYPTO_PAIRS, MARKET_INDICES
from app.sim.service import Simulator
from app.workbench import backtests, optimizations
from app.workbench.backtests import BacktestService
from app.workbench.bots import BotService
from app.workbench.common import find_jobs
from app.workbench.optimizations import OptimizationService
from app.workbench.screen import INDEX_PROXIES, Screener
from app.workbench.strategies import StrategyService

__all__ = ["register"]


async def _start(ctx: AppContext) -> None:
    simulator = ctx.simulator
    if not isinstance(simulator, Simulator):
        raise RuntimeError("the workbench needs the simulator: list app.sim.service before app.workbench.plugin")

    def settings() -> Any:
        return ctx.effective_settings

    async def notify(user_id: int, kind: str, title: str, body: str, deployment_id: int) -> None:
        await ctx.identity.notify(user_id, kind, title, body, ref_type="deployment", ref_id=deployment_id)

    strategies = StrategyService(ctx.db, ctx.market_data, settings)
    bots = BotService(ctx.db, simulator, strategies, settings, notify)
    ctx.services["strategies"] = strategies
    ctx.services["backtests"] = BacktestService(ctx.db, ctx.jobs, ctx.processes, ctx.market_data, strategies, settings)
    ctx.services["optimizations"] = OptimizationService(ctx.db, ctx.jobs, ctx.market_data, strategies, settings)
    ctx.services["bots"] = bots
    ctx.services["screener"] = Screener(ctx.db)
    bots.attach()
    await find_jobs(ctx.db, Backtest, backtests.JOB_KIND)
    await find_jobs(ctx.db, Optimization, optimizations.JOB_KIND)
    # What the first pages show is loaded before anybody asks for it.
    overview = [symbol for symbol, _ in (*INDEX_PROXIES, *MARKET_INDICES)]
    ctx.market_data.preload([ctx.effective_settings.benchmark_symbol, *overview, *MAIN_CRYPTO_PAIRS])
    ctx.features["quant"] = True


async def _begin(ctx: AppContext) -> None:
    bots = ctx.services.get("bots")
    if isinstance(bots, BotService) and ctx.settings.scheduler_enabled:
        await bots.resume_live()


async def _stop(ctx: AppContext) -> None:
    bots = ctx.services.get("bots")
    if isinstance(bots, BotService):
        await bots.stop()
    screener = ctx.services.get("screener")
    if isinstance(screener, Screener):
        await screener.stop()


async def _run_backtest(job: JobContext) -> dict[str, Any] | None:
    service: BacktestService = job.app.service("backtests")
    return await service.run_job(job)


async def _run_optimization(job: JobContext) -> dict[str, Any] | None:
    service: OptimizationService = job.app.service("optimizations")
    return await service.run_job(job)


def register(registry: Registry) -> None:
    registry.add_service("workbench", _start, _stop, begin=_begin)
    registry.add_job_handler(backtests.JOB_KIND, _run_backtest)
    registry.add_job_handler(optimizations.JOB_KIND, _run_optimization)
