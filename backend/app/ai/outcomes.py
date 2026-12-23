"""What the price did after an analysis.

Every finished analysis is followed for 5, 21 and 63 sessions of its symbol's calendar. The first price at which one
could have acted is the open of the first session that begins after the report; the last one is the close of the
last session. Dividends are reinvested as in the benchmark of a backtest, and all prices of one measurement come from
the same split-adjusted series. The benchmark is measured between the same dates.

A measurement is written once, when the clock of the analysis' world has passed its last session: in the live world
by a periodic task, in a replay world after its steps. Prices are read through :class:`WorldMarket`, which knows
nothing beyond that clock. A price that never comes is recorded too. Only "other prices" is not final: a server that
begins with generated prices because its sources are silent changes when they answer, and then it is measured again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final, Literal, cast

import numpy as np
from sqlalchemy import and_, delete, func, select, true

from app.core.clock import ensure_utc
from app.core.errors import NotFound
from app.db.models import LIVE_WORLD_ID, Analysis, AnalysisOutcome
from app.db.session import Database
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.returns import total_return_closes
from app.marketdata.types import BarData, InstrumentRef, date_to_epoch
from app.sim.market_view import WorldMarket
from app.sim.worlds import WorldView, session_close

__all__ = ["FOLLOWED_SESSIONS", "Followed", "OutcomeService", "Span", "known_at", "same_market", "span_after"]

log = logging.getLogger(__name__)

#: Sessions after which the price is compared: a week, a month and a quarter.
FOLLOWED_SESSIONS: Final = (5, 21, 63)
#: How long a price that is due may take before it counts as missing.
PATIENCE: Final = timedelta(days=14)
#: Two series of the same market differ by a constant factor (a split) and by no more than this.
_SAME_MARKET_TOLERANCE: Final = 0.01
#: The data pack rounds prices to four decimals, which is too coarse for lower ones.
_LOWEST_COMPARED: Final = 0.05

#: ``open``: not due, or the price is still awaited. ``world_gone``: the world was deleted, or it
#: ended, before the day came.
FollowedStatus = Literal["done", "no_price", "other_prices", "open", "world_gone"]


@dataclass(frozen=True, slots=True)
class Span:
    """The sessions of one measurement: bought at the open of ``entry``, sold at the close of ``exit``."""

    sessions: int
    entry: date
    exit: date


@dataclass(frozen=True, slots=True)
class Followed:
    """One measurement of an analysis, finished or not."""

    sessions: int
    status: FollowedStatus
    entry_day: date | None = None
    exit_day: date | None = None
    entry_price: float | None = None
    exit_price: float | None = None
    symbol_return: float | None = None
    benchmark_symbol: str = ""
    benchmark_return: float | None = None


@dataclass(frozen=True, slots=True)
class _Pending:
    analysis_id: int
    instrument_id: int
    symbol: str
    known_at: datetime


@dataclass(frozen=True, slots=True)
class _Move:
    entry_price: float
    exit_price: float
    total_return: float


def span_after(calendar: TradingCalendar, known_at: datetime, sessions: int) -> Span:
    """The measurement of a report that was ready at ``known_at``."""
    first = calendar.session_at(calendar.next_open(known_at))
    if first is None:
        raise RuntimeError(f"calendar {calendar.name} has no session at its next open after {known_at}")
    return Span(sessions, first.day, calendar.add_sessions(first.day, sessions - 1))


def known_at(as_of: datetime, finished_at: datetime | None, *, live: bool) -> datetime:
    """When the reader had the report: in the live world after the model had written it, in a replay at the clock."""
    start = ensure_utc(as_of)
    return max(start, ensure_utc(finished_at)) if live and finished_at is not None else start


def same_market(shown: Iterable[Any], bars: BarData) -> bool:
    """Whether ``bars`` continue the prices the model was shown (rows of the data pack: date, open, high, low, close).

    An installation that changes between real and generated prices replaces the history of a symbol. Then the
    ratio between the old and the new closes changes from day to day; after a split it is another constant.
    """
    closes = dict(zip(bars.ts.tolist(), bars.close.tolist(), strict=True))
    ratios: list[float] = []
    for day, _open, _high, _low, close, *_rest in shown:
        now = closes.get(date_to_epoch(date.fromisoformat(day)))
        if now is not None and close is not None and close >= _LOWEST_COMPARED:
            ratios.append(now / close)
    if len(ratios) > 3:  # a source may correct a single close later
        middle = float(np.median(ratios))
        ratios.remove(max(ratios, key=lambda ratio: abs(ratio - middle)))
    return not ratios or max(ratios) <= min(ratios) * (1.0 + _SAME_MARKET_TOLERANCE)


class OutcomeService:
    def __init__(
        self,
        db: Database,
        market_data: MarketData,
        market_for: Callable[[int | None, int], Awaitable[WorldMarket]],
    ) -> None:
        self._db = db
        self._market_data = market_data
        self._market_for = market_for
        self._lock = asyncio.Lock()
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._again: set[int] = set()
        #: By world: the mode of the market data in which its measurements at other prices were last looked at.
        self._looked_at: dict[int, str] = {}

    # ------------------------------------------------------------------ when

    async def measure_due(self) -> int:
        """Measure whatever has become due in any world; returns the number of new measurements."""
        async with self._db.read_session() as session:
            worlds = list(
                await session.scalars(
                    select(Analysis.world_id).where(Analysis.status == "done").distinct().order_by(Analysis.world_id)
                )
            )
        written = 0
        for world_id in worlds:
            written += await self.measure_world(world_id)
        return written

    def clock_moved(self, world_id: int) -> None:
        """Measure what has become due in a replay world, in the background. Several steps in a row share a task."""
        self._again.add(world_id)
        if world_id not in self._tasks:
            self._tasks[world_id] = asyncio.create_task(self._follow(world_id), name=f"outcomes of world {world_id}")

    async def _follow(self, world_id: int) -> None:
        try:
            while world_id in self._again:
                self._again.discard(world_id)
                await self.measure_world(world_id)
        except Exception:
            log.exception("the outcomes in world %s could not be measured; the periodic task tries again", world_id)
        finally:
            self._tasks.pop(world_id, None)

    async def wait_idle(self) -> None:
        while self._tasks:
            await asyncio.wait(set(self._tasks.values()))

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        self._again.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # ------------------------------------------------------------------ measuring

    async def measure_world(self, world_id: int) -> int:
        """Write the measurements of a world that its clock has made due."""
        async with self._lock:
            mode = self._market_data.mode
            again = self._looked_at.get(world_id) != mode
            pending = await self._pending(world_id, again=again)
            if not pending:
                return 0
            try:
                market = await self._market_for(None, world_id)
            except NotFound:
                return 0
            instruments = await self._market_data.instruments_by_id({item.instrument_id for item in pending})
            written, looked_at_all = 0, True
            for item in pending:
                instrument = instruments.get(item.instrument_id)
                if instrument is None:
                    continue
                try:
                    written += await self._measure(market, instrument, item, again=again)
                except Exception:
                    log.exception("the outcome of analysis %s could not be measured", item.analysis_id)
                    looked_at_all = False
            if looked_at_all:
                self._looked_at[world_id] = mode
            return written

    async def _pending(self, world_id: int, *, again: bool) -> list[_Pending]:
        """Finished analyses that lack a measurement, with ``again`` also those measured at other prices."""
        final = AnalysisOutcome.status != "other_prices" if again else true()
        statement = (
            select(
                Analysis.id,
                Analysis.instrument_id,
                Analysis.symbol,
                Analysis.as_of,
                Analysis.finished_at,
            )
            .outerjoin(AnalysisOutcome, and_(AnalysisOutcome.analysis_id == Analysis.id, final))
            .where(Analysis.world_id == world_id, Analysis.status == "done")
            .group_by(Analysis.id)
            .having(func.count(AnalysisOutcome.id) < len(FOLLOWED_SESSIONS))
            .order_by(Analysis.id)
        )
        async with self._db.read_session() as session:
            rows = (await session.execute(statement)).all()
        live = world_id == LIVE_WORLD_ID
        return [
            _Pending(row.id, row.instrument_id, row.symbol, known_at(row.as_of, row.finished_at, live=live))
            for row in rows
        ]

    @staticmethod
    def _due(calendar: TradingCalendar, view: WorldView, span: Span) -> bool:
        return session_close(calendar, span.exit) <= view.now

    async def _measure(self, market: WorldMarket, instrument: InstrumentRef, item: _Pending, *, again: bool) -> int:
        calendar = market.calendar_for(instrument)
        spans = [span_after(calendar, item.known_at, sessions) for sessions in FOLLOWED_SESSIONS]
        due = [span for span in spans if self._due(calendar, market.view, span)]
        if not due:
            return 0
        async with self._db.read_session() as session:
            row = await session.get(Analysis, item.analysis_id)
            measured = {
                sessions: status
                for sessions, status in await session.execute(
                    select(AnalysisOutcome.sessions, AnalysisOutcome.status).where(
                        AnalysisOutcome.analysis_id == item.analysis_id
                    )
                )
            }
        if row is None:
            return 0
        shown = (row.data_pack.get("recent_bars") or {}).get("rows") or []
        outcomes: list[AnalysisOutcome] = []
        outdated: list[int] = []
        for span in due:
            before = measured.get(span.sessions)
            if before is not None and not (again and before == "other_prices"):
                continue
            outcome = await self._outcome(market, calendar, item, span, shown)
            if before is not None:
                if outcome is not None and outcome.status == before:
                    continue
                outdated.append(
                    span.sessions
                )  # the prices are those of the analysis again, perhaps not all of them yet
            if outcome is not None:
                outcome.rating, outcome.confidence = row.signal["rating"], float(row.signal["confidence"])
                outcomes.append(outcome)
        if not outcomes and not outdated:
            return 0
        async with self._db.write_session() as session:
            if await session.get(Analysis, item.analysis_id) is None:
                return 0  # deleted in the meantime
            await session.execute(
                delete(AnalysisOutcome).where(
                    AnalysisOutcome.analysis_id == item.analysis_id, AnalysisOutcome.sessions.in_(outdated)
                )
            )
            session.add_all(outcomes)
        return len(outcomes)

    async def _outcome(
        self, market: WorldMarket, calendar: TradingCalendar, item: _Pending, span: Span, shown: list[Any]
    ) -> AnalysisOutcome | None:
        """The measurement, or ``None`` when its prices may still come."""
        # The clock of a replay that has ended does not move on: there is nothing to wait for.
        waited = market.view.finished or market.view.now - session_close(calendar, span.exit) >= PATIENCE
        since = date.fromisoformat(shown[0][0]) if shown else span.entry
        bars = await self._bars(market, item.symbol, min(since, span.entry), span.exit)
        benchmark, benchmark_late = await self._benchmark(market, item.symbol, bars, span)
        outcome = AnalysisOutcome(
            analysis_id=item.analysis_id,
            sessions=span.sessions,
            status="done",
            entry_day=span.entry,
            exit_day=span.exit,
            benchmark_symbol="" if benchmark is None else market.benchmark_symbol,
            benchmark_return=None if benchmark is None else benchmark.total_return,
        )
        if not same_market(shown, bars):
            outcome.status, outcome.benchmark_symbol, outcome.benchmark_return = "other_prices", "", None
            return outcome
        move = await self._move(market, bars, span)
        complete = bars.last_date == span.exit or await self._traded_later(market, item.symbol, span)
        if move is not None and complete:
            if benchmark_late and not waited:
                return None
            outcome.entry_price, outcome.exit_price = move.entry_price, move.exit_price
            outcome.symbol_return = move.total_return
            return outcome
        # Without the benchmark either, the sources are silent altogether: that says nothing about the symbol.
        if not waited or benchmark_late:
            return None
        outcome.status = "no_price"
        return outcome

    @staticmethod
    async def _bars(market: WorldMarket, symbol: str, start: date, end: date) -> BarData:
        try:
            return await market.bars(symbol, start=start, end=end)
        except NotFound:
            return BarData(symbol=symbol)

    @staticmethod
    async def _move(market: WorldMarket, bars: BarData, span: Span) -> _Move | None:
        """From the first open within the span to the last close, dividends reinvested."""
        held = bars.window(span.entry, span.exit)
        first_day = held.first_date
        if first_day is None or not float(held.open[0]) > 0 or not float(held.close[-1]) > 0:
            return None
        dividends = await market.actions(bars.symbol, start=first_day, end=span.exit, kinds=("dividend",))
        reached = float(total_return_closes(held, dividends)[-1])
        entry = float(held.open[0])
        return _Move(entry, float(held.close[-1]), reached / entry - 1.0)

    async def _traded_later(self, market: WorldMarket, symbol: str, span: Span) -> bool:
        """Trading went on after the span: it was only halted on its last day, and the last close stands."""
        later = await self._bars(market, symbol, span.exit + timedelta(days=1), market.view.now.date())
        return not later.is_empty

    async def _benchmark(
        self, market: WorldMarket, symbol: str, bars: BarData, span: Span
    ) -> tuple[_Move | None, bool]:
        """The benchmark from the symbol's first day in the span on, and whether its prices are still missing.
        Nothing is compared with itself."""
        name = market.benchmark_symbol
        first = bars.window(span.entry, span.exit).first_date or span.entry
        try:
            calendar = market.calendar_for(await market.resolve(name))
        except NotFound:
            return None, False
        series = await self._bars(market, name, first, span.exit)
        if series.last_date != calendar.session_on_or_before(span.exit):
            return None, True
        if series.symbol == symbol:
            return None, False
        return await self._move(market, series, Span(span.sessions, first, span.exit)), False

    # ------------------------------------------------------------------ reads

    async def followed(self, user_id: int, row: Analysis) -> list[Followed]:
        """The measurements of one finished analysis of the user, those to come with their dates."""
        if row.status != "done":
            return []
        async with self._db.read_session() as session:
            stored = {
                outcome.sessions: outcome
                for outcome in await session.scalars(
                    select(AnalysisOutcome).where(AnalysisOutcome.analysis_id == row.id)
                )
            }
        out = {
            sessions: Followed(
                sessions,
                cast(FollowedStatus, outcome.status),
                outcome.entry_day,
                outcome.exit_day,
                outcome.entry_price,
                outcome.exit_price,
                outcome.symbol_return,
                outcome.benchmark_symbol,
                outcome.benchmark_return,
            )
            for sessions, outcome in stored.items()
        }
        missing = [sessions for sessions in FOLLOWED_SESSIONS if sessions not in out]
        if missing:
            try:
                market = await self._market_for(user_id, row.world_id)
                instrument = await market.resolve(row.symbol)
            except NotFound:
                out |= {sessions: Followed(sessions, "world_gone") for sessions in missing}
            else:
                start = known_at(row.as_of, row.finished_at, live=market.view.is_live)
                for sessions in missing:
                    calendar = market.calendar_for(instrument)
                    span = span_after(calendar, start, sessions)
                    ended = market.view.finished and not self._due(calendar, market.view, span)
                    out[sessions] = Followed(sessions, "world_gone" if ended else "open", span.entry, span.exit)
        return [out[sessions] for sessions in FOLLOWED_SESSIONS]
