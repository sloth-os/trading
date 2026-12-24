"""Replay worlds under awkward conditions: instruments that stop trading, mixed calendars, interruptions."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.engine.types import OrderRequest, Side, TimeInForce
from app.sim.replay import ReplayService
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.integration.sim.test_live_cycle import market_buy
from tests.unit.sim.fakes import Harness, received

D = Decimal


async def test_an_instrument_that_stopped_trading_keeps_its_last_close(h: Harness) -> None:
    """Weeks after its last bar a worthless share must not return to the books at what was paid for it."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 1.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(90))
    await h.sim.replay.step(h.alice, world.id, 40)
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert report.end_equity == 1090.0
    assert (await h.sim.accounts.detail(h.alice, account_id)).valuation.equity == D("1090.00")


async def test_a_session_is_not_played_before_its_prices_are_known(h: Harness) -> None:
    """A world that has caught up with the market waits for settled closes, and for a bar that may still come."""
    wednesday, monday = date(2024, 11, 27), date(2024, 12, 2)
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", wednesday, [100.0, 100.0])  # and Friday
    world = await replay_world(h, h.alice, start=wednesday)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.replay.step(h.alice, world.id)
    order = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order

    async def step() -> tuple[int, bool, str]:
        result = await h.sim.replay.step(h.alice, world.id)
        assert result.world.phase == "idle"
        return result.steps, result.at_present, (await h.sim.orders.detail(h.alice, account_id, order.id)).order.status

    bell = datetime(2024, 12, 2, 21, 0, tzinfo=UTC)
    for minutes in (-60, 1, 19):
        h.clock.set(bell + timedelta(minutes=minutes))
        assert await step() == (0, True, "new")
    h.clock.set(bell + timedelta(minutes=21))
    h.market.late_bars = {"AAA"}  # the source is late or silent
    assert await step() == (0, True, "new")
    h.market.set_bar("AAA", monday, 101.0)
    assert await step() == (1, False, "filled")

    # No bar, and none to come: it did not trade on that day.
    h.market.late_bars = set()
    h.clock.set(bell + timedelta(days=1, minutes=21))
    assert await step() == (1, False, "filled")


async def test_generated_prices_are_known_at_the_bell(h: Harness) -> None:
    h.market.mode = "synthetic"
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", date(2024, 11, 27), [100.0, 101.0, 102.0])
    world = await replay_world(h, h.alice, start=date(2024, 11, 27))
    h.clock.set(datetime(2024, 12, 2, 21, 0, 1, tzinfo=UTC))
    result = await h.sim.replay.step(h.alice, world.id, 2)
    assert (result.steps, result.at_present) == (2, False)


async def test_a_day_order_waits_for_the_session_of_its_exchange(h: Harness) -> None:
    """In a round-the-clock world a stock order placed on a Friday is not used up by the weekend."""
    await h.market.add_instrument("AAA")
    await h.market.add_instrument("BTC-USD", asset_class="crypto", calendar="24x7")
    friday = date(2024, 6, 7)
    h.market.set_bars("AAA", friday, [100.0, 101.0])
    h.market.set_bars("BTC-USD", friday, [50_000.0] * 5, calendar="24x7")
    world = await replay_world(h, h.alice, start=friday, calendar="24x7")
    account_id = (await open_account(h, h.alice, world.id)).account.id
    day_order = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order
    at_once = OrderRequest("AAA", Side.BUY, qty=D(1), tif=TimeInForce.IOC)
    immediate = (await h.sim.orders.submit(h.alice, account_id, at_once)).order
    await h.sim.replay.step(h.alice, world.id, 2)  # Saturday and Sunday
    assert (await h.sim.orders.detail(h.alice, account_id, day_order.id)).order.status == "new"
    await h.sim.replay.step(h.alice, world.id)
    for order_id in (day_order.id, immediate.id):
        order = (await h.sim.orders.detail(h.alice, account_id, order_id)).order
        assert (order.status, order.avg_fill_price) == ("filled", D(101))


async def test_a_cancelled_step_leaves_an_idle_world_and_can_be_repeated(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 101.0, 102.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(1))
    reached = asyncio.Event()

    async def hang(*args: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    for method in ("_process_account", "_move_cursor"):
        reached.clear()
        with monkeypatch.context() as patch:
            patch.setattr(ReplayService, method, hang)
            task = asyncio.create_task(h.sim.replay.step(h.alice, world.id))
            await reached.wait()
            assert (await h.sim.worlds.view(h.alice, world.id)).phase == "stepping"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert (await h.sim.worlds.view(h.alice, world.id)).phase == "idle"
    result = await h.sim.replay.step(h.alice, world.id)
    assert (result.steps, result.world.last_session) == (1, date(2024, 6, 4))
    assert await assert_books_reconcile(h, account_id) == D("9899.00")


async def test_play_during_the_last_moment_of_a_run_is_not_lost(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run to a date has arrived and is about to pause the world when the owner presses play."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0] * 8)
    world = await replay_world(h, h.alice)
    stop = ReplayService._stop_playing
    pressed = False

    async def play_first(self: ReplayService, world_id: int, *args: Any) -> None:
        nonlocal pressed
        if not pressed:
            pressed = True
            await self.play(h.alice, world_id, speed=20)
        await stop(self, world_id, *args)

    monkeypatch.setattr(ReplayService, "_stop_playing", play_first)
    await h.sim.replay.run_to(h.alice, world.id, date(2024, 6, 5))
    for _ in range(200):
        await asyncio.sleep(0.02)
        view = await h.sim.worlds.view(h.alice, world.id)
        if view.last_session is not None and view.last_session > date(2024, 6, 6):
            break
    assert view.status == "running"
    assert view.last_session is not None and view.last_session > date(2024, 6, 6)
    assert (await h.sim.replay.pause(h.alice, world.id)).status == "paused"
    assert not h.sim.replay.is_playing(world.id)


async def test_what_accounts_did_in_a_step_that_failed_is_announced_all_the_same(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fill is in the books although the clock has not moved; the page of the account has to hear of it."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 101.0, 102.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(1))
    inbox = h.subscribe(h.alice)

    async def fail(*args: Any) -> None:
        raise RuntimeError("no space left")

    with monkeypatch.context() as patch:
        patch.setattr(ReplayService, "_move_cursor", fail)
        with pytest.raises(RuntimeError):
            await h.sim.replay.step(h.alice, world.id)
    assert {"order", "fill", "account"} <= {event.kind for event in received(inbox)}
    await h.sim.replay.step(h.alice, world.id)
    assert {event.kind for event in received(inbox)} == {"world"}
