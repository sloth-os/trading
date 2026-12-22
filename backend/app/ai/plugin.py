"""Plugs the AI core into the application.

Listed in ``app.main.PLUGIN_MODULES`` after the LLM factory, the simulator and the workbench. Services:
``ctx.services["llm_meter"]`` (:class:`UsageMeter`), ``["llm_providers"]`` (:class:`ProviderService`),
``["ai_llm"]`` (:class:`LLMService`, the entry point for model calls), ``["strategy_builder"]``,
``["analyst"]``, ``["chat"]`` (:class:`ChatService`), ``["proposals"]`` (:class:`ProposalService`),
``["agents"]`` (:class:`AgentService`) and ``["agent_automation"]`` (:class:`AgentAutomation`).
"""

from __future__ import annotations

from typing import Any

from app.ai import analyst
from app.ai.agents import AgentService
from app.ai.analyst import AnalystService
from app.ai.builder import StrategyBuilder
from app.ai.copilot import ChatService
from app.ai.demo_handlers import register_demo_brains, unregister_demo_brains
from app.ai.proposals import ProposalService
from app.ai.providers import ProviderService
from app.ai.schedules import AUTOMATION_KIND, AgentAutomation
from app.ai.service import LLMService
from app.ai.usage import UsageMeter
from app.api.registry import Registry
from app.api.state import AppContext
from app.core.config import Settings
from app.jobs.runner import JobContext
from app.sim.market_view import WorldMarket
from app.sim.service import Simulator

__all__ = ["register"]

#: How often live-world agent schedules are evaluated.
_AGENT_TICK_SECONDS = 30.0
#: Backstop for one bar of a replay world, whose agents run one after the other; each run has its own,
#: much shorter time budget.
_AGENT_BAR_TIMEOUT_SECONDS = 1800.0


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
    ctx.user_end_hooks.append(llm.cancel_user)
    ctx.services["strategy_builder"] = StrategyBuilder(llm, live_market)
    ctx.services["analyst"] = AnalystService(ctx.db, ctx.jobs, llm, simulator.market_for)

    async def notify_owner(user_id: int, kind: str, title: str, body: str, agent_id: int) -> None:
        await ctx.identity.notify(user_id, kind, title, body, ref_type="agent", ref_id=agent_id)

    proposals = ProposalService(ctx.db, simulator, ctx.bus)
    screener = ctx.services.get("screener")
    agents = AgentService(ctx.db, llm, simulator, proposals, ctx.bus, settings, notify_owner, screener=screener)
    proposals.set_agent_risk(agents.agent_risk)
    automation = AgentAutomation(agents, ctx.db, proposals=proposals)

    async def stop_agent(user_id: int, ref_id: str) -> None:
        await agents.stop(user_id, int(ref_id))

    simulator.automation.register(
        AUTOMATION_KIND, automation, timeout_seconds=_AGENT_BAR_TIMEOUT_SECONDS, stop=stop_agent
    )
    await agents.recover()
    await proposals.recover()
    ctx.services["proposals"] = proposals
    ctx.services["chat"] = ChatService(
        ctx.db, llm, simulator, proposals, strategies=ctx.services.get("strategies"), screener=screener
    )
    ctx.services["agents"] = agents
    ctx.services["agent_automation"] = automation
    register_demo_brains()
    ctx.features["ai"] = True


async def _stop(ctx: AppContext) -> None:
    unregister_demo_brains()
    agents = ctx.services.get("agents")
    if isinstance(agents, AgentService):
        await agents.shutdown()


async def _agent_schedules(ctx: AppContext) -> None:
    automation = ctx.services.get("agent_automation")
    if isinstance(automation, AgentAutomation):
        await automation.tick()


async def _run_analysis(job: JobContext) -> dict[str, Any] | None:
    service: AnalystService = job.app.service("analyst")
    return await service.run_job(job)


def register(registry: Registry) -> None:
    registry.add_service("ai", _start, _stop)
    registry.add_periodic("agent_schedules", _agent_schedules, interval_seconds=_AGENT_TICK_SECONDS)
    registry.add_job_handler(analyst.JOB_KIND, _run_analysis)
