"""Splits and dividends that are announced ahead of time. A company may put one off, change it or give it up: until its
ex-date it is as good as the last word of its source."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData

from .fakes import FakeClock, FakeProvider, TradedProvider, price_on

#: Thursday 2026-12-17, an hour after the close. The split is announced for the following Monday (New York: 9:00 UTC is
#: 4:00, when trading before the opening begins).
THURSDAY = datetime(2026, 12, 17, 22, 0, tzinfo=UTC)
MONDAY, WEDNESDAY = date(2026, 12, 21), date(2026, 12, 23)
MONDAY_EARLY = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def split(day: date, ratio: float = 0.1, source: str = "calendar") -> ActionData:
    return ActionData("AAPL", day, "split", ratio, source)


def dividend(day: date) -> ActionData:
    return ActionData("AAPL", day, "dividend", 0.25, "history")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(THURSDAY)


class Desk:
    """A service with bars, a split history that notes a split when it has happened, and a calendar of announced ones."""

    def __init__(self, db: Database, clock: FakeClock, *, as_traded: bool) -> None:
        self.clock = clock
        kind = TradedProvider if as_traded else FakeProvider
        self.bars = kind("bars", [Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES], clock=clock)
        self.history = FakeProvider("history", [Capability.SPLITS, Capability.DIVIDENDS], clock=clock)
        self.calendar = FakeProvider("calendar", [Capability.SPLITS], clock=clock)
        self.calendar.complete_split_history = False  # type: ignore[misc]
        settings = Settings(_env_file=None, market_data_mode="live", market_poller_enabled=False)  # type: ignore[call-arg]
        providers = [self.bars, self.history, self.calendar]
        self.service = MarketDataService(settings, db, providers, clock=clock)  # type: ignore[arg-type]

    async def splits(self) -> list[ActionData]:
        return await self.service.actions("AAPL", kinds=("split",))

    async def dividends(self) -> list[ActionData]:
        return await self.service.actions("AAPL", kinds=("dividend",))


@pytest.fixture(params=[False, True], ids=["adjusted bars", "bars as traded"])
async def desk(
    tmp_path: Path, database_url: str | None, clock: FakeClock, request: pytest.FixtureRequest
) -> AsyncIterator[Desk]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    built = Desk(database, clock, as_traded=request.param)
    yield built
    await built.service.stop()
    await database.dispose()


async def test_a_split_that_is_put_off_counts_on_its_new_day_only(desk: Desk, clock: FakeClock) -> None:
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [split(MONDAY)]

    clock.advance(25 * 3600)
    desk.calendar.split_list = [split(WEDNESDAY)]
    assert await desk.splits() == [split(WEDNESDAY)]

    # The bars keep their basis on Monday and change it on Wednesday.
    clock.set(MONDAY_EARLY + timedelta(hours=14))
    monday = await desk.service.bars("AAPL", limit=1)
    assert float(monday.close[-1]) == price_on(MONDAY)
    desk.history.split_list = [split(WEDNESDAY, source="history")]
    clock.set(MONDAY_EARLY + 2 * DAY)
    wednesday = await desk.service.bars("AAPL", limit=1)
    assert float(wednesday.close[-1]) == pytest.approx(price_on(date(2026, 12, 22)) * 10)
    assert [(item.ex_date, item.value) for item in await desk.splits()] == [(WEDNESDAY, 0.1)]


async def test_a_split_that_is_given_up_is_forgotten(desk: Desk, clock: FakeClock) -> None:
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [split(MONDAY)]
    clock.advance(25 * 3600)
    desk.calendar.split_list = []
    assert await desk.splits() == []


async def test_nobody_looked_while_it_was_put_off(desk: Desk, clock: FakeClock) -> None:
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [split(MONDAY)]
    clock.set(datetime(2027, 1, 6, 15, 0, tzinfo=UTC))
    desk.calendar.split_list = [split(date(2027, 1, 4))]
    desk.history.split_list = [split(date(2027, 1, 4), source="history")]
    assert [item.ex_date for item in await desk.splits()] == [date(2027, 1, 4)]


async def test_bars_of_the_night_before_do_not_keep_a_split_that_is_given_up(desk: Desk, clock: FakeClock) -> None:
    """Bars and dividends change their basis at midnight, the books only when trading begins."""
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [split(MONDAY)]
    heard: list[ActionData] = []
    desk.service.add_split_listener(heard.append)
    clock.set(MONDAY_EARLY - timedelta(hours=3))
    await desk.service.bars("AAPL")

    desk.calendar.split_list = []
    clock.set(MONDAY_EARLY)
    assert await desk.service.confirm_split(split(MONDAY), since=MONDAY_EARLY) is None
    for days in range(4):
        clock.set(MONDAY_EARLY + days * DAY + timedelta(hours=14))
        bars = await desk.service.bars("AAPL", limit=3)
        assert [float(price) for price in bars.close] == [
            price_on(datetime.fromtimestamp(int(ts), tz=UTC).date()) for ts in bars.ts
        ]
    assert not heard and await desk.splits() == []


async def test_a_calendar_that_does_not_answer_puts_nothing_off(desk: Desk, clock: FakeClock) -> None:
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [split(MONDAY)]
    clock.advance(25 * 3600)
    desk.calendar.errors["splits"] = UnavailableError("down")
    assert await desk.splits() == [split(MONDAY)]


async def test_what_has_happened_stays_when_the_calendar_has_moved_on(desk: Desk, clock: FakeClock) -> None:
    desk.calendar.split_list = [split(MONDAY)]
    clock.set(MONDAY_EARLY + timedelta(hours=8))
    assert await desk.splits() == [split(MONDAY)]
    # It drops old entries, and corrects the date of this one after the books have followed it.
    for later, listed in ((2 * DAY, []), (4 * DAY, [split(date(2026, 12, 22))])):
        clock.set(MONDAY_EARLY + later)
        desk.calendar.split_list = listed
        assert await desk.splits() == [split(MONDAY)]


async def test_the_second_split_of_a_year_may_have_the_ratio_of_the_first(desk: Desk) -> None:
    first = split(date(2026, 2, 2), source="history")
    desk.history.split_list = [first]
    desk.calendar.split_list = [split(MONDAY)]
    assert await desk.splits() == [first, split(MONDAY)]


@pytest.mark.parametrize("instead", [[dividend(WEDNESDAY)], []], ids=["put off", "given up"])
async def test_a_dividend_that_does_not_come_on_its_day_is_forgotten(
    desk: Desk, clock: FakeClock, instead: list[ActionData]
) -> None:
    """Or the account would be paid for both days."""
    desk.history.dividend_list = [dividend(MONDAY)]
    assert await desk.dividends() == [dividend(MONDAY)]
    clock.advance(25 * 3600)
    desk.history.dividend_list = instead
    assert await desk.dividends() == instead


async def test_a_dividend_stays_when_nobody_answers_and_when_its_day_has_come(desk: Desk, clock: FakeClock) -> None:
    desk.history.dividend_list = [dividend(MONDAY)]
    assert await desk.dividends() == [dividend(MONDAY)]
    clock.advance(25 * 3600)
    desk.history.errors["dividends"] = UnavailableError("down")
    assert await desk.dividends() == [dividend(MONDAY)]
    desk.history.errors.clear()
    desk.history.dividend_list = []
    clock.set(MONDAY_EARLY + timedelta(hours=14))
    assert await desk.dividends() == [dividend(MONDAY)]
