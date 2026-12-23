"""Automation hooks: one call per completed bar, and at most one automation per account."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

import pytest
from sqlalchemy import update

from app.core.clock import day_start
from app.core.errors import Conflict
from app.db.models import LIVE_WORLD_ID, User, World
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.main import build_registry
from app.sim.accounts import AccountUpdate
from app.sim.automation import AutomationContext
from app.sim.mapping import AutomationClaim
from app.sim.service import Simulator
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.unit.sim.fakes import Harness

D = Decimal


@dataclass
class Recorder:
    """A runner that records its calls and what the world looked like while it ran."""

    sim: Simulator
    mode: Literal["sync", "async"] = "sync"
    calls: list[AutomationContext] = field(default_factory=list)
    phases: list[str] = field(default_factory=list)
    delay: float = 0.0
    fail: bool = False
    #: ``reached`` is set by this many calls.
    wanted: int = 1
    reached: asyncio.Event = field(default_factory=asyncio.Event)

    async def on_bar(self, ctx: AutomationContext) -> None:
        self.calls.append(ctx)
        self.phases.append((await self.sim.worlds.view(None, ctx.world.id)).phase)
        if len(self.calls) >= self.wanted:
            self.reached.set()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("the bot crashed")


async def test_runners_are_called_once_per_bar_for_their_claimed_accounts(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0, 100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    other_world = await replay_world(h, h.alice)
    bot_account = (await open_account(h, h.alice, world.id, name="bot")).account.id
    agent_account = (await open_account(h, h.alice, world.id, name="agent")).account.id
    manual_account = (await open_account(h, h.alice, world.id, name="manual")).account.id
    elsewhere = (await open_account(h, h.alice, other_world.id, name="elsewhere")).account.id
    automation = h.sim.automation
    bots, agents = Recorder(h.sim), Recorder(h.sim, mode="async")
    automation.register("bot", bots)
    automation.register("agent", agents)
    with pytest.raises(ValueError, match="already registered"):
        automation.register("bot", bots)

    assert await automation.claim(bot_account, "bot", 7, user_id=h.alice) == AutomationClaim("bot", "7")
    assert await automation.claim(bot_account, "bot", 7) == AutomationClaim("bot", "7")  # idempotent
    with pytest.raises(Conflict) as taken:
        await automation.claim(bot_account, "agent", 1)
    assert taken.value.code == "automation_active" and taken.value.details == {"kind": "bot", "ref_id": "7"}
    with pytest.raises(Conflict):
        await automation.claim(bot_account, "bot", 8)
    await automation.claim(agent_account, "agent", 3)
    await automation.claim(elsewhere, "bot", 9)
    assert (await h.sim.accounts.detail(h.alice, bot_account)).automation == AutomationClaim("bot", "7")
    assert await automation.holder(manual_account) is None

    await h.sim.replay.step(h.alice, world.id, 2)
    assert [(ctx.bar_ts.date(), ctx.account_ids) for ctx in bots.calls] == [
        (days[1], (bot_account,)),
        (days[2], (bot_account,)),
    ]
    assert [(ctx.world.last_session, ctx.account_ids) for ctx in agents.calls] == [
        (days[1], (agent_account,)),
        (days[2], (agent_account,)),
    ]
    assert bots.calls[0].world.now == bots.calls[0].world.now.replace(hour=20)  # the bar's close is "now"
    assert set(bots.phases + agents.phases) == {"settling"}
    assert (await h.sim.worlds.view(h.alice, world.id)).phase == "idle"

    # Settings updates keep the claim; a claimed account cannot be closed; release frees it.
    await h.sim.accounts.update(h.alice, bot_account, AccountUpdate(settings={"slippage_bps": "2"}))
    assert await automation.holder(bot_account) == AutomationClaim("bot", "7")
    with pytest.raises(Conflict) as claimed:
        await h.sim.accounts.close(h.alice, bot_account)
    assert claimed.value.code == "automation_active"
    assert not await automation.release(bot_account, "agent", 3)
    assert await automation.release(bot_account, "bot", 7)
    await h.sim.replay.step(h.alice, world.id)
    assert len(bots.calls) == 2 and len(agents.calls) == 3
    await automation.claim(bot_account, "agent", 4)  # free for another automation now


async def test_nothing_runs_for_a_disabled_user(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0] * 60)
    world = await replay_world(h, h.alice)
    live = (await open_account(h, h.alice, LIVE_WORLD_ID)).account.id
    others = (await open_account(h, h.bob, LIVE_WORLD_ID)).account.id
    bots = Recorder(h.sim)
    h.sim.automation.register("bot", bots)
    await h.sim.automation.claim(live, "bot", 1)
    await h.sim.automation.claim(others, "bot", 2)
    async with h.db.write_session() as session:
        await session.execute(update(User).where(User.id == h.alice).values(status="disabled"))

    view = await h.sim.worlds.view(None, LIVE_WORLD_ID)
    await h.sim.automation.run_bar(view, day_start(D0))
    assert [ctx.account_ids for ctx in bots.calls] == [(others,)]
    # A replay world that was playing pauses instead of running on without its bots.
    before = await h.sim.worlds.view(None, world.id)
    await h.sim.replay.play(None, world.id, speed=50)
    await asyncio.wait_for(h.sim.replay.wait(world.id), 30)
    after = await h.sim.worlds.view(None, world.id)
    assert after.status == "paused" and after.last_session == before.last_session


async def test_a_bot_trades_on_each_bar_and_its_orders_can_be_cancelled(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 101.0, 102.0, 103.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id

    class Buyer:
        mode: Literal["sync", "async"] = "sync"

        async def on_bar(self, ctx: AutomationContext) -> None:
            for claimed in ctx.account_ids:
                await h.sim.orders.submit(
                    h.alice,
                    claimed,
                    OrderRequest("AAA", Side.BUY, qty=D(1), source="bot", source_ref="7", note=str(ctx.bar_ts.date())),
                )

    h.sim.automation.register("bot", Buyer())
    await h.sim.automation.claim(account_id, "bot", 7)
    await h.sim.replay.step(h.alice, world.id, 3)
    orders, _ = await h.sim.orders.list(h.alice, account_id)
    assert [(row.source, row.status, row.avg_fill_price) for row in reversed(orders)] == [
        ("bot", "filled", D(102)),  # decided at the close of day 1, executed at the open of day 2
        ("bot", "filled", D(103)),
        ("bot", "new", None),
    ]
    assert await assert_books_reconcile(h, account_id) == D("9795.00")

    mine = await h.sim.orders.submit(
        h.alice,
        account_id,
        OrderRequest("AAA", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D(50), tif=TimeInForce.GTC),
    )
    assert await h.sim.automation.cancel_automation_orders(account_id, user_id=h.alice, source_ref="other") == 0
    assert await h.sim.automation.cancel_automation_orders(account_id, user_id=h.alice) == 1
    open_orders, _ = await h.sim.orders.list(h.alice, account_id, status="open")
    assert [row.id for row in open_orders] == [mine.order.id]  # the owner's own order stays


async def test_failing_and_slow_automations_do_not_stop_the_world(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    crashing = (await open_account(h, h.alice, world.id, name="crashing")).account.id
    slow = (await open_account(h, h.alice, world.id, name="slow")).account.id
    bots, agents = Recorder(h.sim, fail=True), Recorder(h.sim, mode="async", delay=5.0)
    h.sim.automation.register("bot", bots)
    h.sim.automation.register("agent", agents, timeout_seconds=0.05)
    await h.sim.automation.claim(crashing, "bot", 1)
    await h.sim.automation.claim(slow, "agent", 1)
    result = await asyncio.wait_for(h.sim.replay.step(h.alice, world.id, 2), timeout=3)
    assert result.steps == 2 and result.world.last_session == days[2] and result.world.phase == "idle"
    assert len(bots.calls) == 2 and len(agents.calls) == 2


@pytest.mark.parametrize("crashed", [False, True])
async def test_a_bar_whose_automations_were_interrupted_is_completed_after_a_restart(h: Harness, crashed: bool) -> None:
    """The application stops while a bot works on the bar. After the restart the bot sees that bar, and only
    then the next one."""
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0, 100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    slow = Recorder(h.sim, delay=60)
    h.sim.automation.register("bot", slow)
    await h.sim.automation.claim(account_id, "bot", 1)
    playing = asyncio.create_task(h.sim.replay.step(h.alice, world.id))
    await slow.reached.wait()
    if not crashed:
        playing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await playing
    async with h.db.write_session() as session:  # it was playing
        row = await session.get(World, world.id)
        assert row is not None and row.phase == ("settling" if crashed else "idle")
        row.status, row.speed = "running", 50.0

    sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
    await sim.start(live_loop=False, resume_worlds=False)
    bots = Recorder(sim, wanted=3)
    sim.automation.register("bot", bots)
    await sim.replay.resume()
    await bots.reached.wait()
    await sim.replay.pause(h.alice, world.id)
    assert [ctx.bar_ts.date() for ctx in bots.calls[:3]] == days[1:4]
    assert set(bots.phases) == {"settling"}
    assert (await sim.worlds.view(h.alice, world.id)).phase == "idle"
    await sim.stop()
    playing.cancel()


def test_playing_worlds_resume_after_the_runners_are_registered() -> None:
    names = [service.name for service in build_registry().services]
    assert names[-1] == "replay_worlds" and {"simulator", "workbench", "ai"} < set(names)
