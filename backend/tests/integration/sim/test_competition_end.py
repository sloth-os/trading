"""The end of a live competition in unusual situations: whoever joins or leaves shortly before it, silent sources, a
server that is off or changes the kind of its prices. The same value has to stand on the page of an account, in the list
of accounts and in the standings, and nobody's own situation may change how everybody is ranked."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models.identity import User
from app.db.models.sim import Position
from app.engine.types import OrderRequest, Side
from app.marketdata.types import ActionData
from app.sim import competition_clock, corporate
from app.sim.competition_clock import CompetitionClock
from tests.integration.sim.support import open_account
from tests.integration.sim.test_closing_prices import SETTLED, closes, coin
from tests.integration.sim.test_competitions import (
    MONDAY,
    START,
    buy,
    compete,
    enter,
    live_tick,
    restart,
    results,
    seen,
)
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness, make_user

D = Decimal
FRIDAY, TUESDAY = date(2024, 11, 29), date(2024, 12, 3)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


@dataclass(frozen=True)
class Row:
    rank: int | None
    difference: float | None


async def table(h: Harness, competition: int) -> tuple[str, dict[int, Row]]:
    """What the members are ranked by, and the rank and the difference to the benchmark of each."""
    h.sim.competitions.invalidate()
    standings = await h.sim.competitions.standings(h.alice, competition)
    return standings.ranked_by, {
        row.user_id: Row(row.rank, None if row.excess_return is None else round(row.excess_return, 6))
        for row in standings.entries
    }


async def at(h: Harness, moment: datetime) -> None:
    h.clock.set(moment)
    await live_tick(h)


async def after(h: Harness, seconds: float) -> None:
    h.clock.advance(seconds)
    await live_tick(h)


async def finished(h: Harness, competition: int) -> bool:
    return (await seen(h, competition)).state == "finished"


def only_bars(h: Harness, symbol: str, closing: dict[date, float]) -> None:
    """These daily bars of ``symbol``, and no others."""
    h.market._bars[symbol].clear()
    for day, price in closing.items():
        h.market.set_bar(symbol, day, price)


async def benchmark(h: Harness, price: float) -> None:
    """SPY closed at 400 on Friday and stands at ``price``."""
    await listed(h, "SPY", 400.0)
    h.market.set_quote("SPY", price, open=400.0)


async def with_coins(h: Harness, end_at: datetime = CLOSE, **fields: Any) -> tuple[int, int]:
    """A competition in which bob holds 10 shares bought at 100 and 20 coins bought at 50."""
    await coin(h)
    competition = await compete(h, end_at=end_at, **fields)
    account = await enter(h, competition, h.bob)
    await at(h, START)
    await h.sim.orders.submit(h.bob, account, buy(10))
    await h.sim.orders.submit(h.bob, account, market_buy(20, "CCC-USD"))
    await after(h, 20)
    return competition, account


async def equity(h: Harness, competition: int, account: int) -> Decimal:
    """What bob's account is worth: the same in the standings, on its page and in the list of accounts."""
    h.sim.competitions.invalidate()
    page = await h.sim.accounts.detail(h.bob, account)
    [entry] = [item for item in await h.sim.accounts.list(h.bob, include_closed=True) if item.account.id == account]
    values = {(await results(h, competition))[h.bob][1], page.valuation.equity, entry.valuation.equity}
    assert len(values) == 1, values
    return values.pop()


# ---------------------------------------------------------------------- the same value everywhere


async def test_the_prices_of_the_end_count_while_the_server_offers_another_kind(h: Harness) -> None:
    """The coin stood at 60 at the end. Then an administrator switches to generated prices."""
    competition, account = await with_coins(h)
    h.market.set_quote("CCC-USD", 60.0, open=50.0)
    await at(h, CLOSE + timedelta(seconds=5))
    assert await equity(h, competition, account) == D("10200.00")
    h.market.mode = "synthetic"
    h.clock.advance(60)
    assert await equity(h, competition, account) == D("10200.00")


async def test_a_dividend_of_the_next_session_is_no_gain_for_the_time_until_then(h: Harness) -> None:
    """Ten shares get a dollar each at the close before their ex-date, and the prices contain it until the opening."""
    competition, account = await with_coins(h, end_at=datetime(2024, 12, 6, 21, 0, tzinfo=UTC))
    h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    evening, night, morning = datetime(2024, 12, 2, 21, 20, 5), datetime(2024, 12, 3, 6), datetime(2024, 12, 3, 14, 29)
    for moment in (evening, night, morning):
        await at(h, moment.replace(tzinfo=UTC))
        assert await equity(h, competition, account) == D("10000.00"), moment
    h.market.set_quote("AAA", 99.0, open=99.0)
    await at(h, datetime(2024, 12, 3, 14, 31, tzinfo=UTC))
    assert await equity(h, competition, account) == D("10000.00")
    assert (await h.sim.accounts.detail(h.bob, account)).valuation.cash == D(10_000 - 1_000 - 1_000 + 10)


@pytest.mark.parametrize("off", [False, True])
async def test_an_end_at_the_opening_of_an_ex_date_counts_the_dividend_once(h: Harness, off: bool) -> None:
    """Nobody has traded the share yet when the competition ends: its last price is that of the evening before."""
    opening = datetime(2024, 12, 3, 14, 30, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=opening)
    h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    if off:
        await restart(h, opening + timedelta(seconds=5))
    await at(h, opening + timedelta(seconds=5))
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


@pytest.mark.parametrize("told", ["the evening before", "on the ex-date"])
@pytest.mark.parametrize("hour", [18, 21], ids=["within the session", "at its close"])
async def test_a_dividend_of_the_last_day_counts_whenever_it_is_told(h: Harness, told: str, hour: int) -> None:
    """Ten shares trade a dollar lower on Tuesday, the day of the end. Some sources tell a dividend on its ex-date only,
    and no close of the account comes after that. What is sold on that day is entitled as well."""
    end_at = datetime(2024, 12, 3, hour, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    if told == "the evening before":
        h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 100.0)
    if told == "on the ex-date":
        h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    h.market.set_quote("AAA", 99.0, open=99.0)
    await at(h, datetime(2024, 12, 3, 14, 31, tzinfo=UTC))
    await h.sim.orders.submit(h.bob, account, OrderRequest("AAA", Side.SELL, qty=D(10)))
    await after(h, 20)
    h.market.set_quote("AAA", 99.0, open=99.0, ts=end_at)
    await at(h, end_at + timedelta(seconds=5))
    await at(h, end_at + SETTLED + timedelta(seconds=5))
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


@pytest.mark.parametrize("told", ["the evening before", "on the ex-date"])
@pytest.mark.parametrize("day", [3, 4])
@pytest.mark.parametrize("hour", [18, 21], ids=["within a session", "at a close"])
async def test_a_dividend_counts_once_when_the_share_has_not_traded_since(
    h: Harness, told: str, day: int, hour: int
) -> None:
    """Ten shares get a dollar each on Tuesday. Nobody trades them on that day or later."""
    end_at = datetime(2024, 12, day, hour, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    if told == "the evening before":
        h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 100.0)
    if told == "on the ex-date":
        h.market.add_action("AAA", TUESDAY, "dividend", 1.0)
    noon = datetime(2024, 12, 3, 17, 0, tzinfo=UTC)
    evening = [CLOSE + timedelta(days=1, minutes=minutes) for minutes in (21, 45, 66, 67)]
    for moment in (noon, *evening, noon + timedelta(days=1)):
        if moment < end_at:
            await at(h, moment)
            assert await equity(h, competition, account) == D("10000.00"), moment
    for minutes in (1, 21, 45, 66, 67):  # without a trade its closing price is waited for
        await at(h, end_at + timedelta(minutes=minutes))
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


async def test_the_end_waits_for_a_split_that_is_not_on_the_books_yet(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database is busy in the pass that books the split and would settle the competition. In the next ones it answers."""
    end_at = datetime(2024, 12, 3, 9, 0, 5, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    await h.market.announce_split(ActionData("AAA", TUESDAY, "split", 2.0))
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 50.0)
    h.market.add_action("AAA", TUESDAY, "split", 2.0)
    book_split = corporate.apply_split

    async def busy(*args: Any, **options: Any) -> bool:
        raise OSError("the database is locked")

    monkeypatch.setattr(corporate, "apply_split", busy)
    await at(h, end_at + timedelta(seconds=5))
    assert not await finished(h, competition)
    monkeypatch.setattr(corporate, "apply_split", book_split)
    await after(h, 20)
    await after(h, 20)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


async def test_a_split_that_waits_on_another_account_does_not_hold_up_the_end(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    end_at = datetime(2024, 12, 3, 9, 0, 5, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    outside = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.orders.submit(h.alice, outside, buy(10))
    await after(h, 20)
    await h.market.announce_split(h.market.add_action("AAA", TUESDAY, "split", 2.0))
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 50.0)
    book_split = corporate.apply_split

    async def busy(session: Any, loaded: Any, *args: Any, **options: Any) -> bool:
        if loaded.account.id == outside:
            raise OSError("the database is locked")
        return await book_split(session, loaded, *args, **options)

    monkeypatch.setattr(corporate, "apply_split", busy)
    await at(h, end_at + timedelta(seconds=5))
    await after(h, 5)
    async with h.db.read_session() as session:
        shares = dict((await session.execute(select(Position.account_id, Position.qty))).all())
    assert (shares[outside], shares[account]) == (D(10), D(20))
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


@pytest.mark.parametrize("ratio", [2.0, 0.25])
@pytest.mark.parametrize("off", [False, True])
async def test_a_split_and_a_dividend_that_are_told_on_the_last_day_only(h: Harness, ratio: float, off: bool) -> None:
    """Nobody has asked since the evening before. The sources tell them when the settlement asks: the shares are split
    first, and the dividend is per share of that day. Whoever has sold "all" since then has sold as many as before."""
    end_at = datetime(2024, 12, 3, 18, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at, late_join=True)
    sold = await enter(h, competition, h.alice)
    await h.sim.orders.submit(h.alice, sold, buy(12))
    await after(h, 20)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    split, dividend = ActionData("AAA", TUESDAY, "split", ratio), ActionData("AAA", TUESDAY, "dividend", 1.0)
    h.market.untold["AAA"] = [split, dividend]
    h.market.set_bar("AAA", MONDAY, 100.0 / ratio)
    ex = 100.0 / ratio - 1.0
    h.market.set_quote("AAA", ex, open=ex)
    if off:
        await restart(h, end_at + timedelta(seconds=5))
    else:
        await at(h, end_at - timedelta(hours=1))
        await h.sim.orders.submit(h.alice, sold, OrderRequest("AAA", Side.SELL, qty=D(3)))
        await after(h, 20)
        await at(h, end_at + timedelta(seconds=5))
    assert not await finished(h, competition)
    await after(h, 5)
    await after(h, 5)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")
    assert (await results(h, competition))[h.alice][1] == D("10000.00")


@pytest.mark.parametrize("told_to", ["the settlement", "the live cycle", "nobody"])
async def test_a_price_noted_at_the_end_is_not_that_of_an_old_share(
    h: Harness, monkeypatch: pytest.MonkeyPatch, told_to: str
) -> None:
    """The competition ends with the bell that opens the first day of the new shares. Nobody knows of the split, and the
    last price is that of the evening before. It comes to light while the sources are asked for the last day."""
    monkeypatch.setattr(competition_clock, "_ANSWERS_AT_ONCE", 0.01)
    opening = datetime(2024, 12, 3, 14, 30, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=opening)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 50.0)
    split = ActionData("AAA", TUESDAY, "split", 2.0)
    h.market.untold["AAA"] = [split]
    told, tell = asyncio.Event(), h.market.refresh_actions

    async def slowly(symbol: str, *, since: datetime) -> bool:
        await told.wait()
        return await tell(symbol, since=since)

    if told_to == "the live cycle":  # which books it before the settlement looks again
        h.market.refresh_actions = slowly  # type: ignore[method-assign]
    if told_to == "nobody":  # the word got lost, and the settlement finds what is stored
        h.market._split_listeners.clear()
    await at(h, opening + timedelta(seconds=5))
    assert not await finished(h, competition)
    if told_to == "the live cycle":
        told.set()
        await asyncio.sleep(0.05)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await after(h, 5)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


@pytest.mark.parametrize("ratio", [10.0, 0.1])
@pytest.mark.parametrize("announced", [True, False])
async def test_a_split_after_the_end_changes_nothing_while_the_closing_prices_are_missing(
    h: Harness, ratio: float, announced: bool
) -> None:
    """The sources fall silent before the bell with which the competition ends, and the share splits that night."""
    competition, account = await with_coins(h)
    split = h.market.add_action("AAA", TUESDAY, "split", ratio)
    if announced:
        await h.market.announce_split(split)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE - timedelta(minutes=1))
    h.market.frozen, h.market.sources_answer = True, False
    for moment in (CLOSE, CLOSE + timedelta(hours=5), datetime(2024, 12, 3, 8, 59, tzinfo=UTC)):
        await at(h, moment)
        assert await equity(h, competition, account) == D("10000.00")
    h.clock.set(datetime(2024, 12, 3, 9, 0, 3, tzinfo=UTC))
    if not announced:
        await h.market.announce_split(split)
    assert await equity(h, competition, account) == D("10000.00")  # and before the live cycle has looked at it
    await at(h, h.clock.now + timedelta(seconds=2))
    assert not await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


async def test_the_standings_while_a_split_comes_to_light(h: Harness) -> None:
    """The shares of the members have been read when the first price of the new ones arrives."""
    competition, _ = await with_coins(h, end_at=datetime(2024, 12, 6, 21, 0, tzinfo=UTC))
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.clock.set(datetime(2024, 12, 3, 14, 31, tzinfo=UTC))
    ask, told = h.market.quotes, asyncio.Event()

    async def quotes(symbols: Any, **options: Any) -> Any:
        if not told.is_set():
            told.set()
            await h.market.announce_split(h.market.add_action("AAA", TUESDAY, "split", 2.0))
            h.market.set_quote("AAA", 50.0, open=50.0)
        return await ask(symbols, **options)

    h.market.quotes = quotes  # type: ignore[method-assign]
    h.sim.competitions.invalidate()
    assert (await results(h, competition))[h.bob][1] == D("10000.00")
    assert told.is_set()


async def test_the_settlement_does_not_wait_for_slow_sources_inside_a_tick(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For many shares it takes minutes until all sources have told the dividends of the last day, and the live cycle
    goes on after the settlement only."""
    monkeypatch.setattr(competition_clock, "_ANSWERS_AT_ONCE", 0.01)
    end_at = datetime(2024, 12, 3, 18, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market.untold["AAA"] = [ActionData("AAA", TUESDAY, "dividend", 1.0)]
    h.market.set_quote("AAA", 99.0, open=99.0)
    told, tell = asyncio.Event(), h.market.refresh_actions

    async def slowly(symbol: str, *, since: datetime) -> bool:
        assert since == end_at
        await told.wait()
        return await tell(symbol, since=since)

    h.market.refresh_actions = slowly  # type: ignore[method-assign]
    await at(h, end_at + timedelta(seconds=5))
    assert not await finished(h, competition)
    h.market.set_quote("AAA", 120.0, open=99.0)  # after the end: it counts for nobody
    await after(h, 60)
    assert not await finished(h, competition)
    told.set()
    await asyncio.sleep(0.05)
    await after(h, 5)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


@pytest.mark.parametrize("told", ["before", "at the settlement", "after a silence"])
async def test_a_share_without_a_trade_on_its_ex_date_when_the_competition_ends(h: Harness, told: str) -> None:
    """Its price is that of the evening before and contains the dividend, which the members get as well: it is taken
    out of the price also when the sources tell it only after the price has been noted."""
    end_at = datetime(2024, 12, 3, 18, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    if told == "before":
        h.market.add_action("AAA", TUESDAY, "dividend", 5.0)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("AAA", MONDAY, 100.0)
    if told != "before":
        h.market.untold["AAA"] = [ActionData("AAA", TUESDAY, "dividend", 5.0)]
    if told == "after a silence":
        h.market.actions_unknown.add("AAA")
    await at(h, end_at + timedelta(seconds=5))
    assert await finished(h, competition) == (told != "after a silence")
    assert await equity(h, competition, account) == D("10000.00")
    h.market.actions_unknown.clear()
    await after(h, 60)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10000.00")


async def test_dividends_that_nobody_tells_are_not_waited_for_without_end(h: Harness) -> None:
    end_at = datetime(2024, 12, 3, 18, 0, tzinfo=UTC)
    competition, account = await with_coins(h, end_at=end_at)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_quote("AAA", 101.0, open=101.0)
    h.market.actions_unknown.add("AAA")
    await at(h, end_at + timedelta(seconds=5))
    await after(h, 40 * 60)
    assert not await finished(h, competition)
    await after(h, 6 * 60)
    assert await finished(h, competition)
    assert await equity(h, competition, account) == D("10010.00")


async def test_an_account_that_stands_still_keeps_its_own_prices(h: Harness) -> None:
    """Bob's coins were last valued at 60. Alice buys some at 62, and then the server changes the kind of its prices."""
    await coin(h)
    competition = await compete(h)
    alice, bob = await enter(h, competition, h.alice), await enter(h, competition, h.bob)
    await at(h, START)
    await h.sim.orders.submit(h.bob, bob, market_buy(20, "CCC-USD"))
    await after(h, 20)
    h.market.set_quote("CCC-USD", 60.0, open=50.0)
    await after(h, 3600)
    h.market.set_quote("CCC-USD", 62.0, open=50.0)
    h.clock.advance(60)
    await h.sim.orders.submit(h.alice, alice, market_buy(10, "CCC-USD"))
    await after(h, 20)
    assert await equity(h, competition, bob) == D("10240.00")
    h.market.mode = "synthetic"
    assert await equity(h, competition, bob) == D("10200.00")


async def test_who_has_left_keeps_the_value_of_that_moment(h: Harness) -> None:
    competition, account = await with_coins(h)
    h.market.set_quote("AAA", 110.0, open=100.0)
    await after(h, 20)
    await h.sim.competitions.leave(h.bob, competition)
    assert await equity(h, competition, account) == D("10100.00")
    h.market.set_quote("AAA", 150.0, open=100.0)
    await after(h, 3600)
    assert await equity(h, competition, account) == D("10100.00")


async def test_the_books_of_a_finished_competition_are_closed_for_good(h: Harness) -> None:
    """Later the server runs on generated prices: nothing goes on for this account, so it does not stand still either."""
    competition, account = await with_coins(h)
    await at(h, CLOSE + timedelta(seconds=5))
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    assert await finished(h, competition)
    h.market.set_quote("AAA", 150.0, open=100.0)
    assert await equity(h, competition, account) == D("10000.00")
    h.market.mode = "synthetic"
    detail = await h.sim.accounts.detail(h.bob, account)
    assert detail.still is None
    assert await equity(h, competition, account) == D("10000.00")


async def test_a_day_booked_after_midnight_takes_the_price_of_the_end(h: Harness) -> None:
    """The end is ten minutes after the bell, with the coin at 50. The sources of the share are silent until half past
    midnight, when the coin's own day has closed at 90."""
    competition, account = await with_coins(h, CLOSE + timedelta(minutes=10))
    await at(h, CLOSE + timedelta(seconds=5))
    await at(h, CLOSE + timedelta(minutes=10, seconds=5))
    h.market.closes_after = timedelta(hours=3, minutes=20)
    h.market.set_quote("CCC-USD", 90.0, open=50.0)
    h.market.set_bar("CCC-USD", MONDAY, 90.0)
    await at(h, datetime(2024, 12, 3, 0, 30, tzinfo=UTC))
    assert await finished(h, competition)
    assert {value for _, value in await closes(h, account)} == {10_000.0}
    [row] = (await h.sim.competitions.standings(h.alice, competition)).entries
    assert (row.equity, row.max_drawdown) == (D("10000.00"), 0.0)


async def test_without_a_closing_price_the_last_valuation_counts(h: Harness) -> None:
    """NEW came to the market on the day of the end, was bought at 10 and stood at 14 an hour later. Then the server is
    off until Friday, and the bars that the sources know begin on Tuesday."""
    await h.market.add_instrument("NEW")
    h.market.set_quote("NEW", 10.0, open=10.0)
    competition = await compete(h, settings={"liquidity_guard": False})
    account = await enter(h, competition, h.bob)
    await at(h, START)
    await h.sim.orders.submit(h.bob, account, market_buy(100, "NEW"))
    await after(h, 20)
    h.market.set_quote("NEW", 14.0, open=10.0)
    await after(h, 3600)
    valued = await equity(h, competition, account)
    for day, price in ((date(2024, 12, 3), 20.0), (date(2024, 12, 4), 30.0), (date(2024, 12, 5), 40.0)):
        h.market.set_bar("NEW", day, price)
        h.market.set_bar("AAA", day, 100.0)
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market.set_quote("NEW", 50.0, open=45.0)
    back = datetime(2024, 12, 6, 16, 0, tzinfo=UTC)
    await restart(h, back)
    for minutes in (0, 20, 46):
        await at(h, back + timedelta(minutes=minutes))
    assert await finished(h, competition)
    assert await equity(h, competition, account) == valued
    h.market.set_quote("NEW", 90.0, open=45.0)
    await after(h, 3600)
    assert await equity(h, competition, account) == valued


# ---------------------------------------------------------------------- the comparison with the benchmark


async def two_that_disagree(h: Harness, **fields: Any) -> int:
    """SPY rises from 400 to 440 in the first hour, alice gains 10 percent with it. Bob joins then and gains 2 percent
    until the bell while SPY stands still: ranked by the difference to the benchmark bob is first, by return alice."""
    await benchmark(h, 400.0)
    competition = await compete(h, late_join=True, rank_by="excess_return", **fields)
    alice = await enter(h, competition, h.alice)
    await at(h, START)
    await h.sim.orders.submit(h.alice, alice, buy(50))
    await after(h, 20)
    h.market.set_quote("AAA", 110.0, open=100.0)
    h.market.set_quote("SPY", 440.0, open=400.0)
    await after(h, 3600)
    bob = await enter(h, competition, h.bob)
    await h.sim.orders.submit(h.bob, bob, buy(20))
    await after(h, 20)
    h.market.set_quote("AAA", 120.0, open=100.0)
    await at(h, CLOSE + timedelta(seconds=5))
    await at(h, CLOSE + timedelta(minutes=5))
    return competition


@pytest.mark.parametrize("late", [False, True])
async def test_joining_on_the_last_evening_does_not_change_how_all_are_ranked(h: Harness, late: bool) -> None:
    """Carol joins five minutes after the bell, when the closing price of the benchmark is not known yet."""
    competition = await two_that_disagree(h, end_at=CLOSE + timedelta(minutes=10))
    if late:
        await enter(h, competition, await make_user(h.db, "carol"))
    await at(h, CLOSE + timedelta(minutes=10, seconds=5))
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    assert await finished(h, competition)
    ranked_by, rows = await table(h, competition)
    assert (ranked_by, rows[h.bob].rank) == ("excess_return", 1)


async def test_a_member_without_a_rank_does_not_change_how_the_others_are_ranked(h: Harness) -> None:
    """A rank takes one trade, and Carol cannot make any after the bell of the last day."""
    competition = await two_that_disagree(h, end_at=CLOSE + timedelta(hours=1), min_trades=1)
    carol = await make_user(h.db, "carol")
    await enter(h, competition, carol)
    ranked_by, rows = await table(h, competition)
    assert (ranked_by, rows[h.bob].rank, rows[carol].rank) == ("excess_return", 1, None)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    await at(h, CLOSE + timedelta(hours=1, seconds=5))
    assert await finished(h, competition)
    ranked_by, rows = await table(h, competition)
    assert (ranked_by, rows[h.bob].rank, rows[carol].rank) == ("excess_return", 1, None)


async def test_the_daily_bar_of_the_benchmark_may_come_after_the_end(h: Harness) -> None:
    """Bob joins five minutes after Monday's bell, the competition ends on Tuesday within the session, and the daily bar
    of Monday arrives half an hour after that. The movement of Monday is alice's alone."""
    await benchmark(h, 400.0)
    end = datetime(2024, 12, 3, 16, 0, tzinfo=UTC)
    competition = await compete(h, end_at=end, late_join=True, rank_by="excess_return")
    await enter(h, competition, h.alice)
    await at(h, START)
    h.market.set_quote("SPY", 388.0, open=400.0)
    await at(h, CLOSE + timedelta(minutes=5))
    await enter(h, competition, h.bob)
    h.market.set_quote("SPY", 380.0, open=380.0)
    await at(h, datetime(2024, 12, 3, 14, 30, 5, tzinfo=UTC))
    h.market.set_quote("SPY", 399.0, open=380.0)
    await at(h, end + timedelta(seconds=5))
    assert await finished(h, competition)
    expected = ("excess_return", {h.alice: Row(1, 0.0025), h.bob: Row(2, -0.05)})
    assert await table(h, competition) == expected
    h.market.set_bar("SPY", MONDAY, 388.0)
    await at(h, end + timedelta(minutes=30))
    assert await table(h, competition) == expected


OPENING = datetime(2024, 12, 3, 14, 30, tzinfo=UTC)


@pytest.mark.parametrize("opening", [380.0, 420.0], ids=["a gap down", "a gap up"])
@pytest.mark.parametrize("joined", [timedelta(hours=-17), timedelta(minutes=-5), timedelta(minutes=1)])
async def test_who_joins_with_the_gap_in_view_gains_nothing_by_it(
    h: Harness, joined: timedelta, opening: float
) -> None:
    """The benchmark closes at 400, and everybody can read at night where it will open. Carol joins without a trade: in
    the evening, five minutes before the opening or a minute after it."""
    await benchmark(h, 400.0)
    competition = await compete(h, end_at=CLOSE + timedelta(days=4), late_join=True, rank_by="excess_return")
    await enter(h, competition, h.alice)
    await at(h, START)
    await at(h, CLOSE + SETTLED + timedelta(seconds=5))
    h.market.set_bar("SPY", MONDAY, 400.0)
    if joined > timedelta(0):
        h.market.set_quote("SPY", opening, open=opening)
    await at(h, OPENING + joined)
    carol = await make_user(h.db, "carol")
    await enter(h, competition, carol)
    h.market.set_quote("SPY", opening, open=opening)
    moved = round(1 - opening / 400, 6)
    for minutes in (2, 30):
        await at(h, OPENING + timedelta(minutes=minutes))
        assert await table(h, competition) == (
            "excess_return",
            {h.alice: Row(1 if moved > 0 else 2, moved), carol: Row(2 if moved > 0 else 1, 0.0)},
        )


@pytest.mark.parametrize("old", [timedelta(minutes=1), timedelta(hours=3)])
async def test_joining_while_the_source_of_the_benchmark_is_silent(h: Harness, old: timedelta) -> None:
    """SPY has fallen from 400 to 384 since its last price in memory, and carol has read that elsewhere. She starts with
    the first price after the silence."""
    await benchmark(h, 400.0)
    competition = await compete(h, end_at=CLOSE + timedelta(days=4), late_join=True, rank_by="excess_return")
    await enter(h, competition, h.bob)
    await at(h, START)
    h.market.frozen, h.market.sources_answer = True, False
    await after(h, old.total_seconds())
    carol = await make_user(h.db, "carol")
    await enter(h, competition, carol)
    await after(h, 60)
    assert (await table(h, competition))[1] == {h.bob: Row(1, 0.0), carol: Row(1, 0.0)}
    h.market.set_quote("SPY", 384.0, open=400.0)
    h.market.frozen, h.market.sources_answer = False, True
    await after(h, 60)
    assert await table(h, competition) == ("excess_return", {h.bob: Row(1, 0.04), carol: Row(2, 0.0)})


async def test_joining_while_all_trading_is_interrupted(h: Harness) -> None:
    """SPY has fallen by 7% and rests for a quarter of an hour, as every share does. The source answers with the last trade."""
    await benchmark(h, 400.0)
    competition = await compete(h, end_at=CLOSE + timedelta(days=4), late_join=True, rank_by="excess_return")
    await enter(h, competition, h.bob)
    await at(h, START)
    h.market.set_quote("SPY", 372.0, open=400.0, ts=h.clock.now)
    await after(h, 600)
    carol = await make_user(h.db, "carol")
    await enter(h, competition, carol)
    await after(h, 60)
    assert await table(h, competition) == ("excess_return", {h.bob: Row(1, 0.07), carol: Row(2, 0.0)})
    h.market.set_quote("SPY", 364.0, open=400.0)
    await after(h, 300)
    assert await table(h, competition) == ("excess_return", {h.bob: Row(1, 0.09), carol: Row(2, 0.0)})


async def test_starting_while_the_source_of_the_benchmark_is_silent(h: Harness) -> None:
    """At the start of the competition its last price is a minute old. A minute later the source answers again."""
    await benchmark(h, 360.0)
    only_bars(h, "SPY", {FRIDAY: 400.0})
    competition = await compete(h, late_join=True, rank_by="excess_return")
    await enter(h, competition, h.bob)
    await at(h, START - timedelta(minutes=1))
    await h.market.quotes(["SPY"])
    h.market.frozen, h.market.sources_answer = True, False
    await at(h, START)
    h.market.frozen, h.market.sources_answer = False, True
    await after(h, 60)
    await at(h, START + timedelta(hours=2, seconds=5))
    assert await finished(h, competition)
    assert (await table(h, competition))[1][h.bob].difference == 0.0


async def test_the_start_of_a_benchmark_that_trades_on_weekends(h: Harness) -> None:
    """The benchmark is a coin at 50 on Friday and at 100 since Sunday. The server is off at the start on Monday."""
    await coin(h)
    h.settings.benchmark_symbol = "CCC-USD"
    only_bars(h, "CCC-USD", {FRIDAY: 50.0, date(2024, 11, 30): 100.0, date(2024, 12, 1): 100.0})
    h.market.set_quote("CCC-USD", 100.0, open=100.0)
    competition = await compete(h, end_at=CLOSE - timedelta(hours=1), late_join=True, rank_by="excess_return")
    await enter(h, competition, h.bob)
    await restart(h, START + timedelta(minutes=40))
    h.market.set_quote("CCC-USD", 100.0, open=100.0)
    await live_tick(h)
    await at(h, CLOSE - timedelta(minutes=59))
    assert await finished(h, competition)
    assert (await table(h, competition))[1][h.bob].difference == 0.0


@pytest.mark.parametrize("off", [False, True])
async def test_a_start_at_generated_prices_is_not_compared_with_real_ones(h: Harness, off: bool) -> None:
    """The competition starts while the server still offers generated prices, SPY 5 percent above its generated close.
    Ten minutes later the real ones are there, and bob trades at them: SPY closed at 400 and stands there all day. With
    ``off`` the server does not notice the start before that."""
    await listed(h, "SPY", 400.0)
    h.market.mode = "synthetic"
    only_bars(h, "SPY", {FRIDAY: 200.0})
    h.market.set_quote("SPY", 210.0, open=200.0)
    competition = await compete(h, late_join=True, rank_by="excess_return")
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    if not off:
        await live_tick(h)
    h.market.mode = "live"
    h.market._quotes.clear()
    only_bars(h, "SPY", {FRIDAY: 400.0})
    h.market.set_quote("SPY", 400.0, open=400.0)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.sim.live.prices_changed()
    await after(h, 600)
    await h.sim.orders.submit(h.bob, account, buy(10))
    await at(h, START + timedelta(hours=2, seconds=5))
    assert await finished(h, competition)
    assert (await table(h, competition))[1][h.bob].difference == 0.0


# ---------------------------------------------------------------------- who is still called, who is still there


async def test_no_automation_is_called_once_the_competition_has_ended(h: Harness) -> None:
    called: list[tuple[int, ...]] = []
    stopped: list[str] = []

    class Runner:
        mode = "sync"

        async def on_bar(self, ctx: Any) -> None:
            called.append(ctx.account_ids)

    async def stop(_user_id: int, ref_id: str) -> None:
        stopped.append(ref_id)

    h.sim.automation.register("bot", Runner(), stop=stop)  # type: ignore[arg-type]
    _, account = await with_coins(h)
    await h.sim.automation.claim(account, "bot", 7)
    h.clock.set(CLOSE + timedelta(seconds=5))
    await h.sim.live.tick()
    await h.sim.live.wait_background()
    await h.sim.competitions.clock.sweep()
    assert (called, stopped) == ([], ["7"])


async def test_an_account_deleted_during_the_settlement_is_no_error(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    end = datetime(2024, 12, 2, 18, 0, tzinfo=UTC)
    competition, _ = await with_coins(h, end)
    prices: Callable[..., Awaitable[dict[str, Decimal]]] = CompetitionClock._live_prices

    async def meanwhile(self: CompetitionClock, *args: Any, **kwargs: Any) -> dict[str, Decimal]:
        found = await prices(self, *args, **kwargs)
        async with h.db.write_session() as session:
            await session.delete(await session.get_one(User, h.bob))
        return found

    monkeypatch.setattr(CompetitionClock, "_live_prices", meanwhile)
    with caplog.at_level("ERROR"):
        await at(h, end + timedelta(seconds=5))
    assert caplog.records == []
    assert await finished(h, competition)


@pytest.mark.parametrize("left", ["nobody", "withdrawn", "deleted"])
@pytest.mark.parametrize("symbol", ["SPY", "NONE"])
async def test_a_competition_without_anybody_ends(h: Harness, left: str, symbol: str) -> None:
    """Also when the benchmark does not exist: nothing is left that it could be waited for."""
    await benchmark(h, 400.0)
    h.settings.benchmark_symbol = symbol
    told: list[tuple[int, str]] = []

    async def notify(user_id: int, kind: str, _title: str, _body: str, _ref: int | None) -> None:
        told.append((user_id, kind))

    h.sim.competitions.clock.notify = notify
    competition = await compete(h, end_at=CLOSE, late_join=True, rank_by="excess_return")
    if left != "nobody":
        account = await enter(h, competition, h.bob)
    await at(h, START)
    if left == "withdrawn":
        await h.sim.orders.submit(h.bob, account, buy(10))
        await after(h, 20)
        await h.sim.competitions.leave(h.bob, competition)
    if left == "deleted":
        async with h.db.write_session() as session:
            await session.delete(await session.get_one(User, h.bob))
        h.sim.competitions.invalidate()
    for minutes in (0, 21, 60):
        await at(h, CLOSE + timedelta(minutes=minutes, seconds=5))
    assert await finished(h, competition)
    assert told.count((h.alice, "competition_finished")) == 1
