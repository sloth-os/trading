"""Trading agents: the run algorithm, hard limits, budgets, the journal, pause rules and the automation slot."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.agents import AgentConfig, AgentUpdate, run_reference
from app.ai.schedules import AUTOMATION_KIND
from app.core.config import Settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models import Agent, AgentMemory, AgentRun, TradeProposal
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.llm.demo import ScriptStep
from app.llm.types import LLMError, StopReason, Usage
from tests.unit.ai.agents_support import Env, make_env, order_args
from tests.unit.sim.fakes import received

JOURNAL = ("write_journal", {"note": "AAA leads; keep the position small."})
FINISH = (
    "finish_run",
    {"summary": "Bought 5 AAA.", "market_view": "Steady climb.", "actions": ["buy 5 AAA"], "confidence": 0.6},
)
ACCOUNT = ("get_account", {"account_id": None})


@pytest.fixture
async def env(db: Database, settings: Settings) -> AsyncIterator[Env]:
    environment = await make_env(db, settings)
    await environment.stack.add_provider(environment.h.alice)
    yield environment
    await environment.agents.shutdown()
    await environment.h.sim.stop()


async def _replay_agent(env: Env, **config: Any) -> tuple[Agent, int, int]:
    """An agent on a fresh replay-world account of alice: ``(agent, account_id, world_id)``."""
    world = await env.replay_world(env.h.alice)
    account_id = await env.account(env.h.alice, world.id)
    agent = await env.agent(env.h.alice, account_id, **config)
    return agent, account_id, world.id


async def _agent_row(env: Env, agent_id: int) -> Agent:
    return await env.agents.get(env.h.alice, agent_id)


async def test_a_run_trades_inside_the_limits_and_leaves_a_decision_record(env: Env) -> None:
    alice = env.h.alice
    agent, account_id, _world_id = await _replay_agent(env, autonomy="execute")
    await env.agents.start(alice, agent.id)
    inbox = env.h.subscribe(alice)
    env.script(
        ScriptStep(
            text="Buying.",
            tool_calls=[
                ("place_order", order_args(quantity=50, rationale="Go big.")),
                ("place_order", order_args(quantity=5, rationale="A sensible size.")),
                ("place_order", order_args("SPY", quantity=1, rationale="Outside my universe.")),
            ],
        ),
        ScriptStep(tool_calls=[JOURNAL, FINISH]),
    )
    run = await env.agents.run_to_completion(agent.id, "manual")

    assert run.status == "done" and run.summary == "Bought 5 AAA." and run.steps == 2 and run.error == ""
    decision = run.decision
    assert decision["reported"] and decision["stopped_by"] == "finish_run" and decision["confidence"] == 0.6
    assert [block["limit"] for block in decision["risk_blocks"]] == ["max_order_pct", "allowed_symbols"]
    assert run.usage["output_tokens"] > 0 and run.finished_at is not None
    # The provider that answered is part of the record, whatever the model wrote.
    assert run.usage["provider"].keys() == {"id", "name", "protocol", "demo"} and run.usage["model"]
    assert run.usage["provider"]["demo"] is (run.usage["provider"]["protocol"] == "demo")
    # Exactly the order inside the limits reached the book, tagged with the run.
    orders, _next = await env.h.sim.orders.list(alice, account_id)
    (order,) = orders
    assert run.order_ids == decision["order_ids"] == [order.id]
    assert (order.source, order.source_ref) == ("agent", run_reference(agent.id, run.id))
    assert order.qty == 5 and order.note == "A sensible size."

    roles = [entry["role"] for entry in run.transcript]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "tool"]
    system = run.transcript[0]["parts"][0]["text"]
    assert system.startswith("[feature: agent]") and "one order at most 10% of equity" in system
    assert "tradable symbols: AAA, BBB" in system and "Trade tools place orders directly." in system
    snapshot = run.transcript[1]["parts"][0]["text"]
    assert '"trade_mode":"execute"' in snapshot and '"symbol":"AAA"' in snapshot and '"journal":[]' in snapshot
    assert '"change_1m"' in snapshot and '"orders_left_this_run":5' in snapshot
    async with env.h.db.read_session() as session:
        notes = list(await session.scalars(select(AgentMemory).where(AgentMemory.agent_id == agent.id)))
    assert [(note.kind, note.content) for note in notes] == [("journal", "AAA leads; keep the position small.")]
    statuses = [event.data["status"] for event in received(inbox) if event.kind == "agent_run"]
    assert statuses[0] == "running" and statuses[-1] == "done"
    stored = await _agent_row(env, agent.id)
    assert stored.consecutive_failures == 0 and stored.peak_equity == 10000 and stored.last_world_ts is not None
    usage = await env.stack.usage_rows()
    assert {(row.feature, row.ref_type, row.ref_id) for row in usage} == {("agent", "agent_run", str(run.id))}

    # The next run is told what happened: the last summary and the journal are in its snapshot.
    env.script(ScriptStep(tool_calls=[FINISH]))
    await env.agents.run_to_completion(agent.id, "manual")
    later = env.factory.requests[-1].messages[0].text
    assert '"summary":"Bought 5 AAA."' in later and "AAA leads; keep the position small." in later
    assert '"open_orders":[{' in later


async def test_a_dividend_on_the_balance_is_told_beside_the_price_that_still_contains_it(env: Env) -> None:
    """The evening before the ex-date: 50 shares at 100 and a dividend of 20. Without a word about it the position would
    look like a loss of 20 percent, in the first message of a run as in the answer of the tool."""
    h = env.h
    await h.sim.live.tick()
    account_id = await env.account(h.alice)
    agent = await env.agent(h.alice, account_id)
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=Decimal(10)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    session = h.market.calendar("XNYS").session_at(h.clock.now)
    assert session is not None
    h.market.closes_after = timedelta(minutes=20)
    h.market.add_action("AAA", h.market.calendar("XNYS").next_session(session.day), "dividend", 20.0)
    [price] = [quote.price for quote in (await h.market.quotes(["AAA"])).values()]
    h.market.set_quote("AAA", price, ts=session.close)
    h.clock.set(session.close + timedelta(minutes=20, seconds=5))
    assert (await h.sim.live.tick()).session_closed == session.day
    env.script(ScriptStep(tool_calls=[ACCOUNT]), ScriptStep(tool_calls=[FINISH]))
    await env.agents.run_to_completion(agent.id, "manual")
    snapshot = env.factory.requests[-1].messages[0].text
    told = json.loads(snapshot[snapshot.index("{") : snapshot.rindex("}") + 1])
    answered = json.loads(env.factory.requests[-1].messages[2].parts[0].content)
    for [position] in (told["account"]["positions"], answered["positions"]):
        assert (float(position["mark"]), position["dividend_ahead"]) == (price - 20, "200.00")


async def test_propose_autonomy_writes_proposals_and_approval_uses_the_agents_limits(env: Env) -> None:
    alice = env.h.alice
    agent, account_id, _world_id = await _replay_agent(env, risk={"max_order_pct": 0.5, "max_position_pct": 0.6})
    env.script(
        ScriptStep(tool_calls=[("place_order", order_args(quantity=30, rationale="Half the account."))]),
        ScriptStep(tool_calls=[FINISH]),
    )
    # A paused agent borrows the automation slot for a manual run and gives it back.
    run = await env.agents.run_now(alice, agent.id)
    assert run.status == "running"
    await env.agents.wait_idle()
    run = await env.agents.run(alice, agent.id, run.id)
    assert run.status == "done" and run.order_ids == [] and len(run.decision["proposal_ids"]) == 1
    assert await env.h.sim.automation.holder(account_id) is None
    assert (await env.h.sim.orders.list(alice, account_id))[0] == []
    async with env.h.db.read_session() as session:
        proposal = await session.get(TradeProposal, run.decision["proposal_ids"][0])
    assert proposal is not None and proposal.source_type == "agent"
    assert proposal.source_id == run_reference(agent.id, run.id)
    # About 37 % of equity: far over the default 10 % order limit, inside this agent's own 50 %.
    approved = await env.proposals.approve(alice, proposal.id)
    assert approved.status == "executed"
    (order,) = (await env.h.sim.orders.list(alice, account_id))[0]
    assert (order.source, order.source_ref) == ("agent", run_reference(agent.id, run.id))


async def test_budgets_bound_steps_tokens_and_orders(env: Env) -> None:
    alice = env.h.alice
    agent, account_id, _world_id = await _replay_agent(
        env, autonomy="execute", budgets={"max_steps": 1}, risk={"max_orders_per_run": 1}
    )
    env.script(
        ScriptStep(
            tool_calls=[("place_order", order_args(quantity=2)), ("place_order", order_args("BBB", quantity=2))]
        ),
        "I placed one order and ran out of steps.",
    )
    run = await env.agents.run_to_completion(agent.id, "manual")
    assert run.status == "done" and run.decision["stopped_by"] == "step_limit" and not run.decision["reported"]
    assert run.summary.startswith("I placed one order and ran out of steps.")
    assert [block["limit"] for block in run.decision["risk_blocks"]] == ["max_orders_per_run"]
    assert len((await env.h.sim.orders.list(alice, account_id))[0]) == 1
    # The wrap-up request at the step limit had the tools switched off.
    assert env.factory.requests[-1].tool_choice == "none"

    await env.agents.update(
        alice,
        agent.id,
        AgentUpdate(config=AgentConfig.model_validate({**agent.config, "budgets": {"max_tokens_per_run": 1000}})),
    )
    env.script(ScriptStep(tool_calls=[ACCOUNT], usage=Usage(input_tokens=900, output_tokens=200)), "Out of tokens.")
    run = await env.agents.run_to_completion(agent.id, "manual")
    assert run.status == "done" and run.decision["stopped_by"] == "budget" and run.steps == 2

    # The per-day order budget counts the agent's orders on the account since the world's day began.
    await env.agents.update(
        alice,
        agent.id,
        AgentUpdate(config=AgentConfig.model_validate({**agent.config, "risk": {"max_orders_per_day": 1}})),
    )
    env.script(ScriptStep(tool_calls=[("place_order", order_args(quantity=1))]), ScriptStep(tool_calls=[FINISH]))
    run = await env.agents.run_to_completion(agent.id, "manual")
    assert [block["limit"] for block in run.decision["risk_blocks"]] == ["max_orders_per_day"]


async def test_three_failures_or_refusals_in_a_row_pause_the_agent_and_notify_the_owner(env: Env) -> None:
    alice = env.h.alice
    agent, account_id, _world_id = await _replay_agent(env, autonomy="execute")
    await env.agents.start(alice, agent.id)
    env.script(ScriptStep(error=LLMError("server", "upstream is down", status=503)))
    first = await env.agents.run_to_completion(agent.id, "replay")
    assert first.status == "failed" and "upstream is down" in first.error
    assert "provider" not in first.usage, "nobody answered this run"
    env.script(ScriptStep(text="I will not trade.", stop=StopReason.REFUSAL))
    second = await env.agents.run_to_completion(agent.id, "replay")
    assert second.status == "refused" and second.summary == "I will not trade." and second.order_ids == []
    stored = await _agent_row(env, agent.id)
    assert (stored.status, stored.consecutive_failures) == ("active", 2) and env.notices == []

    env.script(ScriptStep(error=LLMError("auth", "key rejected", status=401)))
    await env.agents.run_to_completion(agent.id, "replay")
    stored = await _agent_row(env, agent.id)
    assert stored.status == "error" and stored.consecutive_failures == 3 and "3 runs in a row" in stored.error
    assert [(user, kind, agent_id) for user, kind, _body, agent_id in env.notices] == [
        (alice, "agent_paused", agent.id)
    ]
    # The account's automation slot is free again, and a success resets the counter.
    assert await env.h.sim.automation.holder(account_id) is None
    await env.agents.start(alice, agent.id)
    env.script(ScriptStep(tool_calls=[FINISH]))
    assert (await env.agents.run_to_completion(agent.id, "replay")).status == "done"
    stored = await _agent_row(env, agent.id)
    assert (stored.status, stored.consecutive_failures, stored.error) == ("active", 0, "")


async def test_the_drawdown_stop_pauses_the_agent_before_the_model_is_asked(env: Env) -> None:
    alice = env.h.alice
    agent, account_id, _world_id = await _replay_agent(env, autonomy="execute")
    await env.agents.start(alice, agent.id)
    async with env.h.db.write_session() as session:
        stored = await session.get(Agent, agent.id)
        assert stored is not None
        stored.peak_equity = 14000.0  # the account now holds 10,000: 28.6 % below that peak
    run = await env.agents.run_to_completion(agent.id, "replay")
    assert run.status == "skipped" and "Drawdown stop" in run.summary and env.factory.requests == []
    stored = await _agent_row(env, agent.id)
    assert stored.status == "paused" and "Drawdown stop" in stored.error and stored.peak_equity == 14000.0
    assert len(env.notices) == 1 and await env.h.sim.automation.holder(account_id) is None


async def test_one_automation_per_account_and_one_run_at_a_time(env: Env) -> None:
    alice = env.h.alice
    first, account_id, _world_id = await _replay_agent(env, autonomy="execute")
    second = await env.agent(alice, account_id)
    await env.agents.start(alice, first.id)
    holder = await env.h.sim.automation.holder(account_id)
    assert holder is not None and (holder.kind, holder.ref_id) == (AUTOMATION_KIND, str(first.id))
    for attempt in (env.agents.start(alice, second.id), env.agents.run_now(alice, second.id)):
        with pytest.raises(Conflict) as taken:
            await attempt
        assert taken.value.code == "automation_active"
    assert (await _agent_row(env, second.id)).status == "paused"

    # A trigger that arrives while a run is in flight is recorded as skipped.
    env.script(ScriptStep(tool_calls=[FINISH], delay_s=0.3))
    running = await env.agents.launch(first.id, "schedule")
    skipped = await env.agents.launch(first.id, "schedule")
    assert (running.status, skipped.status) == ("running", "skipped")
    with pytest.raises(Conflict) as busy:
        await env.agents.run_now(alice, first.id)
    assert busy.value.code == "agent_busy"
    await env.agents.wait_idle()
    assert (await env.agents.run(alice, first.id, running.id)).status == "done"

    await env.agents.pause(alice, first.id)
    assert (await env.agents.start(alice, second.id)).status == "active"
    stopped = await env.agents.stop(alice, second.id)
    assert stopped.status == "stopped" and await env.h.sim.automation.holder(account_id) is None
    with pytest.raises(Conflict) as retired:
        await env.agents.run_now(alice, second.id)
    assert retired.value.code == "agent_stopped"
    # A stopped agent no longer counts against the allowance, so starting it again is checked.
    for _ in range(env.h.settings.max_agents_per_user - 1):
        await env.agent(alice, account_id)
    with pytest.raises(Conflict) as full:
        await env.agents.start(alice, second.id)
    assert full.value.code == "agent_limit_reached"


async def test_agents_are_private_validated_and_limited(env: Env) -> None:
    alice, bob = env.h.alice, env.h.bob
    agent, account_id, _world_id = await _replay_agent(env)
    for attempt in (
        env.agents.get(bob, agent.id),
        env.agents.start(bob, agent.id),
        env.agents.run_now(bob, agent.id),
        env.agents.runs(bob, agent.id),
        env.agents.memories(bob, agent.id),
        env.agents.delete(bob, agent.id),
        env.agent(bob, account_id),
    ):
        with pytest.raises(NotFound):
            await attempt
    assert (await env.agents.list_agents(bob))[0] == []
    with pytest.raises(ValidationFailed) as unknown:
        await env.agent(alice, account_id, universe={"symbols": ["AAA", "NOPE"]})
    assert unknown.value.code == "unknown_symbol" and unknown.value.details["symbols"] == ["NOPE"]
    with pytest.raises(ValidationFailed) as empty:
        await env.agent(alice, account_id, universe={"symbols": []})
    assert empty.value.code == "empty_universe"
    for _ in range(env.h.settings.max_agents_per_user - 1):
        await env.agent(alice, account_id)
    with pytest.raises(Conflict) as full:
        await env.agent(alice, account_id)
    assert full.value.code == "agent_limit_reached"

    env.script(ScriptStep(tool_calls=[JOURNAL, FINISH]))
    run = await env.agents.run_now(alice, agent.id)
    await env.agents.wait_idle()
    with pytest.raises(NotFound):
        await env.agents.run(bob, agent.id, run.id)
    notes, _next = await env.agents.memories(alice, agent.id)
    with pytest.raises(NotFound):
        await env.agents.delete_memory(bob, agent.id, notes[0].id)
    await env.agents.delete_memory(alice, agent.id, notes[0].id)
    await env.agents.delete(alice, agent.id)
    async with env.h.db.read_session() as session:
        assert list(await session.scalars(select(AgentRun).where(AgentRun.agent_id == agent.id))) == []
