"""Real closing prices are known some time after the bell. Until then nothing is closed or settled at others."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models.sim import EquitySnapshot
from app.engine.types import OrderRequest, Side
from app.marketdata.types import CALENDAR_24X7
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_competitions import (
    MONDAY,
    START,
    buy,
    compete,
    differences,
    enter,
    live_tick,
    restart,
    results,
    seen,
)
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, bought, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
SETTLED = timedelta(minutes=20)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    """A real source: 100 at the bell, 103 in the closing auction, which it shows twenty minutes later."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


async def closes(h: Harness, account_id: int) -> list[tuple[datetime, float]]:
    async with h.db.read_session() as session:
        rows = await session.scalars(
            select(EquitySnapshot)
            .where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind == "eod")
            .order_by(EquitySnapshot.ts)
        )
        return [(row.ts, row.equity) for row in rows if row.ts >= CLOSE]


async def coin(h: Harness, price: float = 50.0) -> None:
    await h.market.add_instrument("CCC-USD", asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars("CCC-USD", date(2024, 11, 25), [price] * 7)
    h.market.set_quote("CCC-USD", price, open=price)


async def test_a_session_is_closed_at_the_price_of_the_closing_auction(h: Harness) -> None:
    holder = (await open_account(h, h.alice, LIVE, name="holder")).account.id
    idle = (await open_account(h, h.alice, LIVE, name="idle")).account.id
    await bought(h, holder, 10)
    h.clock.set(CLOSE + timedelta(seconds=5))
    assert (await h.sim.live.tick()).session_closed == MONDAY
    assert [equity for _, equity in await closes(h, idle)] == [10_000.0], (
        "without holdings there is nothing to wait for"
    )
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    for minutes in (1, 10, 19):
        h.clock.set(CLOSE + timedelta(minutes=minutes))
        await h.sim.live.tick()
        assert await closes(h, holder) == []
        assert h.sim.live._behind == frozenset(), "an ordinary evening is no reason to stop the account"
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await h.sim.live.tick()
    assert await closes(h, holder) == [(CLOSE, 10_030.0)]
    asked = len(h.market.quote_calls)
    h.clock.advance(15)
    await h.sim.live.tick()
    assert len(await closes(h, holder)) == 1 and len(h.market.quote_calls) <= asked + 1
    await assert_books_reconcile(h, holder)


async def test_the_daily_bar_tells_the_close_where_no_quote_does(h: Harness) -> None:
    """A source that goes on with the trades after hours: its 107 is no closing price."""
    h.market.closes_after = None
    holder = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, holder, 10)
    h.market.set_quote("AAA", 107.0, open=100.0)
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await h.sim.live.tick()
    assert await closes(h, holder) == [] and h.sim.live._behind == frozenset()
    h.market.set_bar("AAA", MONDAY, 103.0)
    h.clock.advance(15)
    await h.sim.live.tick()
    assert await closes(h, holder) == [(CLOSE, 10_030.0)]


async def test_a_close_that_nobody_tells_is_given_up_without_a_value(h: Harness) -> None:
    h.market.closes_after = None
    holder = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, holder, 10)
    for minutes in (0.1, 26, 39):
        h.clock.set(CLOSE + timedelta(minutes=minutes))
        await h.sim.live.tick()
        assert (await h.sim.accounts.get(h.alice, holder)).last_bar_ts != datetime(2024, 12, 2, tzinfo=UTC)
    assert h.sim.live._behind == {holder}
    h.clock.set(CLOSE + timedelta(minutes=42))
    await h.sim.live.tick()
    assert (await h.sim.accounts.get(h.alice, holder)).last_bar_ts == datetime(2024, 12, 2, tzinfo=UTC)
    assert await closes(h, holder) == [] and h.sim.live._behind == frozenset()


async def test_coins_trade_on_while_the_close_of_the_shares_is_awaited(h: Harness) -> None:
    await coin(h)
    account = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account, 10)
    await bought(h, account, 20, "CCC-USD")
    h.clock.set(CLOSE + timedelta(seconds=5))
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, account, OrderRequest("CCC-USD", Side.SELL, qty=D(20)))
    h.market.set_quote("CCC-USD", 60.0, open=50.0)
    h.clock.advance(60)
    assert (await h.sim.live.tick()).fills == 1
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await h.sim.live.tick()
    assert [equity for _, equity in await closes(h, account)] == [10_230.0]


async def test_an_account_with_coins_only_is_closed_at_once(h: Harness) -> None:
    await coin(h)
    account = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account, 20, "CCC-USD")
    h.market.set_quote("CCC-USD", 60.0, open=50.0)
    h.clock.set(CLOSE + timedelta(seconds=5))
    await h.sim.live.tick()
    assert await closes(h, account) == [(CLOSE, 10_200.0)]


async def test_a_competition_is_settled_at_the_closing_prices(h: Harness) -> None:
    """The benchmark closes at 408 after 400 at the start and 404 at the bell."""
    await listed(h, "SPY", 400.0)
    h.market.set_quote("SPY", 400.0, open=400.0)
    competition = await compete(h, end_at=CLOSE, late_join=True, rank_by="excess_return")
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 101.0, open=100.0)
    h.market.set_quote("SPY", 404.0, open=400.0)
    h.clock.set(CLOSE + timedelta(seconds=5))
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    h.market.set_quote("SPY", 408.0, open=400.0, ts=CLOSE)
    h.clock.set(CLOSE + timedelta(minutes=19))
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10150.00"))}
    assert await differences(h, competition) == {h.bob: (1, -0.005)}
    assert await closes(h, account) == [(CLOSE, 10_150.0)]


async def test_an_end_within_the_session_is_settled_at_once(h: Harness) -> None:
    competition = await compete(h)
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 101.0, open=100.0)
    h.clock.set(datetime(2024, 12, 2, 18, 0, 5, tzinfo=UTC))
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10050.00"))}


@pytest.mark.parametrize(
    ("before_the_bell", "handled"),
    [
        pytest.param(timedelta(seconds=5), timedelta(seconds=9), id="by the next tick"),
        pytest.param(timedelta(minutes=1), timedelta(minutes=3), id="the server was off for four minutes"),
    ],
)
async def test_an_end_just_before_the_bell_does_not_take_the_trades_after_hours(
    h: Harness, before_the_bell: timedelta, handled: timedelta
) -> None:
    """The share closes at 100. The company reports right after the bell, and it falls to 88."""
    end = CLOSE - before_the_bell
    competition = await compete(h, end_at=end)
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(90))
    for moment in (START + timedelta(seconds=20), end - timedelta(seconds=15)):
        h.clock.set(moment)
        await live_tick(h)
    h.market.set_quote("AAA", 88.0, open=100.0)
    h.clock.set(CLOSE + handled)
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await live_tick(h)
    assert (await seen(h, competition)).state == "finished"
    assert await results(h, competition) == {h.bob: (1, D("10000.00"))}


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("benchmark", ["SPY", "CCC-USD"])
async def test_coins_count_at_their_price_of_the_end(h: Harness, benchmark: str, restarted: bool) -> None:
    """The settlement waits for the closing price of the shares. What the coin does meanwhile is not part of it."""
    await listed(h, "SPY", 400.0)
    await coin(h)
    h.settings.benchmark_symbol = benchmark
    competition = await compete(h, end_at=CLOSE, late_join=True, rank_by="excess_return")
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(10))
    await h.sim.orders.submit(h.bob, account, market_buy(20, "CCC-USD"))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("CCC-USD", 60.0, open=50.0)
    h.clock.set(CLOSE + timedelta(seconds=5))
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.market.set_quote("CCC-USD", 90.0, open=50.0)
    if restarted:
        await restart(h, CLOSE + timedelta(minutes=9))
    h.clock.set(CLOSE + timedelta(minutes=10))
    await live_tick(h)
    h.sim.competitions._cache.clear()
    assert await results(h, competition) == {h.bob: (1, D("10200.00"))}, "nor of the standings until then"
    page, [listed_account] = await h.sim.accounts.detail(h.bob, account), await h.sim.accounts.list(h.bob)
    assert (page.valuation.equity, listed_account.valuation.equity) == (D("10200.00"), D("10200.00"))
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await live_tick(h)
    h.sim.competitions._cache.clear()
    assert await results(h, competition) == {h.bob: (1, D("10230.00"))}
    moved = {"SPY": 0.0, "CCC-USD": 0.2}[benchmark]
    [row] = (await h.sim.competitions.standings(h.alice, competition)).entries
    assert row.excess_return == pytest.approx(0.023 - moved)


@pytest.mark.parametrize("later", [20.0, 90.0])
async def test_the_market_after_the_end_is_in_no_figure_of_a_competition(h: Harness, later: float) -> None:
    """It ends ten minutes after the bell; the day is booked and settled ten minutes later."""
    await coin(h)
    competition = await compete(h, end_at=CLOSE + timedelta(minutes=10))
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(10))
    await h.sim.orders.submit(h.bob, account, market_buy(20, "CCC-USD"))
    h.clock.advance(20)
    for minutes in (0.1, 10.1):
        await live_tick(h)
        h.clock.set(CLOSE + timedelta(minutes=minutes))
    await live_tick(h)
    h.market.set_quote("CCC-USD", later, open=50.0)
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await live_tick(h)
    assert (await seen(h, competition)).state == "finished"
    [row] = (await h.sim.competitions.standings(h.alice, competition)).entries
    assert (row.equity, row.max_drawdown) == (D("10000.00"), 0.0)
    assert {equity for _, equity in await closes(h, account)} == {10_000.0}


async def test_shares_and_benchmark_are_measured_at_the_same_prices_after_a_silence(h: Harness) -> None:
    """The sources fall silent before the end. When they answer again everything costs a tenth more."""
    await listed(h, "SPY", 400.0)
    h.market.set_quote("SPY", 400.0, open=400.0)
    competition = await compete(h, late_join=True, rank_by="excess_return")
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    h.market.frozen, h.market.sources_answer = True, False
    h.clock.set(datetime(2024, 12, 2, 18, 0, 5, tzinfo=UTC))
    await live_tick(h)
    for symbol, price in (("AAA", 110.0), ("SPY", 440.0)):
        h.market.set_quote(symbol, price, open=100.0)
    h.market.frozen, h.market.sources_answer = False, True
    h.clock.advance(3600)
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10500.00"))}
    assert await differences(h, competition) == {h.bob: (1, pytest.approx(-0.05))}


@pytest.mark.parametrize("rank_by", ["return", "excess_return"])
async def test_members_in_cash_are_compared_with_the_closing_price_of_the_benchmark(h: Harness, rank_by: str) -> None:
    """404 was its last trade before the bell, 408 its closing auction. There is nothing else to wait for."""
    await listed(h, "SPY", 400.0)
    h.market.set_quote("SPY", 400.0, open=400.0)
    competition = await compete(h, end_at=CLOSE, late_join=True, rank_by=rank_by)
    await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    h.market.set_quote("SPY", 404.0, open=400.0)
    h.clock.set(CLOSE + timedelta(seconds=5))
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.market.set_quote("SPY", 408.0, open=400.0, ts=CLOSE)
    h.clock.set(CLOSE + SETTLED + timedelta(seconds=5))
    await live_tick(h)
    h.sim.competitions._cache.clear()
    assert (await seen(h, competition)).state == "finished"
    assert await differences(h, competition) == {h.bob: (1, pytest.approx(-0.02))}


async def test_who_joins_after_the_bell_has_no_part_in_the_day_of_the_benchmark(h: Harness) -> None:
    """It loses 3 percent, which is known at the bell already."""
    await listed(h, "SPY", 400.0)
    h.market.set_quote("SPY", 400.0, open=400.0)
    competition = await compete(h, end_at=CLOSE + timedelta(days=4), late_join=True, rank_by="excess_return")
    await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    h.market.set_quote("SPY", 388.0, open=400.0)
    h.clock.set(CLOSE + timedelta(minutes=5))
    await live_tick(h)
    await enter(h, competition, h.alice)
    for minutes in (5, 30):
        h.clock.set(CLOSE + timedelta(minutes=minutes, seconds=15))
        await live_tick(h)
        assert await differences(h, competition) == {h.bob: (1, pytest.approx(0.03)), h.alice: (2, 0.0)}
        h.market.set_bar("SPY", MONDAY, 388.0)


async def test_who_starts_at_night_starts_at_the_opening(h: Harness) -> None:
    """The benchmark closes at 400, opens at 420 and closes at 441: a share bought at night costs 420 as well."""
    await listed(h, "SPY", 390.0)
    h.market.set_quote("SPY", 400.0, open=390.0)
    days = {"start_at": CLOSE + timedelta(minutes=5), "end_at": CLOSE + timedelta(days=4)}
    competition = await compete(h, **days, late_join=True, rank_by="excess_return")
    alice = await enter(h, competition, h.alice)
    h.clock.set(CLOSE + timedelta(minutes=5, seconds=5))
    await live_tick(h)
    bob = await enter(h, competition, h.bob)
    for user, account in ((h.alice, alice), (h.bob, bob)):
        await h.sim.orders.submit(user, account, OrderRequest("SPY", Side.BUY, qty=D(20)))
    h.clock.set(CLOSE + SETTLED + timedelta(minutes=1))
    await live_tick(h)
    h.market.set_bar("SPY", MONDAY, 400.0)
    assert await differences(h, competition) == {h.alice: (1, 0.0), h.bob: (1, 0.0)}
    opening = datetime(2024, 12, 3, 14, 30, tzinfo=UTC)
    h.market.set_quote("SPY", 420.0, open=420.0)
    h.clock.set(opening + timedelta(seconds=5))
    await live_tick(h)
    h.market.set_quote("SPY", 441.0, open=420.0)
    h.clock.set(opening + timedelta(hours=3))
    await live_tick(h)
    in_shares = 20 * 420 / 10_000
    assert await differences(h, competition) == {
        user: (1, pytest.approx(0.05 * in_shares - 0.05)) for user in (h.alice, h.bob)
    }


async def test_silent_sources_are_waited_for_without_a_limit(h: Harness) -> None:
    competition = await compete(h, end_at=CLOSE)
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    h.market.frozen, h.market.sources_answer = True, False
    for hours in (0.01, 0.5, 1, 6, 12):
        h.clock.set(CLOSE + timedelta(hours=hours))
        await live_tick(h)
        assert (await seen(h, competition)).state == "settling"
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    h.clock.advance(60)
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10150.00"))}


async def test_a_server_that_returns_before_the_next_session_uses_the_closing_price(h: Harness) -> None:
    competition = await compete(h, end_at=CLOSE)
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 103.0, open=100.0, ts=CLOSE + timedelta(seconds=38))
    await restart(h, CLOSE + timedelta(hours=9))
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10150.00"))}
