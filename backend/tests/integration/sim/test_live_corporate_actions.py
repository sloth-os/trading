"""Splits and dividends in the live world: when they apply, to what, and exactly once."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ServiceUnavailable
from app.db.models.sim import EquitySnapshot
from app.db.models.sim import Order as OrderRow
from app.engine.types import BracketLeg, OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import CALENDAR_24X7, ActionData, InstrumentRef
from app.sim import corporate
from app.sim import live as live_module
from app.sim.orders import OrderReplace
from app.sim.service import Simulator
from tests.integration.sim.support import open_account
from tests.integration.sim.test_competitions import compete, enter
from tests.integration.sim.test_live_cycle import LIVE, bought, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
EX_DATE = date(2024, 12, 3)  # the session after the one in progress
CLOSED = datetime(2024, 12, 2, 21, 5, tzinfo=UTC)
EVENING = datetime(2024, 12, 3, 1, 0, tzinfo=UTC)
PRE_MARKET = datetime(2024, 12, 3, 9, 1, tzinfo=UTC)
NEXT_OPEN = datetime(2024, 12, 3, 14, 31, tzinfo=UTC)
NEXT_CLOSED = datetime(2024, 12, 3, 21, 5, tzinfo=UTC)


async def holding(h: Harness, account_id: int, symbol: str = "AAA") -> Decimal:
    detail = await h.sim.accounts.detail(h.alice, account_id)
    return next((item.qty for item in detail.positions if item.symbol == symbol), D(0))


async def closes(h: Harness, account_id: int) -> list[float]:
    async with h.db.read_session() as session:
        rows = await session.scalars(
            select(EquitySnapshot.equity)
            .where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind == "eod")
            .order_by(EquitySnapshot.ts)
        )
        return list(rows)


@pytest.mark.parametrize(("ratio", "price"), [(2.0, 50.0), (0.1, 1000.0)])
async def test_a_split_waits_for_its_ex_date(h: Harness, ratio: float, price: float) -> None:
    """The close before the ex-date is still on the old basis: neither the end-of-day value nor the margin
    test may see the new quantity at the old price."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.add_action("AAA", EX_DATE, "split", ratio)
    account_id = (await open_account(h, h.alice, LIVE, kind="margin")).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 150)

    h.clock.set(CLOSED)
    assert (await h.sim.live.tick()).session_closed is not None
    assert (await closes(h, account_id))[-1] == 9_998.89  # one day of interest on the loan of 5,000
    assert await holding(h, account_id) == D(150)
    assert not (await h.sim.accounts.detail(h.alice, account_id)).in_margin_call

    h.clock.set(PRE_MARKET)
    assert (await h.sim.live.tick()).splits == 1
    assert await holding(h, account_id) == D(150) * D(str(ratio))
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", price, open=price)
    assert (await h.sim.live.tick()).splits == 0
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert not detail.in_margin_call
    assert detail.valuation.equity == D("9998.89")
    h.clock.set(NEXT_CLOSED)
    assert (await h.sim.live.tick()).splits == 0
    assert (await closes(h, account_id))[-1] == pytest.approx(9_998.89 - 1.11)


async def test_an_order_placed_the_evening_before_a_split_is_adjusted(h: Harness) -> None:
    await listed(h)
    h.market.add_action("AAA", EX_DATE, "split", 2.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 10)
    h.clock.set(CLOSED)
    await h.sim.live.tick()

    h.clock.set(EVENING)
    stop = OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D(90), tif=TimeInForce.GTC)
    order_id = (await h.sim.orders.submit(h.alice, account_id, stop)).order.id
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    assert (await h.sim.live.tick()).fills == 0  # on the old basis the stop would have been hit
    order = (await h.sim.orders.detail(h.alice, account_id, order_id)).order
    assert (order.status, order.qty, order.stop_price) == ("new", D(20), D(45))


async def test_a_split_noticed_late_leaves_the_trades_of_its_ex_date_alone(h: Harness) -> None:
    """A source may report a split only after its ex-date. Whoever traded that day keeps the split on the
    shares held before; the shares bought that day are on the new basis already."""
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 10)
    h.clock.set(CLOSED)
    await h.sim.live.tick()
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await bought(h, account_id, 4)
    resting = OrderRequest("AAA", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D(40), tif=TimeInForce.GTC)
    order_id = (await h.sim.orders.submit(h.alice, account_id, resting)).order.id

    h.clock.advance(5)
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).splits == 1
    assert await holding(h, account_id) == D(24)
    order = (await h.sim.orders.detail(h.alice, account_id, order_id)).order
    assert (order.qty, order.limit_price) == (D(1), D(40))


async def test_a_waiting_leg_keeps_the_price_it_was_given_on_the_ex_date(h: Harness) -> None:
    """The entry and the other leg are from the evening before; only what was changed is a price of the new basis."""
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.live.tick()
    h.clock.set(CLOSED)
    await h.sim.live.tick()
    entry = OrderRequest(
        "AAA",
        Side.BUY,
        OrderType.LIMIT,
        qty=D(10),
        limit_price=D(80),
        tif=TimeInForce.GTC,
        stop_loss=BracketLeg(price=D(70)),
        take_profit=BracketLeg(price=D(130)),
    )
    placed = await h.sim.orders.submit(h.alice, account_id, entry)
    stop, target = (next(leg for leg in placed.legs if leg.type == kind) for kind in ("stop", "limit"))

    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await h.sim.orders.replace(h.alice, account_id, stop.id, OrderReplace(stop_price=D(36)))
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).splits == 1

    async def order(order_id: int) -> OrderRow:
        return (await h.sim.orders.detail(h.alice, account_id, order_id)).order

    parent = await order(placed.order.id)
    assert (parent.status, parent.qty, parent.limit_price) == ("new", D(20), D(40))
    assert (await order(stop.id)).stop_price == D(36)
    assert (await order(target.id)).limit_price == D(65)


async def test_a_split_noticed_after_everything_was_sold_restores_the_missing_shares(h: Harness) -> None:
    """The old number of shares was sold at the price of the new basis: that was only half of the holding."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    day_trader = (await open_account(h, h.alice, LIVE, name="flat before and after")).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 10)
    h.clock.set(CLOSED)
    await h.sim.live.tick()
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await bought(h, day_trader, 3)
    for item in (account_id, day_trader):
        await h.sim.orders.close_position(h.alice, item, "AAA")
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 2

    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(10), D("10000.00"))
    assert await holding(h, day_trader) == D(0)
    trips = await h.sim.orders.trades(h.alice, account_id)
    assert [(trip.qty, trip.is_open) for trip in trips] == [(D(20), True)]


async def test_a_split_survives_a_failing_write(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 10)
    h.clock.set(PRE_MARKET)

    async def failing(session: AsyncSession, account_id: int, **kwargs: Any) -> Any:
        raise RuntimeError("disk full")

    monkeypatch.setattr(live_module, "load_state", failing)
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    await h.sim.live.tick()
    monkeypatch.undo()
    h.clock.advance(20)
    await h.sim.live.tick()
    assert await holding(h, account_id) == D(20)


async def test_a_dividend_published_late_is_paid_once_to_the_holders_of_the_ex_date(h: Harness) -> None:
    """The generated market and the sources for NYSE listings report a dividend on its ex-date at the
    earliest, long after the close at which the position was entitled to it."""
    await listed(h)
    keeps = (await open_account(h, h.alice, LIVE, name="keeps")).account.id
    sells = (await open_account(h, h.alice, LIVE, name="sells")).account.id
    late = (await open_account(h, h.alice, LIVE, name="buys on the ex-date")).account.id
    await h.sim.live.tick()
    await bought(h, keeps, 10)
    await bought(h, sells, 10)
    h.clock.set(CLOSED)
    await h.sim.live.tick()

    h.clock.set(NEXT_OPEN)
    h.market.add_action("AAA", EX_DATE, "dividend", 0.5)
    await h.sim.orders.close_position(h.alice, sells, "AAA")
    await h.sim.orders.submit(h.alice, keeps, market_buy(5))
    await h.sim.orders.submit(h.alice, late, market_buy(10))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 3
    for close in (NEXT_CLOSED, datetime(2024, 12, 4, 21, 5, tzinfo=UTC)):
        h.clock.set(close)
        await h.sim.live.tick()
    paid = {}
    for account_id in (keeps, sells, late):
        rows, _ = await h.sim.orders.ledger(h.alice, account_id, kind="dividend")
        paid[account_id] = [row.amount for row in rows]
    assert paid == {keeps: [D("5.00")], sells: [D("5.00")], late: []}


async def test_a_holding_without_a_quote_is_valued_at_its_last_close(h: Harness) -> None:
    """Valued at cost instead, a position that has gained would look like a margin call."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    account_id = (await open_account(h, h.alice, LIVE, kind="margin", settings={"allow_short": True})).account.id
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.SELL, qty=D(100)))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 1
    h.market.set_bar("AAA", date(2024, 12, 2), 60.0)
    h.clock.set(NEXT_OPEN)
    h.market._quotes.clear()
    h.market._upstream.clear()  # a restart while the source is unreachable: only stored closes are known
    assert (await h.sim.live.tick()).snapshots == 1
    async with h.db.read_session() as session:
        equity = await session.scalar(
            select(EquitySnapshot.equity).where(EquitySnapshot.kind == "intraday").order_by(EquitySnapshot.ts.desc())
        )
    assert equity == pytest.approx(14_000, abs=5)


@pytest.mark.parametrize(("ratio", "after"), [(2.0, 14), (1.5, 10)])
async def test_a_trade_across_a_split_is_one_round_trip(h: Harness, ratio: float, after: int) -> None:
    """Seven shares become fourteen, or ten and cash for half a share; selling them ends the trade."""
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE, settings={"allow_fractional": False})).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 7)
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", ratio))
    h.clock.set(PRE_MARKET)
    assert (await h.sim.live.tick()).splits == 1
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 100 / ratio, open=100 / ratio)
    await h.sim.orders.close_position(h.alice, account_id, "AAA")
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1

    trips = await h.sim.orders.trades(h.alice, account_id)
    assert [(trip.direction, trip.is_open) for trip in trips] == [("long", False)]
    assert float(trips[0].qty) == 7 * ratio
    assert float(trips[0].entry_price) == pytest.approx(100 / ratio, rel=1e-3)
    assert await holding(h, account_id) == D(0)
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert (report.trades.closed, report.trades.open) == (1, 0)


async def test_a_split_that_cannot_be_applied_does_not_stop_the_market(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the instrument of a due split cannot be resolved, everybody else keeps trading; the split
    follows as soon as it can."""
    await listed(h)
    await h.market.add_instrument("BBB")
    h.market.set_quote("BBB", 20.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 10)
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    await h.sim.live.tick()  # remembered for the ex-date
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    h.market.set_quote("BBB", 20.0, open=20.0)

    resolve = h.market.resolve

    async def unavailable(symbol: str) -> InstrumentRef:
        if symbol == "AAA":
            raise ServiceUnavailable("No source answers.")
        return await resolve(symbol)

    await h.sim.orders.submit(h.alice, account_id, market_buy(1, "BBB"))
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))  # also announced again
    h.clock.advance(20)
    with monkeypatch.context() as patch:
        patch.setattr(h.market, "resolve", unavailable)
        report = await h.sim.live.tick()
        assert (report.fills, report.splits) == (1, 0)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).splits == 1
    assert await holding(h, account_id) == D(20)


@pytest.mark.parametrize("restarted", [False, True])
async def test_the_previous_close_is_restated_on_the_morning_of_a_split(h: Harness, restarted: bool) -> None:
    """Until the first trade of the ex-date the quote is the old close while the books carry the split. The
    account keeps its value, so a deposit at that moment cannot turn a doubled value into a return."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.add_action("AAA", EX_DATE, "split", 2.0)
    account_id = (await open_account(h, h.alice, LIVE, kind="margin")).account.id
    await h.sim.live.tick()
    await bought(h, account_id, 100)
    h.clock.set(CLOSED)
    await h.sim.live.tick()
    h.clock.set(PRE_MARKET)
    h.market.set_quote("AAA", 100.0, ts=datetime(2024, 12, 2, 21, 0, tzinfo=UTC))
    assert (await h.sim.live.tick()).splits == 1
    if restarted:
        h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
        await h.sim.start(live_loop=False)
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert (detail.positions[0].qty, detail.valuation.equity) == (D(200), D("10000.00"))

    await h.sim.accounts.deposit(h.alice, account_id, D(1_000_000))
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    await h.sim.live.tick()
    h.clock.set(NEXT_CLOSED)
    await h.sim.live.tick()
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert (report.metrics.total_return, report.end_equity) == (0.0, 1_010_000.0)


async def test_nothing_trades_on_books_that_lack_a_due_split(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The split cannot be booked on one account at first: its stop must not see the price of the new basis,
    while the account that has the split trades on."""
    await listed(h)
    stuck = (await open_account(h, h.alice, LIVE, name="stuck")).account.id
    other = (await open_account(h, h.alice, LIVE, name="other")).account.id
    await h.sim.live.tick()
    for account_id in (stuck, other):
        await bought(h, account_id, 10)
    stop = OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D(90), tif=TimeInForce.GTC)
    order_id = (await h.sim.orders.submit(h.alice, stuck, stop)).order.id
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 2.0))
    h.clock.set(CLOSED)
    await h.sim.live.tick()
    await h.sim.orders.submit(h.alice, other, market_buy(1))
    h.clock.set(NEXT_OPEN)
    h.market.set_quote("AAA", 50.0, open=50.0)
    book_split = corporate.apply_split

    async def failing(session: AsyncSession, loaded: Any, *args: Any, **kwargs: Any) -> bool:
        if loaded.account.id == stuck:
            raise RuntimeError("database is locked")
        return await book_split(session, loaded, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(corporate, "apply_split", failing)
        report = await h.sim.live.tick()
    assert (report.splits, report.fills, report.snapshots) == (1, 1, 1)
    assert await holding(h, other) == D(22)  # the waiting order for one old share bought two
    h.clock.advance(20)
    report = await h.sim.live.tick()
    assert (report.splits, report.fills) == (1, 0)
    order = (await h.sim.orders.detail(h.alice, stuck, order_id)).order
    assert (order.status, order.qty, order.stop_price) == ("new", D(20), D(45))


@pytest.mark.parametrize("whole", [False, True], ids=["fractions", "whole shares"])
async def test_a_split_that_waits_on_an_account_changes_no_value(h: Harness, whole: bool) -> None:
    """3 for 2 on five shares leaves half a share to be paid out at the last close, and from the closing bell until
    8 o'clock in New York nobody tells that. Until the split is booked the account holds the old shares."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    settings = {"allow_fractional": not whole}
    end = CLOSED + timedelta(days=4)
    start = h.clock.now + timedelta(seconds=10)
    competition = await compete(h, start_at=start, end_at=end, starting_cash=D(1000), settings=settings)
    accounts = [
        await enter(h, competition, h.alice),
        (await open_account(h, h.alice, LIVE, cash="1000", settings=settings)).account.id,
    ]
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 1.5))
    h.clock.advance(20)
    await h.sim.live.tick()
    for account in accounts:
        await h.sim.orders.submit(h.alice, account, market_buy(5))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 2

    async def values() -> set[Decimal]:
        h.sim.competitions.invalidate()
        [entry] = (await h.sim.competitions.standings(h.alice, competition)).entries
        rows = await h.sim.accounts.list(h.alice)
        details = [await h.sim.accounts.detail(h.alice, account) for account in accounts]
        return {round(item.valuation.equity, 1) for item in (*rows, *details)} | {round(entry.equity, 1)}

    h.market.frozen, h.market.sources_answer = True, False
    for moment in (CLOSED, EVENING, PRE_MARKET, PRE_MARKET + timedelta(minutes=5)):
        h.clock.set(moment)
        await h.sim.live.tick()
        assert await values() == {D(1000)}
    assert {await holding(h, account) for account in accounts} == {D(5) if whole else D("7.5")}
    await h.sim.accounts.deposit(h.alice, accounts[1], D(9000))
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_bar("AAA", EX_DATE - timedelta(days=1), 100.0 / 1.5)
    price, bell = 100.0 / 1.5, datetime(2024, 12, 3, 21, 0, tzinfo=UTC)
    h.market.set_quote("AAA", price, open=price, ts=CLOSED)
    for moment in (datetime(2024, 12, 3, 13, 0, tzinfo=UTC), NEXT_OPEN, bell + timedelta(minutes=21)):
        h.clock.set(moment)
        if moment >= NEXT_OPEN:
            h.market.set_quote("AAA", price, open=price, ts=min(moment, bell))
        await h.sim.live.tick()
    assert {await holding(h, account) for account in accounts} == {D(7) if whole else D("7.5")}
    assert await values() == {D(1000), D(10_000)}
    result = (await h.sim.accounts.performance(h.alice, accounts[1])).metrics.total_return
    assert result == pytest.approx(0.0, abs=1e-6)


async def test_no_money_comes_from_a_split_that_waits(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """1 for 10 on 995 shares at 10 in a margin account. The sources of shares are silent, that of the coins is not: what
    can be bought in the meantime depends on 995 shares at 10, not at 100."""
    await listed(h)
    await h.market.add_instrument("CCC-USD", asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars("CCC-USD", date(2024, 11, 25), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 7)
    h.market.set_quote("AAA", 10.0, open=10.0)
    h.market.set_quote("CCC-USD", 50.0, open=50.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    settings = {"allow_fractional": False}
    account = (await open_account(h, h.alice, LIVE, cash="10000", kind="margin", settings=settings)).account.id
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", 0.1))
    await h.sim.orders.submit(h.alice, account, market_buy(995))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    observe = h.market._observe
    monkeypatch.setattr(h.market, "answering", lambda symbol=None: symbol == "CCC-USD")
    monkeypatch.setattr(h.market, "_observe", lambda symbol: observe(symbol) if symbol == "CCC-USD" else None)
    for moment in (CLOSED + timedelta(minutes=16), PRE_MARKET, PRE_MARKET + timedelta(minutes=5)):
        h.clock.set(moment)
        await h.sim.live.tick()
        value = (await h.sim.accounts.detail(h.alice, account)).valuation
        assert (value.equity, value.buying_power) == (D(10_000), D(10_050))

    coins = OrderRequest("CCC-USD", Side.BUY, qty=D(150))
    order = await h.sim.orders.submit(h.alice, account, coins)
    # Accepted before the split came, and filled when it waits.
    async with h.db.write_session() as session:
        row = await session.get(OrderRow, order.order.id)
        assert row is not None
        row.qty = D(1500)
    h.clock.advance(20)
    await h.sim.live.tick()
    value = (await h.sim.accounts.detail(h.alice, account)).valuation
    assert value.cash > D(-11_000) and value.equity == D(10_000)
