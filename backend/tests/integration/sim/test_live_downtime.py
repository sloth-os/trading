"""The live world after the server was off: the closes it missed are made up from the stored daily bars."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.sim import CashTransaction, EquitySnapshot
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import ActionData
from app.sim import live as live_module
from app.sim.service import Simulator
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_live_cycle import LIVE, bought, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY = (date(2024, 12, day) for day in range(2, 7))
MISSED = (TUESDAY, WEDNESDAY, THURSDAY)
MONDAY_EVENING = datetime(2024, 12, 2, 21, 5, tzinfo=UTC)
#: Friday, 90 minutes into the session.
BACK = datetime(2024, 12, 6, 16, 0, tzinfo=UTC)


def close_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 21, 0, tzinfo=UTC)


async def restart(h: Harness, at: datetime) -> None:
    """A new process on the same database."""
    await h.sim.stop()
    h.clock.set(at)
    h.market._quotes.clear()
    h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
    await h.sim.start(live_loop=False)


async def tick(h: Harness, seconds: float = 20) -> Any:
    h.clock.advance(seconds)
    return await h.sim.live.tick()


async def held_since_monday(h: Harness, *, kind: str = "cash", shares: int = 10, name: str = "Test") -> int:
    """An account that bought at 100 on Monday."""
    account_id = (await open_account(h, h.alice, LIVE, kind=kind, name=name)).account.id
    await bought(h, account_id, shares)
    return account_id


async def missed_bars(h: Harness, *closes: float) -> None:
    for day, price in zip(MISSED, closes, strict=False):
        h.market.set_bar("AAA", day, price)


async def closing_values(h: Harness, account_id: int) -> dict[date, float]:
    """End-of-day equity by session, without the base snapshot of the account's opening."""
    async with h.db.read_session() as session:
        rows = await session.scalars(
            select(EquitySnapshot)
            .where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind == "eod")
            .order_by(EquitySnapshot.ts)
        )
        return {row.ts.date(): row.equity for row in list(rows)[1:] if row.ts == close_of(row.ts.date())}


async def ledger(h: Harness, account_id: int, *kinds: str) -> list[tuple[str, datetime, Decimal]]:
    async with h.db.read_session() as session:
        rows = await session.scalars(
            select(CashTransaction)
            .where(CashTransaction.account_id == account_id, CashTransaction.kind.in_(kinds))
            .order_by(CashTransaction.id)
        )
        return [(row.kind, row.ts, row.amount) for row in rows]


@pytest.fixture(autouse=True)
async def monday(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    await h.sim.live.tick()


async def test_three_missed_sessions_are_closed_in_order(h: Harness) -> None:
    """Dividend (ex Wednesday) and split (ex Thursday) fall into the gap. Stored bars and dividends are on the
    basis after the split; so are the books when the closes are made up. The dividend is booked at Tuesday's close,
    whose value does not contain it a second time."""
    cash = await held_since_monday(h, name="cash")
    loan = await held_since_monday(h, kind="margin", shares=150, name="margin")
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    assert await closing_values(h, cash) == {MONDAY: 10_000.0}
    lapsing = OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(5), limit_price=D(120))
    order_id = (await h.sim.orders.submit(h.alice, cash, lapsing)).order.id

    h.market.set_bar("AAA", MONDAY, 50.0)
    await missed_bars(h, 50.5, 51.5, 52.0)
    h.market.add_action("AAA", WEDNESDAY, "dividend", 0.25)
    h.market.add_action("AAA", THURSDAY, "split", 2.0)
    h.market.set_quote("AAA", 48.0, open=53.0)
    await restart(h, BACK)
    assert (await h.sim.live.tick()).session_closed == THURSDAY
    for _ in range(2):  # nothing is made up twice
        await tick(h)
    await restart(h, h.clock())
    await tick(h)

    assert await closing_values(h, cash) == {
        MONDAY: 10_000.0,
        TUESDAY: 10_010.0,
        WEDNESDAY: 10_035.0,
        THURSDAY: 10_045.0,
    }
    assert await ledger(h, cash, "dividend") == [("dividend", close_of(TUESDAY), D("5.00"))]
    assert await closing_values(h, loan) == {
        MONDAY: 9_998.89,
        TUESDAY: 10_147.80,
        WEDNESDAY: 10_521.71,
        THURSDAY: 10_670.61,
    }
    assert (await ledger(h, loan, "dividend", "interest"))[1:] == [
        ("dividend", close_of(TUESDAY), D("75.00")),
        ("interest", close_of(TUESDAY), D("-1.09")),
        ("interest", close_of(WEDNESDAY), D("-1.09")),
        ("interest", close_of(THURSDAY), D("-1.10")),
    ]
    order = (await h.sim.orders.detail(h.alice, cash, order_id)).order
    assert (order.status, order.closed_ts) == ("expired", close_of(TUESDAY))
    for account_id in (cash, loan):
        detail = await h.sim.accounts.detail(h.alice, account_id)
        assert detail.account.last_bar_ts is not None and detail.account.last_bar_ts.date() == THURSDAY
        assert not detail.in_margin_call


@pytest.mark.parametrize("restarted", [False, True])
async def test_an_interrupted_catch_up_goes_on_where_it_stopped(
    h: Harness, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    disturbed = await held_since_monday(h, kind="margin", shares=150, name="disturbed")
    other = await held_since_monday(h, kind="margin", shares=150, name="other")
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    waiting = OrderRequest("AAA", Side.SELL, qty=D(1), tif=TimeInForce.GTC)
    for account_id in (disturbed, other):
        await h.sim.orders.submit(h.alice, account_id, waiting)
    await missed_bars(h, 101.0, 102.0, 103.0)
    h.market.set_quote("AAA", 104.0, open=110.0)
    write = live_module.snapshots.write_snapshot

    async def failing(session: AsyncSession, account: Any, valuation: Any, ts: datetime, *args: Any, **kw: Any) -> Any:
        if account.id == disturbed and ts == close_of(WEDNESDAY):
            raise RuntimeError("database is locked")
        return await write(session, account, valuation, ts, *args, **kw)

    await restart(h, BACK)
    with monkeypatch.context() as patch:
        patch.setattr(live_module.snapshots, "write_snapshot", failing)
        assert (await h.sim.live.tick()).fills == 1  # nothing trades on books that lack a close
    assert set(await closing_values(h, disturbed)) == {MONDAY, TUESDAY}
    assert set(await closing_values(h, other)) == {MONDAY, *MISSED}
    if restarted:
        await restart(h, h.clock())
    assert (await tick(h)).fills == 1
    assert await closing_values(h, disturbed) == await closing_values(h, other)
    assert await ledger(h, disturbed, "interest") == await ledger(h, other, "interest")
    assert len(await ledger(h, disturbed, "interest")) == 4
    await assert_books_reconcile(h, disturbed)


async def test_a_waiting_order_fills_at_the_price_after_the_return(h: Harness) -> None:
    """The official open of a session that began while the server was off is a price of the past."""
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    market = OrderRequest("AAA", Side.SELL, qty=D(4), tif=TimeInForce.GTC)
    limit = OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(5), limit_price=D(103), tif=TimeInForce.GTC)
    sold, kept = [(await h.sim.orders.submit(h.alice, account_id, item)).order.id for item in (market, limit)]
    await missed_bars(h, 101.0, 109.0, 104.0)
    h.market.set_quote("AAA", 96.0, open=108.0)
    await restart(h, BACK)
    assert (await h.sim.live.tick()).fills == 1
    detail = await h.sim.orders.detail(h.alice, account_id, sold)
    assert [(fill.price, fill.market_ts) for fill in detail.fills] == [(D(96), BACK)]
    assert (await h.sim.orders.detail(h.alice, account_id, kept)).order.status == "new"


async def test_a_process_that_was_suspended_over_the_open_does_not_trade_at_it(h: Harness) -> None:
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    order_id = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order.id
    h.market.set_quote("AAA", 96.0, open=90.0)
    h.clock.set(datetime(2024, 12, 3, 17, 0, tzinfo=UTC))
    assert (await h.sim.live.tick()).fills == 1
    assert (await h.sim.orders.detail(h.alice, account_id, order_id)).order.avg_fill_price == D(96)


async def test_an_opening_price_that_the_sources_tell_much_later_is_one_of_the_past(h: Harness) -> None:
    """They are silent over the open. Whoever has sent an order can see elsewhere how the day goes, and take it back."""
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    order_id = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order.id
    h.market.frozen, h.market.sources_answer = True, False
    for minute in range(0, 75, 5):
        h.clock.set(datetime(2024, 12, 3, 14, 25, tzinfo=UTC) + timedelta(minutes=minute))
        assert (await h.sim.live.tick()).fills == 0
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_quote("AAA", 96.0, open=90.0)
    assert (await tick(h)).fills == 1
    assert (await h.sim.orders.detail(h.alice, account_id, order_id)).order.avg_fill_price == D(96)


async def test_a_close_that_is_not_known_yet_is_waited_for(h: Harness) -> None:
    account_id = await held_since_monday(h, kind="margin", shares=150)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.SELL, qty=D(1), tif=TimeInForce.GTC))
    await missed_bars(h, 101.0)
    h.market.set_quote("AAA", 104.0, open=104.0)
    await restart(h, BACK)
    assert (await h.sim.live.tick()).fills == 0
    assert set(await closing_values(h, account_id)) == {MONDAY, TUESDAY}
    await missed_bars(h, 101.0, 102.0, 103.0)
    assert (await tick(h)).fills == 1
    assert set(await closing_values(h, account_id)) == {MONDAY, *MISSED}


async def test_a_close_that_stays_unknown_leaves_a_gap_but_stops_nothing(h: Harness) -> None:
    account_id = await held_since_monday(h, kind="margin", shares=150)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.SELL, qty=D(1), tif=TimeInForce.GTC))
    await missed_bars(h, 101.0)
    h.market.set_quote("AAA", 104.0, open=104.0)
    await restart(h, BACK)
    fills = [(await h.sim.live.tick()).fills]
    for _ in range(4):
        fills.append((await tick(h, 300)).fills)
    assert fills == [0, 0, 0, 1, 0]
    assert set(await closing_values(h, account_id)) == {MONDAY, TUESDAY}  # no invented value
    assert [ts for _, ts, _ in await ledger(h, account_id, "interest")][1:] == [close_of(day) for day in MISSED]


async def test_a_day_without_trades_keeps_the_last_price(h: Harness) -> None:
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    h.market.set_bar("AAA", TUESDAY, 101.0)
    h.market.set_bar("AAA", THURSDAY, 103.0)
    await restart(h, BACK)
    await h.sim.live.tick()
    assert await closing_values(h, account_id) == {
        MONDAY: 10_000.0,
        TUESDAY: 10_010.0,
        WEDNESDAY: 10_010.0,
        THURSDAY: 10_030.0,
    }


async def test_a_round_the_clock_holding_is_valued_at_the_bar_of_the_missed_session(h: Harness) -> None:
    """Off from Friday noon to Sunday: Friday's close is Friday's bar, not the price of Sunday."""
    await h.market.add_instrument("BTC-USD", asset_class="crypto", calendar="24x7")
    h.market.set_quote("BTC-USD", 1000.0, open=1000.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 1, "BTC-USD")
    for day in (MONDAY, *MISSED):
        h.clock.set(close_of(day))
        await tick(h, 60)
    h.market.set_bar("BTC-USD", FRIDAY, 1100.0)
    h.market.set_bar("BTC-USD", date(2024, 12, 7), 1300.0)
    h.market.set_quote("BTC-USD", 1500.0, open=1300.0)
    await restart(h, datetime(2024, 12, 8, 12, 0, tzinfo=UTC))
    await h.sim.live.tick()
    values = await closing_values(h, account_id)
    assert (set(values), values[FRIDAY]) == ({MONDAY, *MISSED, FRIDAY}, 10_100.0)


async def test_a_deposit_made_before_the_catch_up_does_not_change_the_past(h: Harness) -> None:
    """Users may be faster than the first tick after the start."""
    account_id = await held_since_monday(h, kind="margin", shares=150)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await missed_bars(h, 100.0, 100.0, 100.0)
    await restart(h, BACK)
    await h.sim.accounts.deposit(h.alice, account_id, D(50_000))
    await tick(h)
    values = await closing_values(h, account_id)
    assert [values[day] for day in MISSED] == [9_997.78, 9_996.67, 9_995.56]
    assert [amount for _, _, amount in await ledger(h, account_id, "interest")] == [D("-1.11")] * 4
    h.clock.set(datetime(2024, 12, 6, 21, 5, tzinfo=UTC))
    await h.sim.live.tick()
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert report.metrics.periods == 5
    assert report.metrics.total_return == pytest.approx(-0.000444, abs=1e-6)  # the interest, not the deposit
    await assert_books_reconcile(h, account_id)


async def test_a_fall_that_was_over_before_the_return_is_no_margin_call(h: Harness) -> None:
    account_id = await held_since_monday(h, kind="margin", shares=150)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await missed_bars(h, 40.0, 40.0, 95.0)
    h.market.set_quote("AAA", 99.0, open=95.0)
    await restart(h, BACK)
    await h.sim.live.tick()
    assert (await closing_values(h, account_id))[WEDNESDAY] == pytest.approx(995, abs=5)
    assert h.notices == [] and not (await h.sim.accounts.detail(h.alice, account_id)).in_margin_call


async def test_a_margin_call_found_at_the_return_gives_the_owner_an_hour(h: Harness) -> None:
    account_id = await held_since_monday(h, kind="margin", shares=150)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await missed_bars(h, 95.0, 60.0, 41.0)
    h.market.set_quote("AAA", 40.0, open=41.0)
    await restart(h, BACK)
    await h.sim.live.tick()
    account = (await h.sim.accounts.detail(h.alice, account_id)).account
    assert account.margin_call_since_ts == BACK
    await tick(h, 1800)
    assert (await h.sim.orders.list(h.alice, account_id, status="open"))[0] == []
    await tick(h, 1800)
    assert [row.source for row in (await h.sim.orders.list(h.alice, account_id, status="open"))[0]] == ["system"]


async def test_a_short_interruption_over_the_open_keeps_the_official_open(h: Harness) -> None:
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    order_id = (await h.sim.orders.submit(h.alice, account_id, market_buy(1))).order.id
    h.market.set_quote("AAA", 96.0, open=90.0)
    await restart(h, datetime(2024, 12, 3, 14, 32, tzinfo=UTC))
    assert (await h.sim.live.tick()).fills == 1
    assert (await h.sim.orders.detail(h.alice, account_id, order_id)).order.avg_fill_price == D(90)


async def test_a_split_revealed_by_the_missed_bars_is_booked_before_anything_is_valued(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bars come back on a new basis; no source reports the split as such."""
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    await missed_bars(h, 50.5, 51.0, 51.5)
    h.market.set_quote("AAA", 52.0, open=52.0)
    await restart(h, BACK)
    load = h.market.bars
    announced = False

    async def revealing(symbol: str, **kwargs: Any) -> Any:
        nonlocal announced
        if kwargs.get("start") is not None and not announced:
            announced = True
            await h.market.announce_split(ActionData(symbol, THURSDAY, "split", 2.0))
        return await load(symbol, **kwargs)

    monkeypatch.setattr(h.market, "bars", revealing)
    assert (await h.sim.live.tick()).splits == 1
    values = await closing_values(h, account_id)
    assert [values[day] for day in MISSED] == [10_010.0, 10_020.0, 10_030.0]
