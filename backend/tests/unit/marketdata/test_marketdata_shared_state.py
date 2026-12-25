"""What one caller does must not change what others get: negative caches, queues, stale caches, two bases."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.core.caller import caller_id_var
from app.core.config import Settings
from app.core.errors import NotFound, ServiceUnavailable
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import (
    PRIORITY_POLLING,
    Capability,
    NoDataError,
    SymbolNotSupportedError,
    UnavailableError,
    UnknownBatchSymbolError,
)
from app.marketdata.service import MAX_DISCOVERIES, MarketDataService
from app.marketdata.store import MarketStore, NewInstrument
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData, BarData, InstrumentRef, QuoteData, SearchHit

from .fakes import FakeClock, FakeProvider, price_on, wait_until

#: Friday 2026-12-18, 10:00 in New York.
MORNING = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
FRIDAY = date(2026, 12, 18)
ALL = tuple(set(Capability) - {Capability.UNIVERSE, Capability.RATES})

type Build = Callable[..., MarketDataService]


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


@pytest.fixture
async def build(db: Database, clock: FakeClock) -> AsyncIterator[Build]:
    created: list[MarketDataService] = []

    def make(providers: Sequence[object], *, mode: str = "live") -> MarketDataService:
        settings = Settings(_env_file=None, market_data_mode=mode, market_poller_enabled=False, market_backfill_years=2)
        created.append(MarketDataService(settings, db, providers, clock=clock))  # type: ignore[arg-type]
        return created[-1]

    yield make
    for service in created:
        await service.stop()


# ---------------------------------------------------------------------------------------------- search


async def test_a_search_without_hits_does_not_switch_the_search_off(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", ALL, clock=clock, known=["AAPL"])
    service = build([source])
    assert await service.search("zzzzqq") == []
    assert [hit.symbol for hit in await service.search("aap")] == ["AAPL"]
    await service.search("zzzzqq")
    assert source.count("search") == 2


async def test_the_exact_ticker_is_found_although_the_local_table_fills_the_page(
    db: Database, clock: FakeClock, build: Build
) -> None:
    await MarketStore(db).create_instruments([NewInstrument(symbol=f"F{chr(65 + n)}", name="Fund") for n in range(20)])
    source = FakeProvider("one", ALL, clock=clock, known=["F"])
    hits = await build([source]).search("f", limit=12)
    assert len(hits) == 12 and hits[0].symbol == "F"


@pytest.mark.parametrize(("query", "symbol"), [("brk-b", "BRK.B"), ("btcusd", "BTC-USD"), ("^gspc", "^SPX")])
async def test_search_understands_the_spellings_a_symbol_may_have(
    db: Database, clock: FakeClock, build: Build, query: str, symbol: str
) -> None:
    await MarketStore(db).create_instruments([NewInstrument(symbol=symbol, name="Known already")])
    hits = await build([FakeProvider("one", ALL, clock=clock, known=[])]).search(query)
    assert [(hit.symbol, hit.known) for hit in hits] == [(symbol, True)]


async def symbols(service: MarketDataService, query: str) -> list[str]:
    return [hit.symbol for hit in await service.search(query)]


@pytest.mark.parametrize("mode", ["synthetic", "live"])
async def test_the_search_offers_no_beginnings_of_generated_symbols(clock: FakeClock, build: Build, mode: str) -> None:
    """The generator has prices for any text: whoever asks for ``SYN-RE`` gets an instrument of that name."""
    service = build([FakeProvider("one", ALL, clock=clock, known=[]), SyntheticProvider(7, clock)], mode=mode)
    await service.seed_universe()
    assert await symbols(service, "SYN-RE") == ["SYN-REIT"]
    for typed in ("SYN-R", "SYN-RE", "SYN-REI", "SYN-CORE"):
        assert (await service.resolve(typed)).symbol == typed
    clock.advance(301)  # what a search found is kept for a while

    assert await symbols(service, "SYN-R") == ["SYN-RAIL", "SYN-REIT"]
    assert await symbols(service, "SYN-RE") == ["SYN-REIT"]
    assert await symbols(service, "syn re") == await symbols(service, "SYN-CORE") == []
    assert await symbols(service, "synthetic r") == []  # the name that such an instrument has
    assert len(await symbols(service, "SYN-")) == 12
    # An account that holds one keeps it.
    assert set(await service.quotes(["SYN-CORE"])) == {"SYN-CORE"}


async def test_a_stand_in_is_offered_to_whoever_types_the_whole_symbol(clock: FakeClock, build: Build) -> None:
    service = build([SyntheticProvider(7, clock)], mode="synthetic")
    await service.seed_universe()
    for typed in ("S", "SY", "SYN", "AAP", "AAPL", "NFL", "NFLX"):
        await service.resolve(typed)

    for typed in ("S", "SY", "SYN"):
        found = await symbols(service, typed)
        assert len(found) == 12 and all(symbol.startswith("SYN-") for symbol in found)
    assert await symbols(service, "AA") == ["AA", "AAPL"]
    assert await symbols(service, "NF") == ["NF"]
    assert await symbols(service, "nflx") == ["NFLX"]


# ---------------------------------------------------------------------------------------- first-use lookups


async def test_unknown_symbols_of_one_caller_queue_outside_the_shared_budget(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", ALL, clock=clock, known=["AAPL"])
    service = build([source])
    await service.resolve("AAPL")
    running = peak = 0

    async def slow_lookup(symbol: str) -> SearchHit | None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.001)
        running -= 1
        return None

    source.lookup = slow_lookup  # type: ignore[method-assign]
    names = [f"Q{chr(65 + n // 26)}{chr(65 + n % 26)}" for n in range(60)]
    assert await service.resolve_many(names) == {}
    assert peak == 1


async def test_too_many_waiting_lookups_are_refused_not_reported_as_unknown(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", ALL, clock=clock)
    service = build([source])
    await service.resolve("AAPL")
    await service.resolve("MSFT")
    source.gate = asyncio.Event()
    names = [f"{chr(65 + n // 26)}Q{chr(65 + n % 26)}" for n in range(MAX_DISCOVERIES)]
    crowd = [asyncio.create_task(service.resolve(name)) for name in names]
    await wait_until(lambda: service._discovery.waiting(None) == MAX_DISCOVERIES)
    with pytest.raises(ServiceUnavailable):
        await service.resolve("ZZTOP")
    with pytest.raises(ServiceUnavailable):
        await service.resolve_many(["AAPL", "ZZTOP"])
    assert set(await service.resolve_many(["AAPL", "MSFT"])) == {"AAPL", "MSFT"}
    source.gate.set()
    assert len(await asyncio.gather(*crowd)) == MAX_DISCOVERIES
    assert (await service.resolve("ZZTOP")).symbol == "ZZTOP"


async def test_the_lookups_of_one_user_do_not_keep_others_waiting(clock: FakeClock, build: Build) -> None:
    """Whoever fills the queue, on purpose or not, waits alone: users take turns. One answer serves all who wait for
    the same symbol."""
    source = FakeProvider("one", ALL, clock=clock)
    service = build([source])
    await service.resolve("AAPL")
    source.gate = asyncio.Event()

    async def ask(user_id: int, symbol: str) -> str:
        caller_id_var.set(user_id)
        return (await service.resolve(symbol)).symbol

    names = [f"{chr(65 + n // 26)}Q{chr(65 + n % 26)}" for n in range(MAX_DISCOVERIES)]
    crowd = [asyncio.create_task(ask(1, name)) for name in names]
    await wait_until(lambda: service._discovery.waiting(1) == MAX_DISCOVERIES)
    with pytest.raises(ServiceUnavailable):
        await ask(1, "ZZTOP")
    others = [asyncio.create_task(ask(user_id, names[-1])) for user_id in (2, 3)]
    others.append(asyncio.create_task(ask(2, "MSFT")))
    await wait_until(lambda: service._discovery.waiting(2) == 2 and service._discovery.waiting(3) == 1)
    source.gate.set()
    assert await asyncio.gather(*others) == [names[-1], names[-1], "MSFT"]
    order = source.calls["lookup"][2:]  # after AAPL and the one that was running
    assert {"MSFT", names[-1]} <= set(order[:6]) and order.count(names[-1]) == 1
    await asyncio.gather(*crowd)


# ---------------------------------------------------------------------------------------------- intraday


class TodayOnly(FakeProvider):
    """Minute prices of the current session only, like the real source."""

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        bars = await super().intraday_bars(instrument, day)
        if day is not None and day != self.clock().date():
            raise NoDataError("only today")
        return bars


async def test_asking_for_an_old_minute_chart_does_not_hide_the_one_of_today(clock: FakeClock, build: Build) -> None:
    service = build([TodayOnly("one", ALL, clock=clock)])
    assert (await service.bars("AAPL", timeframe="1m", end=date(2020, 3, 16))).is_empty
    assert not (await service.intraday("AAPL")).is_empty


# ---------------------------------------------------------------------------------------------- daily bars


async def test_ever_earlier_starts_cost_a_bounded_number_of_downloads(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", ALL, clock=clock)
    service = build([source])
    for year in range(2025, 1960, -1):
        bars = await service.bars("AAPL", start=date(year, 3, 1))
        if year >= 1980:
            assert bars.first_date is not None and bars.first_date <= date(year, 3, 4)
    assert (await service.bars("AAPL", start=date.min)).first_date == date(1980, 1, 2)
    assert source.count("daily_bars") <= 3


class Listed(FakeProvider):
    """An instrument listed in 2025; earlier ranges have no data, reported like the real adapters do."""

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_POLLING
    ) -> BarData:
        listed = date(2025, 6, 2)
        bars = await super().daily_bars(instrument, max(start, listed), end, priority=priority)
        if bars.is_empty or end < listed:
            raise NoDataError("no bars")
        return bars


async def test_missing_older_history_is_not_asked_for_every_few_minutes(clock: FakeClock, build: Build) -> None:
    source = Listed("one", ALL, clock=clock)
    service = build([source])
    for _ in range(20):
        assert (await service.bars("AAPL", start=date(2001, 1, 2))).first_date == date(2025, 6, 2)
        assert (await service.bars("AAPL", start=date(1999, 1, 4))).first_date == date(2025, 6, 2)
        clock.advance(16 * 60 / 20)
    assert source.count("daily_bars") <= 2
    # Neither does it hold up the bar of the session that has just ended.
    clock.set(datetime(2026, 12, 18, 21, 30, tzinfo=UTC))
    await service.bars("AAPL", start=date(1985, 1, 2))
    assert (await service.bars("AAPL")).last_date == FRIDAY


async def test_a_split_effective_today_is_recorded_once_with_its_true_date(clock: FakeClock, build: Build) -> None:
    """The series was last used a week ago; the source rewrote it this morning, before any new session ended."""
    source = FakeProvider("one", ALL, clock=clock)
    clock.set(datetime(2026, 12, 11, 15, 0, tzinfo=UTC))
    service = build([source])
    heard: list[ActionData] = []
    service.add_split_listener(heard.append)
    await service.bars("AAPL")
    clock.set(MORNING)
    source.divisor = 2.0
    source.split_list = [ActionData("AAPL", FRIDAY, "split", 2.0, "one")]
    await service.bars("AAPL")
    assert await service.actions("AAPL", kinds=("split",)) == source.split_list
    assert heard == source.split_list


async def test_history_rewritten_before_the_ex_date_uses_the_announced_split(clock: FakeClock, build: Build) -> None:
    monday = date(2026, 12, 21)
    source = FakeProvider("one", ALL, clock=clock)
    service = build([source])
    await service.bars("AAPL")
    clock.set(datetime(2026, 12, 20, 15, 0, tzinfo=UTC))  # Sunday
    source.divisor = 2.0
    source.split_list = [ActionData("AAPL", monday, "split", 2.0, "one")]
    await service.bars("AAPL")
    assert await service.actions("AAPL", kinds=("split",)) == source.split_list


# ------------------------------------------------------------------------------------------------ quotes


async def test_a_quote_that_waited_for_its_turn_is_not_from_the_future(clock: FakeClock, build: Build) -> None:
    class Queued(FakeProvider):
        async def quotes(
            self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
        ) -> dict[str, QuoteData]:
            self.clock.advance(150)  # type: ignore[attr-defined]  # a long queue in front of the source
            return await super().quotes(instruments, priority=priority)

    service = build([Queued("one", ALL, clock=clock)])
    quote = (await service.quotes(["AAPL"]))["AAPL"]
    assert quote.observed_at == clock.now


async def test_the_previous_close_is_the_one_of_the_previous_session(clock: FakeClock, build: Build) -> None:
    source = FakeProvider("one", ALL, clock=clock)
    source.quote_overrides["AAPL"] = {"prev_close": None}
    clock.set(datetime(2026, 11, 18, 15, 0, tzinfo=UTC))
    service = build([source])
    await service.bars("AAPL")
    clock.set(MORNING)
    # The newest stored bar is a month old: its close says nothing about today's change.
    assert (await service.quotes(["AAPL"]))["AAPL"].prev_close is None
    await service.bars("AAPL")
    clock.advance(60)
    assert (await service.quotes(["AAPL"]))["AAPL"].prev_close == pytest.approx(price_on(date(2026, 12, 17)))


@pytest.mark.parametrize("known_from", ["quote", "bars"])
async def test_hybrid_mode_never_puts_a_generated_price_next_to_real_ones(
    clock: FakeClock, build: Build, known_from: str
) -> None:
    real = FakeProvider("real", ALL, clock=clock)
    service = build([real, SyntheticProvider(7, clock)], mode="hybrid")
    if known_from == "quote":
        await service.quotes(["AAPL"])
    else:
        await service.bars("AAPL")
        service = build([real, SyntheticProvider(7, clock)], mode="hybrid")  # a restart
    real.errors["quotes"] = UnavailableError("one bad minute")
    clock.advance(60)
    quote = (await service.quotes(["AAPL"])).get("AAPL")
    assert quote is None or quote.source == "real"


async def test_a_generated_price_ends_when_real_bars_arrive(clock: FakeClock, build: Build) -> None:
    real = FakeProvider("real", ALL, clock=clock)
    service = build([real, SyntheticProvider(7, clock)], mode="hybrid")
    real.errors["quotes"] = UnavailableError("one bad hour")
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"  # nothing real is known yet
    assert (await service.bars("AAPL")).source == "real"
    for _ in range(2):
        assert service.cached_quote("AAPL") is None
        assert await service.quotes(["AAPL"]) == {}
        clock.advance(60)


async def test_a_generated_price_is_dropped_when_real_bars_arrive_while_it_is_made(
    clock: FakeClock, build: Build
) -> None:
    class Failing(FakeProvider):
        async def quotes(
            self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
        ) -> dict[str, QuoteData]:
            await service.bars("AAPL")  # the history source answers before this one gives up
            raise UnavailableError("timed out")

    service = build([Failing("real", ALL, clock=clock), SyntheticProvider(7, clock)], mode="hybrid")
    assert await service.quotes(["AAPL"]) == {}


async def test_a_restart_does_not_bring_back_a_generated_price(clock: FakeClock, build: Build) -> None:
    real = FakeProvider("real", ALL, clock=clock)
    real.errors["quotes"] = UnavailableError("down")
    generator = SyntheticProvider(7, clock)
    first = build([real, generator], mode="hybrid")
    await first.quotes(["AAPL", "SYN-ALFA"])
    await first.flush()
    await first.bars("AAPL")
    second = build([real, generator], mode="hybrid")
    await second.start()
    assert second.cached_quote("AAPL") is None
    assert second.cached_quote("SYN-ALFA") is not None


async def test_one_unknown_symbol_does_not_cost_the_others_their_quotes(clock: FakeClock, build: Build) -> None:
    class Strict(FakeProvider):
        async def quotes(
            self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
        ) -> dict[str, QuoteData]:
            if any(ref.symbol == "ODD" for ref in instruments):
                self.calls.setdefault("quotes", []).append([ref.symbol for ref in instruments])
                if len(instruments) == 1:
                    raise SymbolNotSupportedError("unknown")
                raise UnknownBatchSymbolError("a symbol is unknown")
            return await super().quotes(instruments, priority=priority)

    strict = Strict("strict", ALL, clock=clock)
    service = build([strict])
    names = [f"A{chr(65 + n)}" for n in range(19)]
    await service.resolve_many([*names, "ODD"])
    assert set(await service.quotes([*names, "ODD"])) == set(names)
    assert strict.count("quotes") <= 11
    strict.calls.clear()
    clock.advance(3600)
    assert set(await service.quotes([*names, "ODD"])) == set(names)
    assert strict.count("quotes") == 1


async def test_stopping_releases_everybody_who_waits_for_a_quote(clock: FakeClock, build: Build) -> None:
    service = build([FakeProvider("one", ALL, clock=clock)])
    await service.resolve("AAPL")
    refresh = asyncio.create_task(service.quotes(["AAPL"]))
    while not service._quote_flights:  # noqa: ASYNC110 - the very step in which the flight appears
        await asyncio.sleep(0)
    await service.stop()  # the download was scheduled and may not have run yet
    async with asyncio.timeout(30):
        await asyncio.gather(refresh, return_exceptions=True)


async def test_unknown_symbols_stay_unknown_in_every_real_mode(clock: FakeClock, build: Build) -> None:
    classes = ("equity", "etf", "index", "crypto")
    source = FakeProvider("one", ALL, clock=clock, known=["AAPL"], asset_classes=classes)
    for mode in ("live", "hybrid"):
        service = build([source, SyntheticProvider(7, clock)], mode=mode)
        for symbol in ("ZZZZZ", "SYN-", "", "A" * 80, "ZZ-USD", "^NOPE"):
            with pytest.raises(NotFound):
                await service.resolve(symbol)


async def test_live_mode_forgets_stand_ins_that_no_source_knows(clock: FakeClock, build: Build) -> None:
    """A mistyped ticker looked up in synthetic mode got a generated name; it is not an instrument."""
    generator = SyntheticProvider(7, clock)
    simulated = build([generator], mode="synthetic")
    for symbol in ("AAPL", "APPL", "SYN-ALFA"):
        await simulated.resolve(symbol)
    source = FakeProvider("one", ALL, clock=clock, known=["AAPL"])
    source.errors["lookup"] = UnavailableError("down")
    service = build([source, generator], mode="live")
    assert (await service.resolve("APPL")).symbol == "APPL"  # an outage proves nothing

    source.errors = {}
    service = build([source, generator], mode="live")
    for _ in range(2):
        with pytest.raises(NotFound):
            await service.resolve("APPL")
        assert [hit.symbol for hit in await service.search("appl")] == []
        assert set(await service.resolve_many(["AAPL", "APPL", "SYN-ALFA"])) == {"AAPL", "SYN-ALFA"}
        clock.advance(25 * 3600)
    assert (await service.resolve("AAPL")).name == "AAPL Inc"
