"""When agents run: live-world schedules on a controllable clock and replay worlds that wait for their agents."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from app.ai.agents import AgentConfig, AgentUpdate
from app.ai.schedules import AFTER_CLOSE_GRACE, AUTOMATION_KIND, Schedule, bars_due, next_run_at
from app.core.config import Settings
from app.core.errors import Conflict
from app.db.models import Agent, User
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.llm.demo import ScriptStep
from app.marketdata.calendar import get_calendar
from app.sim.competitions import CompetitionCreate
from tests.unit.ai.agents_support import NO_COSTS, WALL_NOW, make_env, order_args

FINISH = ("finish_run", {"summary": "Done.", "market_view": "Calm.", "actions": [], "confidence": None})
XNYS = get_calendar("XNYS")
#: Monday 2024-12-02: the regular session is 14:30 to 21:00 UTC.
OPEN = datetime(2024, 12, 2, 14, 30, tzinfo=UTC)
CLOSE = datetime(2024, 12, 2, 21, 0, tzinfo=UTC)


def test_live_schedules_become_instants_of_the_market_calendar() -> None:
    assert next_run_at(Schedule(), XNYS, WALL_NOW) == CLOSE + AFTER_CLOSE_GRACE
    assert next_run_at(Schedule(), XNYS, CLOSE + AFTER_CLOSE_GRACE) == CLOSE + timedelta(days=1) + AFTER_CLOSE_GRACE
    # Friday evening: the next close is Monday's.
    friday = datetime(2024, 12, 6, 22, 0, tzinfo=UTC)
    assert next_run_at(Schedule(), XNYS, friday) == datetime(2024, 12, 9, 21, 0, tzinfo=UTC) + AFTER_CLOSE_GRACE

    after_open = Schedule(kind="market_open", minutes=45)
    assert next_run_at(after_open, XNYS, WALL_NOW) == OPEN + timedelta(minutes=45)
    assert next_run_at(after_open, XNYS, OPEN + timedelta(hours=1)) == OPEN + timedelta(days=1, minutes=45)
    before_close = Schedule(kind="market_close", minutes=15)
    assert next_run_at(before_close, XNYS, WALL_NOW) == CLOSE - timedelta(minutes=15)

    every = Schedule(kind="interval", minutes=30)
    assert next_run_at(every, XNYS, WALL_NOW) == WALL_NOW + timedelta(minutes=30)
    assert next_run_at(every, XNYS, CLOSE - timedelta(minutes=5)) == OPEN + timedelta(days=1)
    around_the_clock = Schedule(kind="interval", minutes=30, session_only=False)
    assert next_run_at(around_the_clock, XNYS, CLOSE) == CLOSE + timedelta(minutes=30)

    daily = Schedule(kind="daily", time="09:15")
    assert next_run_at(daily, XNYS, WALL_NOW) == datetime(2024, 12, 3, 9, 15, tzinfo=UTC)
    assert next_run_at(daily, XNYS, datetime(2024, 12, 7, 9, 0, tzinfo=UTC)) == datetime(2024, 12, 7, 9, 15, tzinfo=UTC)


def test_schedules_are_validated_and_replay_agents_count_bars() -> None:
    for bad in (
        {"kind": "interval", "minutes": 4},
        {"kind": "daily"},
        {"kind": "daily", "time": "25:00"},
        {"every_bars": 0},
    ):
        with pytest.raises(ValidationError):
            Schedule.model_validate(bad)
    monday = datetime(2024, 6, 3, 20, 0, tzinfo=UTC)
    assert bars_due(Schedule(), XNYS, None, date(2024, 6, 3))
    assert not bars_due(Schedule(), XNYS, monday, date(2024, 6, 3))
    assert bars_due(Schedule(), XNYS, monday, date(2024, 6, 4))
    every_third = Schedule(every_bars=3)
    assert not bars_due(every_third, XNYS, monday, date(2024, 6, 5))
    assert bars_due(every_third, XNYS, monday, date(2024, 6, 6))
    # A weekend is not a bar: Friday to Monday is one session.
    friday = datetime(2024, 6, 7, 20, 0, tzinfo=UTC)
    assert not bars_due(Schedule(every_bars=2), XNYS, friday, date(2024, 6, 10))


async def test_a_replay_world_settles_when_its_agents_have_finished(db: Database, settings: Settings) -> None:
    env = await make_env(db, settings)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        world = await env.replay_world(alice)
        account_id = await env.account(alice, world.id)
        agent = await env.agent(alice, account_id, autonomy="execute", schedule={"every_bars": 2})
        await env.agents.start(alice, agent.id)
        assert (await env.agents.get(alice, agent.id)).next_run_at is None  # replay agents follow the bars

        env.script(ScriptStep(tool_calls=[("place_order", order_args(quantity=3))]), ScriptStep(tool_calls=[FINISH]))
        stepped = await env.h.sim.replay.step(alice, world.id)
        # The step returned only after the agent's run: the run is complete and the world is idle again.
        assert stepped.world.phase == "idle"
        runs, _next = await env.agents.runs(alice, agent.id)
        (run,) = runs
        assert (run.status, run.trigger, run.world_ts) == ("done", "replay", stepped.world.now)
        (order,) = (await env.h.sim.orders.list(alice, account_id))[0]
        assert order.id in run.order_ids and order.status != "filled"

        # The next bar fills the order; the agent is not due (every second bar), so no model is asked.
        asked = len(env.factory.requests)
        await env.h.sim.replay.step(alice, world.id)
        assert (await env.h.sim.orders.detail(alice, account_id, order.id)).order.status == "filled"
        assert len(env.factory.requests) == asked and len((await env.agents.runs(alice, agent.id))[0]) == 1

        env.script(ScriptStep(tool_calls=[FINISH]))
        await env.h.sim.replay.step(alice, world.id)
        runs, _next = await env.agents.runs(alice, agent.id)
        assert [item.status for item in runs] == ["done", "done"]
        # A paused agent holds no slot and is left alone.
        await env.agents.pause(alice, agent.id)
        await env.h.sim.replay.step(alice, world.id, 2)
        assert len((await env.agents.runs(alice, agent.id))[0]) == 2
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_a_replay_world_settles_when_an_agent_times_out(db: Database, settings: Settings) -> None:
    env = await make_env(db, settings, bar_timeout=0.3)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        world = await env.replay_world(alice)
        account_id = await env.account(alice, world.id)
        agent = await env.agent(alice, account_id, autonomy="execute")
        await env.agents.start(alice, agent.id)
        env.script(ScriptStep(tool_calls=[FINISH], delay_s=30.0))
        stepped = await env.h.sim.replay.step(alice, world.id)
        assert stepped.world.phase == "idle" and stepped.steps == 1
        (run,) = (await env.agents.runs(alice, agent.id))[0]
        assert run.status == "canceled" and run.finished_at is not None
        # The interrupted run does not block the next one, which gets the usual time instead of 0.3 s.
        runners = env.h.sim.automation._runners
        runners[AUTOMATION_KIND] = dataclasses.replace(runners[AUTOMATION_KIND], timeout_seconds=60.0)
        env.script(ScriptStep(tool_calls=[FINISH]))
        await env.h.sim.replay.step(alice, world.id)
        assert [item.status for item in (await env.agents.runs(alice, agent.id))[0]] == ["done", "canceled"]
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_agents_of_a_disabled_user_rest_until_the_user_is_back(db: Database, settings: Settings) -> None:
    """A disabled user's agents must not go on spending the operator's model allowance."""
    env = await make_env(db, settings)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        agent = await env.agent(alice, await env.account(alice), schedule={"kind": "after_close"})
        await env.agents.start(alice, agent.id)
        env.h.clock.set(CLOSE + timedelta(hours=1))
        async with db.write_session() as session:
            await session.execute(update(User).where(User.id == alice).values(status="disabled"))
        assert await env.automation.tick() == [] and env.factory.requests == []
        async with db.write_session() as session:
            await session.execute(update(User).where(User.id == alice).values(status="active"))
        env.script(ScriptStep(tool_calls=[FINISH]))
        assert len(await env.automation.tick()) == 1
        await env.agents.wait_idle()
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_live_schedules_are_evaluated_on_the_clock(db: Database, settings: Settings) -> None:
    env = await make_env(db, settings)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        account_id = await env.account(alice)
        agent = await env.agent(alice, account_id, schedule={"kind": "market_close", "minutes": 30})
        assert (await env.agents.get(alice, agent.id)).next_run_at is None
        started = await env.agents.start(alice, agent.id)
        due = CLOSE - timedelta(minutes=30)
        assert started.next_run_at == due

        assert await env.automation.tick() == []
        env.h.clock.set(due - timedelta(seconds=1))
        assert await env.automation.tick() == [] and env.factory.requests == []

        env.h.clock.set(due + timedelta(seconds=20))
        env.script(ScriptStep(tool_calls=[FINISH]))
        (run_id,) = await env.automation.tick()
        await env.agents.wait_idle()
        run = await env.agents.run(alice, agent.id, run_id)
        assert (run.status, run.trigger) == ("done", "schedule")
        stored = await env.agents.get(alice, agent.id)
        assert stored.next_run_at == due + timedelta(days=1) and stored.last_run_at == env.h.clock()
        # Not due again until tomorrow, however often the task ticks.
        assert await env.automation.tick() == []

        # A changed schedule is applied at once; a paused agent is not scheduled at all.
        patched = await env.agents.update(
            alice,
            agent.id,
            AgentUpdate(config=AgentConfig.model_validate({**stored.config, "schedule": {"kind": "after_close"}})),
        )
        assert patched.next_run_at == CLOSE + AFTER_CLOSE_GRACE
        paused = await env.agents.pause(alice, agent.id)
        assert paused.next_run_at is None
        env.h.clock.set(CLOSE + timedelta(hours=1))
        assert await env.automation.tick() == []
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_an_agent_rests_while_its_account_stands_still(db: Database, settings: Settings) -> None:
    """Real prices are away: no run is started or billed, and the one that was due happens once afterwards."""
    env = await make_env(db, settings)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        account_id = await env.account(alice)
        await env.h.sim.orders.submit(alice, account_id, OrderRequest("AAA", Side.BUY, qty=Decimal(1)))
        agent = await env.agent(alice, account_id, schedule={"kind": "after_close"})
        await env.agents.start(alice, agent.id)
        env.h.clock.set(CLOSE + timedelta(hours=1))
        env.h.market.mode = "synthetic"
        assert await env.automation.tick() == [] and env.factory.requests == []
        with pytest.raises(Conflict) as refused:
            await env.agents.run_now(alice, agent.id)
        assert refused.value.code == "price_kind_mismatch"
        assert (await env.agents.runs(alice, agent.id))[0] == []

        env.h.market.mode = "live"
        env.script(ScriptStep(tool_calls=[FINISH]))
        assert len(await env.automation.tick()) == 1
        await env.agents.wait_idle()
        assert [run.status for run in (await env.agents.runs(alice, agent.id))[0]] == ["done"]

        env.h.market.mode = "synthetic"  # a still account can be freed of its agent
        assert (await env.agents.stop(alice, agent.id)).status == "stopped"
        assert await env.h.sim.automation.holder(account_id) is None
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_a_start_after_an_update_leaves_one_run_after_a_close(db: Database, settings: Settings) -> None:
    """Another version may have stored a start two minutes after the close: the agent must not run then and at the present time."""
    env = await make_env(db, settings)
    try:
        alice = env.h.alice
        await env.stack.add_provider(alice)
        after_close = await env.agent(alice, await env.account(alice), schedule={"kind": "after_close"})
        daily = await env.agent(alice, await env.account(alice), schedule={"kind": "daily", "time": "21:02"})
        early = CLOSE + timedelta(minutes=2)
        for agent in (after_close, daily):
            await env.agents.start(alice, agent.id)
        async with db.write_session() as session:
            await session.execute(update(Agent).where(Agent.id == after_close.id).values(next_run_at=early))
        for _ in range(2):
            await env.agents.recover()
            assert (await env.agents.get(alice, after_close.id)).next_run_at == CLOSE + AFTER_CLOSE_GRACE
            assert (await env.agents.get(alice, daily.id)).next_run_at == early
        started = []
        for minutes in (2, 25, 26, 60):
            env.h.clock.set(CLOSE + timedelta(minutes=minutes))
            env.script(ScriptStep(tool_calls=[FINISH]))
            started.append(len(await env.automation.tick()))
            await env.agents.wait_idle()
        assert started == [1, 1, 0, 0]
        assert len((await env.agents.runs(alice, after_close.id))[0]) == 1
    finally:
        await env.agents.shutdown()
        await env.h.sim.stop()


async def test_no_agent_runs_for_a_competition_that_has_ended(db: Database, settings: Settings) -> None:
    """Its settlement waits twenty minutes for the closing prices. The model would be asked for orders nobody takes."""
    env = await make_env(db, settings)
    h, alice = env.h, env.h.alice
    await env.stack.add_provider(alice)
    h.market.closes_after = timedelta(minutes=20)

    async def stop_agent(user_id: int, ref_id: str) -> None:  # as in app.ai.plugin
        await env.agents.stop(user_id, int(ref_id))

    runners = h.sim.automation._runners
    runners[AUTOMATION_KIND] = dataclasses.replace(runners[AUTOMATION_KIND], stop=stop_agent)

    async def tick() -> None:
        await h.sim.live.tick()
        await h.sim.competitions.clock.sweep()
        await env.automation.tick()
        await env.agents.wait_idle()

    start = CLOSE - timedelta(hours=5)
    game = CompetitionCreate(
        name="Cup", market="live", start_at=start, end_at=CLOSE, starting_cash=Decimal(10_000), settings=NO_COSTS
    )
    competition = (await h.sim.competitions.create(alice, game))[0].competition.id
    account = (await h.sim.competitions.join(alice, competition)).account_id
    assert account is not None
    h.clock.set(start)
    await tick()
    await h.sim.orders.submit(alice, account, OrderRequest("AAA", Side.BUY, qty=Decimal(10)))
    h.clock.advance(20)
    await tick()
    agent = await env.agent(alice, account, schedule={"kind": "interval", "minutes": 5, "session_only": False})
    h.clock.set(CLOSE - timedelta(minutes=2))
    await env.agents.start(alice, agent.id)
    env.script(ScriptStep(tool_calls=[FINISH]))
    for minutes in (0, 3, 8, 13, 18):
        h.clock.set(CLOSE + timedelta(minutes=minutes, seconds=5))
        await tick()
        assert (await h.sim.competitions.get(alice, competition)).state == "settling"
    assert (await env.agents.get(alice, agent.id)).status == "stopped"
    assert (await env.agents.runs(alice, agent.id))[0] == []
    await env.agents.shutdown()
    await h.sim.stop()
