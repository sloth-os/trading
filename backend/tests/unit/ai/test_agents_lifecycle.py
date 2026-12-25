"""Agent runs under races and cancellation: one run at a time, nothing trades after a stop, and no run row,
busy mark or automation slot is left behind."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.agents import AgentConfig, AgentUpdate
from app.ai.providers import ProviderUpdate
from app.core.config import Settings
from app.core.errors import Conflict, NotFound
from app.db.models import Agent, AgentRun
from app.db.session import Database
from app.llm.demo import ScriptStep
from app.llm.types import LLMRequest
from tests.unit.ai.agents_support import HISTORY_START, SESSIONS, Env, make_env, order_args

FINISH = (
    "finish_run",
    {"summary": "Done.", "market_view": "Flat.", "actions": [], "confidence": None},
)
BUY = ScriptStep(tool_calls=[("place_order", order_args(quantity=2))])


@pytest.fixture
async def env(db: Database, settings: Settings) -> AsyncIterator[Env]:
    environment = await make_env(db, settings)
    await environment.stack.add_provider(environment.h.alice)
    yield environment
    await environment.agents.shutdown()
    await environment.h.sim.stop()


async def _agent(env: Env, **config: Any) -> tuple[Agent, int]:
    world = await env.replay_world(env.h.alice)
    account_id = await env.account(env.h.alice, world.id)
    return await env.agent(env.h.alice, account_id, autonomy="execute", **config), account_id


async def _runs(env: Env) -> list[AgentRun]:
    async with env.h.db.read_session() as session:
        return list(await session.scalars(select(AgentRun).order_by(AgentRun.id)))


async def _assert_idle(env: Env, agent: Agent, account_id: int) -> None:
    """Nothing is left behind: every run row is closed, the slot is free and the agent can run again."""
    await env.agents.wait_idle()
    assert all(run.status != "running" and run.finished_at is not None for run in await _runs(env))
    assert await env.h.sim.automation.holder(account_id) is None
    env.factory.steps.clear()
    env.script(ScriptStep(tool_calls=[FINISH]))
    again = await env.agents.run_now(env.h.alice, agent.id)
    await env.agents.wait_idle()
    assert (await env.agents.run(env.h.alice, agent.id, again.id)).status == "done"


async def test_two_requests_at_once_start_one_run(env: Env) -> None:
    agent, account_id = await _agent(env)
    env.script(ScriptStep(tool_calls=[FINISH], delay_s=0.05))
    answers = await asyncio.gather(
        *(env.agents.run_now(env.h.alice, agent.id) for _ in range(3)), return_exceptions=True
    )
    started = [answer for answer in answers if isinstance(answer, AgentRun)]
    refused = [answer.code for answer in answers if isinstance(answer, Conflict)]
    assert len(started) == 1 and refused == ["agent_busy", "agent_busy"]
    await env.agents.wait_idle()
    assert [run.status for run in await _runs(env)] == ["done"]
    await _assert_idle(env, agent, account_id)


async def test_triggers_arriving_together_start_one_run(env: Env) -> None:
    agent, _account_id = await _agent(env)
    await env.agents.start(env.h.alice, agent.id)
    env.script(ScriptStep(tool_calls=[FINISH], delay_s=0.05))
    runs = await asyncio.gather(*(env.agents.launch(agent.id, "schedule") for _ in range(3)))
    assert sorted(run.status for run in runs) == ["running", "skipped", "skipped"]
    await env.agents.wait_idle()
    assert sorted(run.status for run in await _runs(env)) == ["done", "skipped", "skipped"]


async def test_starting_during_a_manual_run_keeps_the_automation_slot(env: Env) -> None:
    agent, account_id = await _agent(env)
    env.script(ScriptStep(tool_calls=[FINISH], delay_s=0.2))
    await env.agents.run_now(env.h.alice, agent.id)
    assert (await env.agents.start(env.h.alice, agent.id)).status == "active"
    await env.agents.wait_idle()
    holder = await env.h.sim.automation.holder(account_id)
    assert holder is not None and holder.ref_id == str(agent.id)


@pytest.mark.parametrize("ending", ["stop", "pause"])
async def test_an_agent_is_active_exactly_when_it_holds_the_slot(env: Env, ending: str) -> None:
    """Start and stop pressed together: whichever wins, no active agent trades an account it does not hold."""
    agent, account_id = await _agent(env)
    for delay in range(12):

        async def end(after: int = delay) -> None:
            for _ in range(after):
                await asyncio.sleep(0.001)
            await getattr(env.agents, ending)(env.h.alice, agent.id)

        await asyncio.gather(env.agents.start(env.h.alice, agent.id), end())
        status = (await env.agents.get(env.h.alice, agent.id)).status
        holder = await env.h.sim.automation.holder(account_id)
        assert (status == "active") == (holder is not None), delay
        await env.agents.pause(env.h.alice, agent.id)


async def test_stop_ends_a_replay_run_in_flight(env: Env) -> None:
    agent, account_id = await _agent(env)
    await env.agents.start(env.h.alice, agent.id)
    asked = asyncio.Event()

    def answer_later(_request: LLMRequest) -> ScriptStep:
        asked.set()
        return ScriptStep(tool_calls=[("place_order", order_args(quantity=2))], delay_s=0.3)

    env.script(answer_later, FINISH_STEP)
    waiting = asyncio.create_task(env.agents.run_to_completion(agent.id, "replay"))
    await asked.wait()
    assert (await env.agents.stop(env.h.alice, agent.id)).status == "stopped"
    # The replay waits for its agents: it gets the closed run, not a cancellation of its own.
    run = await waiting
    assert run.status == "canceled"
    assert (await env.h.sim.orders.list(env.h.alice, account_id))[0] == []
    await env.agents.start(env.h.alice, agent.id)
    await env.agents.pause(env.h.alice, agent.id)
    await _assert_idle(env, agent, account_id)


@pytest.mark.parametrize("trigger", ["schedule", "replay"])
@pytest.mark.parametrize("ending", ["stop", "pause"])
async def test_a_trigger_that_loses_against_stop_or_pause_does_not_trade(env: Env, trigger: Any, ending: str) -> None:
    """The scheduler reads the due agents first and starts them later, one after the other."""
    agent, account_id = await _agent(env)
    await env.agents.start(env.h.alice, agent.id)
    await getattr(env.agents, ending)(env.h.alice, agent.id)
    env.script(BUY, FINISH_STEP)
    run = await env.agents.run_to_completion(agent.id, trigger)
    assert run.status == "skipped" and env.factory.requests == []
    assert (await env.h.sim.orders.list(env.h.alice, account_id))[0] == []


async def test_a_run_cancelled_before_its_first_step_is_closed(env: Env) -> None:
    agent, account_id = await _agent(env)
    await env.agents.run_now(env.h.alice, agent.id)
    await env.agents.shutdown()
    assert [run.status for run in await _runs(env)] == ["canceled"]
    await _assert_idle(env, agent, account_id)


async def test_a_run_cancelled_while_its_end_is_stored_is_closed(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    agent, account_id = await _agent(env)
    env.script(ScriptStep(tool_calls=[FINISH]))
    storing = asyncio.Event()
    finish = env.agents._finish

    async def slow_finish(*args: Any) -> AgentRun:
        storing.set()
        await asyncio.sleep(0.02)
        return await finish(*args)

    monkeypatch.setattr(env.agents, "_finish", slow_finish)
    await env.agents.run_now(env.h.alice, agent.id)
    await storing.wait()
    await env.agents.shutdown()
    assert [run.status for run in await _runs(env)] == ["done"]
    await _assert_idle(env, agent, account_id)


async def test_an_agent_can_be_started_again_after_a_drawdown_stop(env: Env) -> None:
    agent, _account_id = await _agent(env)
    await env.agents.start(env.h.alice, agent.id)
    async with env.h.db.write_session() as session:
        stored = await session.get(Agent, agent.id)
        assert stored is not None
        stored.peak_equity = 14000.0
    await env.agents.run_to_completion(agent.id, "replay")
    assert (await env.agents.get(env.h.alice, agent.id)).status == "paused"
    # The owner's decision to go on accepts today's equity as the new reference.
    await env.agents.start(env.h.alice, agent.id)
    env.script(FINISH_STEP)
    assert (await env.agents.run_to_completion(agent.id, "replay")).status == "done"
    after = await env.agents.get(env.h.alice, agent.id)
    assert (after.status, after.peak_equity) == ("active", 10000.0)


async def test_a_withdrawal_is_not_a_drawdown_and_a_deposit_does_not_hide_one(env: Env) -> None:
    agent, account_id = await _agent(env)
    await env.agents.start(env.h.alice, agent.id)

    async def run() -> AgentRun:
        env.script(FINISH_STEP)
        return await env.agents.run_to_completion(agent.id, "replay")

    assert (await run()).status == "done"
    await env.h.sim.accounts.withdraw(env.h.alice, account_id, Decimal(4000))
    for _ in range(2):  # the clock of the world stands still: the withdrawal counts once
        assert (await run()).status == "done"
        assert (await env.agents.get(env.h.alice, agent.id)).peak_equity == pytest.approx(6000)
    async with env.h.db.write_session() as session:
        stored = await session.get(Agent, agent.id)
        assert stored is not None
        stored.peak_equity = 9000.0  # the account now holds 6,000: a third below that peak
    await env.h.sim.accounts.deposit(env.h.alice, account_id, Decimal(6000))
    assert "Drawdown stop" in (await run()).summary


async def test_a_reset_account_starts_a_new_equity_peak(env: Env) -> None:
    agent, account_id = await _agent(env)
    env.script(FINISH_STEP)
    await env.agents.run_now(env.h.alice, agent.id)
    await env.agents.wait_idle()
    await env.h.sim.replay.step(env.h.alice, (await env.h.sim.accounts.get(env.h.alice, account_id)).world_id)
    await env.h.sim.accounts.reset(env.h.alice, account_id, starting_cash=Decimal(5000))
    env.script(FINISH_STEP)
    await env.agents.run_now(env.h.alice, agent.id)
    await env.agents.wait_idle()
    assert [run.status for run in await _runs(env)] == ["done", "done"]
    assert (await env.agents.get(env.h.alice, agent.id)).peak_equity == 5000


async def test_an_order_of_an_interrupted_tool_call_belongs_to_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order is in the book although the tool call never returned: the record must name it."""
    agent, account_id = await _agent(env)
    env.script(BUY, FINISH_STEP)
    placed = asyncio.Event()
    submit = env.h.sim.orders.submit

    async def slow_submit(*args: Any, **options: Any) -> Any:
        result = await submit(*args, **options)
        placed.set()
        await asyncio.sleep(30)
        return result

    monkeypatch.setattr(env.h.sim.orders, "submit", slow_submit)
    run = await env.agents.run_now(env.h.alice, agent.id)
    await placed.wait()
    await env.agents.shutdown()
    (order,) = (await env.h.sim.orders.list(env.h.alice, account_id))[0]
    run = await env.agents.run(env.h.alice, agent.id, run.id)
    assert run.status == "canceled" and run.order_ids == [order.id]


FINISH_STEP = ScriptStep(tool_calls=[FINISH])


async def test_the_universe_is_kept_in_the_symbols_orders_are_booked_under(env: Env) -> None:
    """BRK-B and BRK.B are one share: an agent told to trade it by either name can."""
    market = env.h.market
    ref = await market.add_instrument("BRK.B")
    market.set_bars("BRK.B", HISTORY_START, [100.0] * SESSIONS)
    market.set_quote("BRK.B", 100.0)
    market._instruments["BRK-B"] = ref  # the market data service accepts the other spellings
    agent, account_id = await _agent(env, universe={"symbols": ["brk-b", "BRK.B", "AAA"]})
    assert env.agents.config_of(agent).universe.symbols == ("BRK.B", "AAA")
    env.script(ScriptStep(tool_calls=[("place_order", order_args("BRK.B", quantity=2))]), FINISH_STEP)
    await env.agents.run_now(env.h.alice, agent.id)
    await env.agents.wait_idle()
    (order,) = (await env.h.sim.orders.list(env.h.alice, account_id))[0]
    assert order.symbol == "BRK.B"

    changed = AgentConfig.model_validate({"universe": {"symbols": ["BRK-B"]}})
    updated = await env.agents.update(env.h.alice, agent.id, AgentUpdate(config=changed))
    assert env.agents.config_of(updated).universe.symbols == ("BRK.B",)


async def test_an_agent_can_be_changed_while_its_provider_is_switched_off(env: Env) -> None:
    alice = env.h.alice
    chosen = await env.stack.add_provider(alice, name="Chosen")
    other = await env.stack.add_provider(alice, name="Other")
    agent = await env.agent(alice, await env.account(alice))
    await env.agents.update(alice, agent.id, AgentUpdate(provider_id=chosen, model="model-z"))
    for provider_id in (chosen, other):
        await env.stack.providers.update(alice, provider_id, ProviderUpdate(enabled=False))
    # The form sends the stored choice along with every change.
    saved = await env.agents.update(
        alice, agent.id, AgentUpdate(instructions="Buy strength.", provider_id=chosen, model="model-z")
    )
    assert (saved.instructions, saved.provider_id, saved.model) == ("Buy strength.", chosen, "model-z")
    with pytest.raises(NotFound):
        await env.agents.update(alice, agent.id, AgentUpdate(provider_id=other))


async def test_a_run_started_by_hand_goes_to_no_other_provider_than_the_one_named(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.h.alice
    agent, account_id = await _agent(env)
    await env.stack.add_provider(None, name="Shared", shared=True)
    named = (await env.stack.providers.resolve(alice)).provider_id
    snapshot = env.agents._snapshot

    async def switched_off_meanwhile(*args: Any) -> dict[str, Any]:
        await env.stack.providers.update(alice, named, ProviderUpdate(enabled=False))
        return await snapshot(*args)

    with monkeypatch.context() as patch:
        patch.setattr(env.agents, "_snapshot", switched_off_meanwhile)
        run = await env.agents.run_now(alice, agent.id, expected_provider_id=named)
        await env.agents.wait_idle()
    ended = await env.agents.run(alice, agent.id, run.id)
    assert ended.status == "failed" and "Nothing was sent" in ended.error
    assert env.factory.requests == []
    await _assert_idle(env, agent, account_id)


async def test_a_run_started_by_hand_uses_the_model_of_the_agent_when_the_provider_has_none(env: Env) -> None:
    alice = env.h.alice
    agent, account_id = await _agent(env)
    named = (await env.stack.providers.resolve(alice)).provider_id
    assert named is not None
    await env.stack.providers.update(alice, named, ProviderUpdate(default_model=""))
    await env.agents.update(alice, agent.id, AgentUpdate(provider_id=named, model="model-z"))
    env.script(ScriptStep(tool_calls=[FINISH]))
    run = await env.agents.run_now(alice, agent.id, expected_provider_id=named)
    await env.agents.wait_idle()
    ended = await env.agents.run(alice, agent.id, run.id)
    assert (ended.status, ended.error, ended.usage["model"]) == ("done", "", "model-z")
    await _assert_idle(env, agent, account_id)


async def test_a_server_without_trading_agents_says_so(db: Database, settings: Settings) -> None:
    env = await make_env(db, settings.model_copy(update={"max_agents_per_user": 0}))
    try:
        with pytest.raises(Conflict) as refused:
            await env.agent(env.h.alice, await env.account(env.h.alice))
        assert refused.value.code == "agent_limit_reached"
        assert refused.value.message == "Trading agents are turned off on this server."
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()
