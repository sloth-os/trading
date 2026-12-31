"""A replay world keeps the prices it was created with. When one of its shares splits in the present, the bars of all years
come per new share from then on, but nobody in the world has got new shares for old ones.

Microsoft has the same prices as Apple here and does not split: whatever an account does with the one, another account
does with the other, and both stay equal."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.config import Settings
from app.core.events import EventBus
from app.db.session import Database
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.main import ensure_live_world
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData
from app.sim.competitions import CompetitionCreate
from app.sim.service import Simulator
from app.sim.worlds import WorldCreate
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_split_day import EX_DATE, FRIDAY, OPENING, SOURCE, Real, Vendor
from tests.unit.marketdata.fakes import FakeProvider, price_on, wait_until
from tests.unit.sim.fakes import FakeClock, make_user

D = Decimal
MIDNIGHT = datetime(2026, 12, 21, 5, 0, tzinfo=UTC)
EVENING = OPENING + timedelta(hours=8)
#: The first day of the world, and the days of two dividends, one on each side of the split.
START, PAID = date(2026, 12, 1), (date(2026, 12, 8), date(2026, 12, 28))


@dataclass
class Pair:
    """One account for each of the two shares."""

    apple: int
    microsoft: int


class Desk:
    def __init__(self, db: Database, settings: Settings, ratio: float, *, rewritten: datetime | None) -> None:
        self.clock, self.ratio = FakeClock(FRIDAY), ratio
        self.splitting, self.other = (Vendor(name, SOURCE, clock=self.clock) for name in ("vendor", "other"))
        self.splitting.known, self.other.known = {"AAPL"}, {"MSFT", "SPY"}
        self.splitting.traded_splits = [(EX_DATE, ratio)]
        self.splitting.dividend_list = [
            ActionData("AAPL", PAID[0], "dividend", 0.5, "vendor"),
            ActionData("AAPL", PAID[1], "dividend", 0.5 / ratio, "vendor"),
            *(ActionData("MSFT", day, "dividend", 0.5, "vendor") for day in PAID),
        ]
        if rewritten is not None:
            self.splitting.rewrites_history(rewritten)
        self.db, self.settings = db, settings.model_copy(update={"market_data_mode": "live"})
        self.market = MarketDataService(self.settings, db, [self.splitting, self.other], clock=self.clock)  # type: ignore[arg-type]
        self.sim = Simulator(self.settings, db, self.market, EventBus(), clock=self.clock)  # type: ignore[arg-type]
        self.home = Real(self.settings, db, self.sim)
        self.user = self.world = 0
        #: Shares of Apple that were worth one of Microsoft when the world was created.
        self.basis = 1.0

    def tell(self) -> None:
        self.splitting.split_list = [ActionData("AAPL", EX_DATE, "split", self.ratio, "vendor")]

    async def start(self) -> None:
        await ensure_live_world(self.db, self.settings)
        self.user = await make_user(self.db, "alice")
        await self.sim.start(live_loop=False)

    async def stop(self) -> None:
        await self.sim.stop()
        await self.market.stop()

    async def at(self, moment: datetime) -> None:
        self.clock.now = moment
        await self.sim.live.tick()
        await self.market.quotes(["AAPL", "MSFT"])
        await self.market.bars("AAPL", limit=1)
        await self.sim.live.wait_background()
        await wait_until(lambda: not self.market._tasks)  # a price that does not fit raises a question

    async def create_world(self) -> None:
        self.world = (await self.sim.worlds.create(self.user, WorldCreate(start=START))).id
        self.clock.advance(0.001)  # what its first steps ask for is heard later
        quotes = await (await self.sim.market_for(self.user, self.world)).quotes(["AAPL", "MSFT"])
        self.basis = quotes["MSFT"].price / quotes["AAPL"].price

    async def pair(self, *, kind: str = "cash") -> Pair:
        rules = {"allow_short": True} if kind == "margin" else {}
        opened = [
            (await open_account(self.home, self.user, self.world, kind=kind, settings=rules)).account.id  # type: ignore[arg-type]
            for _ in range(2)
        ]
        return Pair(*opened)

    async def order(
        self, pair: Pair, side: Side, qty: int, price: float | None = None, kind: OrderType | None = None
    ) -> None:
        """The same order for both: for more shares of Apple at a lower price when the world has the new ones."""
        for account, symbol, basis in ((pair.apple, "AAPL", self.basis), (pair.microsoft, "MSFT", 1.0)):
            scaled = None if price is None else D(repr(round(price / basis, 6)))
            limits = {} if scaled is None else {"limit_price" if kind is OrderType.LIMIT else "stop_price": scaled}
            request = OrderRequest(
                symbol,
                side,
                kind or OrderType.MARKET,
                qty=D(repr(round(qty * basis, 6))).normalize(),
                tif=TimeInForce.DAY if price is None else TimeInForce.GTC,
                **limits,
            )
            await self.sim.orders.submit(self.user, account, request)

    async def step(self, days: int = 1) -> None:
        await self.sim.replay.step(self.user, self.world, days)

    async def _figures(self, account: int, basis: float) -> tuple[list[float], list[tuple[str, str]]]:
        """What the account has, counted in shares of Microsoft."""
        page = await self.sim.accounts.detail(self.user, account)
        figures = [float(page.valuation.equity), float(page.account.cash)]
        for held in page.positions:
            figures += [float(held.qty) / basis, float(held.avg_cost) * basis, float(held.mark or 0) * basis]
        orders = (await self.sim.orders.list(self.user, account))[0]
        for order in orders:
            figures += [float(order.qty or 0) / basis, float(order.filled_qty) / basis]
        return figures, [(order.type, order.status) for order in orders]

    async def compare(self, pairs: list[Pair]) -> list[float]:
        """Every figure of the two accounts of a pair is the same. Returns what they are worth."""
        worth = []
        for pair in pairs:
            apple, first = await self._figures(pair.apple, self.basis)
            microsoft, second = await self._figures(pair.microsoft, 1.0)
            assert first == second, self.clock()
            assert apple == pytest.approx(microsoft, abs=0.02), self.clock()
            worth.append(apple[0])
        return worth


CREATED = {
    "before it": FRIDAY,
    "in the night": MIDNIGHT + timedelta(hours=1),
    "after it": OPENING + timedelta(hours=1),
}
TOLD = {"days before": FRIDAY, "at the opening": OPENING, "a day later": OPENING + timedelta(days=1), "never": None}
REWRITTEN = {"as traded": None, "rewritten at midnight": MIDNIGHT, "rewritten in the evening": EVENING}
#: Every two of the circumstances meet at least once.
CASES = [
    pytest.param(
        CREATED[created],
        TOLD[told],
        REWRITTEN[rewritten],
        ratio,
        id=f"created {created}, told {told}, {rewritten}, {ratio:g}",
    )
    for row, created in enumerate(CREATED)
    for column, told in enumerate(TOLD)
    for rewritten, ratio in [(list(REWRITTEN)[(row + column) % 3], (4.0, 0.1)[(row + column) % 2])]
]


@pytest.mark.parametrize(("created", "told", "rewritten", "ratio"), CASES)
async def test_a_split_in_the_present_changes_nothing_in_the_world(
    db: Database, settings: Settings, created: datetime, told: datetime | None, rewritten: datetime | None, ratio: float
) -> None:
    desk = Desk(db, settings, ratio, rewritten=rewritten)
    await desk.start()
    pairs: list[Pair] = []
    moments = [FRIDAY, FRIDAY + timedelta(minutes=81), MIDNIGHT + timedelta(minutes=6), MIDNIGHT + timedelta(hours=1)]
    moments += [OPENING + timedelta(minutes=minutes) for minutes in (0.5, 1, 6, 16, 17, 60, 415)]
    moments += [OPENING + timedelta(days=1, minutes=minutes) for minutes in (0.5, 1)]
    try:
        for moment in moments:
            if told is not None and moment >= told:
                desk.tell()
            await desk.at(moment)
            if moment < created:
                continue
            if not pairs:
                await desk.create_world()
                pairs = [await desk.pair(), await desk.pair(kind="margin")]
                await desk.order(pairs[0], Side.BUY, 40)
                await desk.order(pairs[1], Side.SELL, 30)
                await desk.step()
                # Far enough from the price for every day but one on another basis.
                await desk.order(pairs[0], Side.SELL, 10, 80, OrderType.STOP)
                await desk.order(pairs[0], Side.SELL, 10, 150, OrderType.LIMIT)
                await desk.order(pairs[1], Side.BUY, 10, 150, OrderType.STOP)
                await desk.step()
            before = await desk.compare(pairs)
            assert before == pytest.approx([10_000, 10_000], rel=0.02), moment
            if moment.minute == 0:
                await desk.step()
                await desk.compare(pairs)
        assert desk.basis == pytest.approx(1.0) or desk.basis == pytest.approx(ratio)

        # The world goes past the day of the split, and the days after it come per share of the world as well.
        desk.clock.now = datetime(2027, 1, 8, 17, 0, tzinfo=UTC)
        desk.tell()
        for _ in range(4):
            await desk.step(5)
            await desk.compare(pairs)
        for pair in pairs:
            for account in (pair.apple, pair.microsoft):
                await assert_books_reconcile(desk.home, account)  # type: ignore[arg-type]
            page = await desk.sim.accounts.detail(desk.user, pair.apple)
            assert {position.symbol for position in page.positions} == {"AAPL"}
    finally:
        await desk.stop()


@pytest.mark.parametrize("start", [date(1995, 1, 3), date(2000, 3, 1), date(2005, 6, 1), date(2007, 10, 1)])
@pytest.mark.parametrize("data", ["market", "synthetic"])
async def test_a_world_that_begins_long_ago(db: Database, settings: Settings, start: date, data: str) -> None:
    """The usual history covers the last twenty years."""
    clock = FakeClock(datetime(2026, 12, 18, 17, 0, tzinfo=UTC))
    vendor = FakeProvider("vendor", SOURCE, clock=clock)
    paid = start + timedelta(days=5)
    vendor.dividend_list = [ActionData("AAPL", paid, "dividend", 1.0, "vendor")]
    settings = settings.model_copy(update={"market_data_mode": "live" if data == "market" else "synthetic"})
    await ensure_live_world(db, settings)
    user = await make_user(db, "alice")
    provider = vendor if data == "market" else SyntheticProvider(1, clock)
    market = MarketDataService(settings, db, [provider], clock=clock)  # type: ignore[arg-type,list-item]
    sim = Simulator(settings, db, market, EventBus(), clock=clock)  # type: ignore[arg-type]
    await sim.start(live_loop=False)
    try:
        world = await sim.worlds.create(user, WorldCreate(start=start, data_mode=data))
        account = (await open_account(Real(settings, db, sim), user, world.id)).account.id  # type: ignore[arg-type]
        symbol = "AAPL" if data == "market" else "SYN-ALFA"
        await sim.orders.submit(user, account, OrderRequest(symbol, Side.BUY, qty=D(10)))
        await sim.replay.step(user, world.id, 6)
        page = await sim.accounts.detail(user, account)
        assert [(position.symbol, position.qty) for position in page.positions] == [(symbol, D(10))]
        assert page.positions[0].mark is not None
        if data == "market":
            today = page.world.last_session
            assert today is not None and float(page.positions[0].mark) == pytest.approx(price_on(today))
            kinds = [row.kind for row in (await sim.orders.ledger(user, account))[0]]
            assert kinds.count("dividend") == 1
    finally:
        await sim.stop()
        await market.stop()


async def test_the_world_of_a_competition_keeps_its_prices_as_well(db: Database, settings: Settings) -> None:
    desk = Desk(db, settings, 4.0, rewritten=MIDNIGHT)
    desk.tell()
    await desk.start()
    try:
        await desk.at(FRIDAY)
        competitions = desk.sim.competitions
        cup = CompetitionCreate(
            name="Cup", market="history", start=date(2026, 11, 30), end=date(2026, 12, 14), starting_cash=D(10_000)
        )
        found = (await competitions.create(desk.user, cup))[0]
        desk.world, number = found.world.id, found.competition.id
        desk.clock.advance(0.001)
        players = [desk.user, await make_user(db, "bob")]
        accounts = [(await competitions.join(user, number)).account_id for user in players]
        await desk.step()
        for user, account, symbol in zip(players, accounts, ("AAPL", "MSFT"), strict=True):
            assert account is not None
            await desk.sim.orders.submit(user, account, OrderRequest(symbol, Side.BUY, qty=D(40)))
        await desk.step(3)
        await desk.at(OPENING + timedelta(hours=1))
        await desk.step(3)
        await desk.at(OPENING + timedelta(hours=2))
        table = (await competitions.standings(desk.user, number)).entries
        assert len(table) == 2 and table[0].equity == pytest.approx(table[1].equity)
        assert float(table[0].equity) == pytest.approx(10_000, rel=0.02)
    finally:
        await desk.stop()
