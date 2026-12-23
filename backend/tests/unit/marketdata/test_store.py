"""MarketStore round trips on a temporary SQLite file."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy.dialects import postgresql

from app.db.base import Base
from app.db.models.market import Bar
from app.db.session import Database
from app.marketdata.store import (
    MarketStore,
    NewInstrument,
    ProviderStateRecord,
    SeriesCoverage,
    upsert_statement,
)
from app.marketdata.types import ActionData, NewsData, QuoteData
from tests.unit.marketdata.fakes import synthetic_history

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


@pytest.fixture
async def db(tmp_path: Path, database_url: str | None) -> AsyncIterator[Database]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield database
    await database.dispose()


@pytest.fixture
def store(db: Database) -> MarketStore:
    return MarketStore(db)


async def test_instrument_create_is_idempotent_and_update_changes_fields(store: MarketStore) -> None:
    created = await store.create_instrument(
        NewInstrument(symbol="AAPL", name="Apple Inc.", exchange="XNAS", meta={"source": "nasdaq"})
    )
    again = await store.create_instrument(NewInstrument(symbol="AAPL", name="Something else"))
    assert again == created
    assert (created.symbol, created.name, created.calendar, created.meta) == (
        "AAPL",
        "Apple Inc.",
        "XNYS",
        {"source": "nasdaq"},
    )
    assert await store.get_instrument("AAPL") == created
    assert await store.get_instrument("MSFT") is None
    assert await store.instruments_by_id([created.id, 999]) == {created.id: created}

    updated = await store.update_instrument(created.id, {"name": "Apple", "shortable": False})
    assert updated is not None and (updated.name, updated.shortable) == ("Apple", False)
    assert await store.update_instrument(999, {"name": "x"}) is None
    # A source may describe an instrument at any length; what is only shown is cut to the width of its column.
    long = await store.update_instrument(created.id, {"name": "n" * 300, "exchange": "e" * 40})
    assert long is not None and (long.name, long.exchange) == ("n" * 200, "e" * 32)
    with pytest.raises(ValueError):
        await store.update_instrument(created.id, {"symbol": "APPL"})


async def test_bulk_create_and_search(store: MarketStore) -> None:
    await store.create_instruments(
        [
            NewInstrument(symbol="AA", name="Alcoa Corp"),
            NewInstrument(symbol="AAPL", name="Apple Inc."),
            NewInstrument(symbol="AAL", name="American Airlines Group"),
            NewInstrument(symbol="MSFT", name="Microsoft Corp"),
            NewInstrument(symbol="NSRGY", name="Nestlé S.A."),
            NewInstrument(symbol="RATE:US3M", name="AA internal", exchange="INTERNAL", asset_class="index"),
            NewInstrument(symbol="AAPL", name="duplicate in the same batch"),
        ]
    )
    await store.create_instruments([NewInstrument(symbol="MSFT", name="ignored")])
    assert await store.count_instruments() == 6
    assert [hit.symbol for hit in await store.search_instruments("aa")] == ["AA", "AAL", "AAPL"]
    assert [hit.symbol for hit in await store.search_instruments("airlines")] == ["AAL"]
    assert [hit.symbol for hit in await store.search_instruments("NESTLÉ")] == ["NSRGY"]
    assert [hit.symbol for hit in await store.search_instruments("a", limit=2)] == ["AA", "AAL"]
    assert await store.search_instruments("%") == []
    # Equal in rank: the order of the characters, whatever the language of the database.
    await store.create_instruments(
        [NewInstrument(symbol=code, name="Zeta Fund") for code in ("Z-B", "Z.C", "ZAA", "^ZX")]
    )
    assert [hit.symbol for hit in await store.search_instruments("zeta fund")] == ["Z-B", "Z.C", "ZAA", "^ZX"]
    assert [hit.symbol for hit in await store.search_instruments("zeta fund", limit=2)] == ["Z-B", "Z.C"]
    found = await store.get_instruments(["MSFT", "AAPL", "NOPE"])
    assert sorted(found) == ["AAPL", "MSFT"] and found["MSFT"].name == "Microsoft Corp"


async def test_bar_upsert_is_idempotent_and_reads_ranges(store: MarketStore) -> None:
    instrument = await store.create_instrument(NewInstrument(symbol="AAPL"))
    history = synthetic_history("AAPL", date(2020, 1, 1), date(2026, 12, 17))
    assert len(history) > 1500  # more than one chunk
    assert await store.upsert_bars(instrument.id, history) == len(history)
    assert await store.upsert_bars(instrument.id, history) == len(history)

    stored = await store.read_bars(instrument.id, "AAPL", source="fake")
    assert len(stored) == len(history) and stored.source == "fake"
    np.testing.assert_array_equal(stored.ts, history.ts)
    np.testing.assert_allclose(stored.close, history.close)
    np.testing.assert_allclose(stored.volume, history.volume)

    window = await store.read_bars(instrument.id, "AAPL", start=date(2026, 12, 1), end=date(2026, 12, 10))
    assert (window.first_date, window.last_date, len(window)) == (date(2026, 12, 1), date(2026, 12, 10), 8)
    tail = await store.read_bars(instrument.id, "AAPL", end=date(2026, 12, 10), limit=3)
    assert [d.day for d in map(lambda ts: datetime.fromtimestamp(int(ts), UTC), tail.ts)] == [8, 9, 10]
    assert (await store.read_bars(instrument.id, "AAPL", limit=0)).is_empty
    assert (await store.read_bars(instrument.id, "AAPL", timeframe="1m")).is_empty

    # An upsert overwrites the values of an existing key.
    changed = synthetic_history("AAPL", date(2026, 12, 17), date(2026, 12, 17), divisor=2.0)
    await store.upsert_bars(instrument.id, changed)
    last = await store.read_bars(instrument.id, "AAPL", limit=1)
    assert last.close[0] == pytest.approx(history.close[-1] / 2)


async def test_coverage_and_series_replacement(store: MarketStore) -> None:
    instrument = await store.create_instrument(NewInstrument(symbol="AAPL"))
    assert await store.get_series(instrument.id) is None
    await store.upsert_bars(instrument.id, synthetic_history("AAPL", date(2026, 11, 2), date(2026, 12, 10)))
    coverage = await store.set_series(
        instrument.id,
        source="one",
        coverage_start=date(2006, 12, 10),
        coverage_end=date(2026, 12, 10),
        refreshed_at=NOW,
    )
    assert coverage == SeriesCoverage(
        instrument_id=instrument.id,
        source="one",
        coverage_start=date(2006, 12, 10),
        coverage_end=date(2026, 12, 10),
        refreshed_at=NOW,
    )
    partial = await store.set_series(instrument.id, actions_checked_at=NOW)
    assert (partial.source, partial.coverage_end, partial.actions_checked_at) == ("one", date(2026, 12, 10), NOW)

    rewritten = synthetic_history("AAPL", date(2026, 12, 1), date(2026, 12, 17), divisor=2.0)
    split = ActionData(symbol="AAPL", ex_date=date(2026, 12, 11), kind="split", value=2.0, source="two")
    await store.replace_series(
        SeriesCoverage(
            instrument_id=instrument.id,
            source="two",
            coverage_start=date(2006, 12, 10),
            coverage_end=date(2026, 12, 17),
            refreshed_at=NOW,
        ),
        rewritten,
        actions=[split],
    )
    stored = await store.read_bars(instrument.id, "AAPL")
    assert (stored.first_date, stored.last_date) == (date(2026, 12, 1), date(2026, 12, 17))
    np.testing.assert_allclose(stored.close, rewritten.close)
    series = await store.get_series(instrument.id)
    assert series is not None and (series.source, series.actions_checked_at) == ("two", None)
    assert await store.read_actions(instrument.id, "AAPL") == [split]

    assert await store.delete_bars(instrument.id) == len(rewritten)
    assert (await store.read_bars(instrument.id, "AAPL")).is_empty
    assert await store.get_series(instrument.id) is None


async def test_actions_upsert_and_filters(store: MarketStore) -> None:
    instrument = await store.create_instrument(NewInstrument(symbol="AAPL"))
    dividend = ActionData("AAPL", date(2026, 11, 10), "dividend", 0.25, "nasdaq")
    split = ActionData("AAPL", date(2020, 8, 31), "split", 4.0, "nasdaq")
    generated = ActionData("AAPL", date(2026, 8, 10), "dividend", 0.2, "synthetic")
    assert await store.upsert_actions(instrument.id, [dividend, split, generated, dividend]) == 3
    assert await store.upsert_actions(instrument.id, []) == 0
    corrected = ActionData("AAPL", date(2026, 11, 10), "dividend", 0.26, "nasdaq")
    await store.upsert_actions(instrument.id, [corrected])

    assert await store.read_actions(instrument.id, "AAPL") == [split, generated, corrected]
    assert await store.read_actions(instrument.id, "AAPL", kinds=["split"]) == [split]
    assert await store.read_actions(instrument.id, "AAPL", start=date(2026, 1, 1), end=date(2026, 9, 1)) == [generated]
    assert await store.read_actions(instrument.id, "AAPL", synthetic=False) == [split, corrected]
    assert await store.read_actions(instrument.id, "AAPL", synthetic=True) == [generated]


async def test_quote_snapshots_keep_the_latest_row_per_instrument(store: MarketStore) -> None:
    apple = await store.create_instrument(NewInstrument(symbol="AAPL"))
    microsoft = await store.create_instrument(NewInstrument(symbol="MSFT"))
    first = QuoteData(
        "AAPL", NOW, NOW, 250.0, bid=249.9, ask=250.1, prev_close=248.0, market_state="regular", source="fake"
    )
    other = QuoteData("MSFT", NOW, NOW, 480.0, source="fake")
    assert await store.upsert_quote_snapshots([(apple.id, first), (microsoft.id, other)]) == 2
    later = datetime(2026, 12, 18, 15, 1, tzinfo=UTC)
    second = QuoteData("AAPL", later, later, 251.0, market_state="regular", source="fake")
    assert await store.upsert_quote_snapshots([(apple.id, second)]) == 1
    assert await store.upsert_quote_snapshots([]) == 0

    snapshots = {quote.symbol: quote for quote in await store.read_quote_snapshots()}
    assert snapshots == {"AAPL": second, "MSFT": other}


async def test_news_round_trip(store: MarketStore) -> None:
    instrument = await store.create_instrument(NewInstrument(symbol="AAPL"))
    assert await store.news_fetched_at("AAPL") is None
    older = NewsData("n1", "AAPL", datetime(2026, 12, 17, 12, 0, tzinfo=UTC), "Older headline", "https://news.test/1")
    newer = NewsData("n2", "AAPL", datetime(2026, 12, 18, 9, 0, tzinfo=UTC), "Newer <b>headline</b>", source="Wire")
    general = NewsData("g1", "", datetime(2026, 12, 18, 10, 0, tzinfo=UTC), "Markets open higher")
    assert await store.upsert_news([older, newer, older], instrument_id=instrument.id, fetched_at=NOW) == 2
    await store.upsert_news([general], instrument_id=None, fetched_at=NOW)
    later = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
    await store.upsert_news([newer], instrument_id=instrument.id, fetched_at=later)

    assert await store.read_news("AAPL") == [newer, older]
    assert await store.read_news("AAPL", before=datetime(2026, 12, 18, 0, 0, tzinfo=UTC)) == [older]
    assert await store.read_news(None, limit=2) == [general, newer]
    assert await store.news_fetched_at("AAPL") == later
    assert await store.news_fetched_at("") == NOW


async def test_fundamentals_and_provider_state(store: MarketStore) -> None:
    instrument = await store.create_instrument(NewInstrument(symbol="AAPL"))
    assert await store.get_fundamentals(instrument.id, "profile") is None
    await store.put_fundamentals(instrument.id, "profile", {"sector": "Technology"}, source="fake", fetched_at=NOW)
    later = datetime(2027, 1, 18, 15, 0, tzinfo=UTC)
    await store.put_fundamentals(instrument.id, "profile", {"sector": "Tech"}, source="other", fetched_at=later)
    record = await store.get_fundamentals(instrument.id, "profile")
    assert record is not None
    assert (record.payload, record.source, record.fetched_at) == ({"sector": "Tech"}, "other", later)

    state = ProviderStateRecord("fake", ok_count=3, error_count=1, last_ok_at=NOW, last_error="HTTP 502")
    await store.write_provider_states([state])
    await store.write_provider_states([ProviderStateRecord("fake", ok_count=4, last_ok_at=NOW)])
    await store.write_provider_states([])
    assert await store.read_provider_states() == {"fake": ProviderStateRecord("fake", ok_count=4, last_ok_at=NOW)}


def test_upsert_statement_renders_for_postgresql() -> None:
    statement = upsert_statement("postgresql", Bar, ["instrument_id", "timeframe", "ts"], ["close", "volume"])
    sql = str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]
    assert "ON CONFLICT (instrument_id, timeframe, ts) DO UPDATE SET close = excluded.close" in sql
    nothing = upsert_statement("postgresql", Bar, ["instrument_id", "timeframe", "ts"])
    assert "DO NOTHING" in str(nothing.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]
    with pytest.raises(ValueError):
        upsert_statement("mysql", Bar, ["ts"])
