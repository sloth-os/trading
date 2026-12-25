"""A calendar lists on Saturday that a share splits on Monday. The accounts were closed for Friday long before, and the first
price on the new basis is made on Monday at the opening. Whoever hears of the split in between, and whenever: nobody is
worth more or less by it, and no order fires at a price that means something else than when it was given."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.config import Settings
from app.core.events import EventBus
from app.db.models.sim import LIVE_WORLD_ID
from app.db.session import Database
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.main import ensure_live_world
from app.marketdata.providers.base import PRIORITY_POLLING, Capability
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData, InstrumentRef
from app.sim.service import Simulator
from tests.integration.sim.support import open_account
from tests.integration.sim.test_split_day import EX_DATE, FRIDAY, OPENING, SOURCE, Real, Vendor
from tests.unit.marketdata.fakes import FakeProvider, wait_until
from tests.unit.sim.fakes import FakeClock, make_user

D = Decimal
CLOSED = FRIDAY + timedelta(minutes=90)
SATURDAY = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
#: Four in the morning in New York, when trading on the new basis begins.
EARLY = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SOON = timedelta(seconds=5)


class Announcements(FakeProvider):
    complete_split_history = False
    listed_from = SATURDAY
    ratio = 1.0

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_POLLING
    ) -> list[ActionData]:
        listed = self.clock() >= self.listed_from
        self.split_list = [ActionData("AAPL", EX_DATE, "split", self.ratio, self.name)] if listed else []
        return await super().splits(instrument, start, end, priority=priority)


@dataclass
class Server:
    """A server with real sources that can be started again."""

    settings: Settings
    db: Database
    clock: FakeClock
    vendor: Vendor
    calendar: Announcements
    user: int = 0
    market: MarketDataService = field(init=False)
    sim: Simulator = field(init=False)

    async def start(self) -> None:
        sources = [self.vendor, self.calendar]
        self.market = MarketDataService(self.settings, self.db, sources, clock=self.clock)  # type: ignore[arg-type]
        self.sim = Simulator(self.settings, self.db, self.market, EventBus(), clock=self.clock)  # type: ignore[arg-type]
        await self.sim.start(live_loop=False)

    async def stop(self) -> None:
        await self.sim.stop()
        await self.market.stop()

    async def tick(self, moment: datetime) -> None:
        self.clock.now = moment
        await self.sim.live.tick()
        await self.sim.live.wait_background()
        await wait_until(lambda: not self.market._tasks)  # a price that does not fit raises a question

    async def account(self, *, kind: str = "cash", **rules: object) -> int:
        home = Real(self.settings, self.db, self.sim)
        rules |= {"allow_short": True} if kind == "margin" else {}
        opened = await open_account(home, self.user, LIVE_WORLD_ID, kind=kind, settings=rules)  # type: ignore[arg-type]
        return opened.account.id

    async def order(self, account: int, side: Side, qty: int, *, limit: float = 0, stop: float = 0) -> int:
        kind = OrderType.LIMIT if limit else OrderType.STOP if stop else OrderType.MARKET
        request = OrderRequest(
            "AAPL",
            side,
            kind,
            qty=D(qty),
            limit_price=D(str(limit)) if limit else None,
            stop_price=D(str(stop)) if stop else None,
            tif=TimeInForce.GTC if limit or stop else TimeInForce.DAY,
        )
        return (await self.sim.orders.submit(self.user, account, request)).order.id

    async def orders(self, account: int) -> dict[int, tuple[str, float, float]]:
        rows = (await self.sim.orders.list(self.user, account))[0]
        return {
            row.id: (row.status, float(row.qty or 0), float(row.limit_price or row.stop_price or 0)) for row in rows
        }

    async def worth(self, account: int) -> tuple[float, float]:
        page = await self.sim.accounts.detail(self.user, account)
        held = [float(position.qty) for position in page.positions]
        return (held or [0.0])[0], float(page.valuation.equity)


@pytest.fixture
async def serve(db: Database, settings: Settings) -> AsyncIterator[Callable[[float], Server]]:
    servers: list[Server] = []

    def build(ratio: float) -> Server:
        clock = FakeClock(FRIDAY)
        vendor = Vendor("vendor", SOURCE, clock=clock)
        vendor.traded_splits = [(EX_DATE, ratio)]
        calendar = Announcements("calendar", [Capability.SPLITS], clock=clock)
        calendar.ratio = ratio
        servers.append(Server(settings.model_copy(update={"market_data_mode": "live"}), db, clock, vendor, calendar))
        return servers[-1]

    await ensure_live_world(db, settings)
    yield build
    for server in servers:
        await server.stop()


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("heard", ["on Sunday", "before a restart", "at the opening"])
async def test_whenever_the_server_hears_of_it(
    serve: Callable[[float], Server], db: Database, heard: str, ratio: float
) -> None:
    server = serve(ratio)
    server.user = await make_user(db, "alice")
    await server.start()
    holder = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(holder, Side.BUY, 40)
    await server.tick(FRIDAY + timedelta(seconds=16))
    for minutes in (61, 81, 90):
        await server.tick(FRIDAY + timedelta(minutes=minutes))
    _, worth = await server.worth(holder)

    server.clock.now = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
    if heard != "at the opening":
        asked = server.calendar.count("splits")
        await server.market.actions("AAPL")  # somebody looks at the chart
        assert server.calendar.count("splits") > asked
    if heard == "before a restart":
        await server.stop()
        await server.start()

    for moment in (EARLY - timedelta(hours=1), EARLY + SOON, OPENING, OPENING + SOON, *map(OPENING.__add__, HOURS)):
        await server.tick(moment)
        qty, equity = await server.worth(holder)
        told = moment >= (OPENING if heard == "at the opening" else EARLY)
        if moment != OPENING or not told:
            assert qty == (40 * ratio if told else 40), moment
        assert equity == pytest.approx(worth, rel=0.03), moment


HOURS = (timedelta(minutes=30), timedelta(hours=6, minutes=51), timedelta(hours=7))


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("heard", ["on Sunday", "by nobody"])
@pytest.mark.parametrize(
    "back", [timedelta(hours=21), timedelta(hours=24), timedelta(hours=31), timedelta(days=16)], ids=str
)
async def test_a_server_that_was_off_on_the_ex_date(
    serve: Callable[[float], Server], db: Database, back: timedelta, heard: str, ratio: float
) -> None:
    """Pages are read as soon as it answers again: before the live cycle has looked at anything, and before and after the
    first price."""
    server = serve(ratio)
    server.user = await make_user(db, "alice")
    await server.start()
    holder = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(holder, Side.BUY, 40)
    await server.tick(FRIDAY + timedelta(seconds=16))
    for minutes in (61, 81, 90):
        await server.tick(FRIDAY + timedelta(minutes=minutes))
    _, worth = await server.worth(holder)
    server.clock.now = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
    if heard == "on Sunday":
        await server.market.actions("AAPL")
    await server.stop()

    server.clock.now = began = OPENING + back
    await server.start()
    pages = [await server.worth(holder)]
    for passed in (0, 5, 10, 15, 20, 40, 60):
        await server.market.quotes(["AAPL"], at_once=True)
        pages.append(await server.worth(holder))
        await server.tick(began + timedelta(seconds=passed + 1))
        pages.append(await server.worth(holder))
    assert [equity for _, equity in pages] == [pytest.approx(worth, rel=0.03)] * len(pages), pages
    assert pages[-1][0] == 40 * ratio


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("given", ["on Saturday", "on Monday morning"])
@pytest.mark.parametrize("listed", [True, False], ids=["listed for days", "told at the opening"])
async def test_orders_from_before_the_first_new_price(
    serve: Callable[[float], Server], db: Database, listed: bool, given: str, ratio: float
) -> None:
    """Nobody holds the share, so no close has asked for its splits. The prices the orders were made for are far from
    the present one for every day but one on another basis."""
    server = serve(ratio)
    server.calendar.listed_from = FRIDAY - timedelta(days=9) if listed else OPENING
    server.user = await make_user(db, "alice")
    await server.start()
    if listed:
        await server.market.actions("AAPL")
    account = await server.account(kind="margin")
    for moment in (FRIDAY + SOON, FRIDAY + timedelta(minutes=61), CLOSED):
        await server.tick(moment)
    morning = OPENING - timedelta(minutes=50)
    if given == "on Monday morning":
        await server.tick(EARLY + SOON)
        await server.tick(morning)
    else:
        server.clock.now = SATURDAY
    carried = listed and given == "on Monday morning"  # then the page shows new prices already
    basis = ratio if carried else 1.0
    quantity = round(20 * ratio) if carried else 20
    sell = await server.order(account, Side.SELL, quantity, limit=round(150 / basis, 2))
    buy = await server.order(account, Side.BUY, quantity, limit=round(60 / basis, 2))
    stop = await server.order(account, Side.SELL, quantity, stop=round(60 / basis, 2))
    for moment in (EARLY + SOON, morning + SOON, OPENING, OPENING + SOON, *map(OPENING.__add__, HOURS)):
        if moment > server.clock.now:
            await server.tick(moment)
    assert (await server.worth(account))[0] == 0
    assert await server.orders(account) == {
        sell: ("new", 20 * ratio, pytest.approx(150 / ratio, abs=0.01)),
        buy: ("new", 20 * ratio, pytest.approx(60 / ratio, abs=0.01)),
        stop: ("new", 20 * ratio, pytest.approx(60 / ratio, abs=0.01)),
    }


@pytest.mark.parametrize("ratio", [2.0, 0.1])
async def test_an_order_for_new_shares_when_the_process_ends(
    serve: Callable[[float], Server], db: Database, ratio: float
) -> None:
    """The first price of the day told nothing of the split, and somebody has ordered at it. The process ends right after a
    source has told of the split."""
    server = serve(ratio)
    server.vendor.names_previous_close = False
    server.calendar.listed_from = OPENING + timedelta(days=9)
    server.user = await make_user(db, "alice")
    await server.start()
    account = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.tick(OPENING + SOON)
    limit = round((await server.market.quotes(["AAPL"]))["AAPL"].price * 0.8, 2)
    order = await server.order(account, Side.BUY, 10, limit=limit)
    share = await server.market.resolve("AAPL")
    await server.market._store.upsert_actions(share.id, [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")])
    await server.stop()
    server.clock.now += SOON
    await server.start()
    for seconds in (15, 20, 25):
        await server.tick(OPENING + timedelta(seconds=seconds))
    assert (await server.orders(account))[order] == ("new", 10, limit)
    assert (await server.market.actions("AAPL", kinds=("split",)))[0].value == ratio
