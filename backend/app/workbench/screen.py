"""The screener: strategy-language expressions evaluated over a bounded universe, as of a world's clock.

One request names a universe, a boolean ``filter``, a numeric ``rank`` and extra numeric columns. Every
expression is evaluated on the completed daily bars of each symbol and read at the last one. Bars come
through :class:`~app.sim.market_view.WorldMarket`, so a screen in a replay world cannot see the future.

The cost of a screen is bounded on every side:

* the universe, the expressions and the bars per symbol are capped;
* missing or outdated history is requested through one queue shared by all users (a few downloads at a
  time, one per symbol, on top of the market service's own pacing). A screen waits for it briefly; what is
  not there by then keeps loading in the background and the symbol is reported as ``not_loaded``;
* the arithmetic runs in a worker thread, a limited number of screens at a time, under a time budget.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import select

from app.core.errors import AppError, NotFound, ValidationFailed
from app.db.models import Instrument, Watchlist, WatchlistItem
from app.db.session import Database
from app.marketdata import synthetic
from app.marketdata.symbols import normalize_symbol
from app.marketdata.types import BarData, InstrumentRef
from app.quant.expr import EvalContext, ExprError, ExprType, Node, analyze, evaluate, parse_expression
from app.quant.templates import get_template
from app.sim.market_view import WorldMarket

__all__ = [
    "INDEX_PROXIES",
    "MAX_COLUMNS",
    "MAX_ROWS",
    "MAX_SYMBOLS",
    "PRESETS",
    "SYNTHETIC_PROXIES",
    "ExpressionReport",
    "Preset",
    "ScreenColumn",
    "ScreenQuery",
    "ScreenResult",
    "ScreenRow",
    "Screener",
    "SkipReason",
    "Skipped",
    "Universe",
]

log = logging.getLogger(__name__)

MAX_SYMBOLS: Final = 200
MAX_COLUMNS: Final = 6
MAX_ROWS: Final = 200

#: Daily bars read per symbol: enough for recursive averages to settle, more for long windows.
_MIN_HISTORY_BARS: Final = 1000
_MAX_HISTORY_BARS: Final = 8000
_WARMUP_MULTIPLE: Final = 4
_CALENDAR_DAYS_PER_BAR: Final = 1.5

_LOAD_CONCURRENCY: Final = 4
_MAX_PENDING_LOADS: Final = 1000
#: Reading in parallel gains nothing (the rows are decoded in Python) and would occupy the connection pool.
_READ_CONCURRENCY: Final = 2
_CONCURRENT_EVALUATIONS: Final = 2

Preset = Literal["broad_market", "sector_funds", "synthetic", "watchlists"]
SkipReason = Literal[
    "unknown_symbol", "not_loaded", "no_data", "insufficient_history", "evaluation_error", "time_limit"
]
Role = Literal["filter", "rank", "column"]

#: Broad-market proxies of worlds with real instruments: ``(symbol, name)``.
INDEX_PROXIES: Final[tuple[tuple[str, str], ...]] = (
    ("SPY", "S&P 500 fund"),
    ("QQQ", "Nasdaq 100 fund"),
    ("DIA", "Dow Jones fund"),
    ("IWM", "Russell 2000 fund"),
    ("TLT", "Long-term Treasuries fund"),
    ("GLD", "Gold fund"),
    ("BTC-USD", "Bitcoin"),
)
#: The same for replay worlds that only know generated instruments.
SYNTHETIC_PROXIES: Final[tuple[tuple[str, str], ...]] = (
    ("SYN-MKTX", "Synthetic Total Market"),
    ("SYN-INDX", "Synthetic Composite Index"),
    ("SYN-TECX", "Synthetic Technology Sector"),
    ("SYN-SMLX", "Synthetic Small Cap"),
    ("SYN-LOWV", "Synthetic Low Volatility"),
    ("SYN-COIN", "Synthcoin"),
)
#: The strategy template whose universe is the list of US sector funds.
_SECTOR_TEMPLATE: Final = "low_volatility_rotation"

PRESETS: Final[Mapping[Preset, str]] = {
    "broad_market": "Broad market funds",
    "sector_funds": "US sector funds",
    "synthetic": "Synthetic market",
    "watchlists": "All my watchlists",
}


@dataclass(frozen=True, slots=True)
class Universe:
    """Exactly one of the three is set."""

    symbols: tuple[str, ...] = ()
    watchlist_id: int | None = None
    preset: Preset | None = None


@dataclass(frozen=True, slots=True)
class ScreenColumn:
    label: str
    expr: str


@dataclass(frozen=True, slots=True)
class ScreenQuery:
    """``filter`` and ``rank`` are optional; without a filter every evaluated symbol passes, without a
    rank the rows are ordered by symbol."""

    universe: Universe
    filter: str | None = None
    rank: str | None = None
    descending: bool = True
    columns: tuple[ScreenColumn, ...] = ()
    limit: int = 50


@dataclass(frozen=True, slots=True)
class ExpressionReport:
    """How one expression of the request was understood; ``message`` is empty when it is valid."""

    role: Role
    label: str
    expr: str
    type: Literal["series", "bool", "number"] | None = None
    warmup: int | None = None
    message: str = ""
    position: int | None = None

    @property
    def ok(self) -> bool:
        return not self.message


@dataclass(frozen=True, slots=True)
class ScreenRow:
    symbol: str
    name: str
    asset_class: str
    #: The last completed bar visible in the world; every value of the row was computed on it.
    bar_date: date
    close: float
    change: float | None
    #: A fraction: 0.012 = +1.2 %.
    change_pct: float | None
    rank: float | None
    #: One value per requested column; ``None`` where the expression is undefined or not valid.
    values: tuple[float | None, ...]
    source: str


@dataclass(frozen=True, slots=True)
class Skipped:
    symbol: str
    reason: SkipReason
    message: str


@dataclass(frozen=True, slots=True)
class ScreenResult:
    world_id: int
    #: The world's present.
    as_of: datetime
    last_session: date | None
    universe: str
    requested: int
    expressions: tuple[ExpressionReport, ...]
    evaluated: int = 0
    passed: int = 0
    #: Symbols whose history is still being loaded in the background.
    loading: int = 0
    #: Labels of the data sources behind the evaluated bars.
    sources: tuple[str, ...] = ()
    rows: tuple[ScreenRow, ...] = ()
    skipped: tuple[Skipped, ...] = ()

    @property
    def problems(self) -> list[ExpressionReport]:
        return [report for report in self.expressions if not report.ok]


@dataclass(frozen=True, slots=True)
class _Expression:
    report: ExpressionReport
    node: Node | None


@dataclass(frozen=True, slots=True)
class _Plan:
    filter: _Expression | None
    rank: _Expression | None
    columns: tuple[_Expression, ...]

    @property
    def reports(self) -> tuple[ExpressionReport, ...]:
        return tuple(item.report for item in (self.filter, self.rank, *self.columns) if item is not None)

    @property
    def runnable(self) -> bool:
        return all(item.report.ok for item in (self.filter, self.rank) if item is not None)

    @property
    def warmup(self) -> int:
        """Bars before the filter and the rank are both defined. A column that needs more stays empty."""
        return max((item.report.warmup or 0 for item in (self.filter, self.rank) if item is not None), default=0)

    @property
    def history(self) -> int:
        longest = max((report.warmup or 0 for report in self.reports), default=0)
        return min(_MAX_HISTORY_BARS, max(_MIN_HISTORY_BARS, _WARMUP_MULTIPLE * longest))


@dataclass(slots=True)
class _Evaluation:
    rows: list[ScreenRow] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    evaluated: int = 0


@dataclass(slots=True)
class _History:
    series: list[tuple[InstrumentRef, BarData]] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    loading: int = 0


# --- expressions --------------------------------------------------------------------------------------


def _compile(role: Role, label: str, text: str) -> _Expression:
    def failed(message: str, position: int | None) -> _Expression:
        return _Expression(ExpressionReport(role, label, text, message=message, position=position), None)

    try:
        node = parse_expression(text)
        info = analyze(node)
    except ExprError as exc:
        return failed(exc.message, exc.position)
    if role == "filter" and info.type is not ExprType.BOOL:
        return failed("the filter must be a condition, for example close > sma(close, 200)", node.pos)
    if role != "filter" and info.type is ExprType.BOOL:
        subject = "the rank" if role == "rank" else "a column"
        return failed(f"{subject} must be a number; turn a condition into one with if(condition, 1, 0)", node.pos)
    return _Expression(ExpressionReport(role, label, text, type=info.type.value, warmup=info.warmup), node)


def _plan(query: ScreenQuery) -> _Plan:
    return _Plan(
        filter=None if query.filter is None else _compile("filter", "Filter", query.filter),
        rank=None if query.rank is None else _compile("rank", "Rank", query.rank),
        columns=tuple(_compile("column", column.label, column.expr) for column in query.columns),
    )


def _last_number(node: Node, context: EvalContext) -> float | None:
    result = evaluate(node, context)
    value = result if isinstance(result, float) else float(result[-1])
    return value if math.isfinite(value) else None


def _evaluate_symbol(plan: _Plan, instrument: InstrumentRef, bars: BarData) -> ScreenRow | None:
    """The symbol's row, or ``None`` when the filter does not hold on its last bar."""
    context = EvalContext.from_bars(bars)
    if plan.filter is not None and plan.filter.node is not None:
        holds = evaluate(plan.filter.node, context)
        if isinstance(holds, float) or not bool(holds[-1]):
            return None
    rank = None if plan.rank is None or plan.rank.node is None else _last_number(plan.rank.node, context)
    values = tuple(None if column.node is None else _last_number(column.node, context) for column in plan.columns)
    close = float(bars.close[-1])
    previous = float(bars.close[-2]) if len(bars) > 1 else math.nan
    change = close - previous if math.isfinite(previous) else None
    day = bars.last_date
    assert day is not None
    return ScreenRow(
        symbol=instrument.symbol,
        name=instrument.name,
        asset_class=instrument.asset_class,
        bar_date=day,
        close=close,
        change=change,
        change_pct=change / previous if change is not None and previous > 0 else None,
        rank=rank,
        values=values,
        source=bars.source,
    )


def _evaluate(plan: _Plan, series: Sequence[tuple[InstrumentRef, BarData]], budget: float) -> _Evaluation:
    """All symbols, within ``budget`` seconds. Runs in a worker thread: arrays in, plain values out."""
    outcome = _Evaluation()
    deadline = time.monotonic() + budget
    needed = plan.warmup + 1
    for instrument, bars in series:
        symbol = instrument.symbol
        if len(bars) < needed:
            message = f"The filter and the rank need {needed:,} daily bars; {len(bars):,} are available."
            outcome.skipped.append(Skipped(symbol, "insufficient_history", message))
            continue
        if time.monotonic() > deadline:
            message = "The screen ran out of time; use fewer symbols or simpler expressions."
            outcome.skipped.append(Skipped(symbol, "time_limit", message))
            continue
        try:
            row = _evaluate_symbol(plan, instrument, bars)
        except (ExprError, ArithmeticError, ValueError):
            message = "The expressions could not be evaluated on this symbol's data."
            outcome.skipped.append(Skipped(symbol, "evaluation_error", message))
            continue
        outcome.evaluated += 1
        if row is not None:
            outcome.rows.append(row)
    return outcome


def _canonical(symbol: str) -> str:
    try:
        return normalize_symbol(symbol)
    except ValueError:
        return symbol.strip().upper()  # reported as unknown


def _ordered(rows: Iterable[ScreenRow], *, descending: bool) -> list[ScreenRow]:
    """By rank, then symbol; rows without a rank value come last in either direction."""

    def key(row: ScreenRow) -> tuple[bool, float, str]:
        if row.rank is None:
            return True, 0.0, row.symbol
        return False, -row.rank if descending else row.rank, row.symbol

    return sorted(rows, key=key)


# --- the service --------------------------------------------------------------------------------------


class Screener:
    """One instance per application: its load queue is shared by the screens of all users."""

    def __init__(self, db: Database, *, load_seconds: float = 6.0, evaluation_seconds: float = 8.0) -> None:
        self._db = db
        self._load_seconds = load_seconds
        self._evaluation_seconds = evaluation_seconds
        self._loads: dict[tuple[str, bool, int | None, date | None], asyncio.Task[None]] = {}
        self._load_gate = asyncio.Semaphore(_LOAD_CONCURRENCY)
        self._read_gate = asyncio.Semaphore(_READ_CONCURRENCY)
        self._evaluation_gate = asyncio.Semaphore(_CONCURRENT_EVALUATIONS)

    async def stop(self) -> None:
        """Abandon background loads (application shutdown)."""
        tasks = list(self._loads.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def screen(self, user_id: int, market: WorldMarket, query: ScreenQuery) -> ScreenResult:
        """Evaluate ``query`` for ``user_id`` in the world of ``market``.

        Expression errors are reported in ``expressions``: with an invalid filter or rank nothing is
        evaluated, an invalid column stays empty. Raises 404 for another user's watchlist and 422 for a
        universe that is empty or too large.
        """
        label, symbols = await self._universe(user_id, market, query.universe)
        plan = _plan(query)
        view = market.view
        base: dict[str, Any] = {
            "world_id": view.id,
            "as_of": view.now,
            "last_session": view.last_session,
            "universe": label,
            "requested": len(symbols),
            "expressions": plan.reports,
        }
        if not plan.runnable:
            return ScreenResult(**base)
        history = await self._history(market, symbols, plan)
        async with self._evaluation_gate:
            outcome = await asyncio.to_thread(_evaluate, plan, history.series, self._evaluation_seconds)
        rows = _ordered(outcome.rows, descending=query.descending)
        order = {symbol: index for index, symbol in enumerate(symbols)}
        skipped = sorted(
            (*history.skipped, *outcome.skipped), key=lambda item: (order.get(item.symbol, len(order)), item.symbol)
        )
        return ScreenResult(
            **base,
            evaluated=outcome.evaluated,
            passed=len(rows),
            loading=history.loading,
            sources=tuple(sorted({bars.source for _, bars in history.series if bars.source})),
            rows=tuple(rows[: query.limit]),
            skipped=tuple(skipped),
        )

    # ------------------------------------------------------------------ universe

    async def _universe(self, user_id: int, market: WorldMarket, universe: Universe) -> tuple[str, list[str]]:
        """Label and canonical symbols, without duplicates, of the requested universe."""
        if universe.watchlist_id is not None:
            label, symbols = await self._watchlist(user_id, universe.watchlist_id)
        elif universe.preset is not None:
            label = PRESETS[universe.preset]
            symbols = await self._preset(user_id, market, universe.preset)
        else:
            label, symbols = "Selected symbols", list(universe.symbols)
        wanted = list(dict.fromkeys(_canonical(symbol) for symbol in symbols if symbol.strip()))
        if not wanted:
            raise ValidationFailed("The universe holds no symbols.", code="empty_universe")
        if len(wanted) > MAX_SYMBOLS:
            raise ValidationFailed(
                f"A screen covers at most {MAX_SYMBOLS} symbols; this universe has {len(wanted)}.",
                code="too_many_symbols",
                details={"limit": MAX_SYMBOLS, "symbols": len(wanted)},
            )
        return label, wanted

    async def _watchlist(self, user_id: int, watchlist_id: int) -> tuple[str, list[str]]:
        async with self._db.read_session() as session:
            row = await session.get(Watchlist, watchlist_id)
            if row is None or row.user_id != user_id:
                raise NotFound("Watchlist not found.", code="watchlist_not_found")
            symbols = await session.scalars(
                select(Instrument.symbol)
                .join(WatchlistItem, WatchlistItem.instrument_id == Instrument.id)
                .where(WatchlistItem.watchlist_id == watchlist_id)
                .order_by(WatchlistItem.position)
            )
            return row.name, list(symbols)

    async def _preset(self, user_id: int, market: WorldMarket, preset: Preset) -> list[str]:
        if preset == "broad_market":
            proxies = SYNTHETIC_PROXIES if market.view.synthetic_only else INDEX_PROXIES
            return [symbol for symbol, _ in proxies]
        if preset == "sector_funds":
            return list(get_template(_SECTOR_TEMPLATE).spec.universe)
        if preset == "synthetic":
            return [listing.symbol for listing in synthetic.universe()]
        async with self._db.read_session() as session:
            symbols = await session.scalars(
                select(Instrument.symbol)
                .join(WatchlistItem, WatchlistItem.instrument_id == Instrument.id)
                .join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id)
                .where(Watchlist.user_id == user_id)
                .order_by(Watchlist.position, Watchlist.id, WatchlistItem.position)
            )
            return list(symbols)

    # ------------------------------------------------------------------ history

    def _request_load(self, market: WorldMarket, symbol: str, start: date | None) -> asyncio.Task[None] | None:
        """The shared task that brings the symbol's stored history up to date; ``None`` when the queue is full."""
        # A world with a market of its own has a history of its own.
        view = market.view
        key = (symbol, view.synthetic_only, None if view.market_seed is None else view.id, start)
        task = self._loads.get(key)
        if task is not None:
            return task
        if len(self._loads) >= _MAX_PENDING_LOADS:
            return None

        async def load() -> None:
            async with self._load_gate:
                await market.bars(symbol, start=start, limit=1)

        def finished(done: asyncio.Task[None]) -> None:
            self._loads.pop(key, None)
            error = None if done.cancelled() else done.exception()
            if error is not None and not isinstance(error, AppError):
                log.error("loading the history of %s for a screen failed", symbol, exc_info=error)

        task = asyncio.create_task(load(), name=f"screen:load:{symbol}")
        self._loads[key] = task
        task.add_done_callback(finished)
        return task

    async def _history(self, market: WorldMarket, symbols: Sequence[str], plan: _Plan) -> _History:
        """The latest daily bars of every symbol that can be had within the time budget."""
        # Only instruments the platform knows are read directly: looking up a new symbol asks a source, and
        # that goes through the load queue.
        ready = await self._read(market, await self._known(symbols), plan.history)
        due = [symbol for symbol in symbols if not self._is_current(market, ready.get(symbol), plan)]
        start = self._history_start(market, plan.history)
        loads = {symbol: self._request_load(market, symbol, start) for symbol in due}
        waiting = [task for task in loads.values() if task is not None]
        if waiting:
            await asyncio.wait(waiting, timeout=self._load_seconds)

        history = _History()
        unknown: dict[str, str] = {}
        loaded: list[str] = []
        for symbol, task in loads.items():
            if task is None:
                continue
            if not task.done():
                history.loading += 1
                continue
            error = None if task.cancelled() else task.exception()
            if isinstance(error, NotFound):
                unknown[symbol] = error.message
            else:
                loaded.append(symbol)
        ready |= await self._read(market, loaded, plan.history)

        for symbol in symbols:
            item = ready.get(symbol)
            if symbol in unknown:
                history.skipped.append(Skipped(symbol, "unknown_symbol", unknown[symbol]))
            elif item is not None and not item[1].is_empty:
                history.series.append(item)  # possibly older bars of a symbol that is still loading
            elif symbol in loads and loads[symbol] is None:
                message = "The price history is not loaded yet and the download queue is full; try again later."
                history.skipped.append(Skipped(symbol, "not_loaded", message))
            elif symbol in loads and symbol not in loaded:
                message = "The price history is not loaded yet; it is being fetched in the background."
                history.skipped.append(Skipped(symbol, "not_loaded", message))
            else:
                message = "No price history is available for this symbol up to the world's date."
                history.skipped.append(Skipped(symbol, "no_data", message))
        return history

    @staticmethod
    def _history_start(market: WorldMarket, bars: int) -> date | None:
        """How far back a load has to reach. The usual download window is enough in the live world; a
        world far in the past may need older bars. Whole years keep the number of distinct loads small."""
        view = market.view
        if view.is_live or view.last_session is None:
            return None
        return date((view.last_session - timedelta(days=round(bars * _CALENDAR_DAYS_PER_BAR))).year, 1, 1)

    @staticmethod
    def _is_current(market: WorldMarket, item: tuple[InstrumentRef, BarData] | None, plan: _Plan) -> bool:
        """Whether the stored bars reach the world's last completed session and are long enough."""
        if item is None or item[1].last_date is None or len(item[1]) <= plan.warmup:
            return False
        view = market.view
        expected = view.last_session if view.is_replay else None
        if expected is None:
            expected = market.calendar_for(item[0]).last_completed_session(view.now)
        return expected is not None and item[1].last_date >= expected

    async def _known(self, symbols: Sequence[str]) -> list[str]:
        async with self._db.read_session() as session:
            found = set(await session.scalars(select(Instrument.symbol).where(Instrument.symbol.in_(symbols))))
        return [symbol for symbol in symbols if symbol in found]

    async def _read(
        self, market: WorldMarket, symbols: Sequence[str], bars: int
    ) -> dict[str, tuple[InstrumentRef, BarData]]:
        """Stored bars by symbol; never asks a source for bars. Symbols invisible in the world are omitted."""

        async def one(symbol: str) -> tuple[InstrumentRef, BarData] | None:
            async with self._read_gate:
                try:
                    instrument = await market.resolve(symbol)
                    return instrument, await market.bars(symbol, limit=bars, allow_fetch=False)
                except AppError:
                    return None

        found = await asyncio.gather(*(one(symbol) for symbol in symbols))
        return {symbol: item for symbol, item in zip(symbols, found, strict=True) if item is not None}
