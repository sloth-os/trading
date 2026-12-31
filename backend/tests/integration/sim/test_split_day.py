"""A held share splits and nobody has announced it: the simulator on the market data service, with a source that notes
a split on the day it takes effect. Every price that decides something is on the basis of the books."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.core.events import EventBus
from app.db.models.sim import LIVE_WORLD_ID, Fill, Order
from app.db.session import Database
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.main import ensure_live_world
from app.marketdata.calendar import get_calendar
from app.marketdata.providers.base import PRIORITY_POLLING, Capability
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData, InstrumentRef, QuoteData
from app.sim.service import Simulator
from tests.integration.sim.support import open_account
from tests.unit.marketdata.fakes import TradedProvider, price_on, wait_until
from tests.unit.sim.fakes import FakeClock, make_user

D = Decimal
#: Friday, 18 December 2026, an hour before the close; the ex-date is the following Monday.
FRIDAY = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
EX_DATE = date(2026, 12, 21)
OPENING = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
SOURCE = (Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES, Capability.SPLITS, Capability.DIVIDENDS)


class Vendor(TradedProvider):
    """Follows the closing prices of its bars, half a percent below them during the session."""

    names_previous_close = True

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        now, calendar = self.clock(), get_calendar("XNYS")
        session = calendar.session(now.date())
        day = now.date() if session is not None and now >= session.open else calendar.previous_session(now.date())
        last = calendar.session(day)
        assert last is not None
        price = price_on(day) * (0.995 if now < last.close else 1.0)
        for instrument in instruments:
            self.quote_overrides[instrument.symbol] = {
                "price": price,
                "ts": min(now, last.close + timedelta(seconds=38)),
                "prev_close": price_on(calendar.previous_session(day)),
                "market_state": "",
            }
        found = await super().quotes(instruments, priority=priority)
        if self.names_previous_close:
            return found
        return {symbol: replace(quote, prev_close=None) for symbol, quote in found.items()}


@dataclass
class Real:
    settings: Settings
    db: Database
    sim: Simulator


@pytest.mark.parametrize("known_by", ["the source", "its quotes", "the source, not its quotes"])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
async def test_nothing_happens_to_the_accounts_on_the_day_of_a_split(
    db: Database, settings: Settings, ratio: float, known_by: str
) -> None:
    noted = known_by != "its quotes"
    clock = FakeClock(FRIDAY)
    vendor = Vendor("vendor", SOURCE, clock=clock)
    settings = settings.model_copy(update={"market_data_mode": "live"})
    market = MarketDataService(settings, db, [vendor], clock=clock)  # type: ignore[arg-type]
    await ensure_live_world(db, settings)
    sim = Simulator(settings, db, market, EventBus(), clock=clock)  # type: ignore[arg-type]
    h = Real(settings, db, sim)
    user = await make_user(db, "alice")
    told: list[str] = []

    async def notify(user_id: int, kind: str, title: str, body: str, account_id: int) -> None:
        told.append(f"{clock.now:%a %H:%M} {kind}: {title}")

    async def tick(seconds: float) -> None:
        clock.advance(seconds)
        await sim.live.tick()
        await sim.live.wait_background()
        await wait_until(lambda: not market._tasks)  # a price that does not fit raises a question

    async def submit(
        account: int, side: Side, qty: int, price: float | None = None, kind: OrderType | None = None
    ) -> None:
        kind = kind or OrderType.MARKET
        prices = {"limit_price" if kind is OrderType.LIMIT else "stop_price": D(str(price))} if price else {}
        good = TimeInForce.GTC if price else TimeInForce.DAY
        await sim.orders.submit(user, account, OrderRequest("AAPL", side, qty=D(qty), type=kind, tif=good, **prices))

    sim.set_notifier(notify)
    await sim.start(live_loop=False)
    try:
        accounts = {}
        for name, kind in (("holder", "cash"), ("long", "margin"), ("short", "margin"), ("waiting", "cash")):
            allowed = {"allow_short": True} if name == "short" else {}
            opened = await open_account(h, user, LIVE_WORLD_ID, name=name, kind=kind, settings=allowed)  # type: ignore[arg-type]
            accounts[name] = opened.account.id
        await tick(0)
        await submit(accounts["holder"], Side.BUY, 20)
        await submit(accounts["long"], Side.BUY, 150)
        await submit(accounts["short"], Side.SELL, 60)
        for _ in range(3):
            await tick(15)
        # Far enough from the price for every day but one on another basis.
        await submit(accounts["holder"], Side.SELL, 10, 80, OrderType.STOP)
        await submit(accounts["holder"], Side.SELL, 10, 150, OrderType.LIMIT)
        await submit(accounts["waiting"], Side.BUY, 20, 80, OrderType.LIMIT)
        await submit(accounts["waiting"], Side.BUY, 20, 150, OrderType.STOP)

        worth = {
            name: (await sim.accounts.detail(user, account)).valuation.equity for name, account in accounts.items()
        }
        vendor.traded_splits = [(EX_DATE, ratio)]
        vendor.forgets_previous_close = known_by == "the source, not its quotes"
        vendor.lists_splits_from = OPENING
        if noted:
            vendor.split_list = [ActionData(symbol, EX_DATE, "split", ratio, "vendor") for symbol in ("AAPL", "SPY")]
        moments = [FRIDAY + timedelta(minutes=minutes) for minutes in (30, 60, 65, 81, 90)]
        moments += [OPENING + timedelta(seconds=15 * i) for i in range(-2, 6)]
        moments += [OPENING + timedelta(minutes=minutes) for minutes in (*range(5, 25, 5), 60, 240, 390, 395, 411, 416)]
        for moment in moments:
            clock.now = moment
            await tick(0)
            for name, account in accounts.items():
                equity = (await sim.accounts.detail(user, account)).valuation.equity
                assert abs(equity / worth[name] - 1) < D("0.02"), f"{name}: {worth[name]} became {equity} at {moment}"
        assert not told

        held = {}
        for name, account in accounts.items():
            detail = await sim.accounts.detail(user, account)
            held[name] = [float(position.qty) for position in detail.positions]
        assert held == {"holder": [20 * ratio], "long": [150 * ratio], "short": [-60 * ratio], "waiting": []}
        async with db.read_session() as session:
            traded = [row.account_id for row in await session.scalars(select(Fill).order_by(Fill.id))]
            orders = [
                (row.account_id, row.type, float(row.qty), float(row.stop_price or row.limit_price or 0))
                for row in await session.scalars(select(Order).where(Order.status == "new").order_by(Order.id))
            ]
        assert traded == [accounts["holder"], accounts["long"], accounts["short"]]
        assert orders == [
            (accounts["holder"], "stop", 10 * ratio, pytest.approx(80 / ratio)),
            (accounts["holder"], "limit", 10 * ratio, pytest.approx(150 / ratio)),
            (accounts["waiting"], "limit", 20 * ratio, pytest.approx(80 / ratio)),
            (accounts["waiting"], "stop", 20 * ratio, pytest.approx(150 / ratio)),
        ]
    finally:
        await sim.stop()
        await market.stop()
