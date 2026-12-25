"""A share is halted for news at 15:10 UTC, at 100. The news, a takeover, comes at 16:00; from 16:40 on it trades at 160.
All that time the sources go on telling the last trade. What everybody has read by then is no price for a simulated order,
and no beginning of a comparison."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import CALENDAR_24X7
from app.sim.accounts import AccountUpdate
from app.sim.leaderboard import Leaderboard
from tests.integration.sim.support import open_account
from tests.integration.sim.test_live_cycle import LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
HALTED = datetime(2024, 12, 2, 15, 10, tzinfo=UTC)
RESUMED = datetime(2024, 12, 2, 16, 40, tzinfo=UTC)


async def to(h: Harness, moment: datetime) -> None:
    h.clock.set(moment)
    await h.sim.live.tick()


@pytest.fixture(autouse=True)
async def halt(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = timedelta(minutes=20)
    await to(h, HALTED)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=HALTED)
    await to(h, HALTED + timedelta(minutes=50))


async def held(h: Harness, account: int) -> dict[str, Decimal]:
    return {item.symbol: item.qty for item in (await h.sim.accounts.detail(h.alice, account)).positions}


@pytest.mark.parametrize(
    ("fields", "price"),
    [
        ({}, 160),
        ({"type": OrderType.LIMIT, "limit_price": D(120)}, None),
        ({"type": OrderType.STOP, "stop_price": D(100)}, 160),
        ({"type": OrderType.STOP_LIMIT, "stop_price": D(100), "limit_price": D(101)}, None),
        ({"tif": TimeInForce.IOC}, 160),
    ],
    ids=["market", "limit", "stop", "stop-limit", "immediate"],
)
async def test_an_order_waits_for_the_next_trade(h: Harness, fields: dict[str, Any], price: int | None) -> None:
    account = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", Side.BUY, qty=D(10), **fields))
    for minute in (1, 2, 30):
        await to(h, HALTED + timedelta(minutes=50 + minute))
        assert await held(h, account) == {}
    h.market.set_quote("AAA", 160.0, open=100.0)
    await to(h, RESUMED)
    if price is None:
        assert await held(h, account) == {}
    else:
        [position] = (await h.sim.accounts.detail(h.alice, account)).positions
        assert (position.qty, position.avg_cost) == (D(10), D(price))


async def test_the_preview_says_what_the_order_waits_for(h: Harness) -> None:
    account = (await open_account(h, h.alice, LIVE)).account.id

    async def warnings() -> list[str]:
        preview = await h.sim.orders.preview(h.alice, account, market_buy(1))
        assert preview.accepted and preview.executes == "next_quote"
        return preview.warnings

    assert await warnings() == ["The last known trade of AAA was 50 minutes ago: the order waits for the next one."]
    h.market.set_quote("AAA", 160.0, open=100.0)
    await to(h, RESUMED)
    assert await warnings() == []
    # On the next day it opens late.
    h.market.set_quote("AAA", 160.0, open=160.0, ts=datetime(2024, 12, 2, 21, 0, tzinfo=UTC))
    await to(h, datetime(2024, 12, 3, 14, 40, tzinfo=UTC))
    assert await warnings() == ["There is no price of AAA from this session yet: the order waits for the first one."]
    # The last trade is recent, but from before the opening.
    h.market.set_quote("AAA", 160.0, ts=datetime(2024, 12, 4, 14, 29, 40, tzinfo=UTC))
    h.clock.set(datetime(2024, 12, 4, 14, 30, 20, tzinfo=UTC))
    assert await warnings() == ["There is no price of AAA from this session yet: the order waits for the first one."]


@pytest.mark.parametrize("source", ["closing quote", "daily bar", "daily bar on the next morning"])
async def test_a_record_does_not_begin_at_a_price_from_before_the_halt(h: Harness, source: str) -> None:
    """The account was private until the news was out, and the share does not trade again on that day. A daily bar does not
    tell when the last trade of its session was."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.clock.advance(20)
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, account, market_buy(90))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    h.market.set_quote("AAA", 100.0, open=100.0, ts=h.clock.now)
    await to(h, datetime(2024, 12, 2, 18, 0, tzinfo=UTC))
    await h.sim.accounts.update(h.alice, account, AccountUpdate(is_public=True))
    if source != "closing quote":
        h.market.closes_after = None
    days = [date(2024, 12, day) for day in (2, 3, 4, 5, 6, 9, 10)]
    for day in days:
        h.market.set_bar("AAA", day, 100.0 if day == days[0] else 160.0)
        h.clock.set(datetime(day.year, day.month, day.day, 21, 20, 5, tzinfo=UTC))
        if day != days[0]:
            h.market.set_quote("AAA", 160.0, open=160.0)
        elif source.endswith("morning"):
            h.clock.set(datetime(2024, 12, 3, 14, 35, tzinfo=UTC))
            h.market.set_quote("AAA", 160.0, open=160.0)
        assert (await h.sim.live.tick()).session_closed == day
    [entry] = (await Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock).standings("all")).entries
    assert (entry.standing.return_pct, entry.standing.age_sessions) == (0.0, 5)
    assert entry.standing.since_ts == datetime(2024, 12, 3, 21, 0, tzinfo=UTC)


async def test_a_coin_that_hardly_trades_is_dealt_at_bid_and_ask(h: Harness) -> None:
    """Its last trade was a quarter of an hour ago. What its source tells of the order book is of the moment."""
    await h.market.add_instrument("CCC-USD", asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars("CCC-USD", date(2024, 11, 25), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 7)
    last = h.clock.now - timedelta(minutes=15)
    h.market.set_quote("CCC-USD", 50.0, ts=last, bid=49.5, ask=50.5)
    account = (await open_account(h, h.alice, LIVE)).account.id
    order = OrderRequest("CCC-USD", Side.BUY, qty=D(10))
    assert (await h.sim.orders.preview(h.alice, account, order)).warnings == []
    await h.sim.orders.submit(h.alice, account, order)
    h.clock.advance(20)
    await h.sim.live.tick()
    [position] = (await h.sim.accounts.detail(h.alice, account)).positions
    assert (position.qty, position.avg_cost) == (D(10), D("50.5"))
    # Without them nobody knows what it would cost now.
    h.market.set_quote("CCC-USD", 50.0, ts=last)
    h.clock.advance(70)
    [warning] = (await h.sim.orders.preview(h.alice, account, order)).warnings
    assert warning == "The last known trade of CCC-USD was 16 minutes ago: the order waits for the next one."
    await h.sim.orders.submit(h.alice, account, order)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 0
