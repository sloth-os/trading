"""What the price did after an analysis: when it is measured, from which prices, and what is recorded without them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app.ai.outcomes import OutcomeService, same_market, span_after
from app.ai.scorecard import MIN_OBSERVATIONS, Observation, ScorecardService, is_right, summarize
from app.core.config import Settings
from app.core.errors import ServiceUnavailable, ValidationFailed
from app.db.models import Analysis, AnalysisOutcome
from app.db.session import Database
from app.marketdata.calendar import get_calendar
from app.marketdata.types import BarData, date_to_epoch
from app.sim.worlds import WorldCreate, WorldUpdate
from tests.unit.sim.fakes import Harness, make_harness

#: 10 am in New York, a Monday. The first price after it is the open of Tuesday, 3 December.
ASKED = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)
FIRST = date(2024, 12, 3)
FIFTH = date(2024, 12, 9)
AFTER_FIFTH = datetime(2024, 12, 9, 22, 0, tzinfo=UTC)
XNYS = get_calendar("XNYS")


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, ASKED)
    for symbol in ("AAA", "SPY"):
        await harness.market.add_instrument(symbol)
        harness.market.set_bars(symbol, date(2024, 11, 1), [100.0] * 20)  # up to 29 November
    yield harness
    await harness.sim.stop()


@pytest.fixture
def outcomes(h: Harness) -> OutcomeService:
    return OutcomeService(h.db, h.market, h.sim.market_for)  # type: ignore[arg-type]


def after(h: Harness, symbol: str, closes: list[float], *, start: date = FIRST, open_: float = 100.0) -> None:
    """Sessions from ``start``: the first one opens at ``open_``, every one closes at its close."""
    bars = [
        (open_ if index == 0 else close, close + 1, close - 1, close, 1_000_000.0) for index, close in enumerate(closes)
    ]
    h.market.set_bars(symbol, start, bars)


async def analysis(
    h: Harness, symbol: str = "AAA", *, world_id: int = 1, user_id: int | None = None, **fields: Any
) -> int:
    instrument = await h.market.resolve(symbol)
    rows = [
        [day.isoformat(), 100.0, 100.0, 100.0, 100.0, 1_000_000.0] for day in (date(2024, 11, 27), date(2024, 11, 29))
    ]
    signal = {"rating": fields.pop("rating", "buy"), "confidence": fields.pop("confidence", 0.7)}
    async with h.db.write_session() as session:
        row = Analysis(
            user_id=user_id or h.alice,
            instrument_id=instrument.id,
            symbol=symbol,
            world_id=world_id,
            as_of=fields.pop("as_of", ASKED),
            finished_at=fields.pop("finished_at", ASKED + timedelta(seconds=40)),
            status=fields.pop("status", "done"),
            model=fields.pop("model", "model-x"),
            signal=signal,
            data_pack=fields.pop("data_pack", {"recent_bars": {"rows": rows}}),
            **fields,
        )
        session.add(row)
        await session.flush()
        return row.id


async def stored(h: Harness, analysis_id: int) -> dict[int, AnalysisOutcome]:
    async with h.db.read_session() as session:
        rows = await session.scalars(select(AnalysisOutcome).where(AnalysisOutcome.analysis_id == analysis_id))
        return {row.sessions: row for row in rows}


def test_the_first_price_is_the_open_of_the_next_session() -> None:
    during, overnight = ASKED, datetime(2024, 12, 3, 3, 0, tzinfo=UTC)
    assert span_after(XNYS, during, 5) == span_after(XNYS, overnight, 5)
    span = span_after(XNYS, during, 5)
    assert (span.entry, span.exit) == (FIRST, FIFTH)
    # At the very open the first price is gone, and a holiday is no session.
    assert span_after(XNYS, datetime(2024, 12, 3, 14, 30, tzinfo=UTC), 5).entry == date(2024, 12, 4)
    assert span_after(XNYS, datetime(2024, 12, 24, 20, 0, tzinfo=UTC), 1).exit == date(2024, 12, 26)
    crypto = span_after(get_calendar("24x7"), datetime(2024, 12, 6, 15, 0, tzinfo=UTC), 5)
    assert (crypto.entry, crypto.exit) == (date(2024, 12, 7), date(2024, 12, 11))


async def test_a_measurement_waits_for_the_close_and_is_written_once(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [104.0, 105.0, 106.0, 107.0, 110.0], open_=102.0)
    after(h, "SPY", [100.0, 100.0, 100.0, 100.0, 101.0])
    ident = await analysis(h)
    h.clock.set(datetime(2024, 12, 9, 20, 59, tzinfo=UTC))  # a minute before the fifth close
    assert await outcomes.measure_due() == 0
    h.clock.set(AFTER_FIFTH)
    assert await outcomes.measure_due() == 1
    (outcome,) = (await stored(h, ident)).values()
    assert (outcome.status, outcome.sessions, outcome.rating, outcome.confidence) == ("done", 5, "buy", 0.7)
    assert (outcome.entry_day, outcome.exit_day) == (FIRST, FIFTH)
    assert (outcome.entry_price, outcome.exit_price) == (102.0, 110.0)
    assert outcome.symbol_return == pytest.approx(110 / 102 - 1)
    assert (outcome.benchmark_symbol, outcome.benchmark_return) == ("SPY", pytest.approx(0.01))
    after(h, "AAA", [50.0] * 5)
    assert await outcomes.measure_due() == 0
    assert (await stored(h, ident))[5].exit_price == 110.0


async def test_the_report_counts_from_the_moment_it_was_finished(h: Harness, outcomes: OutcomeService) -> None:
    """Asked before the open and answered after it, the report could not be acted on at that open."""
    before_open = datetime(2024, 12, 2, 14, 29, 30, tzinfo=UTC)
    await analysis(h, as_of=before_open, finished_at=before_open + timedelta(minutes=2))
    async with h.db.read_session() as session:
        row = (await session.scalars(select(Analysis))).one()
    followed = await outcomes.followed(h.alice, row)
    assert [(item.sessions, item.status, item.entry_day) for item in followed] == [
        (5, "open", FIRST),
        (21, "open", FIRST),
        (63, "open", FIRST),
    ]
    assert followed[0].exit_day == FIFTH


async def test_dividends_count_unless_they_were_paid_to_the_holder_before(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [100.0, 100.0, 98.0, 98.0, 98.0])
    after(h, "SPY", [100.0] * 5)
    h.market.add_action("AAA", FIRST, "dividend", 5.0)  # who buys on the ex-date does not get it
    h.market.add_action("AAA", date(2024, 12, 5), "dividend", 2.0)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH)
    await outcomes.measure_due()
    assert (await stored(h, ident))[5].symbol_return == pytest.approx(0.0)


async def test_a_split_changes_neither_the_return_nor_the_market(h: Harness, outcomes: OutcomeService) -> None:
    # Ten for one on 5 December: the whole history is restated, also the days the model was shown.
    h.market.set_bars("AAA", date(2024, 11, 1), [10.0] * 20)
    after(h, "AAA", [10.2, 10.4, 10.6, 10.8, 11.0], open_=10.0)
    after(h, "SPY", [100.0] * 5)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH)
    await outcomes.measure_due()
    outcome = (await stored(h, ident))[5]
    assert outcome.status == "done" and outcome.symbol_return == pytest.approx(0.1)


def test_a_replaced_history_is_recognized() -> None:
    days = [date(2024, 11, day) for day in (18, 19, 20, 21, 22)]
    shown = [[day.isoformat(), 0, 0, 0, close, 0] for day, close in zip(days, (100, 101, 99, 103, 102), strict=True)]

    def bars(*closes: float) -> BarData:
        return BarData.from_rows(
            "AAA", [(date_to_epoch(d), c, c, c, c, 1.0) for d, c in zip(days, closes, strict=True)]
        )

    assert same_market(shown, bars(100, 101, 99, 103, 102))
    assert same_market(shown, bars(25, 25.25, 24.75, 25.75, 25.5))  # a split
    assert same_market(shown, bars(100, 101, 99, 110, 102))  # one corrected close
    assert not same_market(shown, bars(143, 141, 146, 144, 149))
    assert same_market([], bars(1, 2, 3, 4, 5))


async def test_prices_of_another_market_are_not_compared(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [100.0] * 5)
    after(h, "SPY", [100.0] * 5)
    rows = [["2024-11-27", 0, 0, 0, 40.0, 0], ["2024-11-29", 0, 0, 0, 44.0, 0]]
    ident = await analysis(h, data_pack={"recent_bars": {"rows": rows}})
    h.clock.set(AFTER_FIFTH)
    assert await outcomes.measure_due() == 1
    outcome = (await stored(h, ident))[5]
    assert (outcome.status, outcome.symbol_return, outcome.benchmark_return) == ("other_prices", None, None)


async def test_a_price_that_never_comes_is_recorded_after_two_weeks(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [101.0, 102.0])  # delisted after two sessions
    after(h, "SPY", [100.0] * 30)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH + timedelta(days=13))
    assert await outcomes.measure_due() == 0
    h.clock.set(AFTER_FIFTH + timedelta(days=14))
    assert await outcomes.measure_due() == 1
    outcome = (await stored(h, ident))[5]
    assert (outcome.status, outcome.symbol_return, outcome.exit_day) == ("no_price", None, FIFTH)
    card = await ScorecardService(h.db, h.sim.worlds).scorecard(h.alice, sessions=5)
    assert (card.analyses, card.summary.measured, card.no_price, card.open) == (1, 0, 1, 0)


async def test_silent_sources_say_nothing_about_a_symbol(h: Harness, outcomes: OutcomeService) -> None:
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH + timedelta(days=60))
    assert await outcomes.measure_due() == 0 and await stored(h, ident) == {}


async def test_a_halt_on_the_last_day_leaves_the_last_close(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [101.0, 102.0, 103.0, 104.0])  # nothing on the fifth day
    h.market.set_bar("AAA", date(2024, 12, 10), 90.0)
    after(h, "SPY", [100.0] * 6)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH)
    assert await outcomes.measure_due() == 0
    h.clock.set(AFTER_FIFTH + timedelta(days=1))
    assert await outcomes.measure_due() == 1
    assert (await stored(h, ident))[5].exit_price == 104.0


async def test_the_benchmark_is_not_compared_with_itself(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "SPY", [102.0] * 5)
    ident = await analysis(h, "SPY")
    h.clock.set(AFTER_FIFTH)
    assert await outcomes.measure_due() == 1
    outcome = (await stored(h, ident))[5]
    assert outcome.symbol_return == pytest.approx(0.02)
    assert (outcome.benchmark_symbol, outcome.benchmark_return) == ("", None)


async def test_a_replay_measures_with_its_own_clock(h: Harness, outcomes: OutcomeService) -> None:
    """The history after the clock is on the server all the time; nothing of it is written or shown."""
    after(h, "AAA", [100.0 + index for index in range(80)])
    after(h, "SPY", [100.0] * 80)
    h.clock.set(datetime(2025, 6, 2, 15, 0, tzinfo=UTC))
    world = await h.sim.worlds.create(h.alice, WorldCreate(start=date(2024, 12, 2), end=date(2025, 3, 20)))
    h.sim.replay.after_step = outcomes.clock_moved
    ident = await analysis(h, world_id=world.id, as_of=world.now, finished_at=h.clock())
    async with h.db.read_session() as session:
        row = await session.get(Analysis, ident)
    assert row is not None

    await h.sim.replay.step(h.alice, world.id, 4)
    await outcomes.wait_idle()
    assert await outcomes.measure_due() == 0
    (first, *_rest) = await outcomes.followed(h.alice, row)
    assert (first.status, first.exit_day, first.symbol_return) == ("open", FIFTH, None)

    await h.sim.replay.step(h.alice, world.id, 1)
    await outcomes.wait_idle()
    found = await stored(h, ident)
    assert set(found) == {5} and found[5].symbol_return == pytest.approx(0.04)

    await h.sim.replay.step(h.alice, world.id, 60)  # many sessions at once
    await outcomes.wait_idle()
    found = await stored(h, ident)
    assert {sessions: row.exit_price for sessions, row in found.items()} == {5: 104.0, 21: 120.0, 63: 162.0}

    other = await analysis(h, world_id=world.id, as_of=(await h.sim.worlds.view(None, world.id)).now)
    await h.sim.worlds.delete(h.alice, world.id)
    assert await outcomes.measure_due() == 0
    card = await ScorecardService(h.db, h.sim.worlds).scorecard(h.alice, sessions=21, world="replay")
    assert (card.analyses, card.summary.measured, card.open, card.world_gone) == (2, 1, 0, 1)
    async with h.db.read_session() as session:
        gone = await session.get(Analysis, other)
    assert gone is not None and {item.status for item in await outcomes.followed(h.alice, gone)} == {"world_gone"}


async def test_nothing_is_due_after_the_last_day_of_a_replay(h: Harness, outcomes: OutcomeService) -> None:
    """The clock of a world that has ended stands still: what was to come then never comes."""
    after(h, "AAA", [100.0 + index for index in range(20)])
    after(h, "SPY", [100.0] * 20)
    await h.market.add_instrument("GONE")
    h.market.set_bars("GONE", date(2024, 11, 1), [100.0] * 20)  # not traded after the analysis
    h.clock.set(datetime(2025, 6, 2, 15, 0, tzinfo=UTC))
    world = await h.sim.worlds.create(h.alice, WorldCreate(start=date(2024, 12, 2), end=date(2024, 12, 11)))
    h.sim.replay.after_step = outcomes.clock_moved
    ident = await analysis(h, world_id=world.id, as_of=world.now)
    silent = await analysis(h, "GONE", world_id=world.id, as_of=world.now)
    async with h.db.read_session() as session:
        row = await session.get(Analysis, ident)
    assert row is not None

    await h.sim.replay.step(h.alice, world.id, 6)
    await outcomes.wait_idle()
    assert [item.status for item in await outcomes.followed(h.alice, row)] == ["done", "open", "open"]
    await h.sim.replay.step(h.alice, world.id, 1)
    await outcomes.wait_idle()
    assert (await h.sim.worlds.view(None, world.id)).finished
    assert [item.status for item in await outcomes.followed(h.alice, row)] == ["done", "world_gone", "world_gone"]
    assert {key: item.status for key, item in (await stored(h, silent)).items()} == {5: "no_price"}
    service = ScorecardService(h.db, h.sim.worlds)
    card = await service.scorecard(h.alice, sessions=21)
    assert (card.analyses, card.open, card.world_gone, card.no_price) == (2, 0, 2, 0)
    assert await outcomes.measure_due() == 0

    await h.sim.worlds.update(h.alice, world.id, WorldUpdate(end=date(2025, 3, 20)))  # it goes on after all
    assert [item.status for item in await outcomes.followed(h.alice, row)] == ["done", "open", "open"]
    assert (await service.scorecard(h.alice, sessions=21)).open == 2


async def test_the_scorecard_reads_only_the_own_analyses_and_filters_them(h: Harness, outcomes: OutcomeService) -> None:
    after(h, "AAA", [103.0] * 5)
    after(h, "SPY", [101.0] * 5)
    mine = await analysis(h, model="model-a")
    await analysis(h, model="model-b", rating="sell")
    await analysis(h, user_id=h.bob)
    await analysis(h, status="failed")
    h.clock.set(AFTER_FIFTH)
    assert await outcomes.measure_due() == 3
    service = ScorecardService(h.db, h.sim.worlds)
    everything = await service.scorecard(h.alice, sessions=5)
    assert (everything.analyses, everything.summary.measured, everything.summary.symbols) == (2, 2, 1)
    assert [(item.model, item.analyses) for item in everything.models] == [("model-a", 1), ("model-b", 1)]
    assert [(item.id, item.kind, item.analyses) for item in everything.worlds] == [(1, "live", 2)]
    only = await service.scorecard(h.alice, sessions=5, model="model-b", world="live")
    assert (only.summary.direction.count, only.summary.direction.right) == (1, 0)
    assert (await service.scorecard(h.alice, sessions=21)).open == 2
    assert (await service.scorecard(h.alice, sessions=5, world="replay")).analyses == 0
    assert (await service.scorecard(h.alice, sessions=5, world_id=77)).analyses == 0
    with pytest.raises(ValidationFailed):
        await service.scorecard(h.alice, sessions=6)

    async with h.db.write_session() as session:
        await session.delete(await session.get(Analysis, mine))
    async with h.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(AnalysisOutcome)) == 2


def observation(rating: str, change: float, confidence: float = 0.65, benchmark: float | None = 0.0) -> Observation:
    return Observation("AAA", rating, confidence, change, benchmark)


def test_a_rating_is_right_when_the_price_went_its_way() -> None:
    assert is_right("buy", 0.01) is True and is_right("strong_sell", 0.01) is False
    assert is_right("buy", 0.0) is False and is_right("sell", 0.0) is False
    assert is_right("hold", 0.3) is None


def test_figures_need_twenty_measurements_but_counts_do_not() -> None:
    few = summarize([observation("buy", 0.01)] * (MIN_OBSERVATIONS - 1))
    row = next(item for item in few.ratings if item.rating == "buy")
    assert (row.count, row.compared, row.beat) == (19, 19, 19) and row.median_return is None and row.beat_share is None
    assert (few.direction.count, few.direction.right, few.direction.rises) == (19, 19, 19)
    assert few.direction.right_share is None and few.direction.frequent is None
    assert few.confidence[2].count == 19 and few.confidence[2].stated is None and few.confidence[2].actual is None


def test_the_yardstick_is_the_more_frequent_direction_of_the_same_analyses() -> None:
    rises = [observation("buy", 0.02)] * 12 + [observation("sell", 0.03, confidence=0.9)] * 6
    falls = [observation("buy", -0.05)] * 2 + [observation("strong_sell", -0.01, confidence=1.0)] * 5
    summary = summarize([*rises, *falls, *[observation("hold", -0.2)] * 30, observation("buy", 0.0, benchmark=None)])
    direction = summary.direction
    assert (direction.count, direction.right, direction.rises, direction.falls) == (26, 17, 18, 7)
    assert direction.right_share == pytest.approx(17 / 26, abs=1e-6)
    # Always "up" would have been right more often than the analyst.
    assert (direction.frequent, direction.frequent_share) == ("up", pytest.approx(18 / 26, abs=1e-6))
    assert summary.measured == 56
    held = next(item for item in summary.ratings if item.rating == "hold")
    assert (held.count, held.median_return, held.beat, held.beat_share) == (30, -0.2, 0, 0.0)
    bought = next(item for item in summary.ratings if item.rating == "buy")
    assert (bought.count, bought.compared) == (15, 14)
    bands = {(band.low, band.high): (band.count, band.right) for band in summary.confidence}
    assert bands == {
        (0.0, 0.5): (0, 0),
        (0.5, 0.6): (0, 0),
        (0.6, 0.7): (15, 12),
        (0.7, 0.8): (0, 0),
        (0.8, 1.0): (11, 5),
    }


async def test_a_short_time_at_other_prices_costs_no_measurement(h: Harness, outcomes: OutcomeService) -> None:
    """Without an answer from its sources a server begins with generated prices and changes when they answer."""
    after(h, "SPY", [100.0] * 5)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH)
    h.market.mode = "synthetic"
    h.market.set_bars("AAA", date(2024, 11, 1), [40.0 + index % 7 for index in range(20)])
    after(h, "AAA", [44.0] * 5)
    assert await outcomes.measure_due() == 1
    assert (await stored(h, ident))[5].status == "other_prices"
    assert await outcomes.measure_due() == 0  # looked at once per kind of prices, not every quarter of an hour

    h.market.mode = "live"
    h.market.set_bars("AAA", date(2024, 11, 1), [100.0] * 20)
    after(h, "AAA", [100.0] * 4)
    del h.market._bars["AAA"][FIFTH]  # the last close is still on its way
    assert await outcomes.measure_due() == 0
    assert await stored(h, ident) == {}
    after(h, "AAA", [101.0, 102.0, 103.0, 104.0, 105.0])
    assert await outcomes.measure_due() == 1
    outcome = (await stored(h, ident))[5]
    assert (outcome.status, outcome.symbol_return) == ("done", pytest.approx(0.05))


async def test_a_failed_second_look_at_other_prices_is_repeated(
    h: Harness, outcomes: OutcomeService, monkeypatch: pytest.MonkeyPatch
) -> None:
    after(h, "SPY", [100.0] * 5)
    ident = await analysis(h)
    h.clock.set(AFTER_FIFTH)
    h.market.mode = "synthetic"
    h.market.set_bars("AAA", date(2024, 11, 1), [40.0 + index % 7 for index in range(20)])
    after(h, "AAA", [44.0] * 5)
    assert await outcomes.measure_due() == 1

    h.market.mode = "live"
    h.market.set_bars("AAA", date(2024, 11, 1), [100.0] * 20)
    after(h, "AAA", [101.0, 102.0, 103.0, 104.0, 105.0])
    with monkeypatch.context() as patch:

        async def busy(*_args: Any, **_kwargs: Any) -> BarData:
            raise ServiceUnavailable("Too many new symbols are being looked up.", code="lookup_busy")

        patch.setattr(h.market, "bars", busy)
        assert await outcomes.measure_due() == 0
    assert (await stored(h, ident))[5].status == "other_prices"
    assert await outcomes.measure_due() == 1
    assert (await stored(h, ident))[5].status == "done"
