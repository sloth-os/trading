"""A held share is to split on Monday, says a calendar, and the company changes its mind on the weekend: the books follow
what happens, not what was announced."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.config import Settings
from app.core.events import EventBus
from app.db.models.sim import LIVE_WORLD_ID
from app.db.session import Database
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.main import ensure_live_world
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData
from app.sim.service import Simulator
from tests.integration.sim.support import open_account
from tests.integration.sim.test_split_day import EX_DATE as MONDAY
from tests.integration.sim.test_split_day import FRIDAY, OPENING, SOURCE, Real, Vendor
from tests.unit.marketdata.fakes import FakeProvider
from tests.unit.sim.fakes import FakeClock, make_user

D = Decimal
WEDNESDAY = date(2026, 12, 23)
#: Four in the morning in New York, when trading on the new basis begins.
EARLY = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def announced(day: date, ratio: float) -> list[ActionData]:
    return [ActionData("AAPL", day, "split", ratio, "calendar")]


@pytest.mark.parametrize("change", ["put off", "given up", "another ratio", "calendar silent"])
async def test_the_books_follow_the_last_word_about_a_split(db: Database, settings: Settings, change: str) -> None:
    clock = FakeClock(FRIDAY)
    vendor = Vendor("vendor", SOURCE, clock=clock)
    calendar = FakeProvider("calendar", [Capability.SPLITS], clock=clock)
    calendar.complete_split_history = False  # type: ignore[misc]
    calendar.split_list = announced(MONDAY, 0.1)
    settings = settings.model_copy(update={"market_data_mode": "live"})
    market = MarketDataService(settings, db, [vendor, calendar], clock=clock)  # type: ignore[arg-type]
    await ensure_live_world(db, settings)
    sim = Simulator(settings, db, market, EventBus(), clock=clock)  # type: ignore[arg-type]
    user = await make_user(db, "alice")

    async def look(moment: datetime) -> tuple[float, Decimal]:
        clock.now = moment
        await sim.live.tick()
        await sim.live.wait_background()
        detail = await sim.accounts.detail(user, account)
        return float(detail.positions[0].qty), detail.valuation.equity

    await sim.start(live_loop=False)
    try:
        opened = await open_account(Real(settings, db, sim), user, LIVE_WORLD_ID, name="holder", kind="cash")  # type: ignore[arg-type]
        account = opened.account.id
        clock.advance(1)
        await sim.live.tick()
        buy = OrderRequest("AAPL", Side.BUY, qty=D(40), type=OrderType.MARKET, tif=TimeInForce.DAY)
        await sim.orders.submit(user, account, buy)
        clock.advance(15)
        bought, worth = await look(clock.now + timedelta(seconds=15))
        assert bought == 40
        for minutes in (61, 90):
            assert (await look(FRIDAY + timedelta(minutes=minutes)))[0] == 40

        # The weekend.
        day, ratio = {"put off": (WEDNESDAY, 0.1), "another ratio": (MONDAY, 0.05)}.get(change, (MONDAY, 0.1))
        calendar.split_list = [] if change == "given up" else announced(day, ratio)
        if change == "calendar silent":
            calendar.errors["splits"] = UnavailableError("down")
        if change != "given up":
            vendor.traded_splits = [(day, ratio)]
        held = {
            moment: await look(moment)
            for days in range(3)
            for moment in (
                EARLY + days * DAY - timedelta(hours=1),
                EARLY + days * DAY + timedelta(seconds=20),
                OPENING + days * DAY + timedelta(seconds=30),
                OPENING + days * DAY + timedelta(hours=7, minutes=30),
            )
        }
        for moment, (qty, equity) in held.items():
            began = change != "given up" and moment >= EARLY + (day - MONDAY)
            assert qty == (40 * ratio if began else 40), moment
            assert abs(equity / worth - 1) < D("0.03"), f"{worth} became {equity} at {moment}"
        assert calendar.count("splits") <= 9, "one market-wide calendar is not asked at every tick"
    finally:
        await sim.stop()
        await market.stop()
