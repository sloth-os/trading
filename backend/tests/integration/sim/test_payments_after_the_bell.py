"""Money that an owner pays in or out between the bell and the booking of the settled closing prices."""

from __future__ import annotations

import contextlib
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.db.models.sim import Account, CashTransaction, Position, World
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import CALENDAR_24X7
from app.sim.accounts import AccountUpdate
from app.sim.leaderboard import Leaderboard
from app.sim.service import Simulator
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
COIN = "CCC-USD"
SESSION = datetime(2024, 12, 2, 16, 0, tzinfo=UTC)
SETTLED = timedelta(minutes=20)
MOMENT = timedelta(seconds=5)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    """Shares at 100 and a coin at 50; closing prices are known twenty minutes after the bell."""
    for symbol in ("AAA", "BBB"):
        await listed(h, symbol)
        h.market.set_bars(symbol, date(2024, 11, 25), [(100.0, 100.0, 100.0, 100.0, 1e9)] * 4)
        h.market.set_quote(symbol, 100.0, open=100.0)
    await h.market.add_instrument(COIN, asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars(COIN, date(2024, 11, 25), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 7)
    h.market.set_quote(COIN, 50.0, open=50.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


async def tick(h: Harness, at: datetime | None = None) -> None:
    if at is not None:
        h.clock.set(at)
    await h.sim.live.tick()


async def traded(h: Harness, account: int, request: OrderRequest) -> None:
    await h.sim.orders.submit(h.alice, account, request)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1


async def total_return(h: Harness, account: int) -> float:
    return (await h.sim.accounts.performance(h.alice, account)).metrics.total_return


async def quiet_days(h: Harness, coin: float) -> None:
    """The rest of the week and Monday, at prices that do not move."""
    for day in (3, 4, 5, 6, 9):
        for symbol, price in (("AAA", 100.0), (COIN, coin)):
            h.market.set_quote(symbol, price, open=price)
        h.clock.set(datetime(2024, 12, day, 21, 20, 5, tzinfo=UTC))
        assert (await h.sim.live.tick()).session_closed == date(2024, 12, day)


@pytest.mark.parametrize(("coin", "earned"), [(50.5, 0.009), (49.5, -0.009)])
async def test_money_that_comes_after_the_bell_earns_only_from_then_on(h: Harness, coin: float, earned: float) -> None:
    """A million paid into an account of a thousand dollars earns 0.9 percent with coins before the day is booked."""
    account = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await h.sim.accounts.update(h.alice, account, AccountUpdate(is_public=True))
    await traded(h, account, market_buy(1))
    await tick(h, CLOSE + timedelta(minutes=5))
    await h.sim.accounts.deposit(h.alice, account, D(1_000_000))
    await traded(h, account, market_buy(18_000, COIN))
    h.market.set_quote(COIN, coin, open=50.0)
    await tick(h, CLOSE + SETTLED + MOMENT)
    assert await total_return(h, account) == pytest.approx(earned, abs=1e-4)
    await quiet_days(h, coin)
    assert await total_return(h, account) == pytest.approx(earned, abs=1e-4)
    board = await Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock).standings("all")
    assert [entry.standing.return_pct for entry in board.entries] == [pytest.approx(earned, abs=1e-4)]
    await assert_books_reconcile(h, account)


@pytest.mark.parametrize("paid", [9_000, -400])
async def test_the_closing_auction_counts_on_the_money_of_the_session(h: Harness, paid: int) -> None:
    """Five shares gain a dollar each in the auction, on 1,000 dollars: that becomes known after the payment."""
    account = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await traded(h, account, market_buy(5))
    await tick(h, CLOSE + timedelta(minutes=5))
    pay = h.sim.accounts.deposit if paid > 0 else h.sim.accounts.withdraw
    await pay(h.alice, account, D(abs(paid)))
    h.market.set_quote("AAA", 101.0, open=100.0)
    await tick(h, CLOSE + SETTLED + MOMENT)
    assert await total_return(h, account) == pytest.approx(0.005)


async def test_the_value_of_a_day_is_that_at_the_bell_however_late_it_is_booked(h: Harness) -> None:
    """The sources are silent all evening. The owner pays money in at one o'clock UTC on the next day."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    await traded(h, account, market_buy(10))
    h.market.frozen, h.market.sources_answer = True, False
    await tick(h, CLOSE + timedelta(hours=4))
    await h.sim.accounts.deposit(h.alice, account, D(5_000))
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_quote("AAA", 101.0, open=100.0)
    await tick(h, CLOSE + timedelta(hours=5))
    values = await h.sim.accounts.equity(h.alice, account)
    assert [(point.ts, point.equity) for point in values[1:]] == [(CLOSE, 10_010.0)]
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.equity == D(15_010)
    assert await total_return(h, account) == pytest.approx(0.001)


async def test_a_withdrawal_after_the_bell_scales_a_former_equity(h: Harness) -> None:
    """What the drawdown stop of an agent asks for, before and after the booking."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    await traded(h, account, market_buy(10))
    seen = CLOSE + timedelta(minutes=5)
    await tick(h, seen)
    h.clock.set(CLOSE + timedelta(minutes=10))
    await h.sim.accounts.withdraw(h.alice, account, D(5_000))
    for moment in (CLOSE + timedelta(minutes=11), CLOSE + SETTLED + MOMENT):
        await tick(h, moment)
        flows = await h.sim.accounts.flows_since(h.alice, account, seen)
        assert flows is not None and flows.scale == pytest.approx(0.5)


async def evening(h: Harness, seed: int) -> int:
    """An afternoon, an evening on which the owner pays, withdraws and trades coins, and the next day."""
    rng = random.Random(seed)
    kind = "margin" if rng.random() < 0.6 else "cash"
    account = (await open_account(h, h.alice, LIVE, kind=kind)).account.id

    async def order(side: Side, symbol: str, qty: int, **fields: Any) -> None:
        with contextlib.suppress(AppError):  # an order that the account cannot pay
            request = OrderRequest(symbol, side, fields.pop("type", OrderType.MARKET), qty=D(qty), **fields)
            await h.sim.orders.submit(h.alice, account, request)

    await tick(h, SESSION)
    await order(Side.BUY, "AAA", rng.choice([1, 20, 60, 150]))
    if kind == "margin" and rng.random() < 0.4:
        await order(Side.SELL, "BBB", rng.choice([10, 50]))
    if rng.random() < 0.6:
        await order(Side.BUY, COIN, rng.choice([10, 60, 100]))
    await tick(h, SESSION + timedelta(seconds=20))
    if rng.random() < 0.3:
        await order(Side.BUY, "AAA", 1, type=OrderType.LIMIT, limit_price=D(50), tif=TimeInForce.DAY)
    await tick(h, CLOSE + MOMENT)
    price = 50.0
    for minute in (3, 6, 9, 12, 15, 18):
        await tick(h, CLOSE + timedelta(minutes=minute))
        what = rng.random()
        if what < 0.2:
            await h.sim.accounts.deposit(h.alice, account, D(rng.choice([100, 5_000, 200_000])))
        elif what < 0.35:
            with contextlib.suppress(AppError):
                await h.sim.accounts.withdraw(h.alice, account, D(rng.choice([100, 2_000])))
        elif what < 0.6:
            await order(rng.choice([Side.BUY, Side.SELL]), COIN, rng.choice([5, 40, 1_000]))
        price = round(price * (1 + rng.uniform(-0.03, 0.03)), 2)
        h.market.set_quote(COIN, price, open=50.0)
        await tick(h, CLOSE + timedelta(minutes=minute, seconds=20))
    for minutes in (20, 25):
        await tick(h, CLOSE + timedelta(minutes=minutes) + MOMENT)
    for moment in (datetime(2024, 12, 3, 15, 0, tzinfo=UTC), datetime(2024, 12, 3, 21, 25, 5, tzinfo=UTC)):
        await tick(h, moment)
    return account


async def outcome(h: Harness, account: int) -> dict[str, Any]:
    async with h.db.read_session() as session:
        row = await session.get(Account, account)
        entries = select(CashTransaction).where(CashTransaction.account_id == account)
        positions = select(Position).where(Position.account_id == account)
        assert row is not None
        return {
            "cash": row.cash,
            "margin call": row.margin_call_since_ts,
            "positions": {item.symbol: item.qty for item in await session.scalars(positions)},
            "ledger": sorted((item.kind, item.amount) for item in await session.scalars(entries)),
            "return": pytest.approx(await total_return(h, account), abs=1e-6),
        }


async def begin_again(h: Harness) -> None:
    async with h.db.write_session() as session:
        for row in await session.scalars(select(Account)):
            await session.delete(row)
        world = await session.get(World, LIVE)
        assert world is not None
        world.settings = {}
    await h.sim.stop()
    h.market._quotes.clear()
    h.market.set_quote(COIN, 50.0, open=50.0)
    h.clock.set(SESSION - timedelta(hours=1))
    h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
    await h.sim.start(live_loop=False)


@pytest.mark.parametrize("seed", [2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37])
async def test_the_time_of_the_booking_changes_nothing(h: Harness, seed: int) -> None:
    """The same evening with closing prices that are known at the bell, and twenty minutes later."""
    outcomes = []
    for closes_after in (timedelta(0), SETTLED):
        h.market.closes_after = closes_after
        await begin_again(h)
        outcomes.append(await outcome(h, await evening(h, seed)))
    assert outcomes[0] == outcomes[1]
