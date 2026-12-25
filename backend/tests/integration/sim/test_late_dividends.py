"""A dividend that its source publishes only when the share trades without it, or days later. It belongs to the day on
which the share went ex: nobody loses it on that day and gains it on another, and money that is paid in or out in between
neither thins it out nor multiplies it."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.engine.types import OrderRequest, Side
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed
from tests.integration.sim.test_live_downtime import closing_values
from tests.unit.sim.fakes import Harness

D = Decimal
MONDAY, TUESDAY, WEDNESDAY, THURSDAY = (date(2024, 12, day) for day in (2, 3, 4, 5))
SETTLED = timedelta(minutes=20, seconds=5)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()


async def traded(h: Harness, account: int, qty: int) -> None:
    side = Side.BUY if qty > 0 else Side.SELL
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", side, qty=D(abs(qty))))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1


async def evening(h: Harness, day: date, price: float) -> None:
    h.clock.set(datetime(day.year, day.month, day.day, 21, tzinfo=UTC) + SETTLED)
    h.market.set_quote("AAA", price, open=price)
    assert (await h.sim.live.tick()).session_closed == day


async def total_return(h: Harness, account: int) -> float:
    return (await h.sim.accounts.performance(h.alice, account)).metrics.total_return


@pytest.mark.parametrize("told", [TUESDAY, THURSDAY], ids=["on the ex-date", "two days later"])
@pytest.mark.parametrize("paid", [0, 9_000_000, -99_000], ids=["nothing", "in", "out"])
@pytest.mark.parametrize("qty", [900, -900])
async def test_it_belongs_to_the_day_on_which_the_share_went_ex(h: Harness, qty: int, paid: int, told: date) -> None:
    """900 shares at 100 that pay a dollar on Tuesday, sold on Tuesday at 99: nothing is gained, nothing is lost."""
    settings = {"allow_short": True, "borrow_rate_apr": "0"}
    account = (await open_account(h, h.alice, LIVE, cash="100000", kind="margin", settings=settings)).account.id
    await traded(h, account, qty)
    await evening(h, MONDAY, 100.0)
    h.clock.set(datetime(2024, 12, 3, 15, tzinfo=UTC))
    h.market.set_quote("AAA", 99.0, open=99.0)
    await h.sim.live.tick()
    await traded(h, account, -qty)
    if paid > 0:
        await h.sim.accounts.deposit(h.alice, account, D(paid))
    elif paid:
        await h.sim.accounts.withdraw(h.alice, account, D(-paid))
    for day in (TUESDAY, WEDNESDAY, THURSDAY):
        if day == told:
            h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
        await evening(h, day, 99.0)
    rest = 100_000.0 + paid
    assert await closing_values(h, account) == {MONDAY: 100_000.0, TUESDAY: rest, WEDNESDAY: rest, THURSDAY: rest}
    assert await total_return(h, account) == pytest.approx(0.0, abs=1e-9)
    chart = await h.sim.accounts.equity(h.alice, account, range_="1w")
    assert {point.equity for point in chart if point.ts > datetime(2024, 12, 3, 16, tzinfo=UTC)} == {rest}
    await assert_books_reconcile(h, account)


@pytest.mark.parametrize("price", [None, 99.0], ids=["price of the evening before", "first price of the day"])
async def test_a_price_from_before_the_ex_date_contains_it_still(h: Harness, price: float | None) -> None:
    """Money that comes at eight in the morning: the share is ex, but it depends on its trades which price it has."""
    account = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await traded(h, account, 5)
    await evening(h, MONDAY, 100.0)
    h.clock.set(datetime(2024, 12, 3, 13, tzinfo=UTC))
    if price is None:
        h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    else:
        h.market.set_quote("AAA", price, open=price)
    await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account, D(9_000))
    h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    await evening(h, TUESDAY, 99.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 10_000.0}
    assert await total_return(h, account) == pytest.approx(0.0, abs=1e-9)


async def test_money_that_came_while_the_sources_were_silent_follows_the_close(h: Harness) -> None:
    """The payment is valued at the price of the evening before, which contains the dividend. The close, which is known
    on the next day, puts it right: from then on its price is one of the ex-date."""
    account = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await traded(h, account, 5)
    await evening(h, MONDAY, 100.0)
    h.market.frozen, h.market.sources_answer = True, False
    h.clock.set(datetime(2024, 12, 3, 23, tzinfo=UTC))
    await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account, D(9_000))
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_bar("AAA", TUESDAY, 99.0)
    h.clock.set(datetime(2024, 12, 4, 5, tzinfo=UTC))
    h.market.set_quote("AAA", 99.0, open=99.0, ts=datetime(2024, 12, 3, 21, tzinfo=UTC))
    await h.sim.live.tick()
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 995.0}
    h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    await evening(h, WEDNESDAY, 99.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0, WEDNESDAY: 10_000.0}
    assert await total_return(h, account) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("qty", [5, -5])
@pytest.mark.parametrize("told", ["the evening before", "on the day", "while the server was off"])
@pytest.mark.parametrize("whole", [True, False], ids=["whole shares", "fractions"])
async def test_a_split_on_the_same_day_leaves_a_fraction_of_a_share(
    h: Harness, whole: bool, told: str, qty: int
) -> None:
    """Three shares for two, and six dollars for each of the new ones. What an account cannot keep of a share is paid at
    the close before, which contains the dividend, or together with it, but not both."""
    await h.market.add_instrument("BBB", fractionable=not whole)
    h.market.set_bars("BBB", date(2024, 11, 25), [90.0] * 4)
    h.market.set_quote("BBB", 90.0, open=90.0)
    settings = {"allow_short": True, "borrow_rate_apr": "0"}
    account = (await open_account(h, h.alice, LIVE, cash="1000", kind="margin", settings=settings)).account.id
    side = Side.BUY if qty > 0 else Side.SELL
    await h.sim.orders.submit(h.alice, account, OrderRequest("BBB", side, qty=D(5)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1

    async def worth(moment: datetime, price: float, **made: datetime) -> Decimal:
        h.clock.set(moment)
        h.market.set_quote("BBB", price, open=price, **made)
        await h.sim.live.tick()
        return (await h.sim.accounts.detail(h.alice, account)).valuation.equity

    h.market.add_action("BBB", TUESDAY, "split", 1.5)
    if told == "the evening before":
        h.market.add_action("BBB", TUESDAY, "dividend", 6.0)
    if told != "while the server was off":
        assert await worth(CLOSE + SETTLED, 90.0, ts=CLOSE) == 1_000
        assert await worth(datetime(2024, 12, 3, 9, 5, tzinfo=UTC), 90.0, ts=CLOSE) == 1_000
    if told != "the evening before":
        h.market.add_action("BBB", TUESDAY, "dividend", 6.0)
        h.market.set_bar("BBB", MONDAY, 60.0)
    await worth(datetime(2024, 12, 3, 15, tzinfo=UTC), 54.0)
    assert await worth(datetime(2024, 12, 3, 21, tzinfo=UTC) + SETTLED, 54.0) == 1_000
    detail = await h.sim.accounts.detail(h.alice, account)
    assert [abs(position.qty) for position in detail.positions] == [D(7) if whole else D("7.5")]
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0}
    assert await total_return(h, account) == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("first", ["at the opening", "in the afternoon", "two days later"])
@pytest.mark.parametrize("told", ["in the morning", "in the evening", "on the next day"])
@pytest.mark.parametrize("coin", [False, True], ids=["shares", "shares and a coin"])
async def test_every_value_of_a_day_knows_the_age_of_its_price(h: Harness, first: str, told: str, coin: bool) -> None:
    """A share that does not trade at once on its ex-date, or not at all: its price of Monday contains the dividend that
    is told later. No value of these days may count it twice or lack it, neither before the opening nor afterwards."""
    trades = {
        "at the opening": datetime(2024, 12, 3, 14, 30, tzinfo=UTC),
        "in the afternoon": datetime(2024, 12, 3, 18, tzinfo=UTC),
        "two days later": datetime(2024, 12, 5, 16, tzinfo=UTC),
    }[first]
    known = {
        "in the morning": datetime(2024, 12, 3, 15, tzinfo=UTC),
        "in the evening": datetime(2024, 12, 3, 21, 5, tzinfo=UTC),
        "on the next day": datetime(2024, 12, 4, 15, tzinfo=UTC),
    }[told]
    account = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    if coin:
        await h.market.add_instrument("BTC-USD", asset_class="crypto", calendar="24x7")
        h.market.set_quote("BTC-USD", 100.0, open=100.0)
        await h.sim.orders.submit(h.alice, account, OrderRequest("BTC-USD", Side.BUY, qty=D(1)))
        h.clock.advance(20)
        assert (await h.sim.live.tick()).fills == 1
    await traded(h, account, 5)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    noted = False
    for day in (MONDAY, TUESDAY, WEDNESDAY, THURSDAY):
        for hour, minute in ((10, 0), (14, 31), (15, 1), (15, 59), (17, 1), (18, 1), (20, 59), (21, 21)):
            now = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)
            if now <= h.clock():
                continue
            h.clock.set(now)
            if now >= known and not noted:
                h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
                noted = True
            if now >= trades and hour > 10:
                bell = datetime(day.year, day.month, day.day, 21, tzinfo=UTC)
                h.market.set_quote("AAA", 99.0, open=99.0, ts=min(now, bell))
            await h.sim.live.tick()
    chart = await h.sim.accounts.equity(h.alice, account, range_="1w")
    assert len(chart) > 20
    assert {f"{point.ts:%d %H:%M}": point.equity for point in chart if point.equity != 1_000.0} == {}
    assert await total_return(h, account) == pytest.approx(0.0, abs=1e-9)
