"""Plugs the AI core into the application.

Listed in ``app.main.PLUGIN_MODULES`` after the LLM factory, the simulator and the workbench. Services:
``ctx.services["llm_meter"]`` (:class:`UsageMeter`), ``["llm_providers"]`` (:class:`ProviderService`),
``["ai_llm"]`` (:class:`LLMService`, the entry point for model calls), ``["strategy_builder"]`` and
``["analyst"]``.
"""

from __future__ import annotations

from typing import Any

from app.ai import analyst
from app.ai.analyst import AnalystService
from app.ai.builder import StrategyBuilder
from app.ai.providers import ProviderService
from app.ai.service import LLMService
from app.ai.usage import UsageMeter
from app.api.registry import Registry
from app.api.state import AppContext
from app.core.config import Settings
from app.jobs.runner import JobContext
from app.sim.market_view import WorldMarket
from app.sim.service import Simulator

__all__ = ["register"]


async def _start(ctx: AppContext) -> None:
    simulator = ctx.simulator
    if not isinstance(simulator, Simulator):
        raise RuntimeError("the AI features need the simulator: list app.sim.service before app.ai.plugin")

    def settings() -> Settings:
        return ctx.effective_settings

    def factory() -> Any:
        if ctx.llm_factory is None:
            raise RuntimeError("the AI features need the LLM factory: list app.llm.factory before app.ai.plugin")
        return ctx.llm_factory

    async def live_market(user_id: int) -> WorldMarket:
        return await simulator.market_for(user_id)

    meter = UsageMeter(ctx.db, settings)
    providers = ProviderService(ctx.db, ctx.secret_box, factory, settings, meter)
    await providers.bootstrap()
    llm = LLMService(providers, meter, factory)
    ctx.services["llm_meter"] = meter
    ctx.services["llm_providers"] = providers
    ctx.services["ai_llm"] = llm
    ctx.services["strategy_builder"] = StrategyBuilder(llm, live_market)
    ctx.services["analyst"] = AnalystService(ctx.db, ctx.jobs, llm, simulator.market_for)
    ctx.features["ai"] = True


async def _run_analysis(job: JobContext) -> dict[str, Any] | None:
    service: AnalystService = job.app.service("analyst")
    return await service.run_job(job)


def register(registry: Registry) -> None:
    registry.add_service("ai", _start)
    registry.add_job_handler(analyst.JOB_KIND, _run_analysis)
