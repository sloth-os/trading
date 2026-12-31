"""History from before the usual backfill, for readers of a day long ago: prices and the dividends that belong to them."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability, NoDataError, UnavailableError
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData, InstrumentRef

from .fakes import FakeClock, FakeProvider

NOW = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
#: Twenty years before the last session.
USUAL = date(2006, 12, 17)
LONG_AGO = date(1995, 1, 3)
SOURCE = (Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES, Capability.SPLITS, Capability.DIVIDENDS)
DIVIDENDS = [
    ActionData("AAPL", date(1994, 6, 1), "dividend", 0.8, "vendor"),
    ActionData("AAPL", date(1999, 6, 1), "dividend", 0.6, "vendor"),
    ActionData("AAPL", date(2020, 6, 1), "dividend", 0.4, "vendor"),
]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def source(clock: FakeClock) -> FakeProvider:
    vendor = FakeProvider("vendor", SOURCE, clock=clock)
    vendor.dividend_list = list(DIVIDENDS)
    return vendor


Build = Callable[..., MarketDataService]


@pytest.fixture
async def build(tmp_path: Path, database_url: str | None, clock: FakeClock) -> AsyncIterator[Build]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    started: list[MarketDataService] = []

    def make(*providers: Any, mode: str = "live") -> MarketDataService:
        settings = Settings(_env_file=None, market_data_mode=mode, market_poller_enabled=False)  # type: ignore[call-arg]
        started.append(MarketDataService(settings, database, list(providers), clock=clock))
        return started[-1]

    yield make
    for service in started:
        await service.stop()
    await database.dispose()


def asked_since(source: FakeProvider, capability: str) -> list[date]:
    return [call[1] for call in source.calls.get(capability, [])]


async def paid(service: MarketDataService, start: date, end: date) -> list[date]:
    return [action.ex_date for action in await service.actions("AAPL", start=start, end=end, kinds=("dividend",))]


async def test_the_newest_bars_of_a_day_long_ago(build: Build, source: FakeProvider) -> None:
    """A replay world asks for the last bars up to its present, and does not say from when on."""
    service = build(source)
    present = await service.bars("AAPL", limit=2)
    assert len(present) == 2 and asked_since(source, "daily_bars") == [USUAL]

    bars = await service.bars("AAPL", end=LONG_AGO, limit=2)
    assert (len(bars), bars.last_date) == (2, LONG_AGO)
    # Two years, whatever the limit is: indicators need them, and the world does not ask again at every step.
    assert asked_since(source, "daily_bars")[1:] == [LONG_AGO - timedelta(days=732)]
    for day in (0, 1, 30, 4000):
        await service.bars("AAPL", end=LONG_AGO + timedelta(days=day))
    assert source.count("daily_bars") == 2

    # Whoever only looks at what is stored asks for nothing.
    assert (await service.bars("AAPL", end=date(1985, 1, 3), limit=2, allow_fetch=False)).is_empty
    assert source.count("daily_bars") == 2

    chart = await service.prices_as_of(NOW).bars("AAPL", end=LONG_AGO, limit=1000)
    assert len(chart) == 1000 and chart.last_date == LONG_AGO
    assert (await service.bars_many(["AAPL"], end=LONG_AGO))["AAPL"].last_date == LONG_AGO
    assert await service.avg_daily_volume("AAPL", end=LONG_AGO) == pytest.approx(1_000_000.0)
    assert (await service.bars("AAPL", end=date(1985, 1, 3), limit=2)).last_date == date(1985, 1, 3)
    assert (await service.bars("AAPL", end=date(1979, 1, 3), limit=2)).is_empty
    assert source.count("daily_bars") == 3, "the second reader who wants older bars gets all there are"


async def test_a_share_that_was_not_listed_yet(build: Build, source: FakeProvider) -> None:
    source.listed_since = date(1998, 5, 1)
    service = build(source)
    for _ in range(3):
        assert (await service.bars("AAPL", end=LONG_AGO, limit=2)).is_empty
    assert source.count("daily_bars") == 1, "bars that begin later are an answer"
    bars = await service.bars("AAPL", end=date(1998, 5, 5), limit=9)
    assert (bars.first_date, bars.last_date) == (date(1998, 5, 1), date(1998, 5, 5))


async def test_the_dividends_of_early_years(build: Build, source: FakeProvider, clock: FakeClock) -> None:
    """A backtest over old prices, or a world that begins there, books the dividends of these years, too."""
    service = build(source)
    await service.bars("AAPL")
    assert await paid(service, date(1990, 1, 1), NOW.date()) == [date(2020, 6, 1)]
    assert asked_since(source, "dividends") == [USUAL]

    await service.bars("AAPL", start=date(1998, 1, 2))
    assert await paid(service, date(1998, 1, 2), NOW.date()) == [date(1999, 6, 1), date(2020, 6, 1)]
    await service.bars("AAPL", end=LONG_AGO, limit=2)
    assert await paid(service, date(1993, 1, 1), LONG_AGO) == [date(1994, 6, 1)]
    assert asked_since(source, "dividends")[1:] == [date(1998, 1, 2), date(1980, 1, 1)]
    for _ in range(3):
        await paid(service, date(1990, 1, 1), NOW.date())
    assert source.count("dividends") == 3, "asked once for each earlier start"

    # On the next days only what is new is asked for, also after a restart.
    clock.set(NOW + timedelta(days=3))
    again = build(source)
    for reader in (service, again):
        assert await paid(reader, date(1990, 1, 1), LONG_AGO) == [date(1994, 6, 1)]
    assert set(asked_since(source, "dividends")[3:]) == {NOW.date() - timedelta(days=30)}


async def test_marks_of_an_earlier_version(build: Build, source: FakeProvider) -> None:
    """The mark that the dividends are known did not say since when. That was the usual start of its day."""
    service = build(source)
    await service.bars("AAPL")
    await service.actions("AAPL")
    known = await service.resolve("AAPL")
    mark = {name: value for name, value in known.meta["dividend_history"].items() if name != "from"}
    await service._store.update_instrument(known.id, {"meta": {**known.meta, "dividend_history": mark}})
    restarted = build(source)
    assert await paid(restarted, date(1990, 1, 1), NOW.date()) == [date(2020, 6, 1)]
    assert source.count("dividends") == 1, "the usual history is there"
    await restarted.bars("AAPL", start=date(1998, 1, 2))
    assert await paid(restarted, date(1990, 1, 1), NOW.date()) == [date(1999, 6, 1), date(2020, 6, 1)]


async def test_sources_that_do_not_tell_dividends(build: Build, source: FakeProvider, clock: FakeClock) -> None:
    service = build(source)
    await service.bars("AAPL")
    await service.actions("AAPL")
    source.errors["dividends"] = UnavailableError("down")
    await service.bars("AAPL", end=LONG_AGO, limit=2)
    for _ in range(4):
        assert await paid(service, date(1990, 1, 1), NOW.date()) == [date(2020, 6, 1)]
    assert source.count("dividends") == 2, "not asked again at once"
    del source.errors["dividends"]
    clock.advance(11 * 60)
    assert await paid(service, date(1990, 1, 1), LONG_AGO) == [date(1994, 6, 1)]

    # Neither an answer nor a failure: the source has no data at the moment.
    source.errors["dividends"] = NoDataError("nothing")
    await service.bars("AAPL", start=date(1981, 1, 5))
    known = await service.resolve("AAPL")
    later = {**known.meta["dividend_history"], "from": "1995-01-01"}
    await service._store.update_instrument(known.id, {"meta": {**known.meta, "dividend_history": later}})
    third, asked = build(source), source.count("splits")
    for _ in range(4):
        assert await paid(third, date(1990, 1, 1), LONG_AGO) == [date(1994, 6, 1)]
    assert source.count("splits") == asked + 1, "nor the others because of it"

    silent = FakeProvider("silent", SOURCE[:4], clock=clock)  # no source of dividends at all
    other = build(silent)
    await other.bars("MSFT", end=LONG_AGO, limit=2)
    asked = silent.count("splits")
    for _ in range(4):
        await other.actions("MSFT")
    assert silent.count("splits") <= asked + 1


@pytest.mark.parametrize("day", [date(1990, 1, 2), date(2000, 3, 1), date(2006, 12, 18), date(2024, 5, 6)])
async def test_the_generated_market_covers_every_day(build: Build, clock: FakeClock, day: date) -> None:
    """It begins with the year 1990."""
    generator = SyntheticProvider(1, clock)
    service = build(generator, mode="synthetic")
    bars = await service.bars("SYN-ALFA", end=day)
    assert bars.last_date == day and (len(bars) >= 500 or bars.first_date == day)
    asked: list[date] = []
    tell = generator.dividends

    async def dividends(instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        asked.append(start)
        return await tell(instrument, start, end)

    generator.dividends = dividends  # type: ignore[method-assign]
    for _ in range(3):
        paid = await service.actions("SYN-ALFA", end=day, kinds=("dividend",))
    assert len(asked) == 1 and asked[0] <= day
    assert paid == await tell(await service.resolve("SYN-ALFA"), date(1980, 1, 1), day)
