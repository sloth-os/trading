"""The dividend of the next session. It is on the balance from the close on, and prices contain it until the share goes ex:
nobody is worth more in between, wherever the value is shown, and no day, no payment and no limit takes it for a gain or
a loss."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.risk import _day_start_equity
from app.db.models.sim import CashTransaction
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import CALENDAR_24X7
from app.sim.orders import OrderRejected, OrderReplace
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, bought, listed, market_buy
from tests.integration.sim.test_live_downtime import closing_values, restart
from tests.unit.sim.fakes import Harness, received

D = Decimal
MONDAY, TUESDAY = date(2024, 12, 2), date(2024, 12, 3)
SETTLED = timedelta(minutes=20)
EVENING = CLOSE + SETTLED + timedelta(seconds=5)
NIGHT = datetime(2024, 12, 3, 6, 0, tzinfo=UTC)
#: After 4:00 in New York, when the share goes ex, but before anybody has traded it.
MORNING = datetime(2024, 12, 3, 14, 29, tzinfo=UTC)
OPENED = datetime(2024, 12, 3, 15, 0, tzinfo=UTC)
TUESDAY_EVENING = datetime(2024, 12, 3, 21, 20, 5, tzinfo=UTC)
WEDNESDAY = date(2024, 12, 4)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    """A share at 100 that pays 2 dollars on Tuesday."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.add_action("AAA", TUESDAY, "dividend", 2.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


async def holding(h: Harness, qty: int, cash: str = "1000", **rules: Any) -> int:
    """A margin account that has bought ``qty`` shares at 100, or sold them short."""
    settings = {"allow_short": True, "borrow_rate_apr": "0", **rules}
    account = (await open_account(h, h.alice, LIVE, cash=cash, kind="margin", settings=settings)).account.id
    side = Side.BUY if qty > 0 else Side.SELL
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", side, qty=D(abs(qty))))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    return account


async def with_coin(h: Harness) -> None:
    """There is a coin at 10. An account that holds one is valued at night as well."""
    await h.market.add_instrument("CCC-USD", asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars("CCC-USD", date(2024, 11, 25), [(10.0, 10.0, 10.0, 10.0, 1e9)] * 7)
    h.market.set_quote("CCC-USD", 10.0, open=10.0)


async def at(h: Harness, moment: datetime, price: float | None = None) -> None:
    """``price`` is that of the first trade of a session; without one the share rests at its closing price."""
    h.clock.set(moment)
    if price is None:
        h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    else:
        h.market.set_quote("AAA", price, open=price)
    await h.sim.live.tick()


@pytest.mark.parametrize("off", [False, True], ids=["running", "off for the night"])
@pytest.mark.parametrize("qty", [5, -5])
async def test_no_day_gains_or_loses_by_it(h: Harness, qty: int, off: bool) -> None:
    account = await holding(h, qty)
    if off:
        h.market.set_bar("AAA", MONDAY, 100.0)
        h.market.set_quote("AAA", 98.0, open=98.0)
        await restart(h, OPENED)
    else:
        await at(h, EVENING)
    await at(h, OPENED, 98.0)
    await at(h, TUESDAY_EVENING, 98.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0}
    metrics = (await h.sim.accounts.performance(h.alice, account)).metrics
    assert (metrics.total_return, metrics.max_drawdown) == (0.0, 0.0)
    detail = await h.sim.accounts.detail(h.alice, account)
    assert detail.valuation.cash == 1_000 - 100 * qty + 2 * qty
    await assert_books_reconcile(h, account)


@pytest.mark.parametrize("qty", [5, -5])
async def test_every_page_shows_the_same_value_until_and_after_the_share_goes_ex(h: Harness, qty: int) -> None:
    account = await holding(h, qty)
    for moment, first_trade in ((EVENING, None), (NIGHT, None), (MORNING, None), (OPENED, 98.0)):
        await at(h, moment, first_trade)
        page = await h.sim.accounts.detail(h.alice, account)
        [listed_] = await h.sim.accounts.list(h.alice)
        ticket = await h.sim.orders.preview(h.alice, account, market_buy(1))
        assert page.valuation.equity == listed_.valuation.equity == D("1000.00"), moment
        assert page.valuation.buying_power == ticket.buying_power_before, moment
        [position] = page.positions
        assert (position.mark, position.market_value) == (D(98), D(98 * qty)), moment
        # The page can say why its price is not that of the quote.
        assert position.dividend_ahead == (D(2 * qty) if first_trade is None else None), moment
    chart = await h.sim.accounts.equity(h.alice, account, range_="1d")
    assert {point.equity for point in chart if point.ts > CLOSE} == {1_000.0}


@pytest.mark.parametrize("paid", [9_000, 100_000_000])
@pytest.mark.parametrize("moment", [CLOSE + timedelta(minutes=5), EVENING + timedelta(minutes=5), NIGHT, MORNING])
async def test_money_for_the_time_in_between_earns_nothing(h: Harness, moment: datetime, paid: int) -> None:
    account = await holding(h, 5)
    await at(h, CLOSE + timedelta(minutes=1))
    if moment > EVENING:
        await at(h, EVENING)
    await at(h, moment)
    await h.sim.accounts.deposit(h.alice, account, D(paid))
    await at(h, max(moment, EVENING) + timedelta(seconds=30))
    await at(h, OPENED, 98.0)
    await h.sim.accounts.withdraw(h.alice, account, D(paid))
    await at(h, TUESDAY_EVENING, 98.0)
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("told", ["the evening before", "on the ex-date"])
@pytest.mark.parametrize("qty", [5, -5])
async def test_a_share_contains_it_until_somebody_trades_it(h: Harness, qty: int, told: str) -> None:
    """The share is halted on Tuesday, or hardly ever traded: its price stands at 100 until Wednesday afternoon."""
    actions = h.market._actions["AAA"][:]
    if told == "on the ex-date":
        h.market._actions["AAA"].clear()
    account = await holding(h, qty)
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market._actions["AAA"][:] = actions

    async def value() -> Decimal:
        page = await h.sim.accounts.detail(h.alice, account)
        [listed_] = await h.sim.accounts.list(h.alice)
        assert page.valuation.equity == listed_.valuation.equity
        assert page.valuation.equity == page.valuation.cash + page.positions[0].market_value
        return page.valuation.equity

    # After forty minutes a close is made up of the last known price.
    for moment in (OPENED, *(TUESDAY_EVENING + timedelta(minutes=minutes) for minutes in (0, 25, 45, 46))):
        await at(h, moment)
        assert await value() == D("1000.00"), moment
    await h.sim.accounts.deposit(h.alice, account, D(9_000))
    assert await value() == D("10000.00")
    await at(h, OPENED + timedelta(days=1))
    assert await value() == D("10000.00")
    [position] = (await h.sim.accounts.detail(h.alice, account)).positions
    assert (position.mark, position.dividend_ahead) == (D(98), D(2 * qty))
    await at(h, OPENED + timedelta(days=1, minutes=5), 98.0)
    assert await value() == D("10000.00")
    await h.sim.accounts.withdraw(h.alice, account, D(9_000))
    await at(h, TUESDAY_EVENING + timedelta(days=1), 98.0)
    assert await value() == D("1000.00")
    assert (await h.sim.accounts.detail(h.alice, account)).positions[0].dividend_ahead is None
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0, WEDNESDAY: 1_000.0}
    metrics = (await h.sim.accounts.performance(h.alice, account)).metrics
    assert (metrics.total_return, metrics.max_drawdown) == pytest.approx((0.0, 0.0), abs=1e-9)
    await assert_books_reconcile(h, account)


@pytest.mark.parametrize("told", [NIGHT, MORNING], ids=["in the night", "in the morning"])
@pytest.mark.parametrize("untraded", [0, 1], ids=["split of the same day", "split of the day before"])
@pytest.mark.parametrize("ratio", [4.0, 0.2, 1.5])
@pytest.mark.parametrize("whole", [False, True], ids=["fractions", "whole shares"])
@pytest.mark.parametrize("qty", [5, -5])
async def test_a_split_that_is_told_after_the_booking(
    h: Harness, qty: int, whole: bool, ratio: float, untraded: int, told: datetime
) -> None:
    """It is stated per new share, and the close has paid it on the old number of shares."""
    days = timedelta(days=untraded)
    h.market._actions["AAA"].clear()
    h.market.add_action("AAA", TUESDAY + days, "dividend", 2.0)
    account = await holding(h, qty, allow_fractional=not whole)
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    if untraded:
        for minutes in (0, 25, 45, 46):
            await at(h, TUESDAY_EVENING + timedelta(minutes=minutes))
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.cash == 1_000 - 100 * qty + 2 * qty
    await at(h, told + days)
    h.market.set_bars("AAA", date(2024, 11, 25), [100 / ratio] * 5)
    await h.market.announce_split(h.market.add_action("AAA", TUESDAY, "split", ratio))
    for moment in (
        told + timedelta(seconds=30),
        max(told, NIGHT + timedelta(hours=4)),
        MORNING + timedelta(seconds=40),
    ):
        await at(h, moment + days)
        page = await h.sim.accounts.detail(h.alice, account)
        assert page.valuation.equity == pytest.approx(D("1000.00"), abs=D("0.02")), moment
    entitled = D(qty) * D(str(ratio))
    left, [position] = D(int(entitled)) if whole else entitled, page.positions
    assert position.qty == left
    assert position.dividend_ahead == pytest.approx(2 * left, abs=D("0.01"))
    for hours in (0, 1):  # it opens without the dividend, which may be a large part of the price
        await at(h, OPENED + days + timedelta(hours=hours), 100 / ratio - 2)
        page = await h.sim.accounts.detail(h.alice, account)
        assert page.valuation.equity == pytest.approx(D("1000.00"), abs=D("0.02"))
        assert page.positions[0].dividend_ahead is None
    async with h.db.read_session() as session:
        rows = await session.execute(
            select(CashTransaction.kind, CashTransaction.amount).where(CashTransaction.account_id == account)
        )
        booked = list(rows)
    assert sum(amount for kind, amount in booked if kind == "dividend") == pytest.approx(2 * entitled, abs=D("0.01"))
    await at(h, TUESDAY_EVENING + days, 100 / ratio - 2)
    curve = await closing_values(h, account)
    assert list(curve.values()) == [pytest.approx(1_000.0, abs=0.02)] * (2 + untraded)


@pytest.mark.parametrize("late", [False, True], ids=["told in time", "told after the split"])
@pytest.mark.parametrize("qty", [5, -5])
async def test_a_fraction_that_is_paid_out_gets_it_once(h: Harness, qty: int, late: bool) -> None:
    """The share rests on Tuesday, and on Wednesday three new ones take the place of two. Half a share is paid out at the
    price of Monday, which contains the dividend of Tuesday."""
    [dividend] = h.market._actions["AAA"]
    split = h.market.add_action("AAA", WEDNESDAY, "split", 1.5)
    if late:
        h.market._actions["AAA"] = [split]
    account = await holding(h, qty, allow_fractional=False)
    await h.market.announce_split(split)
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    for minutes in (0, 25, 45, 46):
        await at(h, TUESDAY_EVENING + timedelta(minutes=minutes))
    h.clock.set(NIGHT + timedelta(days=1))
    h.market.set_bars("AAA", date(2024, 11, 25), [100 / 1.5] * 5)
    for moment in (NIGHT + timedelta(hours=4), MORNING):
        await at(h, moment + timedelta(days=1))
        page = await h.sim.accounts.detail(h.alice, account)
        assert page.positions[0].qty == (7 if qty > 0 else -7)
        assert page.valuation.equity == pytest.approx(D("1000.00"), abs=D("0.02")), moment
    h.market._actions["AAA"] = [replace(dividend, value=2 / 1.5), split]
    price = 98 / 1.5
    await at(h, OPENED + timedelta(days=1), price)
    await at(h, TUESDAY_EVENING + timedelta(days=1), price)
    page = await h.sim.accounts.detail(h.alice, account)
    assert page.valuation.equity == pytest.approx(D("1000.00"), abs=D("0.02"))
    async with h.db.read_session() as session:
        rows = await session.scalars(select(CashTransaction).where(CashTransaction.account_id == account))
        booked = {row.kind if row.ref_type != "split" else "split": row for row in rows}
    assert booked["split"].memo.endswith("at the price of 2024-12-02")
    curve = await closing_values(h, account)
    assert list(curve.values()) == [pytest.approx(1_000.0, abs=0.02)] * 3


async def test_a_price_may_contain_one_of_two(h: Harness) -> None:
    """On Tuesday nobody gives quotes, and the daily bar tells the close. The last quote contains the dividends of Tuesday
    and of Wednesday, and the one that comes in the night only the second."""
    h.market.add_action("AAA", WEDNESDAY, "dividend", 3.0)
    account = await holding(h, 5)
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market.set_bar("AAA", TUESDAY, 98.0)
    h.market.frozen = True

    async def ahead() -> Decimal | None:
        page = await h.sim.accounts.detail(h.alice, account)
        assert page.valuation.equity == D("1000.00"), h.clock()
        return page.positions[0].dividend_ahead

    h.clock.set(TUESDAY_EVENING)
    await h.sim.live.tick()
    assert await ahead() == D(25)
    h.market.frozen = False
    for moment in (NIGHT, MORNING):
        h.clock.set(moment + timedelta(days=1))
        h.market.set_quote("AAA", 98.0, open=98.0, ts=CLOSE + timedelta(days=1))
        await h.sim.live.tick()
        assert await ahead() == D(15), moment
    await at(h, OPENED + timedelta(days=1), 95.0)
    assert await ahead() is None
    await at(h, TUESDAY_EVENING + timedelta(days=1), 95.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0, WEDNESDAY: 1_000.0}


async def test_an_old_quote_contains_it_although_the_close_is_known(h: Harness) -> None:
    """On Tuesday nobody gives quotes, and the daily bar comes from another source."""
    account = await holding(h, 5)
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market.set_bar("AAA", TUESDAY, 98.0)
    h.market.frozen = True
    for moment in (OPENED, *(TUESDAY_EVENING + timedelta(minutes=minutes) for minutes in (0, 25, 45, 46))):
        h.clock.set(moment)
        await h.sim.live.tick()
        assert (await h.sim.accounts.detail(h.alice, account)).valuation.equity == D("1000.00"), moment
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0}


async def test_it_is_no_loss_of_the_day_for_an_agent(h: Harness) -> None:
    """A special dividend of ten percent: the agent that stops at a loss of five percent a day goes on."""
    h.market._actions["AAA"].clear()
    h.market.add_action("AAA", TUESDAY, "dividend", 10.0)
    account = await holding(h, 95, cash="10000")
    await at(h, EVENING)
    await at(h, OPENED, 90.0)
    ctx: Any = SimpleNamespace(simulator=h.sim, user_id=h.alice, as_of=OPENED)
    present = (await h.sim.accounts.detail(h.alice, account)).valuation.equity
    assert await _day_start_equity(ctx, account) == float(present) == 10_000.0


@pytest.mark.parametrize("premarket", [False, True], ids=["price of the evening", "price before the opening"])
async def test_money_that_comes_in_the_morning_before_the_close_is_booked(h: Harness, premarket: bool) -> None:
    """The sources are silent from the bell until the next morning, and the money comes when the share is ex already:
    whether its price still contained the dividend depends on when that was made."""
    account = await holding(h, 5)
    await at(h, CLOSE + timedelta(minutes=1))
    h.market.frozen, h.market.sources_answer = True, False
    for moment in (EVENING, NIGHT):
        h.clock.set(moment)
        await h.sim.live.tick()
    h.clock.set(datetime(2024, 12, 3, 13, 0, tzinfo=UTC))
    if premarket:
        h.market.frozen = False
        h.market.set_quote("AAA", 98.0, open=98.0, ts=h.clock())
        await h.market.quotes(["AAA"], max_age=0)
        h.market.frozen = True
    await h.sim.accounts.deposit(h.alice, account, D(9_000))
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.clock.advance(600)
    await h.sim.live.tick()
    await at(h, OPENED, 98.0)
    await at(h, TUESDAY_EVENING, 98.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 10_000.0}
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


async def test_money_that_comes_while_the_close_is_booked(h: Harness) -> None:
    """The request has read the prices of the evening before the dividend is on the balance, and pays afterwards."""
    account = await holding(h, 5)
    await at(h, EVENING - timedelta(minutes=1))
    h.clock.set(EVENING)
    ask, read, booked = h.market.quotes, asyncio.Event(), asyncio.Event()

    async def quotes(symbols: Any, **options: Any) -> Any:
        found = await ask(symbols, **options)
        if options.get("at_once") and not read.is_set():
            read.set()
            await booked.wait()
        return found

    h.market.quotes = quotes  # type: ignore[method-assign]
    payment = asyncio.create_task(h.sim.accounts.deposit(h.alice, account, D(9_000)))
    await asyncio.wait_for(read.wait(), 5)
    await h.sim.live.tick()
    assert await closing_values(h, account) == {MONDAY: 1_000.0}
    booked.set()
    assert (await payment).valuation.equity == D("10000.00")
    await at(h, OPENED, 98.0)
    await at(h, TUESDAY_EVENING, 98.0)
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


async def test_it_buys_nothing_at_the_opening(h: Harness) -> None:
    """The other share opens thirty percent higher, before the holding has traded without its dividend of twenty dollars:
    the account can afford as much as its value allows, and the dividend is part of that only once."""
    h.market._actions["AAA"].clear()
    h.market.add_action("AAA", TUESDAY, "dividend", 20.0)
    await listed(h, "BBB")
    h.market.set_quote("BBB", 100.0, open=100.0)
    account = await holding(h, 100, cash="10000")
    h.market.set_quote("BBB", 100.0, open=100.0, ts=CLOSE)
    await at(h, EVENING)
    power = (await h.sim.accounts.detail(h.alice, account)).valuation.buying_power
    await h.sim.orders.submit(h.alice, account, market_buy(int(power / D(102)), "BBB"))
    h.clock.set(datetime(2024, 12, 3, 14, 30, 30, tzinfo=UTC))
    h.market.set_quote("BBB", 130.0, open=130.0)
    assert (await h.sim.live.tick()).fills == 1
    detail = await h.sim.accounts.detail(h.alice, account)
    assert detail.valuation.equity == D("10000.00")
    assert detail.valuation.initial_requirement <= detail.valuation.equity


async def test_it_calls_no_margin_before_the_share_goes_ex(h: Harness) -> None:
    """Short 100 at 100 with 10,000. At 150 there are 5,000 left, and 4,500 are needed. The dividend of 20 that is charged
    in the evening is part of the price of 150, so nobody is worse off by it: not when the close is booked, and not in the
    night, in which a coin keeps the account awake."""
    h.market._actions["AAA"].clear()
    h.market.add_action("AAA", TUESDAY, "dividend", 20.0)
    await with_coin(h)
    account = await holding(h, -100, cash="10000")
    await bought(h, account, 1, "CCC-USD")
    h.market.set_quote("AAA", 150.0, open=100.0, ts=CLOSE)
    for moment in (EVENING, datetime(2024, 12, 3, 1, 0, tzinfo=UTC), datetime(2024, 12, 3, 8, 55, tzinfo=UTC)):
        h.clock.set(moment)
        await h.sim.live.tick()
    chart = await h.sim.accounts.equity(h.alice, account, range_="1w")
    assert [point.equity for point in chart if point.ts > CLOSE] == [5_000.0] * 3  # evening, 1:00 and 8:55
    assert h.notices == []


async def test_a_bar_that_stands_in_for_a_quote_contains_it(h: Harness) -> None:
    """In the pre-market of the ex-date no source has a quote of the share, after a restart for example. The bar of the
    evening before tells its price."""
    await with_coin(h)
    account = await holding(h, 5)
    await bought(h, account, 1, "CCC-USD")
    await at(h, EVENING)
    h.market.set_bar("AAA", MONDAY, 100.0)
    del h.market._quotes["AAA"], h.market._upstream["AAA"]
    h.clock.set(datetime(2024, 12, 3, 9, 5, tzinfo=UTC))
    assert (await h.sim.live.tick()).snapshots == 1
    assert (await h.sim.accounts.equity(h.alice, account, range_="1w"))[-1].equity == 1_000.0
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.equity == D(1_000)


async def test_an_order_that_is_changed_refers_to_the_price_of_the_market(h: Harness) -> None:
    """Like a new one, although the account is valued without the dividend."""
    account = await holding(h, 5, cash="2000")
    await at(h, EVENING)
    trailing = OrderRequest("AAA", Side.SELL, OrderType.TRAILING_STOP, qty=D(2), trail_amount=D(5), tif=TimeInForce.GTC)
    order = (await h.sim.orders.submit(h.alice, account, trailing)).order
    changed = await h.sim.orders.replace(h.alice, account, order.id, OrderReplace(qty=D(3)))
    assert (changed.ref_price, changed.trail_ref_price) == (order.ref_price, order.trail_ref_price) == (D(100), D(100))

    async def accepted(qty: int) -> bool:
        return (await h.sim.orders.preview(h.alice, account, market_buy(qty))).accepted

    most = max([qty for qty in range(1, 60) if await accepted(qty)])
    working = (await h.sim.orders.submit(h.alice, account, market_buy(1))).order
    with pytest.raises(OrderRejected):
        await h.sim.orders.replace(h.alice, account, working.id, OrderReplace(qty=D(most + 1)))
    assert (await h.sim.orders.replace(h.alice, account, working.id, OrderReplace(qty=D(most)))).qty == most


@pytest.mark.parametrize("told", [True, False], ids=["closing price known", "closing price never told"])
async def test_an_account_that_stands_still_over_it_keeps_its_value(h: Harness, told: bool) -> None:
    """After the booking the installation goes over to generated prices, and comes back on the next day."""
    account = await holding(h, 5)

    async def value(moment: datetime, price: float | None = None) -> Decimal:
        await at(h, moment, price)
        return (await h.sim.accounts.detail(h.alice, account)).valuation.equity

    if not told:
        h.market.closes_after = timedelta(hours=9)
    values = {await value(CLOSE + timedelta(minutes=minutes)) for minutes in (1, 21, 45, 60)}
    h.market.mode = "synthetic"
    values |= {await value(moment) for moment in (NIGHT, MORNING, OPENED)}
    assert (await h.sim.accounts.detail(h.alice, account)).still is not None
    h.market.mode = "live"
    h.market.set_bar("AAA", MONDAY, 100.0)
    values.add(await value(OPENED + timedelta(hours=1), 98.0))
    assert values == {D(1000)}


async def test_an_account_that_stands_still_after_a_night_with_a_coin_keeps_its_value(h: Harness) -> None:
    """A coin keeps it awake, so its last valuation is that of the night."""
    await with_coin(h)
    account = await holding(h, 5)
    await bought(h, account, 1, "CCC-USD")
    await at(h, EVENING)
    h.market.set_quote("CCC-USD", 12.0, open=10.0)
    h.clock.set(datetime(2024, 12, 3, 1, 0, tzinfo=UTC))
    assert (await h.sim.live.tick()).snapshots == 1
    h.market.mode = "synthetic"
    detail = await h.sim.accounts.detail(h.alice, account)
    assert detail.still is not None
    assert detail.valuation.equity == D(1_002)


async def test_an_open_page_is_told_when_the_value_of_the_day_is_booked(h: Harness) -> None:
    """The closing auction adds a dollar. The return of the account changes with that, and nothing else does."""
    h.market._actions["AAA"].clear()
    account = await holding(h, 5)
    h.market.set_quote("AAA", 101.0, open=100.0, ts=CLOSE)
    h.clock.set(EVENING - timedelta(seconds=30))
    await h.sim.live.tick()
    page = h.subscribe(h.alice)
    before = (await h.sim.accounts.performance(h.alice, account)).metrics.total_return
    h.clock.set(EVENING)
    await h.sim.live.tick()
    after = (await h.sim.accounts.performance(h.alice, account)).metrics.total_return
    assert (before, after) == (0.0, pytest.approx(0.005))
    assert "account" in {event.kind for event in received(page)}
