"""The first answers: how 'live or synthetic' is decided while sources are slow or silent, and what a chart shows
while the history of a symbol is downloaded for the first time."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pytest

from app.core.caller import caller_id_var
from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.pacing import urgency_var
from app.marketdata.providers.base import (
    BASIS_RAW,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    Capability,
    NoDataError,
    UnavailableError,
)
from app.marketdata.service import MarketDataService
from app.marketdata.store import SeriesCoverage
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData, BarData, ChartBars, InstrumentRef, date_to_epoch
from tests.unit.marketdata.fakes import FakeClock, FakeProvider, settle, synthetic_history, wait_until

#: Friday 10:00 in New York, during the session.
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]

type Build = Callable[..., MarketDataService]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
async def build(tmp_path: Path, clock: FakeClock, database_url: str | None) -> AsyncIterator[Build]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    services: list[MarketDataService] = []

    def make(
        providers: Sequence[object], *, mode: str = "auto", limit: float = 5.0, **settings: object
    ) -> MarketDataService:
        values = {"market_data_mode": mode, "market_poller_enabled": True, "market_backfill_years": 1, **settings}
        service = MarketDataService(
            Settings(_env_file=None, **values),  # type: ignore[arg-type]
            database,
            providers,  # type: ignore[arg-type]
            clock=clock,
            self_test_timeout=limit,
        )
        services.append(service)
        return service

    yield make
    for service in services:
        await service.stop()
    await database.dispose()


def source(name: str, clock: FakeClock, *, answers: bool = True) -> FakeProvider:
    """A source of prices; one that does not answer keeps its callers waiting until its gate is opened."""
    provider = FakeProvider(name, PRICES, clock=clock)
    if not answers:
        provider.gate = asyncio.Event()
    return provider


# --------------------------------------------------------------------------------------------- the start


async def test_the_start_does_not_wait_for_any_source(clock: FakeClock, build: Build) -> None:
    silent = source("silent", clock, answers=False)
    service = build([silent, SyntheticProvider(7, clock)])
    async with asyncio.timeout(30):
        await service.start()
    assert service.mode == "connecting"
    service.preload(["SPY"])  # not dropped although nobody knows yet whether prices are real
    reader = asyncio.create_task(service.bars("AAPL"))
    await settle(50)
    assert not reader.done() and service.loading(["AAPL"]) == {"AAPL"}
    assert service.cached_quote("SPY") is None

    assert silent.gate is not None
    silent.gate.set()
    assert await service.ready() == "live"
    assert (await reader).source == "silent"
    await wait_until(lambda: not service.loading(["SPY"], history=True))
    assert [call[0] for call in silent.calls["daily_bars"]].count("SPY") == 1


async def test_the_first_source_that_answers_decides(clock: FakeClock, build: Build) -> None:
    silent, quick = source("silent", clock, answers=False), source("quick", clock)
    service = build([silent, quick, SyntheticProvider(7, clock)])
    await service.start()
    async with asyncio.timeout(30):
        assert await service.ready() == "live"
    assert service.mode_reason == "self-test passed: quotes from quick, history from quick"

    # The source that has not answered yet is asked last from then on ...
    asked = silent.count("quotes")
    async with asyncio.timeout(30):
        assert (await service.quotes(["AAPL"]))["AAPL"].source == "quick"
        assert (await service.bars("MSFT")).source == "quick"
    assert silent.count("quotes") == asked == 1 and silent.count("daily_bars") == 0
    # ... until it answers after all.
    assert silent.gate is not None
    silent.gate.set()
    await wait_until(lambda: not service._is_silent("silent"))
    assert (await service.quotes(["KO"]))["KO"].source == "silent"
    assert silent.count("daily_bars") == 0  # nobody needs its history to decide any more


async def test_quotes_and_history_may_come_from_different_sources(clock: FakeClock, build: Build) -> None:
    quotes, history = source("quotes", clock), source("history", clock)
    quotes.errors["daily_bars"] = NoDataError("none")
    history.errors["quotes"] = NoDataError("none")
    service = build([quotes, history, SyntheticProvider(7, clock)])
    assert await service.ready() == "live"
    assert service.mode_reason == "self-test passed: quotes from quotes, history from history"
    history.errors["daily_bars"] = NoDataError("none")
    assert await build([quotes, history, SyntheticProvider(7, clock)]).ready() == "synthetic"


async def test_without_any_answer_the_limit_decides(clock: FakeClock, build: Build) -> None:
    silent = source("silent", clock, answers=False)
    service = build([silent, SyntheticProvider(7, clock)], limit=0.05)
    await service.start()
    async with asyncio.timeout(30):
        assert await service.ready() == "synthetic"
    assert "no quote and history source answered" in service.mode_reason
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"
    # A late answer does not change the mode by itself; the sources are asked again after a pause (see
    # test_marketdata_mode.py).
    assert silent.gate is not None
    silent.gate.set()
    await settle(50)
    assert service.mode == "synthetic"


async def test_a_stop_while_connecting_leaves_nothing_running(clock: FakeClock, build: Build) -> None:
    before = asyncio.all_tasks()
    service = build([source("silent", clock, answers=False), SyntheticProvider(7, clock)])
    await service.start()
    service.preload(["SPY"])
    await settle()
    await service.stop()
    assert asyncio.all_tasks() - before == set()


async def test_a_configured_mode_is_known_at_once(clock: FakeClock, build: Build) -> None:
    silent = source("silent", clock, answers=False)
    service = build([silent, SyntheticProvider(7, clock)], mode="live")
    assert service.mode == "live"
    async with asyncio.timeout(30):
        await service.start()
        assert await service.ready() == "live"


# ------------------------------------------------------------------------------------------- first history


async def test_a_slow_first_look_at_the_database_does_not_hide_a_finished_download(
    clock: FakeClock, build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = build([source("one", clock)], mode="live")
    await service.resolve("AAPL")
    read, late = service._store.get_series, asyncio.Event()
    looks = 0

    async def slow_once(instrument_id: int, *timeframe: str) -> SeriesCoverage | None:
        nonlocal looks
        looks += 1
        slow = looks == 1
        stored = await read(instrument_id, *timeframe)
        if slow:
            await late.wait()
        return stored

    monkeypatch.setattr(service._store, "get_series", slow_once)
    slow = asyncio.create_task(service.bars("AAPL"))
    await wait_until(lambda: looks == 1)
    assert not (await service.bars("AAPL")).is_empty
    late.set()
    await settle(5)
    assert service._series[(await service.resolve("AAPL")).id] is not None
    assert not (await slow).is_empty


class Paged(FakeProvider):
    """As-traded bars that come in pages: every step waits until the test lets it answer."""

    def __init__(self, clock: FakeClock, *, ex_date: date | None = None) -> None:
        super().__init__(
            "paged", [Capability.LOOKUP, Capability.DAILY_BARS, Capability.SPLITS], clock=clock, bar_basis=BASIS_RAW
        )
        self.complete_split_history = True  # type: ignore[misc]
        self.log: list[tuple[str, str]] = []
        self.steps = {name: asyncio.Event() for name in ("newest", "newest splits", "older", "splits")}
        self.split_list = [] if ex_date is None else [ActionData("AAPL", ex_date, "split", 4.0, "paged")]

    def let(self, *names: str) -> None:
        for name in names:
            self.steps[name].set()

    async def _step(self, name: str, priority: str) -> None:
        self.log.append((name, priority))
        await self.steps[name].wait()

    def _traded(self, bars: BarData) -> BarData:
        for action in self.split_list:
            after = bars.ts >= date_to_epoch(action.ex_date)
            for column in (bars.open, bars.high, bars.low, bars.close):
                column[after] /= action.value
        return bars

    async def newest_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData | None:
        await self._step("newest", priority)
        return self._traded(synthetic_history(instrument.symbol, start, end, source=self.name).tail(100))

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        await self._step("older", priority)
        return self._traded(await super().daily_bars(instrument, start, end, priority=priority))

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        await self._step("splits" if "older" in dict(self.log) else "newest splits", priority)
        return await super().splits(instrument, start, end, priority=priority)


async def test_a_chart_shows_the_newest_page_then_the_checked_one_then_everything(
    clock: FakeClock, build: Build
) -> None:
    paged = Paged(clock, ex_date=date(2026, 12, 1))
    service = build([paged], mode="live")
    valuation = asyncio.create_task(service.bars("AAPL"))
    charts = [asyncio.create_task(service.chart_bars("AAPL", limit=60)) for _ in range(2)]
    await wait_until(lambda: len(paged.log) == 1 and len(service._newest_arrivals) == 1)
    paged.let("newest")
    async with asyncio.timeout(30):
        first, other = await asyncio.gather(*charts)
    assert first.preliminary and first.loading and len(first.bars) == 60
    np.testing.assert_array_equal(first.bars.close, other.bars.close)
    # Nobody else is given unchecked prices, and nothing is stored.
    await settle(50)
    assert not valuation.done() and (await service.bars("AAPL", allow_fetch=False)).is_empty
    assert await service._store.get_series((await service.resolve("AAPL")).id) is None

    paged.let("newest splits")
    await wait_until(lambda: len(paged.log) == 3)
    checked = await service.chart_bars("AAPL", limit=60)
    assert not checked.preliminary and checked.loading
    before = checked.bars.ts < date_to_epoch(date(2026, 12, 1))
    np.testing.assert_allclose(checked.bars.close[before], first.bars.close[before] / 4)
    np.testing.assert_allclose(checked.bars.close[~before], first.bars.close[~before])
    assert not valuation.done()

    paged.let("older", "splits")
    whole = await valuation
    final = await service.chart_bars("AAPL", limit=60)
    assert not final.preliminary and not final.loading and len(whole) > 200
    np.testing.assert_allclose(final.bars.close, checked.bars.close)
    # Every step once, the ones a chart waits for ahead of the older history.
    assert [name for name, _ in paged.log] == ["newest", "newest splits", "older", "splits"]
    assert dict(paged.log)["newest splits"] == PRIORITY_INTERACTIVE
    assert dict(paged.log)["older"] == PRIORITY_BACKFILL
    assert not service._newest.has((await service.resolve("AAPL")).id)


async def test_the_average_volume_needs_the_newest_page_only(clock: FakeClock, build: Build) -> None:
    paged = Paged(clock)
    service = build([paged], mode="live")
    paged.let("newest")
    async with asyncio.timeout(30):
        first = await service.avg_daily_volume("AAPL")
    assert "older" not in dict(paged.log)
    paged.let("newest splits", "older", "splits")
    await wait_until(lambda: not service.loading(["AAPL"], history=True))
    assert (
        first
        == await service.avg_daily_volume("AAPL")
        == pytest.approx((await service.bars("AAPL")).volume[-20:].mean())
    )


async def test_the_average_volume_waits_when_the_page_may_hide_a_split(clock: FakeClock, build: Build) -> None:
    """Three quarters of the days are from before a split, in old shares."""
    paged = Paged(clock, ex_date=date(2026, 12, 10))
    service = build([paged], mode="live")
    paged.let("newest")
    volume = asyncio.create_task(service.avg_daily_volume("AAPL"))
    await wait_until(lambda: len(paged.log) == 2)
    await settle(50)
    assert not volume.done()
    paged.let("newest splits", "older", "splits")
    assert await volume == pytest.approx((await service.bars("AAPL")).volume[-20:].mean())


async def test_a_chart_that_joins_a_queued_download_makes_its_request_urgent(clock: FakeClock, build: Build) -> None:
    """The first request of a download asks for its priority again while it waits for its turn."""
    seen: list[str] = []

    class Queued(Paged):
        async def _step(self, name: str, priority: str) -> None:
            await super()._step(name, priority)
            urgency = urgency_var.get()
            seen.append("none" if urgency is None else urgency())

    paged = Queued(clock)
    service = build([paged], mode="live")
    valuation = asyncio.create_task(service.bars("AAPL"))
    await wait_until(lambda: len(paged.log) == 1)
    assert paged.log[0] == ("newest", PRIORITY_BACKFILL)  # it waits in the queue as background work ...
    chart = asyncio.create_task(service.chart_bars("AAPL", limit=60))
    await wait_until(lambda: len(service._newest_arrivals) == 1)
    paged.let(*paged.steps)
    await asyncio.gather(valuation, chart)
    assert seen[:2] == [PRIORITY_INTERACTIVE, PRIORITY_INTERACTIVE]  # ... until somebody looks at the chart
    assert seen[2:] == ["none", "none"]  # the older history can wait


async def test_without_a_chart_the_newest_page_is_not_urgent(clock: FakeClock, build: Build) -> None:
    paged = Paged(clock)
    paged.let(*paged.steps)
    assert not (await build([paged], mode="live").bars("AAPL")).is_empty
    assert {priority for _, priority in paged.log} == {PRIORITY_BACKFILL}


async def test_a_chart_keeps_preliminary_bars_when_the_splits_cannot_be_checked(clock: FakeClock, build: Build) -> None:
    paged = Paged(clock)
    paged.errors["splits"] = UnavailableError("down")
    paged.let(*paged.steps)
    service = build([paged], mode="live")
    assert (await service.bars("AAPL")).is_empty
    chart = await service.chart_bars("AAPL")
    assert chart.preliminary and not chart.loading and len(chart.bars) == 100


async def test_a_chart_reader_that_leaves_does_not_stop_the_download(clock: FakeClock, build: Build) -> None:
    paged = Paged(clock)
    service = build([paged], mode="live")
    reader = asyncio.create_task(service.chart_bars("AAPL"))
    await wait_until(lambda: len(paged.log) == 1)
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)
    paged.let(*paged.steps)
    await wait_until(lambda: not service.loading(["AAPL"], history=True))
    assert not (await service.bars("AAPL")).is_empty and len(paged.log) == 4


async def test_a_chart_of_a_source_without_pages_waits_for_the_whole_history(clock: FakeClock, build: Build) -> None:
    service = build([source("one", clock)], mode="live")
    chart = await service.chart_bars("AAPL", limit=10)
    assert (chart.preliminary, chart.loading, len(chart.bars)) == (False, False, 10)


async def test_two_users_who_open_the_same_new_symbol_cause_the_requests_once(clock: FakeClock, build: Build) -> None:
    paged = Paged(clock)
    paged.gate = asyncio.Event()
    service = build([paged], mode="live")

    async def visit(user: int) -> ChartBars:
        caller_id_var.set(user)
        return await service.chart_bars("EXMPL")

    visits = [asyncio.create_task(visit(user)) for user in (1, 2, 3)]
    await settle(50)
    paged.gate.set()
    paged.let(*paged.steps)
    charts = await asyncio.gather(*visits)
    assert all(not chart.bars.is_empty for chart in charts)
    await wait_until(lambda: not service.loading(["EXMPL"], history=True))
    assert paged.count("lookup") == 1
    assert [name for name, _ in paged.log] == ["newest", "newest splits", "older", "splits"]
