"""Closing prices: which quote tells them, from which source and from when on."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.providers.common import SETTLED_AFTER
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from tests.unit.marketdata.fakes import FakeClock, FakeProvider, price_on

#: Friday, 18 December 2026: a full session.
CLOSE = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
FRIDAY, THURSDAY = date(2026, 12, 18), date(2026, 12, 17)
SOURCE = (Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(CLOSE - timedelta(seconds=10))


class Desk:
    """The service on scripted sources."""

    def __init__(self, db: Database, clock: FakeClock) -> None:
        self.db, self.clock = db, clock
        self.services: list[MarketDataService] = []

    def __call__(self, *providers: object, mode: str = "live") -> MarketDataService:
        settings = Settings(_env_file=None, market_data_mode=mode, market_poller_enabled=False)  # type: ignore[call-arg]
        self.services.append(MarketDataService(settings, self.db, providers, clock=self.clock))  # type: ignore[arg-type]
        return self.services[-1]

    def source(self, name: str, *, closes_after: timedelta | None, known: Sequence[str] | None = None) -> FakeProvider:
        provider = FakeProvider(name, SOURCE, clock=self.clock, known=known)
        provider.closes_after = closes_after  # type: ignore[misc]
        return provider


@pytest.fixture
async def desk(tmp_path: Path, database_url: str | None, clock: FakeClock) -> AsyncIterator[Desk]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    built = Desk(database, clock)
    yield built
    for service in built.services:
        await service.stop()
    await database.dispose()


def shows(provider: FakeProvider, price: float, ts: datetime, *symbols: str) -> None:
    for symbol in symbols:
        provider.quote_overrides[symbol] = {"price": price, "ts": ts, "market_state": ""}


def prices(found: dict) -> dict[str, float]:  # type: ignore[type-arg]
    return {symbol: quote.price for symbol, quote in found.items()}


async def test_a_quote_tells_the_close_when_the_prices_have_settled(desk: Desk, clock: FakeClock) -> None:
    source = desk.source("resting", closes_after=SETTLED_AFTER)
    market = desk(source)
    shows(source, 99.0, clock.now, "AAPL", "MSFT")
    assert prices(await market.quotes(["AAPL", "MSFT"])) == {"AAPL": 99.0, "MSFT": 99.0}

    # The closing auction ended half a minute after the bell, and the source shows it a quarter of an hour later.
    shows(source, 100.0, CLOSE + timedelta(seconds=1), "AAPL", "MSFT")
    for seconds in (5, 61, 19 * 60):
        clock.set(CLOSE + timedelta(seconds=seconds))
        assert await market.closing_quotes(["AAPL", "MSFT"]) == {}
    assert source.count("quotes") == 1, "nobody is asked for what cannot be known yet"

    clock.set(CLOSE + SETTLED_AFTER)
    shows(source, 101.0, CLOSE + timedelta(seconds=38), "AAPL", "MSFT")
    assert prices(await market.closing_quotes(["AAPL", "MSFT"])) == {"AAPL": 101.0, "MSFT": 101.0}
    assert source.calls["quotes"][1:] == [["AAPL", "MSFT"]], "one request for all of them"
    clock.advance(3600)
    assert prices(await market.closing_quotes(["AAPL"])) == {"AAPL": 101.0}
    assert source.count("quotes") == 2, "the price is kept"

    clock.set(CLOSE + timedelta(days=3, hours=-1))  # Monday, an hour before the close
    shows(source, 120.0, clock.now, "AAPL")
    await market.quotes(["AAPL"])
    assert prices(await market.closing_quotes(["AAPL"])) == {"AAPL": 101.0}, "still the close of Friday"
    clock.set(CLOSE + timedelta(days=3, minutes=1))
    assert await market.closing_quotes(["AAPL"]) == {}, "that of Monday is not known yet"
    clock.set(CLOSE + timedelta(days=3) + SETTLED_AFTER)
    assert prices(await market.closing_quotes(["AAPL"])) == {"AAPL": 120.0}


async def test_a_price_of_the_open_session_does_not_tell_the_last_close(desk: Desk, clock: FakeClock) -> None:
    source = desk.source("resting", closes_after=SETTLED_AFTER)
    market = desk(source)
    clock.set(CLOSE + timedelta(days=3, hours=-1))
    shows(source, 120.0, clock.now, "AAPL")
    await market.quotes(["AAPL"])
    assert await market.closing_quotes(["AAPL"]) == {}


async def test_the_trades_after_hours_do_not_tell_the_close(desk: Desk, clock: FakeClock) -> None:
    """The first source follows them, the second rests at the closing price."""
    first = desk.source("moving", closes_after=None)
    second = desk.source("resting", closes_after=SETTLED_AFTER, known=["AAPL", "MSFT"])
    market = desk(first, second)
    clock.set(CLOSE + timedelta(minutes=30))
    shows(first, 107.0, clock.now, "AAPL", "MSFT", "NVDA")
    shows(second, 100.0, CLOSE + timedelta(seconds=1), "AAPL", "MSFT")
    everything = ["AAPL", "MSFT", "NVDA"]
    assert prices(await market.quotes(everything)) == dict.fromkeys(everything, 107.0)
    closing = await market.closing_quotes(everything)
    assert prices(closing) == {"AAPL": 100.0, "MSFT": 100.0}, "nobody tells the close of the third"
    assert closing["AAPL"].source == "resting"
    assert second.calls["quotes"] == [everything]
    for _ in range(4):
        clock.advance(15)
        assert (await market.closing_quotes(everything)).keys() == {"AAPL", "MSFT"}
    assert second.count("quotes") == 1, "the third is not asked for again with every tick"
    # What is shown goes on with the trades after hours.
    assert prices(await market.quotes(["AAPL"])) == {"AAPL": 107.0}
    cached = market.cached_quote("AAPL")
    assert cached is not None and cached.price == 107.0


async def test_a_source_that_is_silent_is_not_asked_for_the_close_with_every_tick(desk: Desk, clock: FakeClock) -> None:
    first = desk.source("moving", closes_after=None)
    second = desk.source("resting", closes_after=SETTLED_AFTER)
    second.errors["quotes"] = UnavailableError("no answer", provider="resting")
    market = desk(first, second)
    clock.set(CLOSE + SETTLED_AFTER)
    await market.quotes(["AAPL"])
    for _ in range(8):
        assert await market.closing_quotes(["AAPL"]) == {}
        clock.advance(15)
    assert second.count("quotes") == 1


async def test_right_after_the_close_the_quote_from_before_is_out_of_date(desk: Desk, clock: FakeClock) -> None:
    source = desk.source("resting", closes_after=SETTLED_AFTER)
    market = desk(source)
    await market.quotes(["AAPL"])
    clock.set(CLOSE + timedelta(seconds=5))
    await market.quotes(["AAPL"])
    assert source.count("quotes") == 2
    clock.advance(40)
    await market.quotes(["AAPL"])
    assert source.count("quotes") == 2, "from then on once a minute"


async def test_generated_prices_tell_the_close_at_once(desk: Desk, clock: FakeClock) -> None:
    market = desk(SyntheticProvider("seed", clock), mode="synthetic")
    before = await market.quotes(["SYN-ALFA", "BTC-USD"])
    clock.set(CLOSE + timedelta(seconds=1))
    closing = await market.closing_quotes(["SYN-ALFA", "BTC-USD"])
    assert closing.keys() == {"SYN-ALFA"}, "a coin has no close"
    assert closing["SYN-ALFA"].ts == CLOSE and closing["SYN-ALFA"].price != before["SYN-ALFA"].price
    assert closing["SYN-ALFA"].price == float((await market.bars("SYN-ALFA", limit=1)).close[-1])


@pytest.mark.parametrize(
    ("close", "day", "before"),
    [
        (CLOSE, FRIDAY, THURSDAY),
        pytest.param(datetime(2026, 12, 24, 18, 0, tzinfo=UTC), date(2026, 12, 24), date(2026, 12, 23), id="half day"),
    ],
)
async def test_the_bar_of_a_session_is_asked_for_when_it_can_be_final(
    desk: Desk, clock: FakeClock, close: datetime, day: date, before: date
) -> None:
    source = desk.source("one", closes_after=None)
    market = desk(source)
    source.published_until = before
    clock.set(close - timedelta(hours=1))
    assert (await market.bars("AAPL")).last_date == before
    asked = source.count("daily_bars")
    for minutes in (0, 5, 19):
        clock.set(close + timedelta(minutes=minutes))
        assert (await market.bars("AAPL")).last_date == before
    assert source.count("daily_bars") == asked, "no source has it yet"
    source.published_until = None
    clock.set(close + SETTLED_AFTER)
    assert (await market.bars("AAPL")).last_date == day
    assert source.count("daily_bars") == asked + 1


@pytest.mark.parametrize("listed", [None, FRIDAY], ids=["listed for years", "listed that day"])
async def test_who_asks_first_after_the_bell_gets_no_provisional_bar(
    desk: Desk, clock: FakeClock, listed: date | None
) -> None:
    """Nobody has asked for the bars of the share before. What its source shows as the bar of the day right after the bell
    is not the closing price yet."""
    source = desk.source("one", closes_after=None)
    source.listed_since = listed
    source.base_price = 100.05
    market = desk(source)
    for minutes in (0, 5, 19):
        clock.set(CLOSE + timedelta(minutes=minutes))
        bars = await market.bars("AAPL", limit=1)
        assert bars.last_date == (None if listed else THURSDAY)
    source.base_price = 100.0
    clock.set(CLOSE + SETTLED_AFTER + timedelta(minutes=15))
    bars = await market.bars("AAPL", limit=1)
    assert (bars.last_date, list(bars.close)) == (FRIDAY, [price_on(FRIDAY, 100.0)])


async def test_a_missing_bar_is_awaited_until_the_sources_have_told_what_there_is(desk: Desk, clock: FakeClock) -> None:
    source = desk.source("one", closes_after=None)
    market = desk(source)
    source.published_until = THURSDAY
    assert (await market.bars("AAPL")).last_date == THURSDAY
    assert await market.awaited_bars(["AAPL"], THURSDAY) == set()
    evening = CLOSE + SETTLED_AFTER + timedelta(minutes=5)

    async def awaited(now: datetime, day: date) -> bool:
        clock.set(now)
        await market.bars("AAPL")
        return await market.awaited_bars(["AAPL"], day) == {"AAPL"}

    source.errors["daily_bars"] = UnavailableError("no answer", provider="one")
    assert await awaited(evening, FRIDAY), "nobody has answered"
    assert await awaited(evening + timedelta(days=3), FRIDAY)
    source.errors.clear()
    assert await awaited(evening + timedelta(days=3, hours=1), date(2026, 12, 21)), "published late"
    assert not await market.awaited_bars(["AAPL"], FRIDAY), "the source has told that there is none"
    # Four sessions without a bar: it has stopped trading.
    assert await awaited(evening + timedelta(days=4), date(2026, 12, 22))
    assert not await awaited(evening + timedelta(days=5), date(2026, 12, 23))
    source.published_until = None
    assert not await awaited(evening + timedelta(days=5, hours=7), date(2026, 12, 23))
    assert (await market.bars("AAPL")).last_date == date(2026, 12, 23)


async def test_the_last_bar_is_renewed_with_the_next_one(desk: Desk, clock: FakeClock) -> None:
    """Late trades and corrections come after the evening on which a bar is stored."""
    source = desk.source("one", closes_after=None)
    market = desk(source)
    clock.set(CLOSE + SETTLED_AFTER)
    source.base_price = 100.05
    evening = await market.bars("AAPL", limit=2)
    source.base_price = 100.0
    clock.advance(3 * 24 * 3600)
    monday = await market.bars("AAPL", limit=3)
    assert [float(price) for price in evening.close] == [price_on(THURSDAY, 100.05), price_on(FRIDAY, 100.05)]
    assert [float(price) for price in monday.close] == [
        price_on(THURSDAY, 100.05),
        price_on(FRIDAY, 100.0),
        price_on(date(2026, 12, 21), 100.0),
    ]


async def test_the_last_bar_is_renewed_by_its_own_source_only(desk: Desk, clock: FakeClock) -> None:
    """The bars of another source can be poorer: Nasdaq gives an index the closing price in all four columns."""
    first, second = desk.source("one", closes_after=None), desk.source("two", closes_after=None)
    second.base_price = 100.05
    market = desk(first, second)
    clock.set(CLOSE + SETTLED_AFTER)
    await market.bars("AAPL")
    first.errors["daily_bars"] = [UnavailableError("no answer", provider="one")]
    clock.advance(3 * 24 * 3600)
    monday = await market.bars("AAPL", limit=2)
    assert first.count("daily_bars") == 2 and second.count("daily_bars") == 1
    assert [float(price) for price in monday.close] == [price_on(FRIDAY), price_on(date(2026, 12, 21), 100.05)]


async def test_a_price_from_before_the_correction_does_not_become_the_close(desk: Desk, clock: FakeClock) -> None:
    """The first source does not answer at the bell. Later it confirms the time of a price that the other one has
    corrected since: seeing it once more does not settle the price."""
    first, second = desk.source("nasdaq", closes_after=None), desk.source("tencent", closes_after=SETTLED_AFTER)
    first.errors["quotes"] = UnavailableError("no answer", provider="nasdaq")
    market = desk(first, second)
    clock.set(CLOSE + timedelta(minutes=5))
    shows(second, 93.57, CLOSE + timedelta(seconds=1), "KO")
    assert prices(await market.quotes(["KO"])) == {"KO": 93.57}
    clock.set(CLOSE + timedelta(minutes=25))
    first.errors.clear()
    shows(first, 93.59, CLOSE, "KO")  # it gives times to the minute
    shows(second, 93.59, CLOSE + timedelta(seconds=38), "KO")
    await market.quotes(["KO"])
    assert prices(await market.closing_quotes(["KO"])) == {"KO": 93.59}
