"""A world of the past holds a share that stopped trading then. The server is started again, and its sources have trouble."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.core.config import Settings
from app.core.events import EventBus
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.main import ensure_live_world
from app.marketdata.providers.base import PRIORITY_INTERACTIVE, Capability, UnavailableError
from app.marketdata.service import MarketDataService
from app.marketdata.types import BarData, InstrumentRef
from app.sim.accounts import AccountCreate
from app.sim.service import Simulator
from app.sim.worlds import WorldCreate
from tests.unit.marketdata.fakes import FakeProvider
from tests.unit.sim.fakes import FakeClock, make_user

SOURCE = (Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES, Capability.SPLITS, Capability.DIVIDENDS)
LAST_TRADED = date(2024, 11, 8)


class Vendor(FakeProvider):
    #: Symbols without an answer; ``None``: all.
    failing: frozenset[str] | None = frozenset()

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        if self.failing is None or instrument.symbol in self.failing:
            raise UnavailableError("status 500", provider=self.name)
        last = min(end, LAST_TRADED) if instrument.symbol == "GONE" else end
        return await super().daily_bars(instrument, start, last, priority=priority)


@pytest.mark.parametrize("failing", [frozenset(), frozenset({"GONE"}), None], ids=["none", "one symbol", "all"])
async def test_a_world_of_the_past_goes_on(db: Database, settings: Settings, failing: frozenset[str] | None) -> None:
    """What the sources had at the last download is stored: there is no later bar of the share to wait for."""
    clock = FakeClock(datetime(2026, 12, 18, 17, 0, tzinfo=UTC))
    vendor = Vendor("vendor", SOURCE, clock=clock)
    settings = settings.model_copy(update={"market_data_mode": "live"})
    await ensure_live_world(db, settings)
    user = await make_user(db, "alice")

    async def started() -> tuple[Simulator, MarketDataService]:
        market = MarketDataService(settings, db, [vendor], clock=clock)
        sim = Simulator(settings, db, market, EventBus(), clock=clock)
        await sim.start(live_loop=False)
        return sim, market

    sim, market = await started()
    world = await sim.worlds.create(user, WorldCreate(start=date(2024, 11, 4)))
    data = AccountCreate(name="Past", world_id=world.id, starting_cash=Decimal(100_000))
    account = (await sim.accounts.create(user, data)).account.id
    for symbol in ("AAPL", "GONE"):
        await sim.orders.submit(user, account, OrderRequest(symbol, Side.BUY, qty=Decimal(10)))
    assert (await sim.replay.step(user, world.id, 5)).world.last_session == date(2024, 11, 11)
    await sim.stop()
    await market.stop()

    clock.advance(60)
    vendor.failing = failing
    sim, market = await started()
    assert (await sim.replay.step(user, world.id, 3)).world.last_session == date(2024, 11, 14)
    await sim.stop()
    await market.stop()
