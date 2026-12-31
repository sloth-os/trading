"""Prices as of a past moment: a replay world keeps the prices per share of the day it was created on, whenever a split
since then came to be known and however its source treats its history."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData, BarData

from .fakes import FakeClock, FakeProvider, TradedProvider, price_on, wait_until

#: Friday 2026-12-18 at noon in New York; the share splits on the Monday after.
NOON = datetime(2026, 12, 18, 17, 0, tzinfo=UTC)
EVENING = NOON + timedelta(hours=5)
MIDNIGHT = datetime(2026, 12, 21, 5, 0, tzinfo=UTC)
OPENING = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
FRIDAY, EX_DATE = date(2026, 12, 18), date(2026, 12, 21)
#: The day of a dividend that was paid per old share.
PAID = date(2026, 12, 10)
SOURCE = (Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES, Capability.SPLITS, Capability.DIVIDENDS)


@dataclass
class Shown:
    """What everybody was shown at one moment."""

    at: datetime
    bars: BarData
    dividends: list[ActionData]


class Desk:
    def __init__(self, db: Database, ratio: float) -> None:
        self.clock = FakeClock(NOON)
        self.source = TradedProvider("vendor", SOURCE, clock=self.clock)
        self.source.traded_splits = [(EX_DATE, ratio)]
        self.source.dividend_list = [ActionData("AAPL", PAID, "dividend", 0.5, "vendor")]
        self.source.closes_after = timedelta(minutes=20)  # type: ignore[misc]
        self.ratio = ratio
        settings = Settings(_env_file=None, market_data_mode="live", market_poller_enabled=False)  # type: ignore[call-arg]
        self.service = MarketDataService(settings, db, [self.source], clock=self.clock)

    def tell(self) -> None:
        self.source.split_list = [ActionData("AAPL", EX_DATE, "split", self.ratio, "vendor")]

    async def quote(self) -> None:
        """The price of the moment, with the previous close as the source names it."""
        now = self.clock()
        day = EX_DATE if now >= OPENING else FRIDAY
        if now >= OPENING + timedelta(days=1):
            day = EX_DATE + timedelta(days=1)
        opened = OPENING + (day - EX_DATE)
        before = {FRIDAY: date(2026, 12, 17), EX_DATE: FRIDAY}.get(day, EX_DATE)
        self.source.quote_overrides["AAPL"] = {
            "price": price_on(day),
            "prev_close": price_on(before),
            "ts": min(now, opened + timedelta(hours=6.5)),
        }
        await self.service.quotes(["AAPL"])
        await wait_until(lambda: not self.service._tasks)

    async def shown(self) -> Shown:
        bars = await self.service.bars("AAPL", limit=12)
        await wait_until(lambda: not self.service._tasks)
        return Shown(self.clock(), bars, await self.service.actions("AAPL", start=PAID, end=PAID))


@pytest.fixture
async def db(tmp_path: Path, database_url: str | None) -> AsyncIterator[Database]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield database
    await database.dispose()


async def assert_unchanged(desk: Desk, then: Shown) -> None:
    prices = desk.service.prices_as_of(then.at)
    now = await prices.bars("AAPL", end=then.bars.last_date, limit=12)
    assert now.ts.tolist() == then.bars.ts.tolist()
    for column in ("open", "high", "low", "close", "volume"):
        np.testing.assert_allclose(getattr(now, column), getattr(then.bars, column), rtol=1e-9, err_msg=str(then.at))
    paid = await prices.actions("AAPL", start=PAID, end=PAID)
    assert [action.value for action in paid] == pytest.approx([action.value for action in then.dividends])


STEPS = [
    NOON,
    EVENING,
    MIDNIGHT + timedelta(minutes=5),
    MIDNIGHT + timedelta(hours=5),
    OPENING + timedelta(minutes=1),
    OPENING + timedelta(minutes=2),
    OPENING + timedelta(minutes=17),
    OPENING + timedelta(minutes=18),
    OPENING + timedelta(hours=7),
    OPENING + timedelta(days=1, minutes=1),
    OPENING + timedelta(days=1, hours=7),
]


TOLD = {
    "days before": NOON,
    "in the night": MIDNIGHT + timedelta(hours=1),
    "at the opening": OPENING,
    "a day later": OPENING + timedelta(days=1),
    "never": None,
}
REWRITTEN = {
    "as traded": None,
    "rewritten on friday": EVENING - timedelta(minutes=5),
    "rewritten at midnight": MIDNIGHT,
    "rewritten in the evening": OPENING + timedelta(hours=8),
}


@pytest.mark.parametrize("rewritten", REWRITTEN)
@pytest.mark.parametrize("told", TOLD)
async def test_what_was_shown_once_stays(db: Database, told: str, rewritten: str) -> None:
    """At every moment everybody gets prices per share of the day. Whoever goes on from one of these moments finds the
    same prices, volumes and dividends in the days before it later on."""
    ratio = 4.0 if (list(TOLD).index(told) + list(REWRITTEN).index(rewritten)) % 2 else 0.1
    desk, noted, rewrites = Desk(db, ratio), TOLD[told], REWRITTEN[rewritten]
    if rewrites is not None:
        desk.source.rewrites_history(rewrites)
    seen: list[Shown] = []
    for moment in STEPS:
        desk.clock.set(moment)
        if noted is not None and moment >= noted:
            desk.tell()
        await desk.quote()
        await desk.service.refresh_actions("AAPL", since=moment)
        seen.append(await desk.shown())
        for then in seen:
            await assert_unchanged(desk, then)
        desk.clock.advance(1)
    first, last = seen[0].bars, seen[-1].bars
    # The split did change what everybody else sees.
    assert last.close[-1] == pytest.approx(price_on(EX_DATE + timedelta(days=1)) / ratio)
    day = first.last_date
    assert last.window(day, day).close[0] == pytest.approx(first.close[-1] / ratio)
    assert seen[-1].dividends[0].value == pytest.approx(0.5 / ratio)
    await desk.service.stop()


async def test_a_world_goes_on_after_the_split(db: Database) -> None:
    """Days after the ex-date come per share of the world, too: without a jump, with the split among its events for those
    who came after it only."""
    desk = Desk(db, 4.0)
    desk.tell()
    before, after = NOON, OPENING + timedelta(hours=1)
    await desk.shown()
    desk.clock.set(OPENING + timedelta(days=4, hours=8))
    old, new = desk.service.prices_as_of(before), desk.service.prices_as_of(after)
    present = await desk.service.bars("AAPL", limit=6)
    assert (await new.bars("AAPL", limit=6)).close.tolist() == pytest.approx(present.close.tolist())
    bars = await old.bars("AAPL", limit=6)
    assert bars.first_date is not None and bars.first_date < EX_DATE
    assert bars.close.tolist() == pytest.approx((present.close * 4).tolist())
    assert bars.volume.tolist() == pytest.approx((present.volume / 4).tolist())
    assert await old.avg_daily_volume("AAPL", window=6) == pytest.approx(float(present.volume.mean()) / 4)
    many = await old.bars_many(["AAPL", "NOPE!"], start=FRIDAY)
    assert many.keys() == {"AAPL"} and many["AAPL"].close[-1] == pytest.approx(bars.close[-1])
    assert await old.actions("AAPL", kinds=("split",)) == []
    assert [split.ex_date for split in await new.actions("AAPL", kinds=("split",))] == [EX_DATE]
    assert (await old.actions("AAPL", kinds=("dividend",)))[0].value == pytest.approx(0.5)
    assert (await new.actions("AAPL", kinds=("dividend",)))[0].value == pytest.approx(0.125)
    await desk.service.stop()


async def test_a_share_that_nobody_knew_before_the_split(db: Database) -> None:
    """The world is older than the split, its first look at the share is not."""
    desk = Desk(db, 4.0)
    desk.source.rewrites_history(MIDNIGHT)
    desk.tell()
    desk.clock.set(OPENING + timedelta(days=2))
    bars = await desk.service.prices_as_of(NOON).bars("AAPL", end=FRIDAY, limit=1)
    present = await desk.service.bars("AAPL", end=FRIDAY, limit=1)
    assert present.close[0] == pytest.approx(price_on(FRIDAY) / 4)
    # Nothing was shown before, so that either basis does; it has to stay the same.
    for days in (3, 10):
        desk.clock.set(OPENING + timedelta(days=days))
        again = await desk.service.prices_as_of(NOON).bars("AAPL", end=FRIDAY, limit=1)
        assert again.close[0] == pytest.approx(bars.close[0])
    await desk.service.stop()


async def test_minutes_of_a_session(db: Database) -> None:
    """Intraday bars come as traded."""
    desk = Desk(db, 4.0)
    desk.tell()
    source = FakeProvider("minutes", [Capability.INTRADAY_BARS], clock=desk.clock)
    settings = Settings(_env_file=None, market_data_mode="live", market_poller_enabled=False)  # type: ignore[call-arg]
    service = MarketDataService(settings, db, [desk.source, source], clock=desk.clock)
    await service.bars("AAPL", limit=1)
    desk.clock.set(OPENING + timedelta(hours=1))
    present = await service.bars("AAPL", timeframe="1m")
    assert not present.is_empty and present.close[-1] == pytest.approx(10.2)
    old = await service.prices_as_of(NOON).bars("AAPL", timeframe="1m")
    assert old.close[-1] == pytest.approx(40.8) and old.volume.sum() == pytest.approx(present.volume.sum() / 4)
    new = await service.prices_as_of(OPENING).bars("AAPL", timeframe="1m")
    assert new.close.tolist() == present.close.tolist()
    await service.stop()


async def test_generated_prices_never_split(db: Database) -> None:
    clock = FakeClock(NOON)
    settings = Settings(_env_file=None, market_data_mode="synthetic", market_poller_enabled=False)  # type: ignore[call-arg]
    service = MarketDataService(settings, db, [SyntheticProvider(1, clock)], clock=clock)
    present = await service.bars("SYN-ALFA", limit=5)
    clock.set(NOON + timedelta(days=30))
    later = await service.prices_as_of(NOON).bars("SYN-ALFA", end=present.last_date, limit=5)
    assert later.close.tolist() == present.close.tolist()
    await service.stop()
