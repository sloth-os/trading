"""The first answers after a start: how 'live or synthetic' is decided while sources are slow or silent."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability, NoDataError
from app.marketdata.service import MarketDataService
from app.marketdata.store import SeriesCoverage
from app.marketdata.synthetic import SyntheticProvider
from tests.unit.marketdata.fakes import FakeClock, FakeProvider, settle, wait_until

#: Friday 10:00 in New York, during the session.
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]

type Build = Callable[..., MarketDataService]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
async def build(tmp_path: Path, clock: FakeClock) -> AsyncIterator[Build]:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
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
    async with asyncio.timeout(1):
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
    async with asyncio.timeout(1):
        assert await service.ready() == "live"
    assert service.mode_reason == "self-test passed: quotes from quick, history from quick"

    # The source that has not answered yet is asked last from then on ...
    asked = silent.count("quotes")
    async with asyncio.timeout(1):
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
    async with asyncio.timeout(1):
        assert await service.ready() == "synthetic"
    assert "no quote and history source answered" in service.mode_reason
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"
    # A late answer does not turn generated accounts into real ones: the decision stands until the next start.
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
    async with asyncio.timeout(1):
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
