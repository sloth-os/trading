"""Data loaded before anybody asks for it, the day change of round-the-clock instruments, English names, key
figures of a second source, and sources that refuse batches."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import ClassVar

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.pacing import idle_work_var
from app.marketdata.providers.base import (
    BASIS_RAW,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    Capability,
    NoDataError,
    SymbolNotSupportedError,
    UnavailableError,
    UnknownBatchSymbolError,
)
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import BarData, InstrumentRef, QuoteData, SearchHit
from tests.unit.marketdata.fakes import FakeClock, FakeProvider, price_on, settle, wait_until

#: Friday 10:00 in New York, during the session.
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]
CLASSES = ("equity", "etf", "index")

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

    def make(providers: Sequence[object], mode: str = "live", **settings: object) -> MarketDataService:
        values = {"market_data_mode": mode, "market_poller_enabled": True, "market_backfill_years": 1, **settings}
        service = MarketDataService(
            Settings(_env_file=None, **values),  # type: ignore[arg-type]
            database,
            providers,  # type: ignore[arg-type]
            clock=clock,
        )
        services.append(service)
        return service

    yield make
    for service in services:
        await service.stop()
    await database.dispose()


# ------------------------------------------------------------------------------------------ loading ahead


async def test_instruments_come_in_the_order_asked_for_not_in_the_order_they_were_found(
    clock: FakeClock, build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FakeProvider("stocks", PRICES, clock=clock, asset_classes=CLASSES)
    service = build([source])
    resolve, others_found = service.resolve, asyncio.Event()

    async def first_is_slowest(symbol: str) -> InstrumentRef:
        if symbol == "SPY":
            await others_found.wait()
        found = await resolve(symbol)
        others_found.set()
        return found

    monkeypatch.setattr(service, "resolve", first_is_slowest)
    assert list(await service.quotes(["SPY", "^SPX"])) == ["SPY", "^SPX"]
    assert source.calls["quotes"] == [["SPY", "^SPX"]]


async def test_the_first_pages_are_loaded_before_anybody_asks(clock: FakeClock, build: Build) -> None:
    stocks = FakeProvider("stocks", PRICES, clock=clock, asset_classes=CLASSES)
    crypto = FakeProvider("crypto", PRICES, clock=clock, asset_classes=("crypto",))
    service = build([stocks, crypto])
    stocks.gate = crypto.gate = asyncio.Event()
    wanted = ["SPY", "^SPX", "BTC-USD", "SPY", "not a symbol"]
    service.preload(wanted)  # returns at once: nobody waits for the sources
    symbols = {"SPY", "^SPX", "BTC-USD"}
    assert service.loading(symbols) == service.loading(symbols, history=True) == symbols
    stocks.gate.set()
    await wait_until(lambda: not service.loading(symbols, history=True))
    assert service.loading(symbols) == set()
    assert stocks.calls["quotes"] == [["SPY", "^SPX"]] and crypto.calls["quotes"] == [["BTC-USD"]]
    assert stocks.count("lookup") == crypto.count("lookup") == 0  # their listings are known
    assert [call[0] for call in stocks.calls["daily_bars"]] == ["SPY", "^SPX"]
    for symbol in symbols:
        assert not (await service.bars(symbol, allow_fetch=False)).is_empty
    index = await service.resolve("^SPX")
    assert (index.name, index.asset_class, index.tradable) == ("S&P 500 Index", "index", False)


async def test_nothing_is_loaded_ahead_in_synthetic_mode_or_without_the_poller(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", PRICES, clock=clock)
    build([source, SyntheticProvider(7, clock)], mode="synthetic").preload(["SPY"])
    asleep = build([source], market_poller_enabled=False)
    asleep.preload(["SPY"])
    await settle()
    assert asleep.loading(["SPY"]) == asleep.loading(["SPY"], history=True) == set()
    assert source.calls == {}


async def test_loading_ahead_is_idle_work_until_a_user_joins(clock: FakeClock, build: Build) -> None:
    seen: list[tuple[str, bool]] = []

    class Slow(FakeProvider):
        async def daily_bars(
            self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
        ) -> BarData:
            work = idle_work_var.get()
            assert self.gate is not None
            await self.gate.wait()
            seen.append((instrument.symbol, work is not None and not work.wanted))
            return await super().daily_bars(instrument, start, end, priority=priority)

    source = Slow("one", PRICES, clock=clock)
    service = build([source])
    source.gate = asyncio.Event()
    source.gate.set()
    await service.quotes(["SPY", "QQQ"])
    source.gate.clear()
    service.preload(["SPY", "QQQ"])
    await wait_until(lambda: ("bars", service._instruments["SPY"].id) in service._flights)
    user = asyncio.create_task(service.bars("SPY"))
    await settle(200)
    other = asyncio.create_task(service.bars("AAPL"))
    await settle(200)
    source.gate.set()
    await asyncio.gather(user, other)
    await wait_until(lambda: not service.loading(["SPY", "QQQ"], history=True))
    assert dict(seen) == {"SPY": False, "AAPL": False, "QQQ": True}


async def test_a_symbol_without_a_price_does_not_load_forever(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", PRICES, clock=clock)
    source.errors["quotes"] = UnavailableError("down")
    service = build([source])
    assert service.loading(["AAPL"]) == {"AAPL"}  # nobody has asked yet
    await service.quotes(["AAPL"])
    assert service.loading(["AAPL"]) == set()
    source.errors.clear()
    await service.quotes(["AAPL"])
    assert service.cached_quote("AAPL") is not None and service.loading(["AAPL"]) == set()


async def test_a_price_from_before_the_opening_is_still_to_come(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", PRICES, clock=clock)
    service = build([source])
    clock.set(datetime(2026, 12, 17, 23, 0, tzinfo=UTC))  # Thursday evening, the closing price has settled
    await service.quotes(["SPY"])
    clock.set(datetime(2026, 12, 18, 7, 0, tzinfo=UTC))  # before the pre-market: it is the latest price there is
    assert service.loading(["SPY"]) == set()
    clock.set(datetime(2026, 12, 18, 14, 39, tzinfo=UTC))  # the market has been open for nine minutes
    assert service.loading(["SPY"]) == {"SPY"}
    service.watch(["SPY"], tier="warm")
    await service.poll_once()
    assert service.loading(["SPY"]) == set()
    clock.advance(75)  # the poller comes round about once a minute
    assert service.loading(["SPY"]) == set()
    clock.advance(600)
    source.errors["quotes"] = UnavailableError("down")
    assert service.loading(["SPY"]) == {"SPY"}
    service.watch(["SPY"], tier="warm")
    await service.poll_once()
    assert service.loading(["SPY"]) == set()  # asked for in vain: nobody is kept waiting


async def test_failed_preloading_ends(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", PRICES, clock=clock)
    source.errors = {"quotes": UnavailableError("down"), "daily_bars": UnavailableError("down")}
    service = build([source])
    service.preload(["SPY", "QQQ"])
    await wait_until(lambda: not service.loading(["SPY", "QQQ"], history=True))
    assert source.count("daily_bars") == 2 and service.loading(["SPY", "QQQ"]) == set()


# ------------------------------------------------------------------------------------ change since yesterday


def crypto_source(clock: FakeClock) -> FakeProvider:
    source = FakeProvider("crypto", PRICES, clock=clock, asset_classes=("crypto",))
    source.quote_overrides["BTC-USD"] = {"prev_close": None}  # the exchange names no previous close
    return source


async def test_round_the_clock_quotes_get_the_close_of_the_day_before(clock: FakeClock, build: Build) -> None:
    source = crypto_source(clock)
    service = build([source])
    await service.quotes(["BTC-USD"])

    def close() -> float | None:
        quote = service.cached_quote("BTC-USD")
        return None if quote is None else quote.prev_close

    await wait_until(lambda: close() is not None)
    assert close() == price_on(date(2026, 12, 17))
    [(symbol, first, last, _)] = source.calls["daily_bars"]
    assert (symbol, first, last) == ("BTC-USD", date(2026, 12, 17), date(2026, 12, 17))  # one bar, no history
    clock.advance(20)
    assert (await service.quotes(["BTC-USD"]))["BTC-USD"].change_pct is not None
    assert source.count("daily_bars") == 1

    clock.set(datetime(2026, 12, 19, 0, 0, 30, tzinfo=UTC))  # a new day, on a Saturday
    await service.quotes(["BTC-USD"])
    await wait_until(lambda: close() is not None)
    assert close() == price_on(date(2026, 12, 18))


async def test_a_missing_day_is_not_asked_for_with_every_quote(clock: FakeClock, build: Build) -> None:
    source = crypto_source(clock)
    source.errors["daily_bars"] = NoDataError("not published yet")
    service = build([source])
    for _ in range(4):
        await service.quotes(["BTC-USD"])
        await wait_until(lambda: not service.loading(["BTC-USD"]))
        clock.advance(20)
    assert source.count("daily_bars") == 1
    source.errors.clear()
    clock.advance(300)
    await service.quotes(["BTC-USD"])
    await wait_until(lambda: not service.loading(["BTC-USD"]))
    quote = service.cached_quote("BTC-USD")
    assert quote is not None and quote.prev_close is not None


# --------------------------------------------------------------------------------------------- indices


async def test_index_history_on_the_raw_basis_needs_no_split_history(clock: FakeClock, build: Build) -> None:
    source = FakeProvider(
        "raw",
        [*PRICES, Capability.SPLITS, Capability.DIVIDENDS],
        clock=clock,
        asset_classes=CLASSES,
        bar_basis=BASIS_RAW,
    )
    service = build([source])
    assert (await service.bars("^SPX")).last_date == date(2026, 12, 17)
    assert await service.actions("^SPX") == []
    assert source.count("splits") == source.count("dividends") == 0


async def test_a_source_without_a_company_page_keeps_its_prices(clock: FakeClock, build: Build) -> None:
    """Opening the page of a fund asks for statements it does not have; that says nothing about its quotes."""
    source = FakeProvider("one", [*PRICES, Capability.FINANCIALS], clock=clock)
    source.errors["financials"] = SymbolNotSupportedError("no statements for funds")
    service = build([source])
    assert await service.financials("SPY") == {}
    assert set(await service.quotes(["SPY"])) == {"SPY"}
    clock.advance(3600)
    assert set(await service.quotes(["SPY"])) == {"SPY"} and source.count("quotes") == 2


# ------------------------------------------------------------------------------- names, figures, minute line


class Translating(FakeProvider):
    """Finds instruments under local names; the English ones come from a second request."""

    LOCAL: ClassVar = {"AAPL": "苹果", "APLE": "Apple Hospitality", "MSFT": "微软"}
    ENGLISH: ClassVar = {"AAPL": "Apple Inc.", "MSFT": "Microsoft Corporation"}

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        await self._enter("search", query)
        return [SearchHit(symbol=symbol, name=name) for symbol, name in self.LOCAL.items()]

    async def listings(self, symbols: Sequence[str]) -> dict[str, SearchHit]:
        await self._enter("listings", list(symbols))
        return {symbol: SearchHit(symbol=symbol, name=self.ENGLISH[symbol]) for symbol in symbols}


async def test_search_results_have_english_names(clock: FakeClock, build: Build) -> None:
    source = Translating("one", [*PRICES, Capability.SEARCH], clock=clock)
    service = build([source])
    stored = await service.resolve("MSFT")
    hits = {hit.symbol: hit for hit in await service.search("a")}
    assert source.calls["listings"] == [["AAPL"]]  # one request for those that need it
    assert (hits["AAPL"].name, hits["AAPL"].known) == ("Apple Inc.", False)
    assert hits["APLE"].name == "Apple Hospitality"
    assert (hits["MSFT"].name, hits["MSFT"].known) == (stored.name, True)

    source.errors["listings"] = UnavailableError("down")
    assert {hit.symbol: hit.name for hit in await service.search("ap")}["AAPL"] == "苹果"


async def test_figures_of_the_moment_are_refreshed_and_the_first_source_comes_back(
    clock: FakeClock, build: Build
) -> None:
    first = FakeProvider("first", [*PRICES, Capability.PROFILE, Capability.NEWS], clock=clock)
    second = FakeProvider("second", [*PRICES, Capability.PROFILE], clock=clock)
    second.profile_payload = {"market_cap": 5e12, "as_of": NOW.isoformat(), "source": "second"}
    first.errors["profile"] = UnavailableError("HTTP 503")
    service = build([first, second])
    instrument = await service.resolve("AAPL")
    assert service.has_news_source(instrument)
    assert (await service.profile("AAPL"))["source"] == "second"
    assert not service.has_news_source(instrument)  # it did not answer a moment ago
    await service.profile("AAPL")
    assert second.count("profile") == 1
    first.errors.clear()
    clock.advance(16 * 60)
    assert (await service.profile("AAPL"))["sector"] == "Technology"
    assert service.has_news_source(instrument)
    clock.advance(24 * 3600)
    await service.profile("AAPL")
    assert first.count("profile") == 2  # what describes the company is kept for weeks


async def test_generated_minutes_never_stand_next_to_real_prices(clock: FakeClock, build: Build) -> None:
    real = FakeProvider("real", [*PRICES, Capability.INTRADAY_BARS], clock=clock)
    service = build([real, SyntheticProvider(7, clock)], mode="hybrid")
    assert (await service.bars("AAPL", timeframe="1m")).source == "real"
    real.errors["intraday_bars"] = UnavailableError("down")
    assert (await service.bars("MSFT", timeframe="1m")).source == "synthetic"
    await service.quotes(["NVDA"])
    assert (await service.bars("NVDA", timeframe="1m")).is_empty


# ---------------------------------------------------------------------------------- sources that refuse batches


class NoBatches(FakeProvider):
    """Rejects requests for more than ``allowed`` instruments, whatever they are."""

    allowed = 1

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        if len(instruments) > self.allowed:
            self.calls.setdefault("quotes", []).append([ref.symbol for ref in instruments])
            raise UnknownBatchSymbolError("a symbol is unknown")
        return await super().quotes(instruments, priority=priority)


@pytest.mark.parametrize("allowed", [1, 2])
async def test_a_source_that_rejects_every_batch_is_not_halved_at_every_poll(
    clock: FakeClock, build: Build, allowed: int
) -> None:
    picky, second = NoBatches("picky", PRICES, clock=clock), FakeProvider("second", PRICES, clock=clock)
    picky.allowed = allowed
    service = build([picky, second])
    names = [f"A{chr(65 + n)}" for n in range(20)]
    await service.resolve_many(names)
    assert set(await service.quotes(names)) == set(names)
    assert picky.count("quotes") <= 12  # the first round finds out
    for _ in range(3):
        picky.calls.clear()
        clock.advance(60)
        quotes = await service.quotes(names)
        assert {quote.observed_at for quote in quotes.values()} == {clock.now}
        assert [len(batch) for batch in picky.calls["quotes"]] == [1, 1, 1]
    picky.allowed = 20
    clock.advance(3600)
    await service.quotes(names)
    assert picky.calls["quotes"][-1] == names


async def test_without_a_second_source_the_oldest_quotes_are_asked_for_first(clock: FakeClock, build: Build) -> None:
    picky = NoBatches("picky", PRICES, clock=clock)
    service = build([picky])
    names = ["AA", "AB", "AC", "AD", "AE", "AF"]
    await service.resolve_many(names)
    for _ in range(3):
        await service.quotes(names)
        clock.advance(60)
    asked = [batch[0] for batch in picky.calls["quotes"] if len(batch) == 1]
    assert set(asked) == set(names)


async def test_a_failure_while_halving_proves_nothing(clock: FakeClock, build: Build) -> None:
    picky = NoBatches("picky", PRICES, clock=clock)
    service = build([picky])
    await service.resolve_many(["AA", "AB"])
    picky.errors["quotes"] = [UnavailableError("down"), None]
    await service.quotes(["AA", "AB"])
    picky.calls.clear()
    clock.advance(60)
    await service.quotes(["AA", "AB"])
    assert [len(batch) for batch in picky.calls["quotes"]] == [2, 1, 1]
