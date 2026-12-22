"""Helpers of the agent trial tests: a scripted model that decides per run, and the trial service on a job runner."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from app.ai.trials import JOB_KIND, TrialService, TrialView
from app.core.config import Settings
from app.db.models import Agent, AgentTrial
from app.db.models.sim import World
from app.db.session import Database
from app.jobs.runner import JobRunner
from app.llm.demo import ScriptedClient, ScriptStep
from app.llm.types import EndpointConfig, Usage
from app.quant import BacktestConfig, run_backtest
from app.sim.accounts import AccountCreate
from app.workbench.data import RunData
from app.workbench.strategies import StrategyService
from tests.unit.ai.agents_support import HISTORY_START, SESSIONS, Env, make_env, order_args
from tests.unit.ai.ai_support import FakeFactory

#: The first day of the trials in the tests; the session before it is 2024-06-03.
FIRST = date(2024, 6, 4)
START = date(2024, 6, 3)
RULES = {"slippage_bps": "10", "commission": {"kind": "flat", "rate": "1"}}
USAGE = Usage(input_tokens=100, output_tokens=20, cache_read_tokens=30)


def buy(quantity: float, symbol: str = "AAA") -> ScriptStep:
    call = ("place_order", order_args(symbol, quantity=quantity))
    return ScriptStep(tool_calls=[call], usage=USAGE)


def finish(summary: str = "Done.") -> ScriptStep:
    args = {"summary": summary, "market_view": "Rising.", "actions": ["Held."], "confidence": 0.5}
    return ScriptStep(tool_calls=[("finish_run", args)], usage=USAGE)


class RunFactory(FakeFactory):
    """Asks ``brain(n)`` for the script of the ``n``-th run (from 0) of the whole test."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.brain: Callable[[int], Sequence[Any]] = lambda _run: [finish()]
        self.runs = 0

    def client_for(self, endpoint: EndpointConfig, **_options: Any) -> ScriptedClient:
        self.endpoints.append(endpoint)
        client = ScriptedClient(list(self.brain(self.runs)), endpoint=endpoint)
        self.runs += 1
        self.clients.append(client)
        return client


def wavy(index: int) -> float:
    """A price that rises and falls, so that declines and differences between symbols exist."""
    return 100.0 + 0.2 * index + (6.0 if index % 7 < 3 else 0.0)


def steep(index: int) -> float:
    return 50.0 + 0.3 * index - (4.0 if index % 5 == 0 else 0.0)


async def in_process(spec: Mapping[str, Any], config: BacktestConfig, data: RunData) -> dict[str, Any]:
    result = await asyncio.to_thread(
        run_backtest,
        spec,
        config,
        data.bars,
        actions=data.actions,
        instruments=data.instruments,
        benchmark=data.benchmark,
    )
    return result.to_dict()


@dataclass
class TrialEnv:
    env: Env
    settings: Settings
    trials: TrialService
    jobs: JobRunner
    factory: RunFactory
    strategies: StrategyService
    provider_id: int = 0
    account_id: int = 0
    runners: list[JobRunner] = field(default_factory=list)

    @property
    def db(self) -> Database:
        return self.env.h.db

    @property
    def alice(self) -> int:
        return self.env.h.alice

    def brain(self, script: Callable[[int], Sequence[Any]]) -> None:
        self.factory.brain = script

    async def agent(self, **config: Any) -> Agent:
        config.setdefault("universe", {"symbols": ["AAA", "BBB"]})
        config.setdefault("risk", {"max_order_pct": 1.0, "max_position_pct": 1.0, "max_orders_per_run": 5})
        row = await self.env.agent(self.alice, self.account_id, **config)
        async with self.db.write_session() as session:
            stored = await session.get(Agent, row.id)
            assert stored is not None
            stored.provider_id, stored.model = self.provider_id, ""
        return await self.env.agents.get(self.alice, row.id)

    async def finished(self, trial: TrialView, seconds: float = 60.0) -> TrialView:
        assert trial.row.job_id is not None
        await self.jobs.wait(trial.row.job_id, seconds)
        return await self.trials.get(self.alice, trial.row.id)

    async def until(self, check: Callable[[], Any], seconds: float = 20.0) -> None:
        for _ in range(int(seconds * 100)):
            if await check():
                return
            await asyncio.sleep(0.01)
        raise TimeoutError("the expected state was not reached")

    async def begun(self, runs: int, seconds: float = 20.0) -> None:
        """Wait until the ``runs``-th run of the test has reached its model."""

        async def reached() -> bool:
            return self.factory.runs == runs

        await self.until(reached, seconds)

    async def restart(self) -> int:
        """End the job runner like a shutdown does and begin with a new one; returns the worlds removed."""
        await self.jobs.stop()
        removed = await self.trials.recover()
        self.jobs = self.new_runner()
        self.trials._jobs = self.jobs  # type: ignore[attr-defined]
        await self.jobs.start()
        return removed

    def new_runner(self) -> JobRunner:
        runner = JobRunner(self.db, self.env.h.bus, self.settings, cancel_grace_seconds=5.0, poll_seconds=0.02)
        runner.register(JOB_KIND, lambda job: self.trials.run_job(job), timeout_seconds=120.0, lane_size=2)
        self.runners.append(runner)
        return runner

    async def hidden_worlds(self) -> list[World]:
        async with self.db.read_session() as session:
            return list(await session.scalars(select(World).where(World.trial_id.is_not(None))))

    async def count(self, model: Any) -> int:
        async with self.db.read_session() as session:
            return int(await session.scalar(select(func.count()).select_from(model)) or 0)

    async def row(self, trial_id: int) -> AgentTrial | None:
        async with self.db.read_session() as session:
            return await session.get(AgentTrial, trial_id)


async def make_trials(db: Database, settings: Settings) -> TrialEnv:
    env = await make_env(db, settings)
    env.h.market.set_bars("AAA", HISTORY_START, [wavy(i) for i in range(SESSIONS)])
    env.h.market.set_bars("BBB", HISTORY_START, [steep(i) for i in range(SESSIONS)])
    for symbol in ("SYN-MKTX", "SYN-TREND"):
        await env.h.market.add_instrument(symbol, asset_class="synthetic")
    factory = RunFactory(settings)
    env.stack.factory = factory
    env.stack.providers._factory = lambda: factory  # type: ignore[attr-defined]
    env.stack.llm._factory = lambda: factory  # type: ignore[attr-defined]
    strategies = StrategyService(db, env.h.market, lambda: settings)  # type: ignore[arg-type]
    jobs = JobRunner(db, env.h.bus, settings)
    trials = TrialService(
        db,
        jobs,
        env.h.sim,
        env.agents,
        env.stack.llm,
        env.h.market,  # type: ignore[arg-type]
        strategies,
        lambda: settings,
        in_process,
        clock=env.h.clock,
    )
    made = TrialEnv(env=env, settings=settings, trials=trials, jobs=jobs, factory=factory, strategies=strategies)
    made.jobs = made.trials._jobs = made.new_runner()  # type: ignore[attr-defined]
    await made.jobs.start()
    made.provider_id = await env.stack.add_provider(env.h.alice)
    detail = await env.h.sim.accounts.create(
        env.h.alice, AccountCreate(name="Test", starting_cash=Decimal("10000"), settings=dict(RULES))
    )
    made.account_id = detail.account.id
    return made
