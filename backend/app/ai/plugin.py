"""Plugs the AI core into the application.

Listed in ``app.main.PLUGIN_MODULES`` after the LLM factory, the simulator and the workbench. Services:
``ctx.services["llm_meter"]`` (:class:`UsageMeter`), ``["llm_providers"]`` (:class:`ProviderService`),
``["ai_llm"]`` (:class:`LLMService`, the entry point for model calls), ``["strategy_builder"]``,
``["analyst"]``, ``["analysis_outcomes"]`` (:class:`OutcomeService`), ``["scorecard"]`` (:class:`ScorecardService`), ``["chat"]`` (:class:`ChatService`), ``["proposals"]`` (:class:`ProposalService`),
``["agents"]`` (:class:`AgentService`), ``["agent_automation"]`` (:class:`AgentAutomation`) and
``["agent_trials"]`` (:class:`TrialService`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.ai import analyst
from app.ai.agents import AgentService
from app.ai.analyst import AnalystService
from app.ai.builder import StrategyBuilder
from app.ai.copilot import ChatService
from app.ai.demo_handlers import register_demo_brains, unregister_demo_brains
from app.ai.outcomes import OutcomeService
from app.ai.proposals import ProposalService
from app.ai.providers import ProviderService
from app.ai.schedules import AUTOMATION_KIND, AgentAutomation
from app.ai.scorecard import ScorecardService
from app.ai.service import LLMService
from app.ai.trials import CONCURRENT_TRIALS, TrialService
from app.ai.trials import JOB_KIND as TRIAL_JOB
from app.ai.trials import JOB_TIMEOUT_SECONDS as TRIAL_TIMEOUT_SECONDS
from app.ai.usage import UsageMeter
from app.api.registry import Registry
from app.api.state import AppContext
from app.core.config import Settings
from app.db.models import Analysis
from app.jobs.runner import JobContext
from app.quant import BacktestConfig
from app.sim.market_view import WorldMarket
from app.sim.service import Simulator
from app.workbench.backtests import run_budget
from app.workbench.common import find_jobs
from app.workbench.data import RunData
from app.workbench.strategies import StrategyService
from app.workbench.workers import backtest_worker

__all__ = ["register"]

#: How often live-world agent schedules are evaluated.
_AGENT_TICK_SECONDS = 30.0
#: How often analyses are looked through for prices that have become due. A price is final some time after the
#: close, so nobody waits for the minute.
_OUTCOME_SECONDS = 900.0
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
    await find_jobs(ctx.db, Analysis, analyst.JOB_KIND)
    ctx.services["analyst"] = AnalystService(ctx.db, ctx.jobs, llm, simulator.market_for)
    outcomes = OutcomeService(ctx.db, ctx.market_data, simulator.market_for)
    simulator.replay.after_step = outcomes.clock_moved
    ctx.services["analysis_outcomes"] = outcomes
    ctx.services["scorecard"] = ScorecardService(ctx.db, simulator.worlds)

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
    trials = _trials(ctx, simulator, agents, llm, settings)
    await trials.recover()
    ctx.services["agent_trials"] = trials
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


def _trials(
    ctx: AppContext, simulator: Simulator, agents: AgentService, llm: LLMService, settings: Callable[[], Settings]
) -> TrialService:
    strategies = ctx.services.get("strategies")
    if not isinstance(strategies, StrategyService):
        raise RuntimeError("agent trials need the workbench: list app.workbench.plugin before app.ai.plugin")

    async def run_backtest(spec: Mapping[str, Any], config: BacktestConfig, data: RunData) -> dict[str, Any]:
        return await ctx.processes.run(
            backtest_worker,
            dict(spec),
            config.model_dump(mode="json"),
            data,
            timeout_seconds=run_budget(settings()),
        )

    return TrialService(ctx.db, ctx.jobs, simulator, agents, llm, ctx.market_data, strategies, settings, run_backtest)


async def _stop(ctx: AppContext) -> None:
    unregister_demo_brains()
    agents = ctx.services.get("agents")
    if isinstance(agents, AgentService):
        await agents.shutdown()
    outcomes = ctx.services.get("analysis_outcomes")
    if isinstance(outcomes, OutcomeService):
        await outcomes.stop()


async def _analysis_outcomes(ctx: AppContext) -> None:
    outcomes = ctx.services.get("analysis_outcomes")
    if isinstance(outcomes, OutcomeService):
        await outcomes.measure_due()


async def _agent_schedules(ctx: AppContext) -> None:
    automation = ctx.services.get("agent_automation")
    if isinstance(automation, AgentAutomation):
        await automation.tick()


async def _run_analysis(job: JobContext) -> dict[str, Any] | None:
    service: AnalystService = job.app.service("analyst")
    return await service.run_job(job)


async def _run_trial(job: JobContext) -> dict[str, Any] | None:
    service: TrialService = job.app.service("agent_trials")
    return await service.run_job(job)


def register(registry: Registry) -> None:
    registry.add_service("ai", _start, _stop)
    registry.add_periodic("agent_schedules", _agent_schedules, interval_seconds=_AGENT_TICK_SECONDS)
    registry.add_periodic(
        "analysis_outcomes", _analysis_outcomes, interval_seconds=_OUTCOME_SECONDS, run_immediately=True
    )
    registry.add_job_handler(analyst.JOB_KIND, _run_analysis)
    registry.add_job_handler(
        TRIAL_JOB,
        _run_trial,
        timeout_seconds=TRIAL_TIMEOUT_SECONDS,
        lane_size=CONCURRENT_TRIALS,
    )
