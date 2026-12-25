"""MarketDataService on a temporary SQLite file with scripted providers and a settable clock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from app.core.config import Settings
from app.core.errors import NotFound, ValidationFailed
from app.core.events import EventBus
from app.db.base import Base
from app.db.session import Database
from app.marketdata import registry, synthetic
from app.marketdata.api import MarketData
from app.marketdata.pacing import CircuitOpenError
from app.marketdata.providers.base import (
    BASIS_RAW,
    BASIS_TOTAL,
    PRIORITY_BACKFILL,
    PRIORITY_POLLING,
    Capability,
    RateLimitedError,
    SymbolNotSupportedError,
    UnavailableError,
)
from app.marketdata.service import (
    VERDICT_CONSISTENT,
    VERDICT_DISJOINT,
    VERDICT_MISMATCH,
    VERDICT_SPLIT,
    MarketDataService,
    adjust_for_splits,
    clean_bars,
    compare_overlap,
)
from app.marketdata.store import MarketStore
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData, BarData, NewsData, QuoteData, date_to_epoch
from tests.unit.marketdata.fakes import (
    FakeClock,
    FakeProvider,
    price_on,
    settle,
    synthetic_history,
    wait_until,
)

#: Friday 10:00 in New York: the session of 18 December is in progress, the 17th is the last complete one.
MORNING = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
#: The same day after the close.
EVENING = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
THURSDAY = date(2026, 12, 17)
FRIDAY = date(2026, 12, 18)

ALL = [
    Capability.QUOTES,
    Capability.DAILY_BARS,
    Capability.INTRADAY_BARS,
    Capability.LOOKUP,
    Capability.SEARCH,
    Capability.SPLITS,
    Capability.DIVIDENDS,
    Capability.PROFILE,
    Capability.FINANCIALS,
    Capability.NEWS,
]


@pytest.fixture
async def db(tmp_path: Path, database_url: str | None) -> AsyncIterator[Database]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield database
    await database.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(MORNING)


_created: list[MarketDataService] = []


@pytest.fixture(autouse=True)
async def stop_services(db: Database) -> AsyncIterator[None]:
    """Stops every service a test built (background flushes included) before the database goes away."""
    yield
    while _created:
        await _created.pop().stop()


def make_service(
    db: Database, providers: Sequence[object], clock: FakeClock, *, mode: str = "live", **overrides: object
) -> MarketDataService:
    values: dict[str, object] = {
        "market_data_mode": mode,
        "market_poller_enabled": False,
        "market_backfill_years": 2,
        "quote_ttl_seconds": 15.0,
        "live_tick_seconds": 15.0,
    }
    event_bus = overrides.pop("event_bus", None)
    values.update(overrides)
    settings = Settings(_env_file=None, **values)  # type: ignore[arg-type]
    service = MarketDataService(settings, db, providers, clock=clock, event_bus=event_bus)  # type: ignore[arg-type]
    _created.append(service)
    return service


def fake(name: str, clock: FakeClock, capabilities: Sequence[Capability] = ALL, **kwargs: object) -> FakeProvider:
    return FakeProvider(name, capabilities, clock=clock, **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- pure helpers


def test_compare_overlap_verdicts() -> None:
    stored = synthetic_history("X", date(2026, 12, 1), date(2026, 12, 14))
    same = synthetic_history("X", date(2026, 12, 1), date(2026, 12, 17))
    assert compare_overlap(stored, same).verdict == VERDICT_CONSISTENT

    halved = synthetic_history("X", date(2026, 12, 1), date(2026, 12, 17), divisor=2.0)
    whole = compare_overlap(stored, halved)
    assert (whole.verdict, whole.ratio, whole.ex_date) == (VERDICT_SPLIT, 2.0, None)

    # The stored series already holds two sessions on the new basis: the ex-date is inside the overlap.
    rows = [
        (int(ts), 1.0, 1.0, 1.0, float(close) * (10.0 if ts < date_to_epoch(date(2026, 12, 11)) else 1.0), 1.0)
        for ts, close in zip(same.ts, same.close, strict=True)
    ]
    partial = compare_overlap(BarData.from_rows("X", rows), same)
    assert partial.verdict == VERDICT_SPLIT
    assert partial.ratio == pytest.approx(10.0) and partial.ex_date == date(2026, 12, 11)

    noisy = BarData.from_rows("X", [(int(ts), 1.0, 1.0, 1.0, 1.0 + i, 1.0) for i, ts in enumerate(same.ts)])
    assert compare_overlap(noisy, same).verdict == VERDICT_MISMATCH
    later = synthetic_history("X", date(2026, 12, 15), date(2026, 12, 17))
    assert compare_overlap(stored, later).verdict == VERDICT_DISJOINT


def test_clean_bars_repairs_and_drops_rows() -> None:
    day = date_to_epoch(date(2026, 12, 10))
    raw = BarData.from_rows(
        "x",
        [
            (day + 3600, 10.0, 9.0, 11.0, 10.5, 100.0),  # high below the close, low above the open; off-key
            (day + 86_400, 0.0, float("nan"), 12.0, 12.0, -5.0),  # missing open and high, negative volume
            (day + 2 * 86_400, 10.0, 11.0, 9.0, 0.0, 1.0),  # no close: dropped
            (day + 3 * 86_400, 10.0, 11.0, 9.0, 10.0, 1.0),  # after the last allowed day: dropped
        ],
    )
    cleaned = clean_bars(raw, symbol="X", source="fake", last=date(2026, 12, 12))
    assert (cleaned.symbol, cleaned.source, len(cleaned)) == ("X", "fake", 2)
    assert (int(cleaned.ts[0]), cleaned.high[0], cleaned.low[0]) == (day, 10.5, 10.0)
    assert (cleaned.open[1], cleaned.high[1], cleaned.volume[1]) == (12.0, 12.0, 0.0)


def test_adjust_for_splits_rescales_history_before_the_ex_date() -> None:
    raw = synthetic_history("X", date(2026, 12, 7), date(2026, 12, 11))
    split = ActionData("X", date(2026, 12, 10), "split", 4.0)
    adjusted = adjust_for_splits(raw, [split, ActionData("X", date(2026, 12, 9), "dividend", 1.0)])
    np.testing.assert_allclose(adjusted.close[:3], raw.close[:3] / 4)
    np.testing.assert_allclose(adjusted.volume[:3], raw.volume[:3] * 4)
    np.testing.assert_allclose(adjusted.close[3:], raw.close[3:])


# --------------------------------------------------------------------------- chains and caches


async def test_chain_order_and_fall_through(db: Database, clock: FakeClock) -> None:
    first, second = fake("first", clock), fake("second", clock)
    first.errors["daily_bars"] = UnavailableError("upstream is down")
    service = make_service(db, [first, second], clock)
    assert isinstance(service, MarketData)

    instrument = await service.resolve("aapl")
    assert (instrument.symbol, instrument.name, instrument.meta) == ("AAPL", "AAPL Inc", {"source": "first"})
    assert (first.count("lookup"), second.count("lookup")) == (1, 0)

    bars = await service.bars("AAPL")
    assert bars.source == "second" and bars.last_date == THURSDAY
    assert (first.count("daily_bars"), second.count("daily_bars")) == (1, 1)

    status = {entry.name: entry for entry in await service.status()}
    assert status["first"].error_count == 1 and "upstream is down" in status["first"].last_error
    assert status["first"].last_error_at == MORNING
    assert status["second"].ok_count == 1 and status["second"].error_count == 0
    assert "daily_bars" in status["second"].capabilities


async def test_rate_limited_and_cooling_sources_are_skipped(db: Database, clock: FakeClock) -> None:
    first, second = fake("first", clock), fake("second", clock)
    first.errors["quotes"] = [
        RateLimitedError("HTTP 429", retry_after=60),
        CircuitOpenError("host", "rate_limited", 60),
    ]
    service = make_service(db, [first, second], clock)
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "second"
    clock.advance(1)
    assert (await service.quotes(["AAPL"], max_age=0))["AAPL"].source == "second"
    assert first.count("quotes") == 2
    status = {entry.name: entry for entry in await service.status()}
    assert status["first"].error_count == 1  # a refused request is not a new error
    clock.advance(1)
    assert (await service.quotes(["AAPL"], max_age=0))["AAPL"].source == "first"  # recovered


async def test_provider_filters_asset_class_capability_and_basis(db: Database, clock: FakeClock) -> None:
    crypto = fake("crypto", clock, asset_classes=["crypto"])
    total = fake("total", clock, [Capability.DAILY_BARS], bar_basis=BASIS_TOTAL)
    stocks = fake("stocks", clock, [Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES])
    service = make_service(db, [crypto, total, stocks], clock, market_providers_disabled="ignored")
    assert (await service.bars("AAPL")).source == "stocks"
    assert crypto.calls == {} and total.calls == {}

    coin = await service.resolve("btcusd")
    assert (coin.symbol, coin.asset_class, coin.calendar, coin.shortable) == ("BTC-USD", "crypto", "24x7", False)
    assert (await service.bars("BTC-USD")).source == "crypto"
    assert stocks.count("lookup") == 1  # never asked about the crypto pair


async def test_unknown_symbols_are_negative_cached(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock, known=["AAPL"])
    service = make_service(db, [provider], clock)
    for _ in range(3):
        with pytest.raises(NotFound) as unknown:
            await service.resolve("ZZZZ")
        assert unknown.value.code == "unknown_symbol"
    assert provider.count("lookup") == 1
    with pytest.raises(NotFound):
        await service.resolve("not a symbol!")
    assert provider.count("lookup") == 1
    assert await service.resolve_many(["aapl", "ZZZZ", "??"]) == {"AAPL": await service.resolve("AAPL")}
    assert await service.profile("ZZZZ") == {}

    clock.advance(25 * 3600)
    with pytest.raises(NotFound):
        await service.resolve("ZZZZ")
    assert provider.count("lookup") == 3  # ZZZZ, AAPL, ZZZZ again


async def test_unsupported_instruments_are_not_asked_again(db: Database, clock: FakeClock) -> None:
    first, second = fake("first", clock, [Capability.DAILY_BARS, Capability.QUOTES]), fake("second", clock)
    first.errors["daily_bars"] = SymbolNotSupportedError("no such symbol")
    service = make_service(db, [first, second], clock)
    assert (await service.bars("AAPL")).source == "second"
    assert (await service.quotes(["AAPL", "MSFT"])).keys() == {"AAPL", "MSFT"}
    assert first.calls["quotes"] == [["MSFT"]]
    assert (await service.status())[0].error_count == 0


async def test_single_flight_for_lookups_and_downloads(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    provider.gate = asyncio.Event()
    service = make_service(db, [provider], clock)
    tasks = [asyncio.create_task(service.bars("AAPL")) for _ in range(6)]
    await wait_until(lambda: provider.count("lookup") == 1)
    await settle()
    provider.gate.set()
    results = await asyncio.gather(*tasks)
    assert (provider.count("lookup"), provider.count("daily_bars")) == (1, 1)
    assert all(len(bars) == len(results[0]) > 400 for bars in results)
    assert not service._flights  # finished flights are forgotten

    await service.resolve("MSFT")
    provider.gate = asyncio.Event()
    quote_tasks = [asyncio.create_task(service.quotes(["AAPL", "MSFT"])) for _ in range(4)]
    await wait_until(lambda: provider.count("quotes") == 1)
    await settle()
    provider.gate.set()
    answers = await asyncio.gather(*quote_tasks)
    assert provider.count("quotes") == 1
    assert all(answer == answers[0] and len(answer) == 2 for answer in answers)


# --------------------------------------------------------------------------- daily bars


async def test_backfill_then_incremental_refresh(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    bars = await service.bars("AAPL")
    assert (bars.first_date, bars.last_date) == (date(2024, 12, 17), THURSDAY)
    assert provider.calls["daily_bars"] == [("AAPL", date(2024, 12, 17), THURSDAY, PRIORITY_BACKFILL)]
    assert bars.close[-1] == pytest.approx(price_on(THURSDAY))
    await service.bars("AAPL", start=date(2026, 1, 1))
    assert provider.count("daily_bars") == 1  # served from the database

    clock.set(EVENING)
    provider.published_until = THURSDAY  # the source has not published the new session yet
    assert (await service.bars("AAPL")).last_date == THURSDAY
    assert provider.calls["daily_bars"][1] == ("AAPL", date(2026, 12, 4), FRIDAY, PRIORITY_POLLING)
    await service.bars("AAPL")
    assert provider.count("daily_bars") == 2  # not retried at once

    clock.advance(16 * 60)
    provider.published_until = None
    refreshed = await service.bars("AAPL")
    assert refreshed.last_date == FRIDAY and len(refreshed) == len(bars) + 1
    np.testing.assert_allclose(refreshed.close[:-1], bars.close)
    await service.bars("AAPL")
    assert provider.count("daily_bars") == 3

    window = await service.bars("AAPL", start=date(2026, 12, 14), end=date(2026, 12, 16))
    assert (window.first_date, window.last_date, len(window)) == (date(2026, 12, 14), date(2026, 12, 16), 3)
    assert len(await service.bars("AAPL", limit=5)) == 5
    assert await service.avg_daily_volume("AAPL", window=10) == pytest.approx(1_000_000.0)
    assert (await service.bars_many(["AAPL", "MSFT", "NOPE!"], start=date(2026, 12, 1))).keys() == {"AAPL", "MSFT"}
    with pytest.raises(ValidationFailed):
        await service.bars("AAPL", timeframe="1h")


async def test_cache_only_reads_and_older_history_on_request(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    assert (await service.bars("AAPL", allow_fetch=False)).is_empty
    assert provider.count("daily_bars") == 0
    await service.bars("AAPL")
    older = await service.bars("AAPL", start=date(2023, 6, 1))
    assert older.first_date == date(2023, 6, 1)
    # Up to ten sessions into what is stored, to compare the two.
    assert provider.calls["daily_bars"][1][:3] == ("AAPL", date(2023, 6, 1), date(2024, 12, 31))
    await service.bars("AAPL", start=date(2023, 6, 1))
    assert provider.count("daily_bars") == 2


async def test_split_detection_redownloads_and_publishes_the_event(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    bus = EventBus()
    subscription = bus.subscribe(user_id=1)
    service = make_service(db, [provider], clock, event_bus=bus)
    heard: list[ActionData] = []
    service.add_split_listener(heard.append)
    before = await service.bars("AAPL")
    assert await service.actions("AAPL") == []

    clock.set(EVENING)
    provider.divisor = 2.0  # the source rewrote its whole history for a 2-for-1 split
    after = await service.bars("AAPL")
    assert len(after) == len(before) + 1 and after.last_date == FRIDAY
    np.testing.assert_allclose(after.close[:-1], before.close / 2)
    np.testing.assert_allclose(after.volume[:-1], before.volume * 2)
    assert provider.count("daily_bars") == 3  # backfill, overlap check, re-download

    split = ActionData("AAPL", FRIDAY, "split", 2.0, "inferred")  # no source reports it
    event = subscription.queue.get_nowait()
    assert (event.kind, event.data) == ("market.split", {"symbol": "AAPL", "ex_date": "2026-12-18", "ratio": 2.0})
    assert heard == [split]
    assert await service.actions("AAPL", kinds=["split"]) == [split]

    await service.bars("AAPL")
    assert subscription.queue.empty() and provider.count("daily_bars") == 3


async def test_inconsistent_history_is_downloaded_again_without_a_split(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    bus = EventBus()
    subscription = bus.subscribe(user_id=1)
    service = make_service(db, [provider], clock, event_bus=bus)
    await service.bars("AAPL")
    clock.set(EVENING)
    provider.base_price = 500.0  # every close differs, but not by one ratio
    after = await service.bars("AAPL")
    assert after.close[-1] == pytest.approx(price_on(FRIDAY, 500.0))
    assert after.close[0] == pytest.approx(price_on(date(2024, 12, 17), 500.0))
    assert subscription.queue.empty()
    assert await service.actions("AAPL") == []


async def test_forming_session_is_never_returned(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    provider.overshoot = True  # the source already shows today's unfinished bar
    service = make_service(db, [provider], clock)
    assert (await service.bars("AAPL")).last_date == THURSDAY
    assert (await service.bars("AAPL", end=date(2026, 12, 31))).last_date == THURSDAY
    instrument = await service.resolve("AAPL")
    assert (await MarketStore(db).read_bars(instrument.id, "AAPL")).last_date == THURSDAY

    clock.set(EVENING)
    assert (await service.bars("AAPL")).last_date == FRIDAY


async def test_raw_basis_bars_are_adjusted_with_known_splits(db: Database, clock: FakeClock) -> None:
    raw = fake("raw", clock, [Capability.LOOKUP, Capability.DAILY_BARS], bar_basis=BASIS_RAW)
    actions = fake("actions", clock, [Capability.SPLITS])
    actions.split_list = [ActionData("AAPL", date(2026, 6, 1), "split", 4.0)]
    service = make_service(db, [raw, actions], clock)
    bars = await service.bars("AAPL")
    reference = synthetic_history("AAPL", date(2024, 12, 17), THURSDAY)
    before = reference.ts < date_to_epoch(date(2026, 6, 1))
    np.testing.assert_allclose(bars.close[before], reference.close[before] / 4)
    np.testing.assert_allclose(bars.close[~before], reference.close[~before])

    # Without a split history the as-traded bars are not used at all.
    actions.errors["splits"] = UnavailableError("down")
    assert (await service.bars("MSFT")).is_empty
    assert raw.count("daily_bars") == 2 and (await service.status())[0].error_count == 1


# --------------------------------------------------------------------------- quotes


async def test_quote_ttl_and_batching(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock, max_quote_batch=2)
    service = make_service(db, [provider], clock)
    quotes = await service.quotes(["AAPL", "msft", "NVDA", "NVDA"])
    assert quotes.keys() == {"AAPL", "MSFT", "NVDA"}
    assert sorted(len(batch) for batch in provider.calls["quotes"]) == [1, 2]
    assert quotes["AAPL"].observed_at == MORNING and quotes["AAPL"].delayed
    assert service.cached_quote("aapl") == quotes["AAPL"]
    assert service.cached_quote("TSLA") is None and service.cached_quote("?!") is None

    clock.advance(10)
    assert await service.quotes(["AAPL", "MSFT", "NVDA"]) == quotes
    assert provider.count("quotes") == 2
    assert (await service.quotes(["AAPL"], max_age=5))["AAPL"].observed_at == clock.now
    assert provider.calls["quotes"][-1] == ["AAPL"]

    clock.advance(16)
    refreshed = await service.quotes(["AAPL", "MSFT", "NVDA"])
    assert provider.count("quotes") == 5
    assert all(quote.observed_at == clock.now for quote in refreshed.values())


async def test_a_page_gets_the_last_quote_while_the_next_one_waits_its_turn(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    first = await service.quotes(["AAPL", "MSFT"], at_once=True)  # nothing to show yet: waited for
    assert first.keys() == {"AAPL", "MSFT"}

    clock.advance(20)
    provider.gate = asyncio.Event()  # the source is slow from now on
    async with asyncio.timeout(1):
        assert await service.quotes(["AAPL", "MSFT"], at_once=True) == first
        assert await service.quotes(["AAPL"], at_once=True) == {"AAPL": first["AAPL"]}
    strict = asyncio.create_task(service.quotes(["AAPL"]))  # what is settled at a price waits for the new one
    await asyncio.sleep(0.01)
    assert not strict.done()
    provider.gate.set()
    assert (await strict)["AAPL"].observed_at == clock.now
    assert provider.calls["quotes"] == [["AAPL", "MSFT"], ["AAPL", "MSFT"]]  # one request for all of them
    assert (await service.quotes(["MSFT"], at_once=True))["MSFT"].observed_at == clock.now

    # After a minute, or next to a symbol without a quote, there is nothing to show that is recent enough.
    for symbols, seconds in ((["AAPL"], 61), (["AAPL", "NVDA"], 20)):
        clock.advance(seconds)
        provider.gate.clear()
        waiting = asyncio.create_task(service.quotes(symbols, at_once=True))
        await asyncio.sleep(0.01)
        assert not waiting.done()
        provider.gate.set()
        assert {quote.observed_at for quote in (await waiting).values()} == {clock.now}


async def test_quotes_settle_after_the_close(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    await service.quotes(["AAPL"])
    clock.set(datetime(2026, 12, 19, 15, 0, tzinfo=UTC))  # Saturday
    await service.quotes(["AAPL"])
    assert provider.count("quotes") == 2  # one fetch for the final price of Friday
    clock.advance(6 * 3600)
    await service.quotes(["AAPL"], max_age=0)
    assert provider.count("quotes") == 2  # nothing changes until the next session


async def test_invalid_and_older_quotes_do_not_replace_the_cache(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    first = (await service.quotes(["AAPL", "MSFT"]))["AAPL"]

    clock.advance(30)
    provider.quote_overrides["AAPL"] = {"ts": MORNING - timedelta(minutes=5), "price": 1.0}
    provider.quote_overrides["MSFT"] = {"price": -3.0}
    again = await service.quotes(["AAPL", "MSFT"])
    assert (again["AAPL"].price, again["AAPL"].ts) == (first.price, first.ts)
    assert again["AAPL"].observed_at == clock.now  # the observation still counts
    assert again["MSFT"].price > 0 and again["MSFT"].observed_at == MORNING

    provider.quote_overrides["AAPL"] = {"ts": clock.now + timedelta(hours=1), "price": 9.0}
    clock.advance(30)
    assert (await service.quotes(["AAPL"]))["AAPL"].price == first.price


async def test_prev_close_comes_from_stored_bars_when_missing(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    provider.quote_overrides["AAPL"] = {"prev_close": None}
    service = make_service(db, [provider], clock)
    assert (await service.quotes(["AAPL"]))["AAPL"].prev_close is None
    await service.bars("AAPL")
    clock.advance(30)
    quote = (await service.quotes(["AAPL"]))["AAPL"]
    assert quote.prev_close == pytest.approx(price_on(THURSDAY))
    assert quote.change == pytest.approx(quote.price - price_on(THURSDAY))


async def test_watch_registry_expiry_and_poll_cycles(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    service.watch(["AAPL", "msft", "?!"], tier="hot", ttl=60)
    service.watch(["NVDA"], tier="warm", ttl=300)
    assert service.watched() == ["AAPL", "MSFT", "NVDA"]
    assert (service.watched("hot"), service.watched("warm")) == (["AAPL", "MSFT"], ["NVDA"])
    with pytest.raises(ValueError):
        service.watch(["AAPL"], tier="cold")

    assert await service.poll_once() == 3
    assert sorted(provider.calls["quotes"][0]) == ["AAPL", "MSFT", "NVDA"]
    assert await service.poll_once() == 0
    clock.advance(8)
    assert await service.poll_once() == 2  # hot symbols every tick, the warm one about once a minute
    assert sorted(provider.calls["quotes"][-1]) == ["AAPL", "MSFT"]

    clock.advance(60)
    assert service.watched() == ["NVDA"]
    assert await service.poll_once() == 1
    clock.advance(400)
    assert service.watched() == [] and await service.poll_once() == 0
    assert provider.count("quotes") == 3

    clock.set(datetime(2026, 12, 20, 15, 0, tzinfo=UTC))  # Sunday: settled quotes are not polled
    service.watch(["AAPL"], ttl=3600)
    assert await service.poll_once() == 1
    clock.advance(600)
    assert await service.poll_once() == 0


async def test_hot_symbols_are_capped(db: Database, clock: FakeClock) -> None:
    service = make_service(db, [fake("one", clock)], clock, market_max_hot_symbols=1)
    service.watch(["AAPL", "MSFT"], tier="hot")
    assert (service.watched("hot"), service.watched("warm")) == (["AAPL"], ["MSFT"])
    await service.quotes(["NVDA"])  # asking for a quote registers warm interest
    assert service.watched("warm") == ["MSFT", "NVDA"]


async def test_listeners_receive_refreshed_quotes(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    sync_batches: list[list[str]] = []
    async_batches: list[list[str]] = []

    def broken(quotes: Sequence[QuoteData]) -> None:
        raise RuntimeError("listener bug")

    async def on_quotes(quotes: Sequence[QuoteData]) -> None:
        assert all(service.cached_quote(quote.symbol) == quote for quote in quotes)
        async_batches.append(sorted(quote.symbol for quote in quotes))

    service.add_quote_listener(broken)
    service.add_quote_listener(lambda quotes: sync_batches.append(sorted(quote.symbol for quote in quotes)))
    service.add_quote_listener(on_quotes)
    await service.quotes(["AAPL", "MSFT"])
    await service.quotes(["AAPL", "MSFT"])  # served from the cache: no refresh, no call
    assert sync_batches == async_batches == [["AAPL", "MSFT"]]


# --------------------------------------------------------------------------- reference data


async def test_actions_are_cached_with_a_ttl(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    dividend = ActionData("AAPL", date(2026, 11, 9), "dividend", 0.26)
    provider.dividend_list = [dividend, ActionData("AAPL", date(2026, 8, 10), "dividend", -1.0)]
    provider.split_list = [ActionData("AAPL", date(2025, 6, 9), "split", 4.0)]
    service = make_service(db, [provider], clock)
    actions = await service.actions("AAPL")
    assert [(a.ex_date, a.kind, a.value, a.source) for a in actions] == [
        (date(2025, 6, 9), "split", 4.0, "one"),
        (date(2026, 11, 9), "dividend", 0.26, "one"),
    ]
    assert await service.actions("AAPL", start=date(2026, 1, 1), kinds=["dividend"]) == actions[1:]
    assert (provider.count("splits"), provider.count("dividends")) == (1, 1)
    clock.advance(24 * 3600 - 60)  # a close after the other
    await service.actions("AAPL")
    assert (provider.count("splits"), provider.count("dividends")) == (2, 2)


async def test_actions_are_asked_for_again_when_the_answer_is_too_old_for_the_question(
    db: Database, clock: FakeClock
) -> None:
    """The settlement of a competition has to know what a source tells on the last day only."""
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    assert await service.actions("AAPL") == []
    clock.advance(3600)
    dividend = ActionData("AAPL", clock().date(), "dividend", 0.26)
    provider.dividend_list = [dividend]
    assert await service.actions("AAPL") == []
    end = clock()
    clock.advance(5)
    assert await service.refresh_actions("AAPL", since=end)
    assert [action.value for action in await service.actions("AAPL")] == [0.26]
    assert await service.refresh_actions("AAPL", since=end)
    assert provider.count("dividends") == 2

    clock.advance(60)
    later = clock()
    provider.errors["dividends"] = UnavailableError("down")
    clock.advance(5)
    assert not await service.refresh_actions("AAPL", since=later)
    assert not await service.refresh_actions("AAPL", since=later)
    assert provider.count("dividends") == 3  # a source that fails is left alone for ten minutes
    provider.errors.clear()
    clock.advance(601)
    assert await service.refresh_actions("AAPL", since=later)


async def test_profile_and_financials_are_cached_in_the_database(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    assert await service.profile("AAPL") == {"name": "Example Corp", "sector": "Technology"}
    assert await service.financials("AAPL") == {"revenue": {"2025": 1.0}}
    restarted = make_service(db, [provider], clock)
    assert await restarted.profile("aapl") == {"name": "Example Corp", "sector": "Technology"}
    assert provider.count("profile") == 1

    clock.advance(2 * 86_400)
    provider.errors["financials"] = UnavailableError("down")
    assert await restarted.financials("AAPL") == {"revenue": {"2025": 1.0}}  # stale copy while the source is down
    assert provider.count("financials") == 2
    clock.advance(31 * 86_400)
    await restarted.profile("AAPL")
    assert provider.count("profile") == 2


async def test_news_is_fetched_at_most_every_ten_minutes(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    provider.news_list = [
        NewsData("a", "AAPL", MORNING - timedelta(hours=3), "  Older   headline ", "https://news.test/a"),
        NewsData("b", "AAPL", MORNING - timedelta(hours=1), "Newer headline", "https://news.test/b", "Wire"),
        NewsData("c", "AAPL", MORNING + timedelta(days=1), "From the future"),
        NewsData("d", "AAPL", MORNING, "   "),
    ]
    service = make_service(db, [provider], clock)
    items = await service.news("AAPL")
    assert [(item.title, item.source, item.symbol) for item in items] == [
        ("Newer headline", "Wire", "AAPL"),
        ("Older headline", "one", "AAPL"),
    ]
    assert await service.news("AAPL", before=MORNING - timedelta(hours=2)) == items[1:]
    assert await service.news("AAPL", limit=1) == items[:1]
    assert [item.title for item in await service.news()] == ["Newer headline", "Older headline"]
    assert provider.calls["news"] == ["AAPL", None]

    clock.advance(11 * 60)
    await service.news("AAPL")
    await service.news("AAPL", before=MORNING - timedelta(days=30))  # an old cut-off never triggers a fetch
    assert provider.calls["news"] == ["AAPL", None, "AAPL"]


async def test_risk_free_rate_is_fetched_once_a_day_and_forward_filled(db: Database, clock: FakeClock) -> None:
    treasury = fake("treasury", clock, [Capability.RATES], asset_classes=[])
    treasury.rate_list = [(date(2026, 12, 15), 0.0400), (date(2026, 12, 16), 0.0410)]
    service = make_service(db, [treasury], clock)
    assert await service.risk_free_rate(date(2026, 12, 15)) == 0.04
    assert await service.risk_free_rate(date(2026, 12, 16)) == 0.041
    assert await service.risk_free_rate() == 0.041  # forward filled to today
    assert await service.risk_free_rate(date(2026, 12, 1)) == 0.0
    assert treasury.calls["rates"] == [(date(2024, 12, 18), FRIDAY)]
    assert await service.search("RATE") == []  # the bookkeeping instrument is not a listing

    clock.set(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    treasury.rate_list.append((date(2026, 12, 18), 0.0395))
    assert await service.risk_free_rate() == 0.0395
    assert treasury.calls["rates"][-1] == (date(2026, 12, 17), date(2026, 12, 21))
    restarted = make_service(db, [treasury], clock)
    assert await restarted.risk_free_rate(date(2026, 12, 17)) == 0.041
    assert treasury.count("rates") == 2


async def test_search_merges_local_and_remote_hits(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock, known=["AAPL", "AAL", "AA", "MSFT"])
    service = make_service(db, [provider], clock)
    await service.resolve("AAPL")
    hits = await service.search("aa")
    assert [(hit.symbol, hit.known) for hit in hits] == [("AA", False), ("AAPL", True), ("AAL", False)]
    await service.search("aa")
    assert provider.count("search") == 1
    assert await service.search("  ") == []


async def test_intraday_is_best_effort(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    service = make_service(db, [provider], clock)
    bars = await service.intraday("AAPL")
    assert bars.timeframe == "1m" and 0 < len(bars) < 30  # minutes after the clock are dropped
    assert int(bars.ts[-1]) <= int(MORNING.timestamp())
    await service.intraday("AAPL")
    assert provider.count("intraday_bars") == 1
    assert len(await service.bars("AAPL", timeframe="1m", limit=3)) == 3
    assert (await service.bars("AAPL", timeframe="5m")).is_empty

    provider.errors["intraday_bars"] = UnavailableError("down")
    assert (await service.intraday("MSFT")).is_empty


# --------------------------------------------------------------------------- modes


async def test_auto_mode_falls_back_to_synthetic(db: Database, clock: FakeClock) -> None:
    real = fake("real", clock)
    real.errors["quotes"] = UnavailableError("no route to host")
    service = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="auto")
    assert service.mode == "connecting" and service.configured_mode == "auto"
    await service.start()
    assert await service.ready() == service.mode == "synthetic" and "no quote and history source" in service.mode_reason
    bars = await service.bars("AAPL")
    assert bars.source == "synthetic" and bars.last_date == THURSDAY
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"
    assert real.calls.keys() == {"quotes"} and real.count("quotes") == 1
    notes = {entry.name: entry.note for entry in await service.status()}
    assert "not used in synthetic mode" in notes["real"]
    await service.stop()


async def test_auto_mode_goes_live_when_quotes_and_history_answer(db: Database, clock: FakeClock) -> None:
    real = fake("real", clock)
    service = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="auto")
    bars = await service.bars("AAPL")  # the first request runs the self-test, without start()
    assert service.mode == "live" and bars.source == "real"
    assert service.mode_reason == "self-test passed: quotes from real, history from real"
    assert sorted(real.calls["quotes"][0]) == ["AAPL", "MSFT", "SPY"]


async def test_synthetic_instruments_never_reach_real_providers(db: Database, clock: FakeClock) -> None:
    real = fake("real", clock)
    service = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="live")
    symbol = next(item.symbol for item in synthetic.universe() if synthetic.params(7, item.symbol).dividend_yield_bps)
    instrument = await service.resolve(symbol.lower())
    assert (instrument.asset_class, instrument.meta) == ("synthetic", {"source": "synthetic"})
    assert (await service.bars(symbol)).source == "synthetic"
    assert (await service.quotes([symbol]))[symbol].source == "synthetic"
    assert (await service.profile(symbol))["synthetic"] is True
    assert await service.actions(symbol, kinds=["dividend"]) != []
    assert await service.news(symbol) == []
    assert not (await service.intraday(symbol)).is_empty
    assert real.calls == {}

    assert [hit.symbol for hit in await service.search(symbol)] == [symbol]
    coin = await service.resolve("SYN-COIN")
    assert (coin.calendar, coin.timezone, coin.shortable) == ("24x7", "UTC", False)


async def test_live_mode_never_serves_generated_data_for_real_symbols(db: Database, clock: FakeClock) -> None:
    real = fake("real", clock)
    real.errors["lookup"] = UnavailableError("down")
    service = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="live")
    with pytest.raises(NotFound):
        await service.resolve("AAPL")
    clock.advance(301)  # an outage is not proof that the symbol does not exist
    real.errors = {"daily_bars": UnavailableError("down"), "quotes": UnavailableError("down")}
    assert (await service.resolve("AAPL")).meta == {"source": "real"}
    assert (await service.bars("AAPL")).is_empty
    assert await service.quotes(["AAPL"]) == {}


async def test_hybrid_mode_uses_the_generator_as_last_resort_then_upgrades(db: Database, clock: FakeClock) -> None:
    real = fake("real", clock)
    real.errors = {name: UnavailableError("down") for name in ("lookup", "daily_bars", "quotes")}
    service = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="hybrid")
    instrument = await service.resolve("AAPL")
    assert instrument.meta == {"source": "synthetic"} and instrument.asset_class == "equity"
    generated = await service.bars("AAPL")
    assert generated.source == "synthetic" and not generated.is_empty
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"

    real.errors = {}
    await service.bars("AAPL")
    assert real.count("daily_bars") == 1  # the upgrade is not attempted again right away
    clock.advance(16 * 60)
    upgraded = await service.bars("AAPL")
    assert upgraded.source == "real"
    assert upgraded.close[-1] == pytest.approx(price_on(THURSDAY))
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "real"

    # A restart sees the stand-in reference data and replaces it with the real listing.
    restarted = make_service(db, [real, SyntheticProvider(7, clock)], clock, mode="hybrid")
    assert (await restarted.resolve("AAPL")).name == "AAPL Inc"


async def test_synthetic_mode_end_to_end_with_the_real_generator(db: Database, clock: FakeClock) -> None:
    service = make_service(db, [SyntheticProvider(42, clock)], clock, mode="synthetic")
    await service.start()
    builtin = next(item.symbol for item in synthetic.universe() if synthetic.params(42, item.symbol).dividend_yield_bps)
    apple = await service.resolve("AAPL")
    assert (apple.asset_class, apple.calendar, apple.meta) == ("equity", "XNYS", {"source": "synthetic"})

    bars = await service.bars("AAPL")
    assert bars.source == "synthetic" and bars.last_date == THURSDAY
    assert bars.first_date is not None and bars.first_date <= date(2024, 12, 20)
    assert np.all(bars.high >= np.maximum(bars.open, bars.close)) and np.all(bars.low > 0)
    np.testing.assert_array_equal(bars.close, synthetic.daily_bars(42, "AAPL", bars.first_date, THURSDAY).close)

    quotes = await service.quotes(["AAPL", builtin, "BTC-USD"])
    assert quotes.keys() == {"AAPL", builtin, "BTC-USD"}
    assert all(quote.source == "synthetic" and not quote.delayed for quote in quotes.values())
    assert quotes["AAPL"].prev_close == pytest.approx(float(bars.close[-1]))

    volume = await service.avg_daily_volume("AAPL")
    assert volume is not None and volume > 0
    assert (await service.intraday("AAPL")).timeframe == "1m"
    assert (await service.profile("AAPL"))["synthetic"] is True
    assert await service.financials("AAPL") == {}
    dividends = await service.actions(builtin)
    assert dividends and all((a.kind, a.source) == ("dividend", "synthetic") for a in dividends)
    assert dividends[-1].ex_date <= FRIDAY
    assert await service.news("AAPL") == [] and await service.news() == []
    assert await service.risk_free_rate() == 0.0
    assert builtin in [hit.symbol for hit in await service.search("SYN")]
    assert service.calendar().name == "XNYS" and service.calendar_for(apple).is_open(MORNING)
    assert await service.instruments_by_id([apple.id]) == {apple.id: apple}
    assert await service.seed_universe() == len(synthetic.universe())
    status = await service.status()
    assert [(entry.name, entry.enabled) for entry in status] == [("synthetic", True)]
    await service.stop()


# --------------------------------------------------------------------------- lifecycle and registry


async def test_start_and_stop_leave_no_tasks_and_persist_state(db: Database, clock: FakeClock) -> None:
    provider = fake("one", clock)
    provider.errors["profile"] = UnavailableError("down")
    service = make_service(db, [provider], clock, market_poller_enabled=True)
    baseline = asyncio.all_tasks()
    await service.start()
    await service.start()
    service.watch(["AAPL", "MSFT"])
    await service.profile("AAPL")
    await service.poll_once()
    provider.gate = asyncio.Event()  # the download below never finishes on its own
    hanging = asyncio.create_task(service.bars("NVDA"))
    await wait_until(lambda: provider.count("lookup") == 3)
    await service.stop()
    await service.stop()
    await asyncio.gather(hanging, return_exceptions=True)
    assert asyncio.all_tasks() - baseline == set()
    assert service.cached_quote("AAPL") is not None

    provider.gate = None
    restarted = make_service(db, [provider], clock)
    await restarted.start()
    assert restarted.cached_quote("AAPL") == service.cached_quote("AAPL")  # warmed from the snapshots
    status = (await restarted.status())[0]
    assert status.error_count == 1 and status.ok_count >= 2 and "down" in status.last_error
    await restarted.stop()


@pytest.mark.parametrize("interrupted", ["upsert_quote_snapshots", "write_provider_states"])
async def test_stop_writes_what_an_interrupted_background_flush_had_not(
    db: Database, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, interrupted: str
) -> None:
    provider = fake("one", clock)
    provider.errors["profile"] = UnavailableError("down")
    service = make_service(db, [provider], clock)
    await service.start()
    service.watch(["AAPL"])
    await service.profile("AAPL")

    store = service._store
    write = getattr(store, interrupted)
    entered = asyncio.Event()

    async def hangs_once(rows: Sequence[object]) -> object:
        if entered.is_set():
            return await write(rows)
        entered.set()
        return await asyncio.Event().wait()  # the database never answers; only cancellation ends this

    monkeypatch.setattr(store, interrupted, hangs_once)
    await service.poll_once()  # schedules the background flush
    await entered.wait()
    await service.stop()

    restarted = make_service(db, [provider], clock)
    await restarted.start()
    assert restarted.cached_quote("AAPL") == service.cached_quote("AAPL") is not None
    status = (await restarted.status())[0]
    assert status.error_count == 1 and status.ok_count >= 2 and "down" in status.last_error
    await restarted.stop()


async def test_registry_builds_the_default_chain(
    db: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    disabled = Settings(_env_file=None, market_providers_disabled="nasdaq,tencent,coinbase,treasury,synthetic")
    fetcher = registry.HttpFetcher(disabled)
    assert registry.build_providers(disabled, fetcher) == []

    monkeypatch.setattr(registry, "DEFAULT_PROVIDER_ORDER", ("no_such_adapter",))
    settings = Settings(_env_file=None, market_data_mode="synthetic", market_poller_enabled=False)
    providers, unavailable = registry.build_providers_with_report(settings, fetcher)
    assert [provider.name for provider in providers] == ["synthetic"]
    assert unavailable == {"no_such_adapter": "adapter not installed"}
    assert "no_such_adapter" in caplog.text

    await fetcher.aclose()
    service = registry.build_market_data(settings, db, EventBus())
    _created.append(service)
    await service.start()
    assert service.mode == "synthetic" and not (await service.bars("MSFT")).is_empty
    status = {entry.name: entry for entry in await service.status()}
    assert status["synthetic"].enabled and not status["no_such_adapter"].enabled
    await service.stop()
