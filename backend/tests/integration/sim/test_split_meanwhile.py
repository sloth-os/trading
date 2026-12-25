"""A split is booked at 4 a.m. New York time while somebody pays money in or sends an order, and while pages are read.
90 shares at 100 become 180 at 50. Whoever sees the one without the other sees an account of twice or half its value."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.errors import AppError
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.sim import corporate
from app.sim import live as live_module
from app.sim.access import announce
from app.sim.mapping import Persisted
from app.sim.orders import OrderRejected, OrderReplace
from app.sim.service import Simulator
from tests.integration.sim.support import open_account
from tests.integration.sim.test_live_cycle import LIVE, bought, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
CLOSED = datetime(2024, 12, 2, 21, 21, tzinfo=UTC)
PRE_MARKET = datetime(2024, 12, 3, 9, 0, 5, tzinfo=UTC)
NEXT_OPEN = datetime(2024, 12, 3, 14, 31, tzinfo=UTC)
NEXT_CLOSED = datetime(2024, 12, 3, 21, 21, tzinfo=UTC)


async def shares_listed(h: Harness, ratio: float | None) -> None:
    await listed(h)
    await listed(h, "BBB")
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.set_quote("BBB", 1.0, open=1.0)
    h.market.closes_after = timedelta(minutes=20)
    if ratio is not None:
        h.market.add_action("AAA", date(2024, 12, 3), "split", ratio)


async def holders(h: Harness, accounts: int = 1, **fields: Any) -> list[int]:
    """Accounts of 10,000 with 90 shares each."""
    opened = [(await open_account(h, h.alice, LIVE, cash="10000", **fields)).account.id for _ in range(accounts)]
    await h.sim.live.tick()
    for account in opened:
        await bought(h, account, 90)
    return opened


async def night(h: Harness) -> None:
    """The time passes until a few seconds before the split of the shares takes effect."""
    h.clock.set(CLOSED)
    h.market.set_quote("AAA", 100.0, ts=datetime(2024, 12, 2, 21, 0, tzinfo=UTC))
    await h.sim.live.tick()
    h.clock.set(PRE_MARKET - timedelta(seconds=10))
    assert (await h.sim.live.tick()).splits == 0


async def before_the_split(h: Harness, *, accounts: int = 1, ratio: float | None = 2.0, **fields: Any) -> list[int]:
    await shares_listed(h, ratio)
    opened = await holders(h, accounts, **fields)
    await night(h)
    return opened


async def test_the_process_ends_before_anybody_is_told_of_the_split(h: Harness) -> None:
    """The first price of the day told nothing of it. The pages are read before the live cycle has looked at anything."""
    [account] = await before_the_split(h, ratio=None)
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    h.market.add_action("AAA", date(2024, 12, 3), "split", 2.0)
    await h.sim.stop()
    h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
    await h.sim.start(live_loop=False)
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.equity == D("10000.00")
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(180), D("10000.00"))


async def with_the_split_meanwhile[T](h: Harness, request: Awaitable[T]) -> T:
    """The split is booked after ``request`` has read the prices, and before it changes the account."""
    ask, read, booked = h.market.quotes, asyncio.Event(), asyncio.Event()

    async def quotes(symbols: Any, **options: Any) -> Any:
        found = await ask(symbols, **options)
        if options.get("at_once") and not read.is_set():
            read.set()
            await booked.wait()
        return found

    h.market.quotes = quotes  # type: ignore[method-assign]
    task = asyncio.ensure_future(request)
    await asyncio.wait_for(read.wait(), 5)
    h.clock.set(PRE_MARKET)
    assert (await h.sim.live.tick()).splits == 1
    booked.set()
    return await task


async def test_a_payment(h: Harness) -> None:
    [account] = await before_the_split(h)
    detail = await with_the_split_meanwhile(h, h.sim.accounts.deposit(h.alice, account, D(90_000)))
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(180), D(100_000))
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await h.sim.live.tick()
    h.clock.set(NEXT_CLOSED)
    await h.sim.live.tick()
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


async def test_a_withdrawal_and_an_order_of_more_than_there_is(h: Harness) -> None:
    """The buying power is 11,000, not 29,000, and nothing but the cash and half of the shares can be paid out."""
    [account] = await before_the_split(h, kind="margin")
    with pytest.raises(AppError) as refused:
        await with_the_split_meanwhile(h, h.sim.accounts.withdraw(h.alice, account, D(9_000)))
    assert refused.value.code == "insufficient_funds"
    h.clock.advance(20)
    with pytest.raises(AppError) as rejected:
        await h.sim.orders.submit(h.alice, account, market_buy(390))
    assert rejected.value.code == "insufficient_buying_power"


async def test_an_order(h: Harness) -> None:
    [account] = await before_the_split(h, kind="margin")
    with pytest.raises(AppError) as rejected:
        await with_the_split_meanwhile(h, h.sim.orders.submit(h.alice, account, market_buy(390)))
    assert rejected.value.code == "insufficient_buying_power"
    [order] = (await h.sim.orders.list(h.alice, account))[0][:1]
    assert (order.status, order.ref_price) == ("rejected", D(50))


async def test_no_order_is_taken_while_the_split_waits_for_the_account(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its page shows the old shares, and the market deals in new ones: an order for "all" would be for half of them. What
    was ordered before follows the split when it is booked."""
    [account] = await before_the_split(h, settings={"allow_fractional": False})
    stop = OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(90), stop_price=D(80), tif=TimeInForce.GTC)
    protected = (await h.sim.orders.submit(h.alice, account, stop)).order.id
    book_split = corporate.apply_split

    async def busy(*args: Any, **options: Any) -> bool:
        raise OSError("the database is locked")

    monkeypatch.setattr(corporate, "apply_split", busy)
    h.clock.set(PRE_MARKET)
    assert (await h.sim.live.tick()).splits == 0
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(90), D(10_000))
    for refused in (
        h.sim.orders.submit(h.alice, account, market_buy(1)),
        h.sim.orders.close_position(h.alice, account, "AAA"),
        h.sim.orders.replace(h.alice, account, protected, OrderReplace(stop_price=D(85))),
    ):
        with pytest.raises(OrderRejected) as rejected:
            await refused
        assert rejected.value.code == "split_pending"
    preview = await h.sim.orders.preview(h.alice, account, market_buy(1))
    assert (preview.accepted, preview.reject_reason) == (False, "split_pending")
    other = await h.sim.orders.submit(h.alice, account, market_buy(1, "BBB"))
    await h.sim.orders.cancel(h.alice, account, other.order.id)
    monkeypatch.setattr(corporate, "apply_split", book_split)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).splits == 1
    [order] = [row for row in (await h.sim.orders.list(h.alice, account))[0] if row.id == protected]
    assert (order.qty, order.stop_price) == (D(180), D(40))
    await h.sim.orders.close_position(h.alice, account, "AAA")


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("traded", [False, True], ids=["at 4 a.m.", "after the opening"])
async def test_the_moment_between_the_first_new_price_and_the_booking(h: Harness, ratio: float, traded: bool) -> None:
    """A few seconds pass each morning between 4 a.m. and the tick that books the split: the last price is still one of
    the evening before. A server that starts later that day answers requests before its first tick."""
    [account] = await before_the_split(h, ratio=ratio, kind="margin", settings={"allow_short": True})
    h.clock.set(PRE_MARKET)
    if traded:
        h.clock.set(NEXT_OPEN)
        h.market.set_quote("AAA", 100.0 / ratio, open=100.0 / ratio)
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(90), D(10_000))
    everything = OrderRequest("AAA", Side.SELL, OrderType.MARKET, qty=D(90))
    for refused in (
        h.sim.orders.submit(h.alice, account, everything),
        h.sim.orders.close_position(h.alice, account, "AAA"),
    ):
        with pytest.raises(OrderRejected) as rejected:
            await refused
        assert rejected.value.code == "split_pending"
    with pytest.raises(AppError) as too_much:
        await h.sim.accounts.withdraw(h.alice, account, D(10_001))
    assert too_much.value.code == "insufficient_funds"
    await h.sim.accounts.deposit(h.alice, account, D(90_000))
    h.clock.advance(5)
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(90 * ratio), D(100_000))
    h.clock.set(NEXT_CLOSED)
    h.market.set_quote("AAA", 100.0 / ratio, ts=datetime(2024, 12, 3, 21, 0, tzinfo=UTC))
    await h.sim.live.tick()
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("asked", ["account", "accounts", "preview", "order", "payment"])
async def test_the_split_comes_to_light_while_the_price_is_asked_for(h: Harness, ratio: float, asked: str) -> None:
    """Nobody has announced it, and the first who ask on the ex-date have read the old shares already."""
    await shares_listed(h, 1.0)
    [account] = await holders(h, kind="margin", settings={"allow_short": True})
    await night(h)
    h.clock.set(NEXT_OPEN)
    ask, told = h.market.quotes, asyncio.Event()

    async def quotes(symbols: Any, **options: Any) -> Any:
        if options.get("at_once") and not told.is_set():
            told.set()
            await h.market.announce_split(h.market.add_action("AAA", date(2024, 12, 3), "split", ratio))
            h.market.set_quote("AAA", 100.0 / ratio, open=100.0 / ratio)
        return await ask(symbols, **options)

    h.market.quotes = quotes  # type: ignore[method-assign]
    worth, everything = D(10_000), OrderRequest("AAA", Side.SELL, OrderType.MARKET, qty=D(90))
    if asked == "accounts":
        [found] = await h.sim.accounts.list(h.alice)
        assert found.valuation is not None and found.valuation.equity == worth
    elif asked == "preview":
        preview = await h.sim.orders.preview(h.alice, account, everything)
        assert (preview.accepted, preview.reject_reason) == (False, "split_pending")
    elif asked == "order":
        with pytest.raises(OrderRejected) as rejected:
            await h.sim.orders.submit(h.alice, account, everything)
        assert rejected.value.code == "split_pending"
    elif asked == "payment":
        await h.sim.accounts.deposit(h.alice, account, D(90_000))
        worth += 90_000
    else:
        detail = await h.sim.accounts.detail(h.alice, account)
        assert (detail.positions[0].qty, detail.valuation.equity) == (D(90), worth)
    assert told.is_set()
    h.clock.advance(5)
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(90 * ratio), worth)
    h.clock.set(NEXT_CLOSED)
    h.market.set_quote("AAA", 100.0 / ratio, ts=datetime(2024, 12, 3, 21, 0, tzinfo=UTC))
    await h.sim.live.tick()
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


async def test_a_split_that_could_not_be_noted_is_booked_all_the_same(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await shares_listed(h, 1.0)
    [account] = await holders(h)
    await night(h)
    h.clock.set(NEXT_OPEN)
    listener = h.sim.live._note_split

    async def busy(_split: Any) -> Any:
        raise OSError("the database is locked")

    monkeypatch.setattr(h.sim.live, "_note_split", busy)
    with pytest.raises(OSError, match="locked"):  # the market data service logs it and goes on
        await h.market.announce_split(h.market.add_action("AAA", date(2024, 12, 3), "split", 2.0))
    monkeypatch.setattr(h.sim.live, "_note_split", listener)
    h.market.set_quote("AAA", 50.0, open=50.0)
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(180), D(10_000))


async def test_a_split_does_not_touch_shares_at_generated_prices(h: Harness) -> None:
    """The server has changed over to generated prices since the split was announced."""
    await shares_listed(h, 2.0)
    h.market.mode = "synthetic"
    [invented] = await holders(h)
    h.market.mode = "live"
    await holders(h)
    await night(h)
    h.market.mode = "synthetic"
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 100.0, open=100.0)
    detail = await h.sim.accounts.detail(h.alice, invented)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(90), D(10_000))
    await h.sim.orders.submit(h.alice, invented, market_buy(1))


async def test_the_pages_while_one_account_after_the_other_is_adjusted(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An open page reads its account again as soon as it is told of the split, while others still wait for it."""
    accounts = await before_the_split(h, accounts=3)
    seen: list[tuple[list[Decimal], set[Decimal], set[Decimal]]] = []

    async def told(deps: Any, persisted: Persisted) -> None:
        await announce(deps, persisted)
        details = [await h.sim.accounts.detail(h.alice, account) for account in accounts]
        listed_ = await h.sim.accounts.list(h.alice)
        quantities = [detail.positions[0].qty for detail in details]
        values = {detail.valuation.equity for detail in details}
        seen.append((quantities, values, {item.valuation.equity for item in listed_ if item.valuation is not None}))

    monkeypatch.setattr(live_module, "announce", told)
    h.clock.set(PRE_MARKET)
    assert (await h.sim.live.tick()).splits == 3
    worth = {D(10_000)}
    assert [quantities.count(D(180)) for quantities, _, _ in seen] == [1, 2, 3]
    assert [(values, in_list) for _, values, in_list in seen] == [(worth, worth)] * 3
