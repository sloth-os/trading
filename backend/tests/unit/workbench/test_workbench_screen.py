"""The screener on scripted bars: selection, order, warm-up, skipped symbols, loading, look-ahead."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.core.config import Settings
from app.core.errors import NotFound, ValidationFailed
from app.db.models import Watchlist, WatchlistItem
from app.db.session import Database
from app.marketdata.types import BarData
from app.sim.worlds import WorldCreate
from app.workbench import screen
from app.workbench.screen import MAX_SYMBOLS, ScreenColumn, Screener, ScreenQuery, ScreenResult, Universe
from tests.unit.sim.fakes import Harness, make_harness

NOW = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)
START = date(2024, 1, 2)
REPLAY = date(2024, 6, 3)
SESSIONS = 231  # through Friday 29 November 2024

#: Last closes 146, 77 and 100: rising, falling, flat.
SERIES = {
    "UPP": [100.0 + 0.2 * index for index in range(SESSIONS)],
    "DWN": [100.0 - 0.1 * index for index in range(SESSIONS)],
    "FLT": [100.0] * SESSIONS,
}


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, NOW)
    for symbol, closes in SERIES.items():
        await harness.market.add_instrument(symbol)
        harness.market.set_bars(symbol, START, closes)
    yield harness
    await harness.sim.stop()


@pytest.fixture
async def screener(h: Harness) -> AsyncIterator[Screener]:
    service = Screener(h.db, load_seconds=2.0)
    yield service
    await service.stop()


async def run(h: Harness, service: Screener, *, world_id: int = 1, **fields: Any) -> ScreenResult:
    fields.setdefault("universe", Universe(symbols=("UPP", "DWN", "FLT")))
    return await service.screen(h.alice, await h.sim.market_for(h.alice, world_id), ScreenQuery(**fields))


def symbols(result: ScreenResult) -> list[str]:
    return [row.symbol for row in result.rows]


async def test_filter_rank_direction_and_columns(h: Harness, screener: Screener) -> None:
    result = await run(
        h,
        screener,
        filter="close >= sma(close, 20)",
        rank="roc(close, 10)",
        columns=(ScreenColumn("Average", "sma(close, 20)"), ScreenColumn("Fixed", "2 * 3")),
    )
    assert symbols(result) == ["UPP", "FLT"]
    assert (result.requested, result.evaluated, result.passed, result.loading) == (3, 3, 2, 0)
    assert result.skipped == () and result.sources == ("fake",) and result.universe == "Selected symbols"
    assert result.as_of == NOW and result.last_session == date(2024, 11, 29)
    top = result.rows[0]
    assert top.bar_date == date(2024, 11, 29) and top.close == pytest.approx(146.0)
    assert top.change == pytest.approx(0.2) and top.change_pct == pytest.approx(0.2 / 145.8)
    assert top.rank == pytest.approx((146.0 / 144.0 - 1) * 100)
    assert top.values == (pytest.approx(sum(SERIES["UPP"][-20:]) / 20), 6.0)

    ascending = await run(h, screener, rank="roc(close, 10)", descending=False, limit=2)
    assert symbols(ascending) == ["DWN", "FLT"] and ascending.passed == 3
    unranked = await run(h, screener, filter="close > 1")
    assert symbols(unranked) == ["DWN", "FLT", "UPP"] and unranked.rows[0].rank is None


async def test_undefined_ranks_come_last_in_either_direction(h: Harness, screener: Screener) -> None:
    # The square root of a loss is undefined.
    for descending, expected in ((True, ["UPP", "FLT", "DWN"]), (False, ["FLT", "UPP", "DWN"])):
        result = await run(h, screener, rank="sqrt(roc(close, 10))", descending=descending)
        assert symbols(result) == expected and result.rows[-1].rank is None
    # A comparison with an undefined value does not hold.
    assert symbols(await run(h, screener, filter="sqrt(roc(close, 10)) >= 0")) == ["FLT", "UPP"]


async def test_a_short_history_is_skipped_and_never_passes_a_negated_filter(h: Harness, screener: Screener) -> None:
    await h.market.add_instrument("NEW")
    h.market.set_bars("NEW", date(2024, 11, 18), [10.0] * 9)
    await h.market.add_instrument("NIL")
    universe = Universe(symbols=("NIL", "new", "UPP", "GONE", "UPP", "not a symbol!"))
    result = await run(
        h, screener, universe=universe, filter="not (close < sma(close, 20))", columns=(ScreenColumn("c", "close"),)
    )
    assert symbols(result) == ["UPP"] and result.requested == 5 and result.evaluated == 1
    assert [(item.symbol, item.reason) for item in result.skipped] == [
        ("NIL", "no_data"),
        ("NEW", "insufficient_history"),
        ("GONE", "unknown_symbol"),
        ("NOT A SYMBOL!", "unknown_symbol"),
    ]
    assert result.skipped[1].message == "The filter and the rank need 20 daily bars; 9 are available."

    # A column that needs more history than there is stays empty; the symbol is still screened.
    row = (
        await run(
            h,
            screener,
            universe=Universe(symbols=("NEW",)),
            rank="close",
            columns=(ScreenColumn("c", "sma(close, 20)"),),
        )
    ).rows[0]
    assert row.rank == 10.0 and row.values == (None,)


async def test_expression_errors_are_reported_with_their_position(h: Harness, screener: Screener) -> None:
    result = await run(
        h,
        screener,
        filter="close",
        rank="close > 1",
        columns=(ScreenColumn("a", "close +"), ScreenColumn("b", "close")),
    )
    assert result.rows == () and result.evaluated == 0 and result.requested == 3
    condition, rank, broken, fine = result.expressions
    assert not condition.ok and "must be a condition" in condition.message and condition.position == 0
    assert not rank.ok and "must be a number" in rank.message
    assert not broken.ok and broken.position is not None and fine.ok and fine.type == "series"
    assert [item.role for item in result.problems] == ["filter", "rank", "column"]

    # A broken column does not stop the others.
    result = await run(
        h, screener, rank="close", columns=(ScreenColumn("a", "smaa(close, 2)"), ScreenColumn("b", "close"))
    )
    assert symbols(result)[0] == "UPP" and result.rows[0].values == (None, pytest.approx(146.0))
    assert result.expressions[1].position == 0


async def test_a_replay_world_never_shows_a_later_bar(h: Harness, screener: Screener) -> None:
    world = await h.sim.worlds.create(h.alice, WorldCreate(start=REPLAY))
    for day in (date(2024, 6, 4), date(2024, 6, 5)):  # tomorrow and after: a crash the screen must not see
        h.market.set_bar("UPP", day, 1.0)
    result = await run(h, screener, world_id=world.id, rank="close")
    assert result.last_session == REPLAY and result.as_of < datetime(2024, 6, 4, tzinfo=UTC)
    assert symbols(result)[0] == "UPP" and all(row.bar_date == REPLAY for row in result.rows)
    with pytest.raises(NotFound):
        await h.sim.market_for(h.bob, world.id)


async def _watchlist(h: Harness, user_id: int, name: str, *listed: str) -> int:
    async with h.db.write_session() as session:
        row = Watchlist(user_id=user_id, name=name, position=0)
        session.add(row)
        await session.flush()
        for position, symbol in enumerate(listed):
            ref = await h.market.resolve(symbol)
            session.add(WatchlistItem(watchlist_id=row.id, instrument_id=ref.id, position=position))
        return row.id


async def test_universes(h: Harness, screener: Screener) -> None:
    mine = await _watchlist(h, h.alice, "Growth", "FLT", "UPP")
    await _watchlist(h, h.alice, "Other", "UPP", "DWN")
    theirs = await _watchlist(h, h.bob, "Secret", "DWN")

    result = await run(h, screener, universe=Universe(watchlist_id=mine), rank="close")
    assert result.universe == "Growth" and symbols(result) == ["UPP", "FLT"]
    everything = await run(h, screener, universe=Universe(preset="watchlists"), rank="close")
    assert everything.requested == 3 and symbols(everything) == ["UPP", "FLT", "DWN"]
    for foreign in (theirs, 424242):
        with pytest.raises(NotFound) as missing:
            await run(h, screener, universe=Universe(watchlist_id=foreign), rank="close")
        assert missing.value.code == "watchlist_not_found"

    broad = await run(h, screener, universe=Universe(preset="broad_market"), rank="close")
    assert broad.requested == len(screen.INDEX_PROXIES) and {item.reason for item in broad.skipped} == {
        "unknown_symbol"
    }
    assert (await run(h, screener, universe=Universe(preset="sector_funds"), rank="close")).requested == 9
    assert (await run(h, screener, universe=Universe(preset="synthetic"), rank="close")).requested >= 30

    with pytest.raises(ValidationFailed) as empty:
        await run(h, screener, universe=Universe(symbols=(" ",)), rank="close")
    assert empty.value.code == "empty_universe"
    with pytest.raises(ValidationFailed) as many:
        too_many = tuple(f"SYN-{index}" for index in range(MAX_SYMBOLS + 1))
        await run(h, screener, universe=Universe(symbols=too_many), rank="close")
    assert many.value.code == "too_many_symbols"


async def test_missing_history_loads_once_in_the_background(h: Harness) -> None:
    """Stored bars are used without asking a source; the rest shares one load per symbol."""
    release = asyncio.Event()
    stored = {"UPP"}
    fetches: list[str] = []
    original = h.market.bars

    async def bars(symbol: str, *, allow_fetch: bool = True, **options: Any) -> BarData:
        if allow_fetch and symbol not in stored:
            fetches.append(symbol)
            await release.wait()
            stored.add(symbol)
        return await original(symbol, **options) if symbol in stored else BarData(symbol=symbol)

    h.market.bars = bars  # type: ignore[method-assign,assignment]
    service = Screener(h.db, load_seconds=0.05)
    universe = Universe(symbols=("UPP", "FLT"))
    try:
        first, second = await asyncio.gather(
            run(h, service, universe=universe, rank="close"), run(h, service, universe=universe, rank="close")
        )
        for result in (first, second):
            assert symbols(result) == ["UPP"] and result.loading == 1
            assert [(item.symbol, item.reason) for item in result.skipped] == [("FLT", "not_loaded")]
        assert fetches == ["FLT"]
        release.set()
        complete = await run(h, service, universe=universe, rank="close")
        assert symbols(complete) == ["UPP", "FLT"] and complete.loading == 0 and fetches == ["FLT"]
    finally:
        await service.stop()


async def test_a_new_session_is_loaded_before_the_screen(h: Harness) -> None:
    """Outdated bars are refreshed when the source answers in time and used as they are when it does not."""
    stale, slow = True, False
    original = h.market.bars

    async def bars(symbol: str, *, allow_fetch: bool = True, end: date | None = None, **options: Any) -> BarData:
        nonlocal stale
        if allow_fetch and stale:
            await asyncio.sleep(30 if slow else 0)
            stale = False
        return await original(symbol, end=date(2024, 11, 27) if stale else end, **options)

    h.market.bars = bars  # type: ignore[method-assign,assignment]
    service = Screener(h.db, load_seconds=0.05)
    try:
        slow = True
        late = await run(h, service, universe=Universe(symbols=("UPP",)), rank="close")
        assert late.loading == 1 and late.rows[0].bar_date == date(2024, 11, 27) and late.skipped == ()
    finally:
        await service.stop()
    slow = False
    fresh = await run(h, Screener(h.db), universe=Universe(symbols=("UPP",)), rank="close")
    assert fresh.loading == 0 and fresh.rows[0].bar_date == date(2024, 11, 29)


async def test_evaluation_leaves_the_event_loop_and_keeps_its_time_budget(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: set[int] = set()
    original = screen._evaluate_symbol

    def spy(*args: Any) -> Any:
        threads.add(threading.get_ident())
        return original(*args)

    monkeypatch.setattr(screen, "_evaluate_symbol", spy)
    assert (await run(h, Screener(h.db), rank="close")).evaluated == 3
    assert threads and threading.get_ident() not in threads

    late = await run(h, Screener(h.db, evaluation_seconds=-1.0), rank="close")
    assert late.evaluated == 0 and {item.reason for item in late.skipped} == {"time_limit"}

    def fail(*_args: Any) -> Any:
        raise ValueError("bad data")

    monkeypatch.setattr(screen, "_evaluate_symbol", fail)
    broken = await run(h, Screener(h.db), rank="close")
    assert broken.evaluated == 0 and {item.reason for item in broken.skipped} == {"evaluation_error"}
