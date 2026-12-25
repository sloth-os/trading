"""Order rules of the services that the engine alone cannot enforce: acceptance time, protected orders,
reference prices, and concurrent use of one account."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.core.errors import AppError, Conflict
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import QuoteData
from app.sim.orders import OrderRejected, OrderReplace
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.integration.sim.test_live_cycle import LIVE, bought, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal


async def test_a_quote_fetched_while_an_order_is_prepared_cannot_fill_it(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fetching the reference price takes time: that quote was observed before the order was accepted."""
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    fetch = h.market.quotes

    async def slow(symbols: Sequence[str], **options: Any) -> dict[str, QuoteData]:
        h.clock.advance(1)
        found = await fetch(symbols, **options)
        h.clock.advance(1)
        return found

    monkeypatch.setattr(h.market, "quotes", slow)
    order = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order
    monkeypatch.undo()
    known = h.market.cached_quote("AAA")
    assert known is not None and known.observed_at < h.clock()
    h.market.frozen = True
    assert (await h.sim.live.tick()).fills == 0
    assert order.submitted_ts == h.clock()


async def test_a_forced_liquidation_cannot_be_called_off(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 60.0, 60.0, 60.0, 60.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin")).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(190))
    await h.sim.replay.step(h.alice, world.id, 3)
    forced = (await h.sim.orders.list(h.alice, account_id, status="open"))[0]
    assert [row.source for row in forced] == ["system"]

    with pytest.raises(Conflict) as cancel:
        await h.sim.orders.cancel(h.alice, account_id, forced[0].id)
    with pytest.raises(Conflict) as replace:
        await h.sim.orders.replace(h.alice, account_id, forced[0].id, OrderReplace(qty=D("0.000001")))
    assert {cancel.value.code, replace.value.code} == {"liquidation_order"}
    assert await h.sim.orders.cancel_all(h.alice, account_id) == 0
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.orders.detail(h.alice, account_id, forced[0].id)).order.status == "filled"
    await h.sim.orders.close_position(h.alice, account_id, "AAA")  # going further is the owner's choice


async def test_a_replaced_order_takes_the_present_reference_price(h: Harness) -> None:
    """A trailing entry on an instrument that is not held: the stop trails from today's price, not from the
    price at which the order was first placed."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 80.0, 83.0, 83.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    trailing = OrderRequest("AAA", Side.BUY, OrderType.TRAILING_STOP, qty=D(1), trail_amount=D(5), tif=TimeInForce.GTC)
    order_id = (await h.sim.orders.submit(h.alice, account_id, trailing)).order.id
    await h.sim.replay.step(h.alice, world.id)
    row = await h.sim.orders.replace(h.alice, account_id, order_id, OrderReplace(trail_amount=D(2)))
    assert (row.ref_price, row.trail_ref_price) == (D(80), D(80))
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.orders.detail(h.alice, account_id, order_id)).order.avg_fill_price == D(83)


async def test_everything_at_once_keeps_the_books_exact(h: Harness) -> None:
    """Steps, submissions, cancellations and cash movements race on one account of a playing world."""
    await h.market.add_instrument("AAA")
    prices = [100.0 + (index * 37 % 11) - 5 for index in range(40)]
    h.market.set_bars("AAA", D0, [(p, p + 3, p - 3, p + 1, 1e6) for p in prices])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin", settings={"allow_short": True})).account.id
    orders, accounts = h.sim.orders, h.sim.accounts

    async def tolerate(work: Any) -> None:
        with contextlib.suppress(AppError):  # rejected orders and the like are part of the exercise
            await work

    async def trade(number: int) -> None:
        for turn in range(8):
            side = Side.BUY if (number + turn) % 3 else Side.SELL
            request = OrderRequest("AAA", side, qty=D(5 + number), client_order_id=f"c{turn}")
            await tolerate(orders.submit(h.alice, account_id, request))
            await tolerate(orders.submit(h.alice, account_id, OrderRequest("AAA", side, notional=D(200))))
            await tolerate(accounts.deposit(h.alice, account_id, D("10.01")))
            await tolerate(accounts.withdraw(h.alice, account_id, D("7.77")))
            if turn % 4 == 3:
                await tolerate(orders.cancel_all(h.alice, account_id))

    async def advance() -> None:
        for _ in range(25):
            await h.sim.replay.step(h.alice, world.id)
            await asyncio.sleep(0)

    await asyncio.gather(advance(), *(trade(number) for number in range(4)))
    await assert_books_reconcile(h, account_id)
    rows, _ = await orders.list(h.alice, account_id, limit=500)
    ids = [row.client_order_id for row in rows if row.client_order_id is not None]
    assert sorted(ids) == [f"c{turn}" for turn in range(8)]
    assert all(row.filled_qty <= row.qty for row in rows if row.qty is not None)
    fills, _ = await orders.fills(h.alice, account_id, limit=500)
    accepted = {row.id: row.submitted_ts for row in rows}
    assert fills and all(accepted[fill.order_id] < fill.ts for fill in fills)
    view = await h.sim.worlds.view(h.alice, world.id)
    assert view.last_session is not None and view.last_session > date(2024, 7, 1)


async def test_a_deposit_that_restores_the_margin_calls_the_liquidation_off(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 60.0, 60.0, 60.0, 60.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin")).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(190))
    await h.sim.replay.step(h.alice, world.id, 3)
    forced = (await h.sim.orders.list(h.alice, account_id, status="open"))[0][0]

    await h.sim.accounts.deposit(h.alice, account_id, D(100))  # not enough
    assert (await h.sim.orders.detail(h.alice, account_id, forced.id)).order.status == "new"
    detail = await h.sim.accounts.deposit(h.alice, account_id, D(20_000))
    assert not detail.in_margin_call
    order = (await h.sim.orders.detail(h.alice, account_id, forced.id)).order
    assert (order.status, order.reject_reason) == ("canceled", "margin_restored")
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.accounts.detail(h.alice, account_id)).positions[0].qty == D(190)


async def test_a_sale_accepted_during_a_margin_call_never_opens_a_short(h: Harness) -> None:
    """The forced liquidation fills first and shrinks the position the owner's own sale was accepted for."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 60.0, 60.0, 60.0, 60.0])
    world = await replay_world(h, h.alice)
    account = await open_account(h, h.alice, world.id, kind="margin", settings={"allow_short": True})
    account_id = account.account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(190))
    await h.sim.replay.step(h.alice, world.id, 3)
    forced = (await h.sim.orders.list(h.alice, account_id, status="open"))[0]
    assert [row.source for row in forced] == ["system"]
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.SELL, qty=D(190)))
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.accounts.detail(h.alice, account_id)).positions == []


async def test_a_position_that_cannot_be_closed_keeps_its_stop(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """No source tells a price at the moment. The closing order is refused, and what protected the position stays."""
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 10)
    stop = OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D(90), tif=TimeInForce.GTC)
    protection = (await h.sim.orders.submit(h.alice, account_id, stop)).order.id
    prepare = h.sim.orders._prepare

    async def without_a_price(*args: Any) -> Any:
        return dataclasses.replace(await prepare(*args), ref_price=None)

    monkeypatch.setattr(h.sim.orders, "_prepare", without_a_price)
    with pytest.raises(OrderRejected) as failure:
        await h.sim.orders.close_position(h.alice, account_id, "AAA")
    assert failure.value.code == "no_market_data"
    rows, _ = await h.sim.orders.list(h.alice, account_id)
    assert [(row.id, row.status) for row in rows][1:] == [(protection, "new"), (1, "filled")]
    monkeypatch.undo()
    await h.sim.orders.close_position(h.alice, account_id, "AAA")
    assert (await h.sim.orders.detail(h.alice, account_id, protection)).order.status == "canceled"


async def test_closing_the_position_does_not_call_a_forced_liquidation_off(h: Harness) -> None:
    """The owner closes the position, which is allowed, and then cancels that order again."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 60.0, 60.0, 60.0, 60.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin")).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(190))
    await h.sim.replay.step(h.alice, world.id, 3)
    forced = (await h.sim.orders.list(h.alice, account_id, status="open"))[0][0]
    closing = (await h.sim.orders.close_position(h.alice, account_id, "AAA")).order
    await h.sim.orders.cancel(h.alice, account_id, closing.id)
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.orders.detail(h.alice, account_id, forced.id)).order.status == "filled"
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.positions[0].qty == D(190) - forced.qty and not detail.in_margin_call
