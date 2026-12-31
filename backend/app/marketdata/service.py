"""The market data facade: provider chains, caches, the quote poller and mode resolution.

:class:`MarketDataService` implements :class:`app.marketdata.api.MarketData`. It owns

* the **provider chains**: for every capability the enabled adapters in the given order, filtered by
  asset class and :meth:`provider_symbol`; a provider that fails, is cooling down or does not know the
  instrument is skipped and the next one answers;
* **negative caches** (unknown symbols, instruments a source does not carry, empty answers) and
  **single flight** (concurrent identical requests share one upstream call);
* the **bar cache** in the database: first-use backfill, one incremental refresh after each session
  close with a ten-session overlap check that detects a rewritten (split) history, and never the
  still-forming session;
* the **quote cache** in memory with batched refreshes, a watch registry (hot and warm symbols with
  expiring interest), a poller task and snapshots flushed to the database in batches;
* **mode resolution**: ``synthetic`` (the generator serves every symbol), ``live`` (never generated data
  for real symbols), ``hybrid`` (generated data as the labelled last resort) and ``auto`` (``live`` or
  ``synthetic``: see :mod:`app.marketdata.mode`; the start does not wait for the sources, whoever needs data
  does). Instruments of asset class ``synthetic`` are served by the generator in every mode;
* **asking again**: while the sources do not answer, or ``auto`` has settled for generated data, they are asked
  again in the background with growing pauses.

Network I/O always happens outside database transactions: data is fetched first and stored afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import itertools
import json
import logging
import math
import operator
import random
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Hashable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, Final, Protocol, cast

import numpy as np

from app.core.caller import caller_id_var
from app.core.clock import day_start, ensure_utc, utcnow
from app.core.config import Settings
from app.core.errors import NotFound, ServiceUnavailable, ValidationFailed
from app.core.events import EventBus
from app.core.logging import redact
from app.db.session import Database
from app.marketdata import synthetic
from app.marketdata.api import ModeListener, ModeRule, PriceSource, QuoteListener, TradingCalendar
from app.marketdata.calendar import get_calendar
from app.marketdata.mode import (
    GENERATED,
    MODE_AUTO,
    MODE_HYBRID,
    MODE_LIVE,
    MODE_SYNTHETIC,
    Decision,
    KindsInUse,
    decide,
)
from app.marketdata.pacing import (
    CircuitOpenError,
    FairQueue,
    IdleWork,
    Pacer,
    QueueFullError,
    idle_work_var,
    urgency_var,
)
from app.marketdata.providers.base import (
    BASIS_RAW,
    BASIS_TOTAL,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    Capability,
    MarketDataProvider,
    NoDataError,
    NotSupportedError,
    ProviderError,
    SymbolNotSupportedError,
    UnavailableError,
    UnknownBatchSymbolError,
)
from app.marketdata.providers.common import SETTLED_AFTER, is_latin_text, snap_ratio
from app.marketdata.reference import BUILT_IN_SOURCE, WELL_KNOWN
from app.marketdata.store import (
    INTERNAL_EXCHANGE,
    MarketStore,
    NewInstrument,
    ProviderStateRecord,
    SeriesCoverage,
)
from app.marketdata.symbols import guess_asset_class, is_synthetic_symbol, normalize_symbol
from app.marketdata.types import (
    ASSET_CLASSES,
    CALENDAR_24X7,
    CALENDAR_XNYS,
    MODE_CONNECTING,
    SECONDS_PER_DAY,
    TIMEFRAME_DAILY,
    TIMEFRAMES,
    ActionData,
    BarData,
    ChartBars,
    InstrumentRef,
    NewsData,
    ProviderStatus,
    QuoteData,
    SearchHit,
    SessionInfo,
    date_to_epoch,
    epoch_to_date,
)

logger = logging.getLogger(__name__)

SYNTHETIC: Final = "synthetic"
TIER_HOT: Final = "hot"
TIER_WARM: Final = "warm"

#: Internal instrument whose ``rate`` bars hold the risk-free rate history (close = annualized fraction).
RATES_SYMBOL: Final = "RATE:US3M"
RATES_TIMEFRAME: Final = "rate"

#: Sessions re-fetched with every incremental refresh to detect a rewritten history.
OVERLAP_SESSIONS: Final = 10
#: Stored and fresh closes within this relative distance are the same price (vendors round differently).
PRICE_TOLERANCE: Final = 0.02
#: How far the per-session ratios of a rewritten history may spread and still be one common ratio.
RATIO_TOLERANCE: Final = 0.003
#: Smallest relative change of a whole history that is treated as a split (a 3 % stock dividend).
MIN_SPLIT_CHANGE: Final = 0.03

#: First-use lookups and searches one user may have waiting for the real sources; further ones are refused.
#: They go out one at a time and users take turns, so whoever tries many symbols waits in this queue and not
#: in front of everybody's quotes or of the lookups of others.
MAX_DISCOVERIES: Final = 200

SplitListener = Callable[[ActionData], Awaitable[None] | None]

_DAY: Final = timedelta(days=1)
_UNKNOWN_SYMBOL_TTL: Final = 24 * 3600.0
_UNCERTAIN_SYMBOL_TTL: Final = 300.0
_UNSUPPORTED_TTL: Final = 24 * 3600.0
_NO_DATA_TTL: Final = 300.0
_RETRY_TTL: Final = 600.0
#: How long a source that did not answer is asked after the others.
_SILENT_SOURCE_TTL: Final = 300.0
_BAR_RETRY_TTL: Final = 900.0
#: How long the answer of a lookup serves other users who wait for the same one.
_LISTING_REUSE_TTL: Final = 60.0
#: How long a chart that asked for a history counts as waiting for it.
_CHART_INTEREST_TTL: Final = 30.0
_BAR_RETRY_SLOW_TTL: Final = 6 * 3600.0
#: Daily bars that are missing for more sessions than this are not late: the instrument stopped trading.
_LATE_SESSIONS: Final = 3
#: Less than a day, so that every close asks again: some sources tell a split or a dividend on its ex-date only.
_ACTIONS_TTL: Final = timedelta(hours=20)
_ACTIONS_LOOKAHEAD: Final = timedelta(days=60)
#: A source that delivered the whole history of an instrument is asked for the time since then only.
_ACTIONS_OVERLAP: Final = timedelta(days=30)
#: The usual histories of bars and dividends begin a few days apart: at the last session and at the present day.
_DIVIDENDS_SLACK: Final = timedelta(days=7)
#: Splits are needed for as long as any source has bars or dividends, whatever the backfill length is.
_SPLITS_START: Final = date(1980, 1, 1)
#: No daily history is asked for before this day: no source has any.
_HISTORY_FLOOR: Final = date(1980, 1, 1)
#: What a reader of the newest bars up to a day before the usual backfill gets at least.
_BEFORE_A_DAY: Final = timedelta(days=2 * 366)
_CALENDAR_DAYS_PER_BAR: Final = 1.6
_MOST_BARS_BEFORE: Final = 10_000
#: A source may rewrite its history shortly before the announced ex-date.
_SPLIT_ANNOUNCED: Final = timedelta(days=7)
#: ``Instrument.meta`` keys: which source delivered the history of this kind and when it was last asked.
_SPLIT_HISTORY: Final = "split_history"
_SPLIT_CALENDAR: Final = "split_calendar"
_DIVIDEND_HISTORY: Final = "dividend_history"
_GENERATED_DIVIDENDS: Final = "generated_dividends"
#: The source of a split that nobody has told: prices or a rewritten history show it. No calendar can take it back.
_INFERRED: Final = "inferred"
#: How long a quote whose previous close does not follow from the last one waits for word of a split.
_BASIS_PATIENCE: Final = timedelta(minutes=15)
#: Before the first price of a day the splits of so many days are told once more, and all since the last bar.
_SPLITS_TOLD: Final = timedelta(days=10)
#: Pause before the split history is asked again meanwhile: longer than a source reuses its downloads.
_BASIS_RETRY_TTL: Final = 330.0
#: How far a previous close may be from the last price seen the day before when that was not the closing price.
_GAP_TO_LAST_PRICE: Final = 0.15
#: How many earlier previous closes of a day that do not follow from the last price are remembered.
_ODD_CLOSES_KEPT: Final = 7
_NEWS_TTL: Final = 600.0
_NEWS_RECENT: Final = timedelta(days=2)
_PROFILE_TTL: Final = timedelta(days=30)
#: Profiles with ``as_of`` hold prices and ratios of that moment.
_FIGURES_TTL: Final = timedelta(minutes=15)
_FINANCIALS_TTL: Final = timedelta(hours=24)
_EMPTY_FUNDAMENTALS_TTL: Final = timedelta(hours=24)
_SEARCH_TTL: Final = 300.0
_INTRADAY_TTL: Final = 60.0
_INTRADAY_PAST_TTL: Final = 3600.0
_RATES_RETRY: Final = timedelta(minutes=30)
_WARM_POLL_SECONDS: Final = 55.0
_EXTENDED_HOURS_TTL: Final = 60.0
_CLOSED_TTL: Final = 300.0
#: The poller renews every price it watches well within this time, also while its sources are slow.
_OLD_QUOTE_TTL: Final = 300.0
#: Hardly any split changes the price by less than this.
_SPLIT_STEP: Final = 0.1
#: A page is shown a quote up to this many times older than it may be while the next one is fetched.
_MEANWHILE: Final = 4
_QUOTE_INTEREST_TTL: Final = 120.0
_FUTURE_TOLERANCE: Final = timedelta(minutes=2)
_FLUSH_SECONDS: Final = 30.0
_FLUSH_ROWS: Final = 200
#: How long a source that rejected a batch without an unknown symbol in it is not asked for batches again.
_BATCH_BACKOFF_TTL: Final = 3600.0
#: Instruments asked for one by one per round meanwhile.
_MAX_SINGLE_QUOTES: Final = 3
#: Without a quote and a history by then ``auto`` means generated data.
_SELF_TEST_TIMEOUT: Final = 8.0
#: Pause before the decision is repeated after it could not be made or stored.
_DECISION_RETRY: Final = 2.0
#: Pause before the sources are asked again, and its upper limit; it doubles with every attempt.
_ASK_AGAIN: Final = (30.0, 1800.0)
_CALENDAR_WARNING_DAYS: Final = 60
_BARS_MANY_CONCURRENCY: Final = 8
_MAX_ERROR_TEXT: Final = 300
_MAX_QUERY: Final = 64

_STEP_FULL: Final = "full"
_STEP_UPGRADE: Final = "upgrade"
_STEP_INCREMENTAL: Final = "incremental"
_STEP_EXTEND: Final = "extend"

_OK: Final = "ok"
_MISS: Final = "miss"
_ERROR: Final = "error"
_REJECTED: Final = "rejected"

_PROBES: Final = (
    InstrumentRef(id=0, symbol="AAPL", name="Apple Inc.", asset_class="equity"),
    InstrumentRef(id=0, symbol="MSFT", name="Microsoft Corporation", asset_class="equity"),
    InstrumentRef(id=0, symbol="SPY", name="SPDR S&P 500 ETF Trust", asset_class="etf"),
)


# --------------------------------------------------------------------------- pure helpers


VERDICT_CONSISTENT: Final = "consistent"
VERDICT_SPLIT: Final = "split"
VERDICT_MISMATCH: Final = "mismatch"
VERDICT_DISJOINT: Final = "disjoint"


@dataclass(frozen=True, slots=True)
class OverlapCheck:
    """Result of comparing stored bars with freshly fetched bars of the same sessions."""

    verdict: str
    #: New shares per old share (``split`` only).
    ratio: float = 1.0
    #: First session on the new basis when it lies inside the overlap; ``None`` when every common
    #: session was rewritten (the ex-date is then the first session after the stored series).
    ex_date: date | None = None
    #: The last session that was rewritten: the split came after it.
    last_old: date | None = None


def _rounding_error(prices: Any) -> Any:
    """The relative error rounding may have put into each price: sources give whole cents, below one dollar
    usually four decimals (seen by any such price that is not a whole number of cents)."""
    small = prices < 1.0
    finer = bool(np.any(np.abs(prices[small] * 100 - np.round(prices[small] * 100)) > 1e-6))
    return np.where(small & finer, 0.000051, 0.0051) / prices


def simple_split(before: float, after: float, *, loosely: bool = True) -> float | None:
    """The split that restates a price of ``before`` as ``after``, when its ratio is a simple one (10, 3/2, 4/25) but
    for the rounding of both prices. The ratios of most splits, whole numbers and 3/2, may be a percent off
    (``loosely``): the two prices need not be from one source, and one of them may have been corrected."""
    if before <= 0:
        return None
    ratio = before / after
    size = max(ratio, 1 / ratio)
    exact = max(0.001, float(_rounding_error(np.array([before, after])).sum()))
    # A large one is a round number. The others in their order: the simplest one that explains the prices.
    round_number = [5.0 * round(size / 5)] if size > 20 else []
    for simple in (*round_number, *(round(size * denominator) / denominator for denominator in (1, 2, 3, 4))):
        usual = simple in round_number or simple == 1.5 or (simple == round(simple) and size <= 20)
        if simple >= 1.5 and abs(simple / size - 1) <= (max(exact, 0.01) if usual and loosely else exact):
            return simple if ratio > 1 else 1 / simple
    return None


def _first(values: Iterable[float], fits: Callable[[float], bool]) -> float | None:
    return next((value for value in values if fits(value)), None)


def _is_nearly(one: float, other: float) -> bool:
    """Whether two prices are the same but for rounding and a late correction."""
    return abs(one / other - 1.0) <= max(0.002, float(_rounding_error(np.array([one, other])).sum()))


@dataclass(frozen=True, slots=True)
class _KnownPrice:
    """A real price that is known of a day, to compare another one with."""

    price: float
    day: date
    #: Whether both have to be the same: a close, or the price of the same moment.
    exact: bool
    #: The series whose bar it is, when it is per share of today and not of its day.
    series: SeriesCoverage | None = None
    #: The close of the last day on which the share was traded, as far as the sources of daily bars can tell.
    latest: bool = False

    def fits(self, value: float, expected: float | None = None) -> bool:
        """Whether ``value`` is ``expected`` (the price itself), but for a difference that no split makes."""
        expected = self.price if expected is None else expected
        tolerance = MIN_SPLIT_CHANGE if self.exact else _GAP_TO_LAST_PRICE
        return expected > 0 and abs(math.log(value / expected)) < math.log1p(tolerance)


def _is_about(one: float, other: float) -> bool:
    """Whether two prices may belong to one day without a split in between."""
    return abs(math.log(one / other)) < math.log1p(_GAP_TO_LAST_PRICE)


def _is_nearer(price: float, one: float, other: float) -> bool:
    """Whether ``price`` is nearer to ``one`` than to ``other``."""
    return abs(math.log(price / one)) < abs(math.log(price / other))


@dataclass(frozen=True, slots=True)
class _OddClose:
    """A previous close that is told for a day although it does not follow from the last price before, and that is no
    word of a split."""

    day: date
    told: float
    #: The right one, when it is the close of the day itself, which some sources count from after the bell.
    #: ``None``: it is taken for what it is.
    right: float | None = None


def _carried(bars: BarData, splits: Sequence[ActionData], price: _KnownPrice | None) -> int | None:
    """How many of ``splits``, which all came after the last of ``bars``, their source has rewritten its history for.
    Some do so days before the ex-date, others hours after it has begun. ``price``, that of this last day per share of
    it, tells; ``None`` when it does not."""
    if price is None or bars.is_empty:
        return None
    ratios = [1.0, *itertools.accumulate((split.value for split in splits), operator.mul)]
    gaps = [abs(math.log(float(bars.close[-1]) * ratio / price.price)) for ratio in ratios]
    return gaps.index(min(gaps)) if min(gaps) < math.log1p(_GAP_TO_LAST_PRICE) else None


def compare_overlap(stored: BarData, fresh: BarData) -> OverlapCheck:
    """Detects a rewritten history.

    A split makes upstream sources divide every earlier price by the split ratio. Stored closes then
    differ from fresh ones by one common ratio on all sessions before the ex-date and agree from the
    ex-date on. Anything else that differs is a ``mismatch`` (a correction or another source). When all the closes
    before it tell of a split, the last stored one may be off: it need not have been the final one yet.
    """
    _, in_stored, in_fresh = np.intersect1d(stored.ts, fresh.ts, return_indices=True)
    if len(in_stored) == 0:
        return OverlapCheck(VERDICT_DISJOINT)
    ratios = stored.close[in_stored] / fresh.close[in_fresh]
    same = np.abs(ratios - 1.0) <= PRICE_TOLERANCE
    if bool(same.all()):
        return OverlapCheck(VERDICT_CONSISTENT)
    rewritten = len(same) if bool((~same).all()) else int(np.argmax(same))
    if rewritten == 0 or not bool(same[rewritten:].all()):
        return OverlapCheck(VERDICT_MISMATCH)
    head = ratios[:rewritten]
    ratio = float(np.median(head))
    # One source rewrites all sessions by exactly the same factor; only rounding on both sides may blur it,
    # which matters more the lower the price is. The median is itself such a blurred value.
    rounding = _rounding_error(stored.close[in_stored][:rewritten]) + _rounding_error(fresh.close[in_fresh][:rewritten])
    blur = float(rounding.max())
    fits = np.abs(head / ratio - 1.0) <= np.maximum(RATIO_TOLERANCE, rounding + blur)
    if rewritten == len(same) > 2 and _is_nearer(float(head[-1]), ratio, 1.0):
        fits[-1] = True
    common = bool(fits.all())
    if not common or not math.isfinite(ratio) or ratio <= 0 or abs(math.log(ratio)) < math.log1p(MIN_SPLIT_CHANGE):
        return OverlapCheck(VERDICT_MISMATCH)
    ex_date = epoch_to_date(int(stored.ts[in_stored[rewritten]])) if rewritten < len(same) else None
    last_old = epoch_to_date(int(stored.ts[in_stored[rewritten - 1]]))
    return OverlapCheck(VERDICT_SPLIT, ratio=snap_ratio(ratio, precision=blur), ex_date=ex_date, last_old=last_old)


def _may_hide_a_split(bars: BarData, quote: QuoteData | None) -> bool:
    """Whether a change between two closes, or from the last one to ``quote``, is large enough for a split."""
    prices = bars.close if quote is None else np.append(bars.close, quote.price)
    return bool(np.any(np.abs(np.diff(np.log(prices))) > math.log(1 + _SPLIT_STEP)))


def adjust_for_splits(bars: BarData, splits: Iterable[ActionData]) -> BarData:
    """Converts as-traded (raw) bars to the split-adjusted basis: prices before each ex-date are divided
    by the split ratio and volumes multiplied by it."""
    factor = np.ones(len(bars), dtype=np.float64)
    for split in splits:
        if split.kind == "split" and math.isfinite(split.value) and split.value > 0:
            factor[bars.ts < date_to_epoch(split.ex_date)] *= split.value
    return BarData(
        symbol=bars.symbol,
        timeframe=bars.timeframe,
        ts=bars.ts,
        open=bars.open / factor,
        high=bars.high / factor,
        low=bars.low / factor,
        close=bars.close / factor,
        volume=bars.volume * factor,
        source=bars.source,
    )


def before_splits(bars: BarData, splits: Iterable[ActionData]) -> BarData:
    """The reverse of :func:`adjust_for_splits`: prices before each ex-date per share of that time."""
    return adjust_for_splits(bars, [replace(split, value=1.0 / split.value) for split in splits])


def restate_dividends(
    actions: Iterable[ActionData], splits: Sequence[ActionData], today: date, *, since: float = 1.0
) -> list[ActionData]:
    """Puts dividends paid per share of their day on the split-adjusted basis: each amount is divided by the
    ratios of the later splits that are effective ``today``. Generated dividends are on that basis already.
    ``since``: how many shares of today take the place of one of those that the amounts are to be per share of."""
    restated: list[ActionData] = []
    for action in actions:
        if action.kind == "dividend" and action.source != SYNTHETIC:
            factor = math.prod(split.value for split in splits if action.ex_date < split.ex_date <= today) / since
            restated.append(action if factor == 1.0 else replace(action, value=action.value / factor))
        else:
            restated.append(action)
    return restated


def _was_carried(split: ActionData, moment: datetime, day: date) -> bool:
    """Whether the bars that were given out at ``moment``, on ``day`` in New York, carried ``split``."""
    return split.ex_date <= day if split.carried_from is None else split.carried_from <= moment


def _split_since(splits: Iterable[ActionData], moment: datetime, tz: tzinfo) -> float:
    """New shares per share of ``moment`` by those of the effective ``splits`` that the bars have come to carry since."""
    day = moment.astimezone(tz).date()
    return math.prod(split.value for split in splits if not _was_carried(split, moment, day))


def without_known_splits(
    reported: Sequence[ActionData], stored: Iterable[ActionData], *, guessed: bool = True
) -> list[ActionData]:
    """The reported splits without those already recorded under another date.

    A split found by comparing bars is dated at the first session after the stored series when the split
    history could not be asked; the simulator has applied it under that date, so a second record with the
    true date would apply it twice. Dates that a source has told, not ``guessed`` ones, differ by a few days at
    most for the same split: one of the same ratio months later is another one.
    """
    dates = {split.ex_date for split in reported}
    earlier = [split for split in stored if split.ex_date not in dates]

    def is_same(split: ActionData, other: ActionData) -> bool:
        latest = timedelta(days=366 if guessed and other.source != split.source else 7)
        same_ratio = abs(other.value / split.value - 1.0) <= MIN_SPLIT_CHANGE
        return same_ratio and timedelta(days=-7) <= split.ex_date - other.ex_date <= latest

    return [split for split in reported if not any(is_same(split, other) for other in earlier)]


def clean_bars(
    bars: BarData,
    *,
    symbol: str,
    source: str,
    first: date | None = None,
    last: date | None = None,
    not_after: datetime | None = None,
) -> BarData:
    """Validates a provider's bars before they are stored or served.

    Rows without a positive, finite close are dropped, as are rows outside ``[first, last]`` and rows
    later than ``not_after``. A missing open, high or low is replaced by the close, and high and low are
    widened to contain open and close. Daily keys are floored to midnight UTC. The result is ascending
    without duplicate keys.
    """
    if bars.is_empty:
        return BarData(symbol=symbol, timeframe=bars.timeframe, source=source)
    ts = np.asarray(bars.ts, dtype=np.int64)
    if bars.timeframe == TIMEFRAME_DAILY:
        ts = ts - ts % SECONDS_PER_DAY  # a daily bar is keyed by its session date at 00:00 UTC
    # Ascending and unique; of duplicate keys the last row wins.
    _, last_seen = np.unique(ts[::-1], return_index=True)
    pick = len(ts) - 1 - last_seen
    ts = ts[pick]
    close = np.asarray(bars.close, dtype=np.float64)[pick]
    with np.errstate(invalid="ignore"):
        keep = np.isfinite(close) & (close > 0)

        def filled(column: Any) -> Any:
            values = np.asarray(column, dtype=np.float64)[pick]
            return np.where(np.isfinite(values) & (values > 0), values, close)

        open_ = filled(bars.open)
        high = np.maximum(np.maximum(filled(bars.high), open_), close)
        low = np.minimum(np.minimum(filled(bars.low), open_), close)
        volume = np.asarray(bars.volume, dtype=np.float64)[pick]
        volume = np.where(np.isfinite(volume) & (volume >= 0), volume, 0.0)
    if first is not None:
        keep &= ts >= date_to_epoch(first)
    if last is not None:
        keep &= ts <= date_to_epoch(last)
    if not_after is not None:
        keep &= ts <= int(not_after.timestamp())
    return BarData(
        symbol=symbol,
        timeframe=bars.timeframe,
        ts=ts[keep],
        open=open_[keep],
        high=high[keep],
        low=low[keep],
        close=close[keep],
        volume=volume[keep],
        source=source,
    )


def _copy_bars(bars: BarData) -> BarData:
    return BarData(
        symbol=bars.symbol,
        timeframe=bars.timeframe,
        ts=bars.ts.copy(),
        open=bars.open.copy(),
        high=bars.high.copy(),
        low=bars.low.copy(),
        close=bars.close.copy(),
        volume=bars.volume.copy(),
        source=bars.source,
    )


def _positive(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) and value > 0 else None


def _describe(exc: BaseException) -> str:
    return redact(f"{type(exc).__name__}: {exc}")[:_MAX_ERROR_TEXT]


class _Expiring[K: Hashable, V]:
    """A bounded mapping whose entries expire (on the service clock)."""

    def __init__(self, clock: Callable[[], datetime], max_size: int = 20_000) -> None:
        self._clock = clock
        self._max_size = max_size
        self._items: dict[K, tuple[datetime, V]] = {}

    def get(self, key: K) -> V | None:
        item = self._items.get(key)
        if item is None:
            return None
        if item[0] <= self._clock():
            del self._items[key]
            return None
        return item[1]

    def has(self, key: K) -> bool:
        return self.get(key) is not None

    def put(self, key: K, value: V, ttl: float) -> None:
        now = self._clock()
        if len(self._items) >= self._max_size:
            self._items = {k: item for k, item in self._items.items() if item[0] > now}
            for stale in list(self._items)[: max(0, len(self._items) - self._max_size * 9 // 10)]:
                del self._items[stale]
        self._items[key] = (now + timedelta(seconds=ttl), value)

    def discard(self, key: K) -> None:
        self._items.pop(key, None)

    def clear(self) -> None:
        self._items.clear()


@dataclass(frozen=True, slots=True)
class _Outcome[T]:
    status: str
    value: T | None = None


@dataclass(frozen=True, slots=True)
class _Answer[T]:
    """What a chain produced: the answering provider and its value, or neither. ``errors`` counts the
    providers that failed for a reason other than not carrying the data."""

    provider: MarketDataProvider | None
    value: T | None
    errors: int = 0


@dataclass(slots=True)
class _Stats:
    ok_count: int = 0
    error_count: int = 0
    last_ok_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str = ""
    #: When a request last went unanswered (timeout, connection failure, HTTP 5xx) without a success since.
    silent_since: datetime | None = None
    dirty: bool = False


@dataclass(slots=True)
class _Interest:
    hot_until: datetime | None = None
    warm_until: datetime | None = None

    def is_hot(self, now: datetime) -> bool:
        return self.hot_until is not None and self.hot_until > now

    def is_warm(self, now: datetime) -> bool:
        return self.warm_until is not None and self.warm_until > now


@dataclass(frozen=True, slots=True)
class _Listing:
    """Outcome of a first-use lookup: the listing and who vouches for it, or how many sources failed."""

    hit: SearchHit | None
    source: str = ""
    errors: int = 0


class _Closable(Protocol):
    async def aclose(self) -> None: ...


def _usable_always(value: object) -> bool:
    return True


async def _first_name(probes: Iterable[asyncio.Task[str]]) -> str:
    """The first name one of ``probes`` returns; empty when none does. The others go on."""
    for finished in asyncio.as_completed(list(probes)):
        if name := await finished:
            return name
    return ""


# --------------------------------------------------------------------------- the service


class _PricesAsOf:
    """See :meth:`MarketDataService.prices_as_of`."""

    def __init__(self, service: MarketDataService, moment: datetime) -> None:
        self._service = service
        self._moment = moment

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData:
        return await self._service._bars(
            symbol,
            start=start,
            end=end,
            timeframe=timeframe,
            limit=limit,
            allow_fetch=allow_fetch,
            moment=self._moment,
        )

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        return await self._service._bars_many(
            symbols, start=start, end=end, timeframe=timeframe, allow_fetch=allow_fetch, moment=self._moment
        )

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None:
        if window <= 0:
            return None
        bars = await self.bars(symbol, end=end, limit=window)
        return None if bars.is_empty else float(bars.volume.mean())

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        return await self._service._actions(symbol, start=start, end=end, kinds=kinds, moment=self._moment)


class MarketDataService:
    """See the module docstring. Construct it once per process and call :meth:`start` / :meth:`stop`
    from the application lifespan.

    ``providers`` are consulted in the given order. ``pacer`` (for circuit states on the status page),
    ``fetcher`` (closed by :meth:`stop`) and ``unavailable`` (provider id → reason, listed as disabled by
    :meth:`status`) are supplied by :func:`app.marketdata.registry.build_market_data`.
    """

    def __init__(
        self,
        settings: Settings,
        db: Database,
        providers: Sequence[MarketDataProvider],
        *,
        calendars: Callable[[str], TradingCalendar] = get_calendar,
        clock: Callable[[], datetime] = utcnow,
        event_bus: EventBus | None = None,
        pacer: Pacer | None = None,
        fetcher: _Closable | None = None,
        unavailable: Mapping[str, str] | None = None,
        self_test_timeout: float = _SELF_TEST_TIMEOUT,
        ask_again: tuple[float, float] = _ASK_AGAIN,
    ) -> None:
        self._settings = settings
        self._store = MarketStore(db)
        self._calendars = calendars
        self._clock = clock
        self._bus = event_bus
        self._pacer = pacer
        self._fetcher = fetcher
        self._self_test_timeout = self_test_timeout

        disabled = {name.strip().lower() for name in settings.market_providers_disabled}
        self._unavailable: dict[str, str] = dict(unavailable or {})
        self._providers: list[MarketDataProvider] = []
        for provider in providers:
            if provider.name in disabled:
                self._unavailable.setdefault(provider.name, "disabled by configuration")
            else:
                self._providers.append(provider)
        self._synthetic = next((p for p in self._providers if p.name == SYNTHETIC), None)

        self._configured_mode: str = settings.market_data_mode
        self._mode: str | None = None if self._configured_mode == MODE_AUTO else self._configured_mode
        self._mode_reason = "self-test pending" if self._mode is None else "configured"
        self._mode_rule: ModeRule = self._decide_alone
        self._mode_listeners: list[ModeListener] = []
        self._ask_again = ask_again
        self._real_prices_available = False
        #: What :meth:`preload` was asked for; loaded once more when the mode changes.
        self._ahead: list[str] = []
        #: Hybrid mode: the kind of the prices of the symbols that accounts hold (see :meth:`hold_kinds`).
        self._held_kinds: dict[str, str] = {}

        self._instruments: dict[str, InstrumentRef] = {}
        self._by_id: dict[int, InstrumentRef] = {}
        #: Stand-ins whose real listing was asked for a short while ago.
        self._reference_checked: _Expiring[str, bool] = _Expiring(self._now)
        self._unknown: _Expiring[str, bool] = _Expiring(self._now)
        self._skip: _Expiring[tuple[Hashable, ...], bool] = _Expiring(self._now)
        self._attempts: _Expiring[tuple[Hashable, ...], bool] = _Expiring(self._now)
        #: By instrument: the mode in which its actions were last asked for, and when. The stored series cannot tell
        #: while it is still of the other kind or empty.
        self._actions_asked: _Expiring[int, tuple[str, datetime]] = _Expiring(self._now)
        self._bar_retry: _Expiring[tuple[int, str], bool] = _Expiring(self._now)
        self._search_cache: _Expiring[tuple[str, int], list[SearchHit]] = _Expiring(self._now, 2_000)
        self._intraday_cache: _Expiring[tuple[int, date | None], BarData] = _Expiring(self._now, 500)
        self._news_checked: _Expiring[str, bool] = _Expiring(self._now)
        self._series: dict[int, SeriesCoverage | None] = {}
        self._listings: _Expiring[str, _Listing] = _Expiring(self._now, 2_000)
        #: The newest bars of instruments whose first download has not ended, for charts only.
        self._newest: _Expiring[int, ChartBars] = _Expiring(self._now, 200)
        #: Set when newest bars arrive, by instrument.
        self._newest_arrivals: dict[int, asyncio.Event] = {}
        #: Instruments whose chart somebody is looking at.
        self._charted: _Expiring[int, bool] = _Expiring(self._now, 2_000)
        #: By symbol, the close before a day, per share of another day (today when it was read).
        self._prev_close: dict[str, tuple[date, date, float | None]] = {}
        #: By instrument, the splits its stored bars do not carry yet, for a day and a refresh of the series.
        self._uncarried: dict[int, tuple[date, datetime, list[ActionData]]] = {}
        #: Counts the changes of the stored splits.
        self._splits_version = 0
        #: By symbol, a day on which its previous close could not be explained, and since when.
        self._unexplained: dict[str, tuple[date, datetime]] = {}
        #: By symbol, the previous closes of a day that do not follow from the last price before, once that is settled.
        self._odd_closes: dict[str, tuple[_OddClose, ...]] = {}
        #: By symbol, the day of its latest price when that is held back (:meth:`awaits_split`).
        self._held_back: _Expiring[str, date] = _Expiring(self._now)
        #: By instrument, when its sources last told which daily bars there are.
        self._bars_answered: dict[int, datetime] = {}
        #: Splits that the listeners have been told of, and since when one of them could not deal with the others.
        self._announced: _Expiring[ActionData, bool] = _Expiring(self._now, 2_000)
        self._untold: dict[ActionData, datetime] = {}
        self._splits_told = 0
        #: By instrument, the day of its latest quote whose splits have been looked up for the listeners.
        self._told_of_day: dict[int, date | None] = {}

        self._quotes: dict[str, QuoteData] = {}
        #: The latest quotes that tell a closing price (:meth:`closing_quotes`), as their source gave them.
        self._closing: dict[str, QuoteData] = {}
        self._quote_flights: dict[str, asyncio.Future[None]] = {}
        #: Symbols without a price although their sources were asked.
        self._unquoted: _Expiring[str, bool] = _Expiring(self._now)
        #: Symbols whose daily history is still to be loaded ahead of demand.
        self._preloading: set[str] = set()
        self._dirty: dict[int, QuoteData] = {}
        self._flushed_at: datetime | None = None
        self._watch: dict[str, _Interest] = {}
        self._listeners: list[QuoteListener] = []
        self._split_listeners: list[SplitListener] = []

        self._rates: tuple[Any, Any] | None = None
        self._rates_valid_until: datetime | None = None
        self._rates_instrument: InstrumentRef | None = None

        self._stats: dict[str, _Stats] = {}
        self._flights: dict[Hashable, asyncio.Task[Any]] = {}
        #: The idle work that started a flight nobody waited for.
        self._idle_flights: dict[Hashable, IdleWork] = {}
        self._discovery = FairQueue(MAX_DISCOVERIES)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._poller: asyncio.Task[None] | None = None
        self._started = False

    # ------------------------------------------------------------------ plumbing

    def _now(self) -> datetime:
        return ensure_utc(self._clock())

    def _spawn[T](self, coro: Coroutine[Any, Any, T], name: str) -> asyncio.Task[T]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._reap)
        return task

    def _reap(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved here; callers awaiting the task receive it as well

    async def _single[T](self, key: tuple[Hashable, ...], factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Single flight: concurrent callers with the same key share one run of ``factory``. The work
        runs in its own task, so a cancelled caller does not cancel it for the others."""
        task = self._flights.get(key)
        work = idle_work_var.get()
        if task is None:
            task = self._spawn(factory(), f"marketdata:{key[0]}")
            self._flights[key] = task
            if work is not None:
                self._idle_flights[key] = work

            def landed(_done: asyncio.Task[Any]) -> None:
                self._flights.pop(key, None)
                self._idle_flights.pop(key, None)

            task.add_done_callback(landed)
        elif (idle := self._idle_flights.get(key)) is not None and idle is not work:
            idle.wanted = True
        return cast(T, await asyncio.shield(task))

    def _stats_for(self, name: str) -> _Stats:
        stats = self._stats.get(name)
        if stats is None:
            stats = self._stats[name] = _Stats()
        return stats

    async def _invoke[T](
        self,
        provider: MarketDataProvider,
        capability: Capability,
        call: Callable[[], Awaitable[T]],
        *,
        symbol: str | None = None,
        scope: Hashable = None,
    ) -> _Outcome[T]:
        """Runs one provider call and classifies the outcome; provider errors never propagate.

        ``scope`` names what the answer depends on besides the symbol (a query, a day): an empty answer
        is remembered for that scope only.
        """
        stats = self._stats_for(provider.name)
        try:
            value = await call()
        except SymbolNotSupportedError:
            if symbol is not None:
                # A source without a company page for a fund still has its prices.
                prices = capability in (Capability.QUOTES, Capability.DAILY_BARS)
                key = (provider.name, "*", symbol) if prices else (provider.name, capability.value, symbol, scope)
                self._skip.put(key, True, _UNSUPPORTED_TTL)
            return _Outcome(_MISS)
        except UnknownBatchSymbolError:
            return _Outcome(_REJECTED)
        except NoDataError:
            self._skip.put((provider.name, capability.value, symbol, scope), True, _NO_DATA_TTL)
            return _Outcome(_MISS)
        except NotSupportedError:
            return _Outcome(_MISS)
        except CircuitOpenError:
            return _Outcome(_ERROR)  # nothing was sent: no new entry in the provider's error log
        except ProviderError as exc:
            self._record_error(stats, exc)
            if isinstance(exc, UnavailableError):
                stats.silent_since = self._now()
            logger.info("market data provider %s failed for %s: %s", provider.name, capability.value, _describe(exc))
            return _Outcome(_ERROR)
        except Exception as exc:  # an adapter bug must not take the request down while others can answer
            self._record_error(stats, exc)
            logger.exception("market data provider %s raised an unexpected error for %s", provider.name, capability)
            return _Outcome(_ERROR)
        stats.ok_count += 1
        stats.silent_since = None
        stats.last_ok_at = self._now()
        stats.dirty = True
        return _Outcome(_OK, value)

    def _record_error(self, stats: _Stats, exc: BaseException) -> None:
        stats.error_count += 1
        stats.last_error_at = self._now()
        stats.last_error = _describe(exc)
        stats.dirty = True

    def _skipped(
        self, provider: MarketDataProvider, capability: Capability, symbol: str | None, scope: Hashable = None
    ) -> bool:
        if symbol is not None and self._skip.has((provider.name, "*", symbol)):
            return True
        return self._skip.has((provider.name, capability.value, symbol, scope))

    async def _first[T](
        self,
        capability: Capability,
        chain: Sequence[MarketDataProvider],
        call: Callable[[MarketDataProvider], Awaitable[T]],
        *,
        symbol: str | None = None,
        scope: Hashable = None,
        usable: Callable[[T], bool] = _usable_always,
    ) -> _Answer[T]:
        """The first provider of ``chain`` that answers with a usable value (``scope``: see :meth:`_invoke`)."""
        errors = 0
        for provider in chain:
            if self._skipped(provider, capability, symbol, scope):
                continue
            outcome = await self._invoke(
                provider,
                capability,
                lambda p=provider: call(p),  # type: ignore[misc]
                symbol=symbol,
                scope=scope,
            )
            if outcome.status == _ERROR:
                errors += 1
                continue
            if outcome.status != _OK:
                continue
            value = cast(T, outcome.value)
            if not usable(value):
                self._skip.put((provider.name, capability.value, symbol, scope), True, _NO_DATA_TTL)
                continue
            return _Answer(provider, value, errors)
        return _Answer(None, None, errors)

    @contextlib.asynccontextmanager
    async def _discover(self) -> AsyncIterator[None]:
        """The turn of a request about something new (a first-use lookup, a search) at the real sources."""
        try:
            async with self._discovery.turn(caller_id_var.get()):
                yield
        except QueueFullError:
            raise ServiceUnavailable(
                "Too many new symbols are being looked up. Try again in a few minutes.", code="lookup_busy"
            ) from None

    # ------------------------------------------------------------------ mode and chains

    @property
    def mode(self) -> str:
        """Effective mode; ``connecting`` until the self-test of ``auto`` has decided (see :meth:`ready`)."""
        return self._mode or MODE_CONNECTING

    @property
    def splits_told(self) -> int:
        return self._splits_told

    @property
    def configured_mode(self) -> str:
        return self._configured_mode

    @property
    def mode_reason(self) -> str:
        """Why the effective mode is what it is (for the status page banner)."""
        return self._mode_reason

    @property
    def real_prices_available(self) -> bool:
        """``auto`` serves generated prices although the sources answered when they were last asked."""
        return self._real_prices_available

    def set_mode_rule(self, rule: ModeRule) -> None:
        """Let the accounts take part in the decision of ``auto``. Call it before :meth:`start`."""
        self._mode_rule = rule

    def add_mode_listener(self, listener: ModeListener) -> None:
        self._mode_listeners.append(listener)

    async def _decide_alone(self, answered: bool | None, apply: Callable[[Decision], None]) -> None:
        decision = decide(self._configured_mode, KindsInUse(), answered=answered)
        if decision is not None:
            apply(decision)

    def _apply(self, decision: Decision) -> None:
        self._set_mode(decision.mode)
        self._mode_reason = decision.reason

    async def use_real_prices(self) -> bool:
        """Repeat the decision after an administrator has chosen real prices. Returns whether the mode changed."""
        return await self._decide_again(None)

    async def _decide_again(self, answered: bool | None) -> bool:
        before = self._mode
        try:
            await self._mode_rule(answered, self._apply)
        except Exception:
            if self._mode == before:
                raise
            logger.exception("the change of the market data mode is in effect but could not be recorded")
        if self._mode == before:
            return False
        logger.info("market data mode changed from %s to %s (%s)", before, self.mode, self._mode_reason)
        self._real_prices_available = False
        await self._read_stored_quietly()
        if self._settings.market_poller_enabled:
            self._spawn(self._seed_quietly(), "marketdata:universe")
        self.preload(self._ahead)
        await self._tell_mode()
        return True

    async def _tell_mode(self) -> None:
        for listener in list(self._mode_listeners):
            try:
                await listener()
            except Exception:
                logger.exception("a listener to the market data mode failed")

    async def ready(self) -> str:
        if self._mode is None:
            await self._single(("self-test",), self._connect)
        return self.mode

    async def _connect(self) -> None:
        while True:
            try:
                await self.self_test()
                break
            except Exception:  # the live market, the bots and the jobs wait for the decision: there has to be one
                logger.exception("could not decide between real and generated prices; trying again")
                await asyncio.sleep(_DECISION_RETRY)
        if self._started:
            await self._read_stored_quietly()

    def _set_mode(self, mode: str) -> None:
        if mode == self._mode:
            return
        self._mode = mode
        # Data of the wrong kind must not survive a mode change.
        self._drop_unfit_quotes()
        for cache in (
            self._instruments,
            self._by_id,
            self._reference_checked,
            self._unknown,
            self._listings,
            self._search_cache,
            self._intraday_cache,
            self._newest,
            self._news_checked,
            self._bar_retry,
            self._unquoted,
            self._prev_close,
            self._unexplained,
            self._odd_closes,
            self._held_back,
        ):
            cache.clear()
        self._rates_valid_until = None

    def _drop_unfit_quotes(self) -> None:
        self._quotes, self._closing = (
            {symbol: quote for symbol, quote in quotes.items() if self._kind_fits(symbol, quote.source)}
            for quotes in (self._quotes, self._closing)
        )
        self._dirty = {key: quote for key, quote in self._dirty.items() if self._kind_fits(quote.symbol, quote.source)}

    def hold_kinds(self, kinds: Mapping[str, str]) -> None:
        """Hybrid mode: from now on the prices of these symbols are of the given kind (``real`` or ``generated``),
        because accounts hold them. Every other symbol is served by whatever source has it."""
        self._held_kinds = dict(kinds)
        self._drop_unfit_quotes()

    def _mode_for(self, symbol: str) -> str:
        """The mode that decides on the sources of ``symbol``."""
        if is_synthetic_symbol(symbol):
            return MODE_SYNTHETIC
        if self.mode == MODE_HYBRID and symbol in self._held_kinds:
            return MODE_SYNTHETIC if self._held_kinds[symbol] == GENERATED else MODE_LIVE
        return self.mode

    def _kind_fits(self, symbol: str, source: str) -> bool:
        """Whether data from ``source`` may be served for ``symbol`` in the current mode."""
        mode = self._mode_for(symbol)
        return mode not in (MODE_SYNTHETIC, MODE_LIVE) or (source == SYNTHETIC) == (mode == MODE_SYNTHETIC)

    def _wants_synthetic(self, instrument: InstrumentRef) -> bool:
        return instrument.is_synthetic or self._mode_for(instrument.symbol) == MODE_SYNTHETIC

    def answering(self, symbol: str | None = None) -> bool:
        instrument = _PROBES[0] if symbol is None else self._instruments.get(symbol)
        chain = self._chain(Capability.QUOTES, instrument, symbol=symbol)
        return not chain or any(self._is_answering(provider.name) for provider in chain)

    def _source_filter(self, instrument: InstrumentRef) -> bool | None:
        """``True``: only generated records, ``False``: only real ones, ``None``: both (hybrid)."""
        if self._wants_synthetic(instrument):
            return True
        return False if self._mode_for(instrument.symbol) == MODE_LIVE else None

    def _chain(
        self,
        capability: Capability,
        instrument: InstrumentRef | None = None,
        *,
        symbol: str | None = None,
    ) -> list[MarketDataProvider]:
        """Providers for a capability in the configured order, real sources before the generator.

        With ``instrument`` the chain is filtered by asset class and :meth:`provider_symbol`; with a
        bare canonical ``symbol`` (first-use lookup) by the asset class the symbol suggests.
        """
        mode = self.mode
        if instrument is not None:
            mode = self._mode_for(instrument.symbol)
            synthetic_only = self._wants_synthetic(instrument)
            classes = {instrument.asset_class}
        elif symbol is not None:
            mode = self._mode_for(symbol)
            synthetic_only = mode == MODE_SYNTHETIC
            guessed = guess_asset_class(symbol)
            classes = {"equity", "etf"} if guessed in ("equity", "etf") else {guessed}
        else:
            synthetic_only = mode == MODE_SYNTHETIC
            classes = set()
        real: list[MarketDataProvider] = []
        generated: list[MarketDataProvider] = []
        for provider in self._providers:
            if capability not in provider.capabilities:
                continue
            is_generator = provider.name == SYNTHETIC
            if synthetic_only != is_generator and (synthetic_only or mode == MODE_LIVE):
                continue
            if classes and not classes & provider.asset_classes:
                continue
            if instrument is not None and provider.provider_symbol(instrument) is None:
                continue
            (generated if is_generator else real).append(provider)
        return self._silent_last(real) + generated

    def _silent_last(self, providers: Iterable[MarketDataProvider]) -> list[MarketDataProvider]:
        """Waiting for the timeout of a source that has just not answered would delay every request."""
        return sorted(providers, key=lambda provider: self._is_silent(provider.name))

    def _is_silent(self, provider_name: str) -> bool:
        since = self._stats_for(provider_name).silent_since
        return since is not None and (self._now() - since).total_seconds() < _SILENT_SOURCE_TTL

    def _is_answering(self, provider_name: str) -> bool:
        """False when the last request to the source went unanswered or it is cooling down."""
        return self._stats_for(provider_name).silent_since is None and self._cooldown(provider_name)[0] is None

    async def self_test(self) -> str:
        """Asks the real sources (:meth:`_ask_sources`) and, in ``auto`` mode, decides the effective mode with what
        they said. Returns the effective mode."""
        passed, found = await self._ask_sources()
        if self._configured_mode == MODE_AUTO:
            await self._mode_rule(passed, self._apply)
            self._mode_reason = found if self._mode_reason.startswith("self-test") else self._mode_reason
            logger.info("market data mode auto resolved to %s (%s)", self.mode, self._mode_reason)
        else:
            self._mode_reason = f"configured; {found}"
        return self.mode

    async def _ask_sources(self, *, histories_wanted: bool = True) -> tuple[bool, str]:
        """Probes the real sources once, all at the same time: a batch quote and, if ``histories_wanted``, a few
        daily bars of well-known symbols.

        Passed as soon as one source has answered with quotes and one with a history, failed at the latest after
        the time limit. A source that has not answered by then counts as silent. Returns the result and a sentence
        about it.
        """
        real = [provider for provider in self._providers if provider.name != SYNTHETIC]
        quotes = {provider.name: self._spawn(self._probe_quotes(provider), "marketdata:probe") for provider in real}
        histories: dict[str, asyncio.Task[str]] = {}
        decided = False

        async def history(provider: MarketDataProvider) -> str:
            await quotes[provider.name]
            # A source that has just not answered is not made to delay the decision a second time.
            return "" if decided or self._is_silent(provider.name) else await self._probe_history(provider)

        quote_source = history_source = ""
        try:
            async with asyncio.timeout(self._self_test_timeout):
                quote_source = await _first_name(quotes.values())
                if histories_wanted and (quote_source or self._configured_mode != MODE_AUTO):
                    histories = {provider.name: self._spawn(history(provider), "marketdata:probe") for provider in real}
                    history_source = await _first_name(histories.values())
        except TimeoutError:
            logger.warning("market data self-test timed out after %.0f s", self._self_test_timeout)
        decided = True
        for provider in real:
            if any(not probes[provider.name].done() for probes in (quotes, histories) if provider.name in probes):
                # Its late answer takes this back.
                self._stats_for(provider.name).silent_since = self._now()
        if quote_source and history_source:
            return True, f"self-test passed: quotes from {quote_source}, history from {history_source}"
        missing = " and ".join(
            name for name, source in (("quote", quote_source), ("history", history_source)) if not source
        )
        return False, f"self-test failed: no {missing} source answered"

    async def _keep_asking(self, *, at_once: bool) -> None:
        """Asks the sources again while they do not answer, and while ``auto`` serves generated prices. ``at_once``:
        the mode was decided without them, so the first question tells whether they answer at all."""
        first, longest = self._ask_again
        pause = first
        if at_once:
            await self._ask_again_now()
        while True:
            await asyncio.sleep(pause * random.uniform(0.9, 1.1))  # noqa: S311 - jitter, not a secret
            settled_for_generated = self._configured_mode == MODE_AUTO and self._mode == MODE_SYNTHETIC
            if self._mode is None or (self._mode == MODE_SYNTHETIC and not settled_for_generated):
                continue
            if not settled_for_generated and self.answering():
                pause = first
                continue
            pause = min(pause * 2, longest)
            await self._ask_again_now()

    async def _ask_again_now(self) -> None:
        try:
            settled_for_generated = self._configured_mode == MODE_AUTO and self._mode == MODE_SYNTHETIC
            # Only the change to real prices needs a history, too.
            answered, _ = await self._ask_sources(histories_wanted=settled_for_generated)
            if settled_for_generated and not (answered and await self._decide_again(True)):
                changed = answered != self._real_prices_available
                self._real_prices_available = answered
                if changed:
                    await self._tell_mode()
        except Exception:
            logger.exception("asking the market data sources again failed")

    async def _probe_quotes(self, provider: MarketDataProvider) -> str:
        """The name of the source when it has prices for the probes, otherwise empty."""
        probes = [ref for ref in _PROBES if provider.provider_symbol(ref) is not None]
        if Capability.QUOTES not in provider.capabilities or not probes:
            return ""
        outcome = await self._invoke(
            provider, Capability.QUOTES, lambda: provider.quotes(probes, priority=PRIORITY_INTERACTIVE)
        )
        answered = outcome.status == _OK and any(_positive(quote.price) for quote in (outcome.value or {}).values())
        return provider.name if answered else ""

    async def _probe_history(self, provider: MarketDataProvider) -> str:
        """The name of the source when it has recent daily bars of a probe, otherwise empty."""
        probe = next((ref for ref in _PROBES if provider.provider_symbol(ref) is not None), None)
        if Capability.DAILY_BARS not in provider.capabilities or provider.bar_basis == BASIS_TOTAL or probe is None:
            return ""
        last = self.calendar_for(probe).last_completed_session(self._now())
        if last is None:
            return ""
        outcome = await self._invoke(
            provider,
            Capability.DAILY_BARS,
            lambda: provider.daily_bars(probe, last - 10 * _DAY, last, priority=PRIORITY_INTERACTIVE),
        )
        answered = outcome.status == _OK and outcome.value is not None and not outcome.value.is_empty
        return provider.name if answered else ""

    # ------------------------------------------------------------------ lifecycle and status

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        for name, record in (await self._store.read_provider_states()).items():
            stats = self._stats_for(name)
            stats.ok_count = record.ok_count
            stats.error_count = record.error_count
            stats.last_ok_at = record.last_ok_at
            stats.last_error_at = record.last_error_at
            stats.last_error = record.last_error
        self._warn_about_calendar_data()
        if self._mode is None:
            await self._mode_rule(None, self._apply)
        decided = self._mode is not None
        if not decided:
            self._spawn(self.ready(), "marketdata:connect")
        else:
            await self._read_stored()
        if self._configured_mode != MODE_SYNTHETIC:
            self._spawn(self._keep_asking(at_once=decided), "marketdata:ask-again")
        if self._settings.market_poller_enabled:
            self._poller = asyncio.create_task(self._poll_loop(), name="marketdata:poller")
            self._spawn(self._seed_quietly(), "marketdata:universe")

    async def stop(self) -> None:
        was_started, self._started = self._started, False
        tasks = list(self._tasks)
        if self._poller is not None:
            tasks.append(self._poller)
            self._poller = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._flights.clear()
        # A download that was cancelled before its first step could not release its callers itself.
        self._release_quote_flights(list(self._quote_flights))
        if was_started or self._dirty:
            try:
                await self.flush()
            except Exception:
                logger.exception("could not flush market data state on shutdown")
        if self._fetcher is not None:
            await self._fetcher.aclose()

    def _warn_about_calendar_data(self) -> None:
        try:
            version = getattr(self.calendar(CALENDAR_XNYS), "data_version", None)
        except ValueError:
            return
        last_day = getattr(version, "last_day", None)
        if isinstance(last_day, date) and (last_day - self._now().date()).days < _CALENDAR_WARNING_DAYS:
            logger.warning(
                "the XNYS calendar data ends on %s; later sessions follow the holiday rules only", last_day.isoformat()
            )

    async def _read_stored(self) -> None:
        """What the stored data has to give in the mode that was just decided: stand-ins are named as such while
        prices are generated, and by their symbol until their real name is known otherwise."""
        if self.mode != MODE_HYBRID:
            await self._store.name_stand_ins(synthetic.STAND_IN_LABEL if self.mode == MODE_SYNTHETIC else "")
        await self._warm_quotes()

    async def _read_stored_quietly(self) -> None:
        """The mode is decided and has to be made known whether or not the stored data can be read."""
        try:
            await self._read_stored()
        except Exception:
            logger.exception("could not read the stored market data")

    async def _warm_quotes(self) -> None:
        delayed = {provider.name: provider.delayed for provider in self._providers}
        for quote in await self._store.read_quote_snapshots():
            # A generated last resort (hybrid mode) is made anew when it is still needed.
            stand_in = quote.source == SYNTHETIC and self._mode_for(quote.symbol) == MODE_HYBRID
            if quote.symbol not in self._quotes and self._kind_fits(quote.symbol, quote.source) and not stand_in:
                self._quotes[quote.symbol] = replace(quote, delayed=delayed.get(quote.source, True))

    async def flush(self) -> None:
        """Writes pending quote snapshots and provider health counters to the database.

        What a failed or cancelled write did not store stays pending for the next flush: :meth:`stop`
        cancels a background flush in flight and then flushes once more.
        """
        self._flushed_at = self._now()
        dirty, self._dirty = self._dirty, {}
        if dirty:
            try:
                await self._store.upsert_quote_snapshots(list(dirty.items()))
            except BaseException:
                self._dirty = {**dirty, **self._dirty}
                raise
        pending = [(name, stats) for name, stats in self._stats.items() if stats.dirty]
        records = [
            ProviderStateRecord(
                provider=name,
                ok_count=stats.ok_count,
                error_count=stats.error_count,
                last_ok_at=stats.last_ok_at,
                last_error_at=stats.last_error_at,
                last_error=stats.last_error,
                cooldown_until=self._cooldown(name)[0],
            )
            for name, stats in pending
        ]
        for _, stats in pending:
            stats.dirty = False
        try:
            await self._store.write_provider_states(records)
        except BaseException:
            for _, stats in pending:
                stats.dirty = True
            raise

    async def _flush_quietly(self) -> None:
        try:
            await self.flush()
        except Exception:
            logger.exception("could not flush market data state")

    def _schedule_flush(self) -> None:
        if not self._dirty or ("flush",) in self._flights:
            return
        now = self._now()
        due = self._flushed_at is None or (now - self._flushed_at).total_seconds() >= _FLUSH_SECONDS
        if due or len(self._dirty) >= _FLUSH_ROWS:
            task = self._spawn(self._flush_quietly(), "marketdata:flush")
            self._flights[("flush",)] = task
            task.add_done_callback(lambda _done: self._flights.pop(("flush",), None))

    def _cooldown(self, provider_name: str) -> tuple[datetime | None, list[str]]:
        """Latest circuit cool-down among the provider's host groups, with one note per open circuit."""
        provider = next((p for p in self._providers if p.name == provider_name), None)
        if provider is None or self._pacer is None:
            return None, []
        until: datetime | None = None
        notes: list[str] = []
        for snapshot in self._pacer.snapshot():
            if snapshot.group in provider.host_groups and snapshot.cooldown_until is not None:
                until = snapshot.cooldown_until if until is None else max(until, snapshot.cooldown_until)
                notes.append(f"{snapshot.group}: {snapshot.reason.replace('_', ' ')}")
        return until, notes

    async def status(self) -> list[ProviderStatus]:
        out: list[ProviderStatus] = []
        for provider in self._providers:
            stats = self._stats.get(provider.name) or _Stats()
            cooldown_until, notes = self._cooldown(provider.name)
            is_generator = provider.name == SYNTHETIC
            if self.mode == MODE_SYNTHETIC and not is_generator:
                notes.append("not used in synthetic mode")
            elif self.mode == MODE_LIVE and is_generator:
                notes.append("serves synthetic instruments only")
            elif self.mode == MODE_HYBRID and is_generator:
                notes.append("last resort for real symbols")
            if provider.delayed and Capability.QUOTES in provider.capabilities:
                notes.append("delayed quotes")
            out.append(
                ProviderStatus(
                    name=provider.name,
                    enabled=True,
                    capabilities=tuple(sorted(capability.value for capability in provider.capabilities)),
                    ok_count=stats.ok_count,
                    error_count=stats.error_count,
                    last_ok_at=stats.last_ok_at,
                    last_error_at=stats.last_error_at,
                    last_error=stats.last_error,
                    cooldown_until=cooldown_until,
                    requires_key=provider.requires_key,
                    note="; ".join(notes),
                )
            )
        out.extend(
            ProviderStatus(name=name, enabled=False, note=note) for name, note in sorted(self._unavailable.items())
        )
        return out

    def reset_provider(self, name: str) -> None:
        provider = next((p for p in self._providers if p.name == name), None)
        if provider is None:
            if name in self._unavailable:
                return
            raise NotFound("There is no market data source with this name.", code="unknown_provider")
        if self._pacer is not None:
            for group in provider.host_groups:
                self._pacer.reset(group)
        self._stats_for(name).silent_since = None
        # Downloads that failed while the source was cooling down are due again.
        self._bar_retry.clear()

    # ------------------------------------------------------------------ calendars

    def calendar(self, name: str = CALENDAR_XNYS) -> TradingCalendar:
        return self._calendars(name)

    def calendar_for(self, instrument: InstrumentRef) -> TradingCalendar:
        return self._calendars(instrument.calendar)

    # ------------------------------------------------------------------ instruments

    def _remember(self, instrument: InstrumentRef) -> InstrumentRef:
        self._instruments[instrument.symbol] = instrument
        self._by_id[instrument.id] = instrument
        return instrument

    def _is_stale_stand_in(self, instrument: InstrumentRef) -> bool:
        """A row created from the generator for a real symbol, seen again while real sources are in use."""
        return (
            instrument.meta.get("source") == SYNTHETIC
            and not instrument.is_synthetic
            and self.mode != MODE_SYNTHETIC
            and not self._reference_checked.has(instrument.symbol)
        )

    def _new_instrument(self, symbol: str, hit: SearchHit, source: str) -> NewInstrument:
        asset_class = hit.asset_class if hit.asset_class in ASSET_CLASSES else guess_asset_class(symbol)
        if is_synthetic_symbol(symbol):
            asset_class = "synthetic"
        tradable = asset_class != "index"
        shortable = asset_class in ("equity", "etf")
        if asset_class == "synthetic":
            listing = synthetic.listing(symbol)
            calendar = listing.calendar
            tradable = listing.kind != synthetic.KIND_INDEX
            shortable = listing.kind in (synthetic.KIND_STOCK, synthetic.KIND_ETF)
        elif asset_class == "crypto":
            calendar = CALENDAR_24X7
        else:
            calendar = CALENDAR_XNYS
        return NewInstrument(
            symbol=symbol,
            name=" ".join(hit.name.split()),
            exchange=hit.exchange,
            asset_class=asset_class,
            currency=hit.currency or "USD",
            timezone="UTC" if calendar == CALENDAR_24X7 else "America/New_York",
            calendar=calendar,
            tradable=tradable,
            shortable=shortable and tradable,
            meta={"source": source},
        )

    async def _lookup(self, symbol: str) -> _Listing:
        """The listing of a symbol: known here, or asked of the lookup chain. The generator vouches for a
        real symbol only when it is the only source (synthetic mode) or when the real sources could not be
        asked (hybrid mode)."""
        chain = self._chain(Capability.LOOKUP, symbol=symbol)
        real = [provider for provider in chain if provider.name != SYNTHETIC]
        generated = [provider for provider in chain if provider.name == SYNTHETIC]
        if real and symbol in WELL_KNOWN:
            return _Listing(WELL_KNOWN[symbol], BUILT_IN_SOURCE)

        async def call(provider: MarketDataProvider) -> SearchHit | None:
            return await provider.lookup(symbol)

        def found(hit: SearchHit | None) -> bool:
            return hit is not None

        async def ask() -> _Listing:
            # A source may have fallen silent while this request waited for its turn.
            answer = await self._first(Capability.LOOKUP, self._silent_last(real), call, symbol=symbol, usable=found)
            name = "" if answer.provider is None else answer.provider.name
            listing = _Listing(answer.value, name, answer.errors)
            if not listing.errors:
                self._listings.put(symbol, listing, _LISTING_REUSE_TTL)
            return listing

        errors = 0
        if real:
            async with self._discover():
                # Another user may have asked the same meanwhile, or be asking now.
                known = self._listings.get(symbol)
                listing = known if known is not None else await self._single(("lookup", symbol), ask)
            if listing.hit is not None:
                return listing
            errors = listing.errors
        if generated and (not real or errors):
            answer = await self._first(Capability.LOOKUP, generated, call, symbol=symbol, usable=found)
            errors += answer.errors
            if answer.provider is not None:
                return _Listing(answer.value, answer.provider.name, errors)
        return _Listing(None, errors=errors)

    async def _resolve_uncached(self, symbol: str) -> InstrumentRef | None:
        stored = await self._store.get_instrument(symbol)
        if stored is not None:
            if self._is_stale_stand_in(stored):
                refreshed = await self._refresh_reference(stored)
                if refreshed is None:
                    self._unknown.put(symbol, True, _UNKNOWN_SYMBOL_TTL)
                    return None
                stored = refreshed
            return self._remember(stored)
        listing = await self._lookup(symbol)
        if listing.hit is None:
            self._unknown.put(symbol, True, _UNCERTAIN_SYMBOL_TTL if listing.errors else _UNKNOWN_SYMBOL_TTL)
            return None
        created = await self._store.create_instrument(self._new_instrument(symbol, listing.hit, listing.source))
        return self._remember(created)

    async def _refresh_reference(self, instrument: InstrumentRef) -> InstrumentRef | None:
        """Replaces the generator's stand-in reference data once real sources know the symbol; ``None`` in
        live mode when they answered that there is no such instrument."""
        try:
            listing = await self._lookup(instrument.symbol)
        except ServiceUnavailable:
            return instrument
        if listing.hit is None and not listing.errors and self.mode == MODE_LIVE:
            return None
        self._reference_checked.put(instrument.symbol, True, _RETRY_TTL if listing.errors else _UNKNOWN_SYMBOL_TTL)
        if listing.hit is None or listing.source == SYNTHETIC:
            return instrument
        new = self._new_instrument(instrument.symbol, listing.hit, listing.source)
        updated = await self._store.update_instrument(
            instrument.id,
            {
                "name": new.name,
                "exchange": new.exchange,
                "asset_class": new.asset_class,
                "calendar": new.calendar,
                "timezone": new.timezone,
                "tradable": new.tradable,
                "shortable": new.shortable,
                "meta": {**instrument.meta, "source": listing.source},
            },
        )
        return updated or instrument

    @staticmethod
    def _unknown_symbol(symbol: str) -> NotFound:
        return NotFound(f"Unknown symbol {symbol[:40]}", code="unknown_symbol", details={"symbol": symbol[:40]})

    async def resolve(self, symbol: str) -> InstrumentRef:
        try:
            canonical = normalize_symbol(symbol)
        except ValueError:
            raise self._unknown_symbol(symbol.strip()) from None
        await self.ready()
        cached = self._instruments.get(canonical)
        if cached is not None and not self._is_stale_stand_in(cached):
            return cached
        if self._unknown.has(canonical):
            raise self._unknown_symbol(canonical)
        # Shared by the requests of one user only: another one's may be at the end of a long queue.
        key = ("resolve", caller_id_var.get(), canonical)
        instrument = await self._single(key, lambda: self._resolve_uncached(canonical))
        if instrument is None:
            raise self._unknown_symbol(canonical)
        return instrument

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]:
        found, refused = await self._resolve_known(symbols)
        if refused is not None:
            raise refused  # a symbol nobody could ask about is not an unknown one
        return found

    async def _resolve_known(
        self, symbols: Sequence[str]
    ) -> tuple[dict[str, InstrumentRef], ServiceUnavailable | None]:
        """The instruments found, and the refusal when a lookup was not possible right now."""
        await self.ready()
        canonical: dict[str, str] = {}
        for given in symbols:
            try:
                canonical[given] = normalize_symbol(given)
            except ValueError:
                continue
        missing = {name for name in canonical.values() if name not in self._instruments}
        if len(missing) > 1:
            for stored in (await self._store.get_instruments(missing)).values():
                if not self._is_stale_stand_in(stored):
                    self._remember(stored)
        found: dict[str, InstrumentRef] = {}
        refused: ServiceUnavailable | None = None

        async def one(given: str) -> None:
            nonlocal refused
            try:
                found[given.strip().upper()] = await self.resolve(given)
            except NotFound:
                return
            except ServiceUnavailable as exc:
                refused = exc

        await asyncio.gather(*(one(given) for given in canonical))
        # In the order asked for: the lookups finish in any order, and batches are built from this.
        names = [given.strip().upper() for given in canonical]
        return {name: found[name] for name in names if name in found}, refused

    async def instruments_by_id(self, ids: Iterable[int]) -> dict[int, InstrumentRef]:
        wanted = set(ids)
        found = {key: self._by_id[key] for key in wanted if key in self._by_id}
        missing = wanted - found.keys()
        if missing:
            for key, stored in (await self._store.instruments_by_id(missing)).items():
                found[key] = stored
                if stored.exchange != INTERNAL_EXCHANGE and not self._is_stale_stand_in(stored):
                    self._remember(stored)
        return found

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        needle = " ".join(query.split())[:_MAX_QUERY]
        if not needle or limit <= 0:
            return []
        await self.ready()
        try:
            exact: str | None = normalize_symbol(needle)
        except ValueError:
            exact = None
        local = await self._store.search_instruments(needle, spelling=exact, limit=limit)
        hits: dict[str, SearchHit] = {
            ref.symbol: SearchHit(
                symbol=ref.symbol,
                name=ref.name,
                exchange=ref.exchange,
                asset_class=ref.asset_class,
                currency=ref.currency,
                known=True,
            )
            for ref in local
            if not self._unknown.has(ref.symbol)
        }
        # A full page of similar names must not hide the instrument whose ticker was typed.
        if len(hits) < limit or (exact is not None and exact not in hits):
            key = (needle.upper(), limit)
            remote = self._search_cache.get(key)
            if remote is None:
                flight = ("search", caller_id_var.get(), *key)  # see :meth:`resolve`
                remote = await self._single(flight, lambda: self._remote_search(needle, limit))
            for hit in remote:
                hits.setdefault(hit.symbol, hit)
        upper = needle.upper()

        def rank(hit: SearchHit) -> int:
            if hit.symbol in (upper, exact):
                return 0
            return 1 if hit.symbol.startswith(upper) else 2

        return sorted(hits.values(), key=rank)[:limit]

    async def _remote_search(self, needle: str, limit: int) -> list[SearchHit]:
        mode = self.mode
        chain = self._chain(Capability.SEARCH)
        real = [provider for provider in chain if provider.name != SYNTHETIC]

        async def call(provider: MarketDataProvider) -> list[SearchHit]:
            return await provider.search(needle, limit=limit)

        answer: _Answer[list[SearchHit]] = _Answer(None, None)
        refused = False
        if real:
            try:
                async with self._discover():
                    answer = await self._first(
                        Capability.SEARCH, self._silent_last(real), call, scope=needle.upper(), usable=bool
                    )
            except ServiceUnavailable:
                refused = True
        found = list(answer.value or [])
        generator = self._synthetic
        if generator is not None and Capability.SEARCH in generator.capabilities:
            outcome = await self._invoke(generator, Capability.SEARCH, lambda: generator.search(needle, limit=limit))
            # Outside synthetic mode the generator only contributes its own instruments, plus stand-ins
            # in hybrid mode when no real source could be asked.
            stand_ins = self.mode == MODE_SYNTHETIC or (self.mode == MODE_HYBRID and not found and answer.errors > 0)
            found.extend(hit for hit in outcome.value or [] if stand_ins or hit.asset_class == "synthetic")
        cleaned: dict[str, SearchHit] = {}
        for hit in found:
            try:
                symbol = normalize_symbol(hit.symbol)
            except ValueError:
                continue
            cleaned.setdefault(symbol, replace(hit, symbol=symbol, name=" ".join(hit.name.split())[:200]))
        known = await self._store.get_instruments(cleaned) if cleaned else {}
        result = [
            replace(hit, known=True, name=known[hit.symbol].name or hit.name) if hit.symbol in known else hit
            for hit in cleaned.values()
        ][:limit]
        if answer.provider is not None:
            result = await self._with_english_names(answer.provider, result)
        if not refused and self.mode == mode:  # hits of the other kind of prices are not kept
            self._search_cache.put((needle.upper(), limit), result, _SEARCH_TTL)
        return result

    async def _with_english_names(self, provider: MarketDataProvider, hits: list[SearchHit]) -> list[SearchHit]:
        """Replaces names in another script by the English ones, with one request to the source of the hits.
        Without an answer the source's own names stay."""
        foreign = [hit.symbol for hit in hits if not is_latin_text(hit.name)][: provider.max_quote_batch]
        if not foreign:
            return hits
        outcome = await self._invoke(provider, Capability.LOOKUP, lambda: provider.listings(foreign))
        listings = outcome.value or {}
        return [
            replace(hit, name=listing.name, asset_class=listing.asset_class)
            if hit.symbol in foreign and (listing := listings.get(hit.symbol)) is not None and listing.name
            else hit
            for hit in hits
        ]

    async def seed_universe(self) -> int:
        """Stores the listings of every source that publishes one (existing rows are left untouched).
        Returns the number of listings read."""
        await self.ready()
        listings: dict[str, NewInstrument] = {}
        for provider in self._providers:
            if Capability.UNIVERSE not in provider.capabilities:
                continue
            if provider.name != SYNTHETIC and self.mode == MODE_SYNTHETIC:
                continue
            outcome = await self._invoke(provider, Capability.UNIVERSE, provider.universe)
            for hit in outcome.value or []:
                try:
                    symbol = normalize_symbol(hit.symbol)
                except ValueError:
                    continue
                if provider.name == SYNTHETIC and not is_synthetic_symbol(symbol):
                    continue
                listings.setdefault(symbol, self._new_instrument(symbol, hit, provider.name))
        await self._store.create_instruments(list(listings.values()))
        return len(listings)

    async def _seed_quietly(self) -> None:
        try:
            count = await self.seed_universe()
            logger.info("market data universe: %d listings read", count)
        except Exception:
            logger.exception("could not seed the instrument table")

    # ------------------------------------------------------------------ daily bars

    async def _series_of(self, instrument: InstrumentRef, *, reload: bool = False) -> SeriesCoverage | None:
        if reload:
            self._series[instrument.id] = await self._store.get_series(instrument.id)
        elif instrument.id not in self._series:
            stored = await self._store.get_series(instrument.id)
            # A download may have ended while the database was read: its series is the newer one.
            return self._series.setdefault(instrument.id, stored)
        return self._series[instrument.id]

    def _actions_changed(self, instrument: InstrumentRef, *, splits: bool) -> None:
        """Forgets what was derived from the corporate actions known so far, and with new ``splits`` also which previous
        closes were taken although they do not follow from the last price."""
        self._splits_version += 1
        self._uncarried.pop(instrument.id, None)
        self._prev_close.pop(instrument.symbol, None)
        if splits:
            self._odd_closes.pop(instrument.symbol, None)

    def _series_changed(self, instrument: InstrumentRef, series: SeriesCoverage | None) -> None:
        self._series[instrument.id] = series
        self._newest.discard(instrument.id)
        self._prev_close.pop(instrument.symbol, None)
        quote = self._quotes.get(instrument.symbol)
        if quote is not None and self._is_misplaced(instrument, quote, series):
            del self._quotes[instrument.symbol]
            self._dirty.pop(instrument.id, None)

    def _backfill_start(self, last: date) -> date:
        years = max(1, self._settings.market_backfill_years)
        return date(last.year - years, last.month, min(last.day, 28))

    def _bar_chain(self, instrument: InstrumentRef, *, generated: bool | None = None) -> list[MarketDataProvider]:
        """History sources on a storable basis; ``generated`` restricts them to the generator or to
        real sources."""
        return [
            provider
            for provider in self._chain(Capability.DAILY_BARS, instrument)
            if provider.bar_basis != BASIS_TOTAL and (generated is None or (provider.name == SYNTHETIC) == generated)
        ]

    def _plan(
        self, instrument: InstrumentRef, series: SeriesCoverage | None, last: date, want_start: date | None
    ) -> str | None:
        """The next maintenance step of the instrument's daily series, or ``None`` when it is current
        (or the step was tried recently)."""
        steps: list[str] = []
        if series is None or series.coverage_end is None:
            steps.append(_STEP_FULL)
        else:
            generated = series.source == SYNTHETIC
            wants_generated = self._wants_synthetic(instrument)
            if wants_generated and not generated:
                steps.append(_STEP_FULL)
            else:
                if generated and not wants_generated:
                    steps.append(_STEP_UPGRADE)
                if series.coverage_end < (last if generated else self._last_final(instrument, last)):
                    steps.append(_STEP_INCREMENTAL)
                elif (
                    want_start is not None and series.coverage_start is not None and want_start < series.coverage_start
                ):
                    steps.append(_STEP_EXTEND)
        return next((step for step in steps if not self._bar_retry.has((instrument.id, step))), None)

    def _last_final(self, instrument: InstrumentRef, last: date) -> date:
        """The last session up to ``last`` whose bar real sources can have: right after a close they are not asked."""
        final = self.calendar_for(instrument).last_completed_session(self._now() - self._settles_after(instrument))
        return last if final is None else min(last, final)

    @staticmethod
    def _settles_after(instrument: InstrumentRef) -> timedelta:
        """How long after the end of a session real sources can tell its closing price."""
        return timedelta(0) if instrument.is_24x7 else SETTLED_AFTER

    async def _ensure_daily(self, instrument: InstrumentRef, last: date, want_start: date | None) -> None:
        # A step changes the series or marks itself as tried, so the plan converges; several steps can
        # be due in a row (for example a re-download followed by an extension).
        for _ in range(3):
            series = await self._series_of(instrument)
            if self._plan(instrument, series, last, want_start) is None:
                return
            version = self._splits_version
            await self._single(("bars", instrument.id), lambda: self._maintain(instrument, last, want_start))
            if version != self._splits_version:  # they may have been noted after the bars had been compared with them
                await self._check_basis(instrument)

    async def _maintain(self, instrument: InstrumentRef, last: date, want_start: date | None) -> None:
        series = await self._series_of(instrument, reload=True)
        step = self._plan(instrument, series, last, want_start)
        if step == _STEP_FULL:
            await self._download(instrument, last, want_start, upgrade=False)
        elif step == _STEP_UPGRADE:
            await self._download(instrument, last, want_start, upgrade=True)
        elif step == _STEP_INCREMENTAL and series is not None:
            await self._refresh_incremental(instrument, series, last)
        elif step == _STEP_EXTEND and series is not None and want_start is not None:
            await self._extend_back(instrument, series, want_start)

    async def _fetch_daily(
        self,
        instrument: InstrumentRef,
        chain: Sequence[MarketDataProvider],
        start: date,
        end: date,
        priority: str,
        *,
        newest_first: bool = False,
    ) -> _Answer[BarData]:
        async def call(provider: MarketDataProvider) -> BarData:
            if newest_first:
                await self._load_newest(instrument, provider, start, end)
            raw = await provider.daily_bars(instrument, start, end, priority=priority)
            bars = clean_bars(raw, symbol=instrument.symbol, source=provider.name, first=start, last=end)
            if provider.bar_basis == BASIS_RAW and not bars.is_empty:
                bars = adjust_for_splits(bars, await self._known_splits(instrument, cast(date, bars.last_date)))
            return bars

        return await self._first(
            Capability.DAILY_BARS,
            chain,
            call,
            symbol=instrument.symbol,
            scope=start,
            usable=lambda bars: not bars.is_empty,
        )

    async def _load_newest(
        self, instrument: InstrumentRef, provider: MarketDataProvider, start: date, end: date
    ) -> None:
        """Shows charts the newest bars before the older history is downloaded: as they came, then with their
        splits checked. They stay in memory; what is stored and served to everybody else is the whole series."""

        def priority() -> str:
            return PRIORITY_INTERACTIVE if self._charted.has(instrument.id) else PRIORITY_BACKFILL

        # A chart that joins while a request of these steps waits for its turn makes that one urgent, too.
        token = urgency_var.set(priority)
        try:
            await self._newest_steps(instrument, provider, start, end, priority)
        finally:
            urgency_var.reset(token)

    async def _newest_steps(
        self,
        instrument: InstrumentRef,
        provider: MarketDataProvider,
        start: date,
        end: date,
        priority: Callable[[], str],
    ) -> None:
        raw = await provider.newest_bars(instrument, start, end, priority=priority())
        if raw is None:
            return
        page = clean_bars(raw, symbol=instrument.symbol, source=provider.name, first=start, last=end)
        if page.is_empty:
            return
        if provider.bar_basis == BASIS_RAW and instrument.asset_class != "index":
            self._show_newest(instrument, ChartBars(page, preliminary=True))
            splits = await self._splits_within(instrument, page, priority())
            if splits is None:
                return  # the whole series asks once more and decides
            page = adjust_for_splits(page, splits)
        self._show_newest(instrument, ChartBars(page))

    def _show_newest(self, instrument: InstrumentRef, newest: ChartBars) -> None:
        self._newest.put(instrument.id, newest, _BAR_RETRY_TTL)
        arrival = self._newest_arrivals.pop(instrument.id, None)
        if arrival is not None:
            arrival.set()

    async def _splits_within(
        self, instrument: InstrumentRef, page: BarData, priority: str
    ) -> Sequence[ActionData] | None:
        """The effective splits since the first bar of ``page``; ``None`` when no source could tell."""
        first, last = cast(date, page.first_date), cast(date, page.last_date)
        checked = self._history_mark(instrument, _SPLIT_HISTORY)[1]
        if checked is not None and checked >= self._close_of(instrument, last):
            return await self._effective_splits(instrument)
        today = self._local_today(instrument)
        answer = await self._first(
            Capability.SPLITS,
            [item for item in self._chain(Capability.SPLITS, instrument) if item.complete_split_history],
            lambda provider: provider.splits(instrument, first, today, priority=priority),
            symbol=instrument.symbol,
            scope="newest",
        )
        return answer.value

    async def _known_splits(self, instrument: InstrumentRef, through: date) -> list[ActionData]:
        """Effective splits for adjusting as-traded bars up to the session ``through``.

        Refuses to guess: the split history must have been read after that session closed, otherwise the
        first bar after an unnoticed split would look like a crash. The source of the bars then counts as
        unavailable.
        """
        if instrument.asset_class == "index":
            return []
        needed = self._close_of(instrument, through)
        await self._refresh_actions(instrument, splits_since=needed)
        source, checked = self._history_mark(instrument, _SPLIT_HISTORY)
        if checked is None or checked < needed or source == SYNTHETIC:
            raise UnavailableError("split history is unavailable; as-traded bars cannot be adjusted")
        return await self._effective_splits(instrument)

    def _close_of(self, instrument: InstrumentRef, day: date) -> datetime:
        session = self.calendar_for(instrument).session(day)
        return day_start(day) if session is None else session.close

    async def _effective_splits(self, instrument: InstrumentRef) -> list[ActionData]:
        return await self._store.read_actions(
            instrument.id, instrument.symbol, end=self._local_today(instrument), kinds=("split",), synthetic=False
        )

    async def _uncarried_splits(self, instrument: InstrumentRef, series: SeriesCoverage) -> list[ActionData]:
        """The effective splits that the stored bars do not carry. A series is stored on the basis of the day of its
        download, and nobody downloads it again on an ex-date for that reason alone."""
        today = self._local_today(instrument)
        if series.refreshed_at is None or series.source == SYNTHETIC:
            return []
        carried = series.refreshed_at.astimezone(self.calendar_for(instrument).tz).date()
        if carried >= today:
            return []
        known = self._uncarried.get(instrument.id)
        if known is None or known[:2] != (today, series.refreshed_at):
            version = self._splits_version
            splits = [split for split in await self._effective_splits(instrument) if split.ex_date > carried]
            known = (today, series.refreshed_at, splits)
            if version == self._splits_version:  # else another one may have been noted while these were read
                self._uncarried[instrument.id] = known
        return known[2]

    def _is_as_traded(self, series: SeriesCoverage) -> bool:
        """Whether the bars came as traded and were adjusted here for the splits known then."""
        return any(item.name == series.source and item.bar_basis == BASIS_RAW for item in self._providers)

    async def _forget_splits(self, instrument: InstrumentRef, splits: Sequence[ActionData]) -> None:
        """Removes announced splits that do not take place, and the bars when they were adjusted for one of them."""
        first = min(split.ex_date for split in splits)
        days = ", ".join(split.ex_date.isoformat() for split in splits)
        logger.warning("%s no longer lists the split of %s on %s", splits[0].source, instrument.symbol, days)
        await self._store.delete_actions(instrument.id, splits)
        series = await self._series_of(instrument)
        if series is None or series.refreshed_at is None or not self._is_as_traded(series):
            return
        if series.refreshed_at.astimezone(self.calendar_for(instrument).tz).date() >= first:
            await self._store.delete_bars(instrument.id)
            self._series_changed(instrument, None)

    async def _forget_dividends(
        self, instrument: InstrumentRef, source: str, listed: Sequence[ActionData], *, after: date, until: date
    ) -> None:
        """Removes dividends of ``source`` that are still ahead and that it does not list any more: put off or given up.
        They would be paid as well as those that take their place."""
        ahead = await self._store.read_actions(
            instrument.id, instrument.symbol, start=after + timedelta(days=1), end=until, kinds=("dividend",)
        )
        dates = {dividend.ex_date for dividend in listed}
        gone = [dividend for dividend in ahead if dividend.source == source and dividend.ex_date not in dates]
        if gone:
            days = ", ".join(dividend.ex_date.isoformat() for dividend in gone)
            logger.warning("%s no longer lists the dividend of %s on %s", source, instrument.symbol, days)
            await self._store.delete_actions(instrument.id, gone)

    async def _add_actions(
        self, instrument: InstrumentRef, actions: Sequence[ActionData], unheard: Collection[date] = ()
    ) -> None:
        """Stores corporate actions, among them the splits of the ex-dates ``unheard``, which nobody knew here. From this
        moment on the bars that are given out carry those that have taken effect, unless they have done so before."""
        today = self._local_today(instrument)
        if unheard:  # what the bars have carried so far
            await self._check_basis(instrument, also=[action for action in actions if action.kind == "split"])
        await self._store.add_splits(
            instrument.id,
            actions,
            {day for day in unheard if day <= today},
            as_traded={item.name for item in self._providers if item.bar_basis == BASIS_RAW},
            now=self._now(),
            tz=self.calendar_for(instrument).tz,
        )
        self._actions_changed(instrument, splits=any(action.kind == "split" for action in actions))
        if unheard:  # bars that were downloaded meanwhile are thought to carry them
            await self._check_basis(instrument)

    async def _outdate(self, instrument: InstrumentRef, series: SeriesCoverage | None, ex_date: date) -> None:
        """Notes that the bars of ``series`` do not carry the split of ``ex_date`` although they were refreshed since
        then: nobody knew of it. Whoever reads them gets them adjusted from now on."""
        before = self._just_before(instrument, ex_date)
        if series is None or series.refreshed_at is None or series.source == SYNTHETIC:
            return
        if series.refreshed_at > before:
            await self._redate(instrument, series.refreshed_at, before)

    async def _redate(
        self, instrument: InstrumentRef, seen: datetime, refreshed_at: datetime, *, ratio: float = 1.0
    ) -> None:
        tz = self.calendar_for(instrument).tz
        updated = await self._store.redate_series(
            instrument.id, seen=seen, refreshed_at=refreshed_at, ratio=ratio, now=self._now(), tz=tz
        )
        if updated is not None:
            self._series_changed(instrument, updated)

    async def _check_basis(
        self, instrument: InstrumentRef, quote: QuoteData | None = None, *, also: Sequence[ActionData] = ()
    ) -> bool:
        """Compares the stored bars with the price that is known of their last day, or with ``quote``, whether they
        carry the splits up to the day of their download, as is presumed, ``also`` those that are about to be stored.
        ``True`` when they did not: they do now."""
        series = await self._series_of(instrument)
        if series is None or series.refreshed_at is None or series.source == SYNTHETIC or self._is_as_traded(series):
            return False
        if ("bars", instrument.id) in self._flights:
            return False  # a download is about to change them
        last = await self._store.read_bars(instrument.id, instrument.symbol, limit=1)
        splits = await self._splits_since(instrument, last.last_date, also=also)
        refreshed = series.refreshed_at.astimezone(self.calendar_for(instrument).tz).date()
        expected, effective = (
            sum(split.ex_date <= day for split in splits) for day in (refreshed, self._local_today(instrument))
        )
        carried = _carried(last, splits, self._price_known_of(instrument, last.last_date, splits, quote))
        if carried is None or carried == expected or (carried < expected and quote is not None):
            return False  # a quote that nobody has checked yet may itself be per new share too early
        as_of = self._now() if carried >= effective else self._just_before(instrument, splits[carried].ex_date)
        too_early = math.prod(split.value for split in splits[effective:carried])
        await self._redate(instrument, series.refreshed_at, as_of, ratio=too_early)
        return True

    def _just_before(self, instrument: InstrumentRef, day: date) -> datetime:
        tz = self.calendar_for(instrument).tz
        return datetime(day.year, day.month, day.day, tzinfo=tz) - timedelta(microseconds=1)

    async def _read_series(
        self,
        instrument: InstrumentRef,
        series: SeriesCoverage,
        *,
        start: date | None = None,
        end: date | None = None,
        limit: int | None = None,
    ) -> BarData:
        """The stored bars on the basis of today: they carry exactly the splits that are effective."""
        while True:
            splits = await self._uncarried_splits(instrument, series)
            bars = await self._store.read_bars(
                instrument.id, instrument.symbol, start=start, end=end, limit=limit, source=series.source
            )
            if not splits:
                return bars
            present = await self._store.get_series(instrument.id)
            if present is None or present.refreshed_at == series.refreshed_at:
                return adjust_for_splits(bars, splits)
            series = present  # downloaded again meanwhile: the bars may carry the splits already

    async def _store_series(
        self,
        instrument: InstrumentRef,
        provider: MarketDataProvider,
        bars: BarData,
        start: date,
        last: date,
        *,
        splits: Sequence[ActionData] = (),
    ) -> None:
        current = await self._series_of(instrument)
        same_kind = current is not None and (current.source == SYNTHETIC) == (provider.name == SYNTHETIC)
        refreshed_at = self._now()
        if provider.name != SYNTHETIC and provider.bar_basis != BASIS_RAW:
            today, since = (
                self._local_today(instrument),
                await self._splits_since(instrument, bars.last_date, also=splits),
            )
            effective = sum(split.ex_date <= today for split in since)
            price = self._price_known_of(instrument, bars.last_date, since)
            carried = _carried(bars, since, price)
            if carried is not None:
                bars = before_splits(bars, since[effective:carried])
                if carried < effective:
                    refreshed_at = self._just_before(instrument, since[carried].ex_date)
            elif price is not None:
                self._ask_soon(instrument)  # adjusted for a split that nobody has told of yet?
                ratio = simple_split(price.price, float(bars.close[-1])) if price.exact else None
                if ratio is not None and not self._follows_from(instrument, bars):
                    # The first price per new share is to tell of it, so they are not to go with that one yet.
                    bars = before_splits(bars, [ActionData(instrument.symbol, today + _DAY, "split", ratio)])
                    refreshed_at = self._just_before(instrument, today)
        coverage = SeriesCoverage(
            instrument_id=instrument.id,
            source=provider.name,
            coverage_start=start,
            coverage_end=bars.last_date,
            refreshed_at=refreshed_at,
            # Adjusting as-traded bars may just have refreshed the actions.
            actions_checked_at=current.actions_checked_at if current is not None and same_kind else None,
        )
        tz = self.calendar_for(instrument).tz
        await self._store.replace_series(coverage, bars, actions=splits, now=self._now(), tz=tz)
        self._series_changed(instrument, coverage)
        self._bars_answered[instrument.id] = self._now()
        due = last if provider.name == SYNTHETIC else self._last_final(instrument, last)
        if bars.last_date is not None and bars.last_date < due:
            self._bar_retry.put((instrument.id, _STEP_INCREMENTAL), True, _BAR_RETRY_TTL)
        if provider.name == SYNTHETIC and not self._wants_synthetic(instrument):
            self._bar_retry.put((instrument.id, _STEP_UPGRADE), True, _BAR_RETRY_TTL)

    def _follows_from(self, instrument: InstrumentRef, bars: BarData) -> bool:
        """Whether the price that is known of the last of ``bars`` came with the close of the one before it. Where it is
        far from the last one, that is then not the final one yet, and all are on the basis of the price."""
        quote = self._quotes.get(instrument.symbol)
        if quote is None or quote.prev_close is None or len(bars) < 2:
            return False
        return _KnownPrice(float(bars.close[-2]), epoch_to_date(int(bars.ts[-2])), True).fits(quote.prev_close)

    async def _splits_since(
        self, instrument: InstrumentRef, day: date | None, *, also: Iterable[ActionData] = ()
    ) -> list[ActionData]:
        """The splits after ``day`` in their order, also those that are still ahead."""
        if day is None:
            return []
        end = self._local_today(instrument) + _SPLIT_ANNOUNCED
        stored = await self._store.read_actions(
            instrument.id, instrument.symbol, start=day + _DAY, end=end, kinds=("split",), synthetic=False
        )
        by_day = {split.ex_date: split for split in [*also, *stored] if split.ex_date > day}
        return [by_day[ex_date] for ex_date in sorted(by_day)]

    def _price_known_of(
        self, instrument: InstrumentRef, day: date | None, splits: Sequence[ActionData], quote: QuoteData | None = None
    ) -> _KnownPrice | None:
        """The price of ``day`` per share of that day, as ``quote`` or the last known one shows it (``exact`` when that is
        the close) or names it for the previous close. ``splits`` are those after ``day``."""
        calendar = self.calendar_for(instrument)
        quote = quote or self._quotes.get(instrument.symbol)
        if day is None or quote is None or quote.source == SYNTHETIC:
            return None
        made = quote.ts.astimezone(calendar.tz).date()
        if made == day:
            return _KnownPrice(quote.price, day, self._tells_close(instrument, quote))
        if quote.prev_close is None or calendar.previous_session(made) != day:
            return None
        ratio = math.prod(split.value for split in splits if split.ex_date <= made)
        return _KnownPrice(quote.prev_close * ratio, day, False)

    async def _download(
        self,
        instrument: InstrumentRef,
        last: date,
        want_start: date | None,
        *,
        upgrade: bool,
    ) -> None:
        """First-use backfill, or (``upgrade``) the replacement of generated stand-in bars by real ones."""
        wanted = last
        if not self._wants_synthetic(instrument):
            last = self._last_final(instrument, last)  # what sources show right after a close is not the closing price
        start = self._backfill_start(last)
        if want_start is not None and want_start < start:
            start = want_start
        chain = self._bar_chain(instrument, generated=False if upgrade else None)
        answer = await self._fetch_daily(instrument, chain, start, last, PRIORITY_BACKFILL, newest_first=not upgrade)
        if answer.provider is not None and answer.value is not None:
            await self._store_series(instrument, answer.provider, answer.value, start, last)
            return
        # The first bar of a new listing may be the one that is not final yet.
        retry = _BAR_RETRY_TTL if answer.errors or last < wanted else _BAR_RETRY_SLOW_TTL
        self._bar_retry.put((instrument.id, _STEP_UPGRADE if upgrade else _STEP_FULL), True, retry)
        if upgrade and self.mode == MODE_LIVE:
            # Live mode never serves generated data for a real instrument.
            await self._store.delete_bars(instrument.id)
            self._series_changed(instrument, None)
            self._bar_retry.put((instrument.id, _STEP_FULL), True, retry)

    async def _refresh_incremental(self, instrument: InstrumentRef, series: SeriesCoverage, last: date) -> None:
        """Fetches the sessions since the last stored bar together with the ten before them and
        compares the overlap: equal → append; rewritten by a common ratio → a split; else → re-download."""
        end = cast(date, series.coverage_end)
        calendar = self.calendar_for(instrument)
        overlap_start = calendar.add_sessions(end, -(OVERLAP_SESSIONS - 1))
        generated = series.source == SYNTHETIC
        last = last if generated else self._last_final(instrument, last)
        chain = sorted(self._bar_chain(instrument, generated=generated), key=lambda p: p.name != series.source)
        answer = await self._fetch_daily(instrument, chain, overlap_start, last, PRIORITY_POLLING)
        provider, fresh = answer.provider, answer.value
        seen = self._bars_answered.get(instrument.id, series.refreshed_at)
        if provider is not None or not answer.errors:
            self._bars_answered[instrument.id] = self._now()
        if provider is None or fresh is None:
            self._bar_retry.put((instrument.id, _STEP_INCREMENTAL), True, _BAR_RETRY_TTL)
            return
        series = await self._series_of(instrument) or series  # the splits may have been asked for along the way
        stored = await self._store.read_bars(instrument.id, instrument.symbol, start=overlap_start, end=end)
        check = compare_overlap(stored, fresh)
        reported: list[ActionData] = []
        if check.verdict == VERDICT_SPLIT:
            reported = await self._reported_splits(instrument, check, last)
            if not reported:
                ex_date = check.ex_date or self._first_new_session(instrument, fresh, check.ratio, end, seen)
                reported = [ActionData(instrument.symbol, ex_date, "split", check.ratio, _INFERRED)]
        # Some sources rewrite their history days before the ex-date. It is stored as it is until then.
        ahead = [split for split in reported if split.ex_date > self._local_today(instrument)]
        if ahead and len(ahead) == len(reported):
            fresh = before_splits(fresh, ahead)
            check = compare_overlap(stored, fresh)
            # Where only the history tells of a split that is to come, the first price per new share tells the day.
            reported = [split for split in reported if split.source != _INFERRED]
            for split in reported:
                await self._announce_split(split)
        new = fresh.window(start=end + _DAY)
        if check.verdict == VERDICT_CONSISTENT:
            if new.is_empty and last > end:
                # The source has not published the session yet (or the instrument stopped trading).
                gap = len(calendar.sessions_between(end + _DAY, last))
                retry = _BAR_RETRY_TTL if gap <= _LATE_SESSIONS else _BAR_RETRY_SLOW_TTL
                self._bar_retry.put((instrument.id, _STEP_INCREMENTAL), True, retry)
                return
            # Others rewrite it late: the bars before the ex-date stay on the basis they were stored on.
            uncarried = await self._uncarried_splits(instrument, series)
            if uncarried and provider.bar_basis == BASIS_RAW:
                fresh = before_splits(fresh, uncarried)  # as-traded bars came adjusted for them
            # Its own source renews the last stored bar: late trades and corrections came after it was stored.
            renewed = end if provider.name == series.source else end + _DAY
            await self._store.upsert_bars(instrument.id, fresh.window(start=renewed))
            if new.is_empty:
                self._series_changed(instrument, series)
                return
            refreshed_at = series.refreshed_at if uncarried else self._now()
            updated = await self._store.set_series(instrument.id, coverage_end=new.last_date, refreshed_at=refreshed_at)
            self._series_changed(instrument, updated)
            if new.last_date is not None and new.last_date < last:
                self._bar_retry.put((instrument.id, _STEP_INCREMENTAL), True, _BAR_RETRY_TTL)
            return

        start = series.coverage_start or self._backfill_start(last)
        full = await self._fetch_daily(instrument, [provider], start, last, PRIORITY_BACKFILL)
        if full.provider is None or full.value is None:
            self._bar_retry.put((instrument.id, _STEP_INCREMENTAL), True, _BAR_RETRY_TTL)
            return
        if check.verdict != VERDICT_SPLIT:
            logger.warning(
                "stored bars of %s disagree with %s (%s); the series was downloaded again",
                instrument.symbol,
                provider.name,
                check.verdict,
            )
        await self._store_series(instrument, provider, before_splits(full.value, ahead), start, last, splits=reported)
        for split in reported:
            await self._announce_split(split)

    async def _renew_last_bar(self, instrument: InstrumentRef) -> None:
        """Compares the last stored bars with their source once more, because a price does not follow from the last
        close. That may have been corrected since it was stored, or not have been the final one, and a history that was
        rewritten in the meantime tells of a split."""
        series = await self._series_of(instrument, reload=True)
        if series is None or series.source == SYNTHETIC or series.coverage_end is None:
            return
        if not await self._uncarried_splits(instrument, series):  # else somebody has just told of a split
            await self._refresh_incremental(instrument, series, series.coverage_end)

    def _first_new_session(
        self, instrument: InstrumentRef, fresh: BarData, ratio: float, stored_until: date, seen: datetime | None
    ) -> date:
        """The ex-date of a split that nobody tells, by a history that was rewritten for it since the bars were stored:
        the day of the first price whose previous close did not follow from the last one, else the session after the
        latest one with a price per old share, or after which the history was ``seen`` as it had been."""
        calendar = self.calendar_for(instrument)
        unexplained = self._unexplained.get(instrument.symbol)
        if unexplained is not None and unexplained[0] > stored_until:
            return calendar.session_on_or_after(unexplained[0])
        if seen is not None and (over := calendar.last_completed_session(seen)) is not None:
            stored_until = max(stored_until, over)
        last = self._quotes.get(instrument.symbol)
        if last is not None and last.source != SYNTHETIC:
            day = last.ts.astimezone(calendar.tz).date()
            now = fresh.window(day, day)
            if day > stored_until and not now.is_empty:
                change = math.log(last.price / float(now.close[-1]))
                if abs(change - math.log(ratio)) < abs(change):
                    stored_until = day
        return calendar.next_session(stored_until)

    async def _reported_splits(self, instrument: InstrumentRef, check: OverlapCheck, last: date) -> list[ActionData]:
        """The latest reported splits that explain what was measured, with their true ex-dates; empty
        when no source reports them.

        The history may have been rewritten for a split of the running session, or of one of the next days,
        whose bar does not exist yet. An older split of the same ratio is no explanation: the stored bars carry it.
        """
        today = self._local_today(instrument)
        midnight = datetime(today.year, today.month, today.day, tzinfo=self.calendar_for(instrument).tz)
        await self._refresh_actions(instrument, splits_since=max(self._close_of(instrument, last), midnight))
        reported = await self._store.read_actions(
            instrument.id,
            instrument.symbol,
            start=cast(date, check.last_old) + _DAY,
            end=check.ex_date or today + _SPLIT_ANNOUNCED,
            kinds=("split",),
            synthetic=False,
        )
        for candidates in ([split for split in reported if split.ex_date <= today], reported):
            for index in range(len(candidates)):
                if abs(math.prod(split.value for split in candidates[index:]) / check.ratio - 1.0) <= MIN_SPLIT_CHANGE:
                    return candidates[index:]
        return []

    async def _extend_back(self, instrument: InstrumentRef, series: SeriesCoverage, want_start: date) -> None:
        """Fetches history older than the stored coverage (a caller asked for an earlier start).

        A series that was extended before gets all there is, so ever earlier starts cost one more download.
        """
        since = cast(date, series.coverage_start)
        until, joint = since - _DAY, self.calendar_for(instrument).add_sessions(since, OVERLAP_SESSIONS - 1)
        if until < self._backfill_start(cast(date, series.coverage_end)) - _DAY:
            want_start = _HISTORY_FLOOR
        generated = series.source == SYNTHETIC
        chain = sorted(self._bar_chain(instrument, generated=generated), key=lambda p: p.name != series.source)

        async def call(provider: MarketDataProvider) -> BarData:
            raw = await provider.daily_bars(instrument, want_start, joint, priority=PRIORITY_BACKFILL)
            bars = clean_bars(raw, symbol=instrument.symbol, source=provider.name, first=want_start, last=joint)
            if provider.bar_basis == BASIS_RAW and not bars.is_empty:
                bars = adjust_for_splits(bars, await self._known_splits(instrument, cast(date, bars.last_date)))
            return bars

        # An empty answer is an answer: the source has no older history. The dividends of these years are asked for
        # when somebody wants to know them (:meth:`_dividends_from`).
        answer = await self._first(Capability.DAILY_BARS, chain, call, symbol=instrument.symbol, scope=want_start)
        if answer.provider is None or answer.value is None:
            retry = _BAR_RETRY_TTL if answer.errors else _BAR_RETRY_SLOW_TTL
            self._bar_retry.put((instrument.id, _STEP_EXTEND), True, retry)
            return
        older = answer.value.window(end=until)
        if not older.is_empty:
            stored = await self._store.read_bars(instrument.id, instrument.symbol, start=since, end=joint)
            check = compare_overlap(stored, answer.value)
            if check.verdict == VERDICT_SPLIT and check.ex_date is None:
                older = before_splits(older, [ActionData(instrument.symbol, since, "split", check.ratio)])
            elif check.verdict != VERDICT_CONSISTENT:
                older = before_splits(older, await self._uncarried_splits(instrument, series))
            await self._store.upsert_bars(instrument.id, older)
        updated = await self._store.set_series(instrument.id, coverage_start=want_start)
        self._series_changed(instrument, updated)

    async def _announce_split(self, split: ActionData) -> bool:
        """Tells the listeners of ``split``, once. Returns when all of them have dealt with it, whoever told them.
        ``False`` when one of them could not: then they are told again with the next price of the instrument, which
        waits for them, but not longer than for word of a split."""
        told = replace(split, source="")
        if self._announced.has(told):  # on its ex-date, before the history was rewritten for it
            return True
        return await self._single(("split", told), lambda: self._tell_listeners(split))

    async def _tell_listeners(self, split: ActionData) -> bool:
        told = replace(split, source="")
        if told not in self._untold:
            logger.warning(
                "split detected for %s: %g new shares per old share, ex-date %s",
                split.symbol,
                split.value,
                split.ex_date.isoformat(),
            )
        failed = False
        for listener in list(self._split_listeners):
            try:
                result = listener(split)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("a split listener failed for %s", split.symbol)
                failed = True
        if failed and self._now() - self._untold.setdefault(told, self._now()) < _BASIS_PATIENCE:
            return False
        self._untold.pop(told, None)
        self._splits_told += 1
        self._announced.put(told, True, 30 * _DAY.total_seconds())
        if self._bus is not None:
            self._bus.emit("market.split", symbol=split.symbol, ex_date=split.ex_date.isoformat(), ratio=split.value)
        return True

    async def _tell_of_the_day(self, instrument: InstrumentRef, quote: QuoteData) -> bool:
        """Before the first price of a day counts, the listeners know the splits of that day and of those before. As a
        rule they have been told when a split was noted, but what follows the note may have failed, the process may have
        ended, or the split was heard of late. ``False`` when they do not know them yet."""
        day = quote.ts.astimezone(self.calendar_for(instrument).tz).date()
        if instrument.is_24x7 or quote.source == SYNTHETIC or self._told_of_day.get(instrument.id) == day:
            return True

        async def tell() -> bool:
            while self._told_of_day.get(instrument.id) != day:
                self._told_of_day[instrument.id] = None  # a split that is stored from here on removes the entry
                start, series = day - _SPLITS_TOLD, await self._series_of(instrument)
                if series is not None and series.source != SYNTHETIC and series.coverage_end is not None:
                    start = min(start, series.coverage_end + _DAY)
                for split in await self._store.read_actions(
                    instrument.id, instrument.symbol, start=start, end=day, kinds=("split",), synthetic=False
                ):
                    if not await self._announce_split(split):
                        return False
                if instrument.id in self._told_of_day:
                    self._told_of_day[instrument.id] = day
            return True

        return await self._single(("splits-of-day", instrument.id), tell)

    def add_split_listener(self, listener: SplitListener) -> None:
        """Calls ``listener`` for every split that is found by a rewritten history (after the re-downloaded series was
        committed) or on its ex-date, and waits for it: no price of that day is given out before all listeners have
        returned. The same notification goes to the event bus as ``market.split``."""
        self._split_listeners.append(listener)

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData:
        return await self._bars(
            symbol, start=start, end=end, timeframe=timeframe, limit=limit, allow_fetch=allow_fetch, moment=None
        )

    async def _bars(
        self,
        symbol: str,
        *,
        start: date | None,
        end: date | None,
        timeframe: str,
        limit: int | None,
        allow_fetch: bool,
        moment: datetime | None,
    ) -> BarData:
        """:meth:`bars`, per share as they were given out at ``moment`` (``None``: now)."""
        if timeframe not in TIMEFRAMES:
            raise ValidationFailed(f"Unsupported timeframe {timeframe[:16]!r}", code="invalid_timeframe")
        instrument = await self.resolve(symbol)
        if timeframe != TIMEFRAME_DAILY:
            intraday = await self._intraday(instrument, end, allow_fetch=allow_fetch)
            if intraday.timeframe != timeframe:
                return BarData(symbol=instrument.symbol, timeframe=timeframe)
            window = intraday.window(start, end)
            bars = _copy_bars(window if limit is None else window.tail(max(0, limit)))
            return bars if moment is None else await self._traded_as_of(instrument, bars, moment)
        last = self.calendar_for(instrument).last_completed_session(self._now())
        if last is None:
            return BarData(symbol=instrument.symbol)
        # The session in progress is never served as a bar.
        upper = last if end is None else min(end, last)
        if allow_fetch:
            await self._ensure_daily(instrument, last, self._wanted_from(start, upper, limit, last))
        if moment is not None:
            return await self._read_as_of(instrument, moment, start=start, end=upper, limit=limit)
        series = await self._series_of(instrument)
        if series is None or not self._kind_fits(instrument.symbol, series.source):
            return BarData(symbol=instrument.symbol)
        return await self._read_series(instrument, series, start=start, end=upper, limit=limit)

    def _wanted_from(self, start: date | None, end: date, limit: int | None, last: date) -> date | None:
        """The first day that a request needs from before the usual backfill, if any. Whoever asks for the newest bars up
        to a day long ago, as a replay world does with its present, names no start: it gets the years before that day."""
        if start is None:
            if end >= last or end - _BEFORE_A_DAY >= self._backfill_start(last):
                return None
            bars = 0 if limit is None else min(limit, _MOST_BARS_BEFORE)
            start = end - max(_BEFORE_A_DAY, _DAY * round(bars * _CALENDAR_DAYS_PER_BAR))
        return max(start, _HISTORY_FLOOR)

    def prices_as_of(self, moment: datetime) -> PriceSource:
        return _PricesAsOf(self, moment)

    async def _read_as_of(
        self, instrument: InstrumentRef, moment: datetime, *, start: date | None, end: date, limit: int | None
    ) -> BarData:
        """The stored bars per share as they were given out at ``moment``: without the splits that they have come to
        carry since. Whoever keeps shares and prices of that time next to them would see a jump that is none."""
        series, bars, splits = await self._store.read_series(
            instrument.id, instrument.symbol, start=start, end=end, limit=limit
        )
        if series is None or not self._kind_fits(instrument.symbol, series.source):
            return BarData(symbol=instrument.symbol)
        if not splits or series.source == SYNTHETIC or series.refreshed_at is None:
            return bars
        tz = self.calendar_for(instrument).tz
        carried, today = series.refreshed_at.astimezone(tz).date(), self._local_today(instrument)
        effective = [split for split in splits if split.ex_date <= today]
        bars = adjust_for_splits(bars, [split for split in effective if split.ex_date > carried])
        since = _split_since(effective, moment, tz)
        return bars if since == 1.0 else bars.per_old_share(since)

    async def _traded_as_of(self, instrument: InstrumentRef, bars: BarData, moment: datetime) -> BarData:
        """Intraday bars, which come as traded, on the basis of :meth:`_read_as_of`."""
        if bars.is_empty or bars.source == SYNTHETIC:
            return bars
        tz = self.calendar_for(instrument).tz
        splits = await self._effective_splits(instrument)
        for split in splits:
            bars = bars.per_new_share(split.value, self._just_before(instrument, split.ex_date))
        return bars.per_old_share(_split_since(splits, moment, tz))

    async def chart_bars(self, symbol: str, *, end: date | None = None, limit: int | None = None) -> ChartBars:
        instrument = await self.resolve(symbol)
        last = self.calendar_for(instrument).last_completed_session(self._now())
        if last is None or await self._series_of(instrument) is not None:
            return ChartBars(await self.bars(symbol, end=end, limit=limit))
        self._charted.put(instrument.id, True, _CHART_INTEREST_TTL)
        # Joins the download when there is one; its end does not depend on this request.
        download = self._spawn(self._ensure_daily(instrument, last, None), "marketdata:chart")
        if self._newest.get(instrument.id) is None:
            arrival = self._newest_arrivals.setdefault(instrument.id, asyncio.Event())
            waiting = self._spawn(arrival.wait(), "marketdata:chart")
            try:
                await asyncio.wait({download, waiting}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiting.cancel()
        if download.done():
            self._newest_arrivals.pop(instrument.id, None)
            await download  # its failure is this request's failure
        newest = self._newest.get(instrument.id)
        if newest is None or await self._series_of(instrument) is not None:
            return ChartBars(await self.bars(symbol, end=end, limit=limit))
        bars = newest.bars.window(None, end)
        return ChartBars(
            _copy_bars(bars if limit is None else bars.tail(max(0, limit))),
            preliminary=newest.preliminary,
            loading=self._plan(instrument, None, last, None) is not None,
        )

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = TIMEFRAME_DAILY,
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        return await self._bars_many(
            symbols, start=start, end=end, timeframe=timeframe, allow_fetch=allow_fetch, moment=None
        )

    async def _bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None,
        end: date | None,
        timeframe: str,
        allow_fetch: bool,
        moment: datetime | None,
    ) -> dict[str, BarData]:
        gate = asyncio.Semaphore(_BARS_MANY_CONCURRENCY)
        found: dict[str, BarData] = {}

        async def one(symbol: str) -> None:
            async with gate:
                try:
                    data = await self._bars(
                        symbol,
                        start=start,
                        end=end,
                        timeframe=timeframe,
                        limit=None,
                        allow_fetch=allow_fetch,
                        moment=moment,
                    )
                except NotFound:
                    return
                found[data.symbol] = data

        await asyncio.gather(*(one(symbol) for symbol in dict.fromkeys(symbols)))
        return found

    async def awaited_bars(self, symbols: Iterable[str], day: date) -> set[str]:
        awaited: set[str] = set()
        for instrument in {ref.id: ref for ref in (await self.resolve_many(list(symbols))).values()}.values():
            calendar, series = self.calendar_for(instrument), await self._series_of(instrument)
            session = calendar.session(day)
            if session is None or series is None or series.source == SYNTHETIC or series.coverage_end is None:
                continue
            if series.coverage_end >= day:
                continue  # it did not trade in that session
            # Since the server was started nobody may have been asked: what the sources had by then has been stored.
            answered = self._bars_answered.get(instrument.id, series.refreshed_at)
            if answered is None or answered < session.close + self._settles_after(instrument):
                awaited.add(instrument.symbol)
            elif day == calendar.last_completed_session(self._now() - self._settles_after(instrument)):
                # Published later than expected, unless the instrument stopped trading some time ago.
                if len(calendar.sessions_between(series.coverage_end + _DAY, day)) <= _LATE_SESSIONS:
                    awaited.add(instrument.symbol)
        return awaited

    async def _intraday(self, instrument: InstrumentRef, day: date | None, *, allow_fetch: bool = True) -> BarData:
        key = (instrument.id, day)
        cached = self._intraday_cache.get(key)
        if cached is not None:
            return cached
        if not allow_fetch:
            return BarData(symbol=instrument.symbol, timeframe="1m")
        bars = await self._single(("intraday", *key), lambda: self._fetch_intraday(instrument, day))
        fits = bars.is_empty or self._kind_fits(instrument.symbol, bars.source)
        return bars if fits else BarData(symbol=instrument.symbol, timeframe="1m")

    async def _fetch_intraday(self, instrument: InstrumentRef, day: date | None) -> BarData:
        now = self._now()

        async def call(provider: MarketDataProvider) -> BarData:
            raw = await provider.intraday_bars(instrument, day)
            return clean_bars(raw, symbol=instrument.symbol, source=provider.name, not_after=now)

        answer = await self._first(
            Capability.INTRADAY_BARS,
            await self._priced_chain(Capability.INTRADAY_BARS, instrument),
            call,
            symbol=instrument.symbol,
            scope=day,
            usable=lambda bars: not bars.is_empty,
        )
        bars = answer.value if answer.value is not None else BarData(symbol=instrument.symbol, timeframe="1m")
        past = day is not None and day < now.date() and not bars.is_empty
        if not bars.is_empty and not self._kind_fits(instrument.symbol, bars.source):
            return bars  # asked for before the mode changed
        self._intraday_cache.put((instrument.id, day), bars, _INTRADAY_PAST_TTL if past else _INTRADAY_TTL)
        return bars

    async def intraday(self, symbol: str, *, day: date | None = None) -> BarData:
        instrument = await self.resolve(symbol)
        return _copy_bars(await self._intraday(instrument, day))

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None:
        if window <= 0:
            return None
        if end is None:
            # The older history of a new symbol takes a while, and the first order in it does not need that.
            chart = await self.chart_bars(symbol, limit=window)
            if not chart.preliminary or not _may_hide_a_split(chart.bars, self.cached_quote(symbol)):
                return None if chart.bars.is_empty else float(chart.bars.volume.mean())
        bars = await self.bars(symbol, end=end, limit=window)
        return None if bars.is_empty else float(bars.volume.mean())

    # ------------------------------------------------------------------ quotes

    def _is_fresh(
        self,
        instrument: InstrumentRef,
        quote: QuoteData | None,
        now: datetime,
        max_age: float,
        *,
        meanwhile: bool = False,
    ) -> bool:
        """Whether the cached quote is good enough. While the market is closed a quote taken after the
        final price settled stays fresh until the next pre-market: nothing is fetched for nothing.
        ``meanwhile``: good enough to be shown until the next one is there."""
        if quote is None:
            return False
        age = (now - quote.observed_at).total_seconds() / (_MEANWHILE if meanwhile else 1)
        calendar = self.calendar_for(instrument)
        state = calendar.market_state(now)
        if state == "regular":
            return age <= max_age
        completed = calendar.last_completed_session(now)
        session = None if completed is None else calendar.session(completed)
        if state == "post" and session is not None and quote.observed_at < session.close and not meanwhile:
            return False  # the session has ended since
        if state in ("pre", "post"):
            return age <= max(max_age, _EXTENDED_HOURS_TTL)
        if session is not None:
            settled = session.close + SETTLED_AFTER
            if quote.observed_at >= settled:
                return True
            if now >= settled:
                return False
        return age <= max(max_age, _CLOSED_TTL)

    def _is_misplaced(self, instrument: InstrumentRef, quote: QuoteData, series: SeriesCoverage | None) -> bool:
        """A generated quote next to real bars would be on a different price level."""
        return (
            quote.source == SYNTHETIC
            and not self._wants_synthetic(instrument)
            and series is not None
            and series.source != SYNTHETIC
        )

    async def _priced_chain(self, capability: Capability, instrument: InstrumentRef) -> list[MarketDataProvider]:
        """The chain for present prices. Next to real bars or after a real quote generated prices would be on
        a different level: the generator is left out then."""
        chain = self._chain(capability, instrument)
        if self._mode_for(instrument.symbol) != MODE_HYBRID:
            return chain
        series = await self._series_of(instrument)
        quote = self._quotes.get(instrument.symbol)
        if (series is not None and series.source != SYNTHETIC) or (quote is not None and quote.source != SYNTHETIC):
            chain = [provider for provider in chain if provider.name != SYNTHETIC]
        return chain

    async def quotes(
        self, symbols: Sequence[str], *, max_age: float | None = None, at_once: bool = False
    ) -> dict[str, QuoteData]:
        found, _ = await self._resolve_known(symbols)
        instruments = {ref.symbol: ref for ref in found.values()}
        self._register(instruments, TIER_WARM, _QUOTE_INTEREST_TTL)
        now = self._now()
        ttl = self._settings.quote_ttl_seconds if max_age is None else max(0.0, max_age)
        stale = [ref for ref in instruments.values() if not self._is_fresh(ref, self._quotes.get(ref.symbol), now, ttl)]
        if stale:
            refresh = self._refresh_quotes(stale, PRIORITY_INTERACTIVE)
            # One request for all of them: whoever has to wait for one symbol gets the others with it.
            if at_once and all(
                self._is_fresh(ref, self._quotes.get(ref.symbol), now, ttl, meanwhile=True) for ref in stale
            ):
                self._spawn(refresh, "marketdata:quotes-behind")
            else:
                await refresh
        return {symbol: quote for symbol in instruments if (quote := self._quotes.get(symbol)) is not None}

    def cached_quote(self, symbol: str) -> QuoteData | None:
        try:
            return self._quotes.get(normalize_symbol(symbol))
        except ValueError:
            return None

    async def closing_quotes(self, symbols: Sequence[str]) -> dict[str, QuoteData]:
        found, _ = await self._resolve_known(symbols)
        closing: dict[str, QuoteData] = {}
        wanted: list[InstrumentRef] = []
        for instrument in {ref.symbol: ref for ref in found.values()}.values():
            symbol = instrument.symbol
            quote = self._closing.get(symbol)
            if quote is not None and self._tells_close(instrument, quote):
                closing[symbol] = quote
            elif not instrument.is_24x7:
                wanted.append(instrument)
        if wanted:
            for instrument, fresh in await self._collect_quotes(wanted, PRIORITY_INTERACTIVE, closing=True):
                quote = await self._accepted(instrument, fresh)
                if quote is not None and quote.ts == fresh.ts and self._tells_close(instrument, quote):
                    self._closing[instrument.symbol] = closing[instrument.symbol] = quote
        return closing

    def _tells_close(self, instrument: InstrumentRef, quote: QuoteData) -> bool:
        """Whether ``quote`` shows the closing price of the instrument's last completed session."""
        source = next((provider for provider in self._providers if provider.name == quote.source), None)
        if source is None or self.calendar_for(instrument).is_open(quote.observed_at):
            return False
        return self._tells_closes_at(source, instrument, quote.observed_at)

    def _tells_closes_at(self, source: MarketDataProvider, instrument: InstrumentRef, at: datetime) -> bool:
        """Whether the quotes of ``source`` have come to rest at the instrument's last closing price by ``at``."""
        calendar = self.calendar_for(instrument)
        completed = calendar.last_completed_session(self._now())
        session = None if completed is None else calendar.session(completed)
        return source.closes_after is not None and session is not None and at >= session.close + source.closes_after

    async def _refresh_quotes(self, instruments: Sequence[InstrumentRef], priority: str) -> None:
        """Refreshes the quotes of ``instruments``; a symbol that is being refreshed already is awaited,
        not fetched twice."""
        loop = asyncio.get_running_loop()
        waiting: list[asyncio.Future[None]] = []
        mine: list[InstrumentRef] = []
        for instrument in instruments:
            flight = self._quote_flights.get(instrument.symbol)
            if flight is None:
                flight = loop.create_future()
                self._quote_flights[instrument.symbol] = flight
                mine.append(instrument)
            waiting.append(flight)
        if mine:
            self._spawn(self._fetch_quotes(mine, priority), "marketdata:quotes")
        await asyncio.gather(*(asyncio.shield(flight) for flight in waiting))

    async def _fetch_quotes(self, instruments: Sequence[InstrumentRef], priority: str) -> None:
        try:
            accepted = await self._collect_quotes(instruments, priority)
            updated = await self._ingest_quotes(accepted)
            if updated:
                await self._notify(updated)
                self._schedule_flush()
        except Exception:
            logger.exception("quote refresh failed")
        finally:
            self._release_quote_flights([instrument.symbol for instrument in instruments])

    def _release_quote_flights(self, symbols: Iterable[str]) -> None:
        for symbol in symbols:
            flight = self._quote_flights.pop(symbol, None)
            if flight is not None and not flight.done():
                flight.set_result(None)

    async def _collect_quotes(
        self, instruments: Sequence[InstrumentRef], priority: str, *, closing: bool = False
    ) -> list[tuple[InstrumentRef, QuoteData]]:
        """Walks every instrument down its chain; instruments that share the next source are asked in
        batches, different sources concurrently. ``closing``: only sources that tell the closing price by now and
        that are not silent."""
        chains = {ref.symbol: await self._priced_chain(Capability.QUOTES, ref) for ref in instruments}
        if closing:
            now = self._now()
            chains = {
                ref.symbol: [
                    provider
                    for provider in chains[ref.symbol]
                    if self._tells_closes_at(provider, ref, now) and not self._is_silent(provider.name)
                ]
                for ref in instruments
            }
        position = dict.fromkeys(chains, 0)
        pending = {ref.symbol: ref for ref in instruments}
        accepted: list[tuple[InstrumentRef, QuoteData]] = []
        while pending:
            groups: dict[str, tuple[MarketDataProvider, list[InstrumentRef]]] = {}
            for symbol, instrument in list(pending.items()):
                chain = chains[symbol]
                index = position[symbol]
                while index < len(chain) and self._skipped(chain[index], Capability.QUOTES, symbol):
                    index += 1
                position[symbol] = index
                if index >= len(chain):
                    del pending[symbol]
                    continue
                groups.setdefault(chain[index].name, (chain[index], []))[1].append(instrument)
            if not groups:
                break
            answers = await asyncio.gather(
                *(self._quote_group(provider, members, priority) for provider, members in groups.values())
            )
            for (_provider, members), answer in zip(groups.values(), answers, strict=True):
                for instrument in members:
                    quote = answer.get(instrument.symbol)
                    if quote is None:
                        position[instrument.symbol] += 1
                    else:
                        accepted.append((instrument, quote))
                        del pending[instrument.symbol]
        if closing:
            return accepted
        priced = {instrument.symbol for instrument, _ in accepted}
        for symbol in chains:
            if symbol in priced:
                self._unquoted.discard(symbol)
            else:
                self._unquoted.put(symbol, True, _NO_DATA_TTL)
        return accepted

    async def _quote_group(
        self, provider: MarketDataProvider, members: Sequence[InstrumentRef], priority: str
    ) -> dict[str, QuoteData]:
        size = max(1, provider.max_quote_batch)
        found: dict[str, QuoteData] = {}
        refuses_batches = (provider.name, "batch")

        async def ask(batch: list[InstrumentRef]) -> bool:
            """Collects the quotes of ``batch``. True when something in it explains the rejection of a larger
            batch: an unknown symbol, or a failure that leaves the question open."""
            outcome = await self._invoke(
                provider,
                Capability.QUOTES,
                lambda: provider.quotes(batch, priority=priority),
                symbol=batch[0].symbol if len(batch) == 1 else None,
            )
            if outcome.status == _REJECTED and len(batch) > 1:
                # Halving isolates the unknown symbol; asked alone it is remembered as not supported.
                middle = len(batch) // 2
                explained = False
                for half in (batch[:middle], batch[middle:]):
                    explained = await ask(half) or explained
                    if self._skip.has(refuses_batches):
                        return True
                if not explained:
                    logger.warning(
                        "market data provider %s rejects batches of quotes although it knows every symbol in them",
                        provider.name,
                    )
                    self._skip.put(refuses_batches, True, _BATCH_BACKOFF_TTL)
                return True
            if outcome.status != _OK or outcome.value is None:
                return True
            now = self._now()  # the request may have waited for its turn
            for instrument in batch:
                quote = self._checked_quote(instrument, outcome.value.get(instrument.symbol), provider, now)
                if quote is None:
                    self._skip.put(
                        (provider.name, Capability.QUOTES.value, instrument.symbol, None), True, _NO_DATA_TTL
                    )
                else:
                    found[instrument.symbol] = quote
            return False

        batches = [list(members[offset : offset + size]) for offset in range(0, len(members), size)]
        for batch in batches:
            if len(batch) > 1 and self._skip.has(refuses_batches):
                break
            await ask(batch)
        if self._skip.has(refuses_batches):
            # Whoever has waited longest for a new price goes first; the others are left to the next source.
            left = [
                ref
                for ref in members
                if ref.symbol not in found and not self._skipped(provider, Capability.QUOTES, ref.symbol)
            ]
            left.sort(key=self._quote_age, reverse=True)
            for instrument in left[:_MAX_SINGLE_QUOTES]:
                await ask([instrument])
        return found

    def _quote_age(self, instrument: InstrumentRef) -> timedelta:
        quote = self._quotes.get(instrument.symbol)
        return timedelta.max if quote is None else self._now() - quote.observed_at

    def _checked_quote(
        self, instrument: InstrumentRef, quote: QuoteData | None, provider: MarketDataProvider, now: datetime
    ) -> QuoteData | None:
        """Validates a provider's quote: a positive price and a market time that is not in the future."""
        if quote is None or _positive(quote.price) is None:
            return None
        ts = ensure_utc(quote.ts)
        if ts > now + _FUTURE_TOLERANCE:
            return None
        volume = (
            quote.volume if quote.volume is not None and math.isfinite(quote.volume) and quote.volume >= 0 else None
        )
        return replace(
            quote,
            symbol=instrument.symbol,
            ts=ts,
            observed_at=min(ensure_utc(quote.observed_at), now),
            bid=_positive(quote.bid),
            ask=_positive(quote.ask),
            open=_positive(quote.open),
            high=_positive(quote.high),
            low=_positive(quote.low),
            prev_close=_positive(quote.prev_close),
            volume=volume,
            market_state=quote.market_state or self.calendar_for(instrument).market_state(now),
            source=quote.source or provider.name,
        )

    async def _own_prev_close(self, instrument: InstrumentRef, quote: QuoteData) -> float | None:
        """Close of the session before the quote's session when it is stored. For an instrument that trades
        around the clock a missing one is fetched in the background: its sources name no previous close, and
        the stored history ends with the day it was last asked for."""
        day = quote.ts.astimezone(self.calendar_for(instrument).tz).date()
        value = await self._stored_close_before(instrument, quote, day)
        if value is not None or not self._kind_fits(instrument.symbol, quote.source):
            return value  # when the mode changed meanwhile the quote is of no use
        attempt = ("prev_close", instrument.id, day)
        if instrument.is_24x7 and quote.source != SYNTHETIC and not self._attempts.has(attempt):
            self._attempts.put(attempt, True, _NO_DATA_TTL)
            self._spawn(
                self._single(("prev_close", instrument.symbol), lambda: self._fetch_prev_close(instrument, day)),
                "marketdata:prev_close",
            )
        return None

    async def _stored_close_before(self, instrument: InstrumentRef, quote: QuoteData, day: date) -> float | None:
        """Per share of today, for which the bars of an instrument that can be split are read."""
        basis = day if instrument.is_24x7 else self._local_today(instrument)
        cached = self._prev_close.get(instrument.symbol)
        if cached is not None and cached[:2] == (day, basis):
            return cached[2]
        series = await self._series_of(instrument)
        value = None
        if series is not None and (series.source == SYNTHETIC) == (quote.source == SYNTHETIC):
            previous = self.calendar_for(instrument).previous_session(day)
            bars = await self._read_series(instrument, series, start=previous, end=previous)
            value = None if bars.is_empty else float(bars.close[-1])
        if self._kind_fits(instrument.symbol, quote.source) and series is self._series.get(instrument.id):
            self._prev_close[instrument.symbol] = (day, basis, value)
        return value

    async def _accepted(self, instrument: InstrumentRef, quote: QuoteData) -> QuoteData | None:
        """``quote`` as it may be given out, ``None`` while what is stored and what the accounts hold is, or may be, on
        another basis."""
        if self._is_misplaced(instrument, quote, await self._series_of(instrument)):
            return None  # the real bars arrived while the sources of real quotes were being asked
        placed = await self._per_share_of_its_day(instrument, quote)
        if placed is None or not await self._tell_of_the_day(instrument, placed):
            return None
        if placed.prev_close is None:
            placed = replace(placed, prev_close=await self._own_prev_close(instrument, placed))
        self._held_back.discard(instrument.symbol)
        # Asked for before the mode changed, it is of no use. Nothing is awaited between here and the cache.
        return placed if self._kind_fits(instrument.symbol, placed.source) else None

    async def _per_share_of_its_day(self, instrument: InstrumentRef, quote: QuoteData) -> QuoteData | None:
        """``quote`` per share of the day it was made, ``None`` as long as that is in doubt.

        The previous close that comes with it tells: it follows from the last close known here. On an ex-date the
        sources restate it for the splits and dividends of the day. Where the stored ones do not explain it, nobody has
        told of a split: the bars and the books are on another basis than this quote, which waits until the split
        history was asked. It notes a split from the opening of the ex-date on. When it does not within
        :data:`_BASIS_PATIENCE`, a simple ratio is taken for a split and anything else for what it is.

        On the ex-date of a known split a source may still show its row of the day before, per old share.

        After days without a price (the server was off, or nobody has asked for the instrument) the last one that is
        known takes its place. A split may have come in between, and the bars of these days tell it. The first price of
        a day that comes without a previous close is compared itself, in the same way.

        Once the session of that day is over, the price that is known of the day itself counts as well:

        * Some sources count the change from it as from then on, and name it as the previous close.
        * It stays when the source shows another one: per new share already, ahead of an ex-date that is to come.
        * As long as there is none, the quote waits for the bars of that day. It could be the one or the other.

        The night before a session belongs to its trading day, also that of a Sunday, on which there is no session.
        Prices of such a day may come per new share as well.
        """
        calendar = self.calendar_for(instrument)
        day, today = quote.ts.astimezone(calendar.tz).date(), self._local_today(instrument)
        session, told = calendar.session(day), quote.prev_close
        if instrument.is_24x7 or instrument.asset_class == "index" or quote.source == SYNTHETIC:
            return quote
        over = session is None or self._now() >= session.close
        #: What was given out for the day is on the basis of the books, and so is what agrees with it. A bar need not be.
        given = self._given_out(instrument, day) if over else None
        odd = None if told is None else await self._odd_close(instrument, day, told, given)
        if odd is not None and odd.right is not None:
            quote, told = replace(quote, prev_close=odd.right), odd.right
            odd = self._noted_odd_close(instrument, day, told)
        if odd is not None and odd.right is None:
            self._ask_soon(instrument)  # a source may tell of a split hours after the opening
            return quote
        last = None
        if told is not None or not self._has_price_of(instrument, day):
            last = await self._last_price_before(instrument, quote, day)
        if last is not None and told is not None and await self._is_wrong_bar(instrument, last, told):
            self._note_odd_close(instrument, _OddClose(day, told))
            self._ask_soon(instrument, renew=True)
            return quote
        if last is not None and told is None:
            told, last = quote.price, replace(last, exact=False, latest=False)
        #: Far from its previous close: a source may restate only the one of them for a split.
        jumped = told is not None and not _is_about(quote.price, told)
        if last is not None and told is not None and last.series is not None and last.fits(told) and day >= today:
            if not jumped:
                self._no_longer_in_doubt(instrument, day)
                return quote
        seen = await self._price_of(instrument, day) if over else None
        if last is None and (seen is None or seen.fits(quote.price)):
            return quote  # there is nothing to compare it with, or it is what is known

        actions = await self._store.read_actions(
            instrument.id,
            instrument.symbol,
            start=(day if last is None else last.day) + _DAY,
            end=today + _SPLIT_ANNOUNCED,
            synthetic=False,
        )
        if await self._check_basis(instrument, quote):
            return await self._per_share_of_its_day(instrument, quote)
        until = [action for action in actions if action.kind == "split" and action.ex_date <= day]
        later = [action for action in actions if action.kind == "split" and action.ex_date > day]
        #: New shares per share of that day after each of the later splits, some of which are ahead.
        ratios = list(itertools.accumulate((split.value for split in later), operator.mul))
        if last is None or told is None:
            assert seen is not None
            return self._ahead_of_a_split(instrument, quote, seen, ratios)

        #: New shares per share from before the splits up to that day, and the last price known, per share of the day.
        by = math.prod(split.value for split in until)
        if last.series is None:
            known = last.price / by
        else:  # its bars also carry the splits since the day of the quote
            known = last.price * math.prod(split.value for split in later if split.ex_date <= today)
        paid = sum(action.value for action in actions if action.kind == "dividend" and action.ex_date <= day)
        if until and jumped and _is_nearly(quote.price, known * by):
            return replace(quote.per_new_share(by), prev_close=known)  # still the row of the day before the split
        if jumped and seen is not None and _first(ratios, lambda by: seen.fits(quote.price * by)) is not None:
            return self._ahead_of_a_split(instrument, quote, seen, ratios)  # its previous close is not restated yet
        is_known = any(split.ex_date == day for split in until)  # an instrument never splits twice on one day
        if last.fits(told, known) or last.fits(told, known - paid):
            #: After the session a price near the one that was given out for the day is nothing new.
            news = given is None or not _is_about(quote.price, given.price)
            if not jumped:
                self._no_longer_in_doubt(instrument, day)
            elif news and not is_known and self._asks_about_jump(instrument, day, session):
                self._held_back.put(instrument.symbol, day, _DAY.total_seconds())
                return None
            return quote
        if until and last.series is not None and last.fits(told, known / by - paid):
            # The bars were refreshed on the ex-date or later, but before anybody knew of the split.
            await self._outdate(instrument, last.series, until[0].ex_date)
            return quote
        if not _is_nearer(quote.price, told, known):
            # The price has not moved along with its previous close, which a source may have forgotten to restate.
            return replace(quote, prev_close=known) if is_known and last.fits(told, known * by) else quote
        if until and _is_nearer(quote.price, known * by, known):
            return replace(quote.per_new_share(by), prev_close=known)  # the same, with another previous close

        if seen is not None and not seen.fits(quote.price) and not _is_nearly(told, seen.price):
            return self._ahead_of_a_split(instrument, quote, seen, ratios)
        # A previous close that is the close of the day itself tells of its move, and that may be nearly simple, too.
        loosely = seen is None or not _is_nearly(told, seen.price)
        simple = simple_split(known, told + paid, loosely=loosely) or simple_split(known - paid, told, loosely=loosely)
        if seen is not None and (
            (given is not None and _is_about(given.price, seen.price))
            or (_is_nearly(told, seen.price) and simple is None)
            or (_is_nearly(told, quote.price) and today >= calendar.next_session(day))
        ):
            right = (given and given.prev_close) or known
            self._note_odd_close(instrument, _OddClose(day, told, None if _is_nearly(right, told) else right))
            return replace(quote, prev_close=right)
        unseen = over and seen is None
        if unseen and (ratio := _first(ratios, lambda by: last.fits(told, (known - paid) / by))) is not None:
            return self._per_old_share(instrument, quote, ratio)
        bars_until = None if last.exact else calendar.previous_session(day)
        if self._awaits_split(
            instrument,
            day,
            self._now() if session is None else session.open,
            bars_until=day if unseen and session is not None else bars_until,
            always=unseen and not self._has_bars_until(await self._series_of(instrument), day),
        ):
            self._held_back.put(instrument.symbol, day, _DAY.total_seconds())
            return None
        # A dividend of the same day may be stated per new share or per old one.
        if simple is not None and (last.exact or last.latest) and not unseen and not is_known:
            split = ActionData(instrument.symbol, day, "split", simple, _INFERRED)
            await self._outdate(instrument, last.series, day)
            await self._add_actions(instrument, [split], {day})
            await self._announce_split(split)
            return quote
        self._note_odd_close(instrument, _OddClose(day, told))
        logger.warning(
            "the previous close of %s, %g from %s, does not follow from the last close known here, %g",
            instrument.symbol,
            told,
            quote.source,
            known,
        )
        return quote

    def _given_out(self, instrument: InstrumentRef, day: date) -> QuoteData | None:
        """The last real quote that was given out, when it is one of ``day``."""
        last = self._quotes.get(instrument.symbol)
        if last is None or last.source == SYNTHETIC:
            return None
        return last if last.ts.astimezone(self.calendar_for(instrument).tz).date() == day else None

    async def _odd_close(
        self, instrument: InstrumentRef, day: date, told: float, given: QuoteData | None
    ) -> _OddClose | None:
        """What is known of ``told``, the previous close of a quote of ``day``, if it does not follow from the last price
        before. After the session it may be the close of the day itself: then it is nearer to the prices of the day
        than to the previous close that was ``given`` out with them."""
        if (noted := self._noted_odd_close(instrument, day, told)) is not None:
            return noted
        if given is None or given.prev_close is None or _is_nearly(told, given.prev_close):
            return None
        seen = await self._price_of(instrument, day)
        if seen is None or not _is_about(given.price, seen.price) or not seen.fits(told):
            return None
        if not _is_nearer(told, seen.price, given.prev_close):
            return None
        return self._note_odd_close(instrument, _OddClose(day, told, given.prev_close))

    def _noted_odd_close(self, instrument: InstrumentRef, day: date, told: float) -> _OddClose | None:
        noted = self._odd_closes.get(instrument.symbol, ())
        return next((odd for odd in noted if odd.day == day and _is_nearly(told, odd.told)), None)

    def _note_odd_close(self, instrument: InstrumentRef, odd: _OddClose) -> _OddClose:
        """The sources need not agree, and the same one may name another previous close after the bell."""
        others = [other for other in self._odd_closes.get(instrument.symbol, ()) if other.day == odd.day]
        self._odd_closes[instrument.symbol] = (*others[-_ODD_CLOSES_KEPT:], odd)
        return odd

    def _no_longer_in_doubt(self, instrument: InstrumentRef, day: date) -> None:
        """A quote of ``day`` follows from the last price before: what did not a while ago was a mistake of its source."""
        since = self._unexplained.get(instrument.symbol)
        if since is not None and since[0] == day:
            del self._unexplained[instrument.symbol]

    def _ahead_of_a_split(
        self, instrument: InstrumentRef, quote: QuoteData, seen: _KnownPrice, ratios: Sequence[float]
    ) -> QuoteData | None:
        """What to take for ``quote``, whose day is over and had another price, the one that was ``seen``: it comes per
        new share, ahead of a split that nobody has told of when none of the ``ratios`` explains it."""
        ratio = _first(ratios, lambda by: seen.fits(quote.price * by))
        if ratio is None:  # or the price seen was not the last one of its day
            self._ask_soon(instrument, bars_until=None if seen.exact else seen.day)
        return self._per_old_share(instrument, quote, ratio)

    def _per_old_share(self, instrument: InstrumentRef, quote: QuoteData, ratio: float | None) -> QuoteData | None:
        """The price that is known of the moment of ``quote``, else the same quote from before a split of ``ratio``."""
        self._held_back.discard(instrument.symbol)
        last = self._quotes.get(instrument.symbol)
        if last is not None and last.source != SYNTHETIC and last.ts >= quote.ts:
            # Its source has answered, and nothing has changed.
            return replace(last, observed_at=max(last.observed_at, quote.observed_at))
        if ratio is None:
            return None
        given = self._given_out(instrument, quote.ts.astimezone(self.calendar_for(instrument).tz).date())
        quote = quote.per_new_share(1 / ratio)
        return quote if given is None or given.prev_close is None else replace(quote, prev_close=given.prev_close)

    async def _last_price_before(self, instrument: InstrumentRef, quote: QuoteData, day: date) -> _KnownPrice | None:
        """The close of the session before ``day`` or, without it, the latest price that is known from before ``day``.
        ``None`` as soon as there is a price of ``day`` itself then: it has been found right already."""
        calendar = self.calendar_for(instrument)
        series, previous = await self._series_of(instrument), calendar.previous_session(day)
        close = await self._stored_close_before(instrument, quote, day)
        if close is not None:
            return _KnownPrice(close, previous, True, series)
        made, last = date.min, self._quotes.get(instrument.symbol)
        if last is not None and last.source != SYNTHETIC:
            made = last.ts.astimezone(calendar.tz).date()
            if made >= day:
                return None
        if series is not None and series.source != SYNTHETIC and made < previous:
            bars = await self._read_series(instrument, series, end=previous, limit=1)
            if bars.last_date is not None and bars.last_date >= made:
                answered = self._bars_answered.get(instrument.id)
                ended = self._close_of(instrument, previous) + self._settles_after(instrument)
                latest = answered is not None and answered >= ended
                return _KnownPrice(float(bars.close[-1]), bars.last_date, False, series, latest)
        if last is None or made == date.min:
            return None
        return _KnownPrice(last.price, made, made == previous and self._tells_close(instrument, last))

    async def _is_wrong_bar(self, instrument: InstrumentRef, last: _KnownPrice, told: float) -> bool:
        """Whether ``told``, the previous close of a quote, does not follow from the close that is stored but from the
        last price that was given out for the same day, which itself followed from the close before: then that bar was
        not the final one, and there is no split in between."""
        given = self._given_out(instrument, last.day) if last.series is not None and not last.fits(told) else None
        if given is None or given.prev_close is None:
            return False
        stored = await self._price_of(instrument, last.day)
        before = await self._price_of(instrument, self.calendar_for(instrument).previous_session(last.day))
        if stored is None or before is None or stored.fits(given.price):
            return False
        return before.fits(given.prev_close) and _KnownPrice(given.price, last.day, True).fits(told)

    async def _price_of(self, instrument: InstrumentRef, day: date) -> _KnownPrice | None:
        """The close of ``day`` or, without it, the latest price from that day, per share of that day."""
        series = await self._series_of(instrument)
        if series is not None and self._has_bars_until(series, day):
            bars = await self._read_series(instrument, series, start=day, end=day)
            if not bars.is_empty:
                later = [split.value for split in await self._effective_splits(instrument) if split.ex_date > day]
                return _KnownPrice(float(bars.close[-1]) * math.prod(later), day, True)
        last = self._quotes.get(instrument.symbol)
        if last is None or last.source == SYNTHETIC:
            return None
        if last.ts.astimezone(self.calendar_for(instrument).tz).date() != day:
            return None
        return _KnownPrice(last.price, day, self._tells_close(instrument, last))

    def _has_price_of(self, instrument: InstrumentRef, day: date) -> bool:
        last = self._quotes.get(instrument.symbol)
        if last is None or last.source == SYNTHETIC:
            return False
        return last.ts.astimezone(self.calendar_for(instrument).tz).date() >= day

    def _has_bars_until(self, series: SeriesCoverage | None, day: date) -> bool:
        covered = None if series is None or series.source == SYNTHETIC else series.coverage_end
        return covered is not None and covered >= day

    def _awaits_split(
        self, instrument: InstrumentRef, day: date, opens: datetime, *, bars_until: date | None, always: bool
    ) -> bool:
        """Whether a quote of ``day`` on an unknown basis still waits for word of a split, which is asked for, and with
        ``bars_until`` for the daily bars that are missing up to then. ``always``: without them for any time. The wait
        does not end before the sources have been asked at its end: no quote may have come in the meantime."""
        now = self._now()
        since = self._unexplained.get(instrument.symbol)
        if since is None or since[0] != day:
            since = self._unexplained[instrument.symbol] = (day, max(now, opens))
        if now - since[1] >= _BASIS_PATIENCE and not always and self._attempts.has(("basis", instrument.id)):
            return False
        self._ask_soon(instrument, bars_until=bars_until, again_after=(opens - now).total_seconds(), renew=True)
        return True

    def _asks_about_jump(self, instrument: InstrumentRef, day: date, session: SessionInfo | None) -> bool:
        """Whether a price of ``day`` far from its previous close, which follows from the last one known, waits: a
        source may restate only the price for a split of the day. The first one ahead of the opening and the first one
        after it wait until the split history has been asked, whether or not it answers. While the price stays there,
        it is asked every quarter of an hour until the close: a source may tell of a split hours after the opening."""
        now, flight = self._now(), ("jump", instrument.id)
        asked = (*flight, day, session is not None and now >= session.open)
        if self._attempts.has(asked):
            if session is not None and now < session.close:
                self._ask_soon(instrument)
        else:
            self._attempts.put(asked, True, _DAY.total_seconds())
            self._attempts.put(("basis", instrument.id), True, _BAR_RETRY_TTL)
            question = self._spawn(self._ask_for_split(instrument, None, renew=False), "marketdata:split-of-today")
            self._flights[flight] = question
            question.add_done_callback(lambda _done: self._flights.pop(flight, None))
        return flight in self._flights

    def _ask_soon(
        self,
        instrument: InstrumentRef,
        *,
        bars_until: date | None = None,
        again_after: float = _BAR_RETRY_TTL,
        renew: bool = False,
    ) -> None:
        asked = ("basis", instrument.id)
        if not self._attempts.has(asked):
            self._attempts.put(asked, True, max(_BASIS_RETRY_TTL, again_after))
            self._spawn(self._ask_for_split(instrument, bars_until, renew), "marketdata:split-of-today")

    def awaits_split(self, symbol: str) -> date | None:
        try:
            return self._held_back.get(normalize_symbol(symbol))
        except ValueError:
            return None

    async def _ask_for_split(self, instrument: InstrumentRef, bars_until: date | None, renew: bool) -> None:
        """Asks the split history before everything else. :meth:`_fetch_actions` announces what it notes for today, and
        :meth:`_refresh_incremental` what it finds in rewritten bars. ``renew``: the last stored close is in doubt."""
        urgency_var.set(lambda: PRIORITY_INTERACTIVE)
        await self._refresh_actions(instrument, splits_since=self._now())
        if bars_until is not None:
            await self._ensure_daily(instrument, bars_until, None)
        elif renew:
            await self._single(("bars", instrument.id), lambda: self._renew_last_bar(instrument))

    async def _fetch_prev_close(self, instrument: InstrumentRef, day: date) -> None:
        """Asks for the one bar before ``day`` and completes the quote that waits for it."""
        previous = self.calendar_for(instrument).previous_session(day)
        chain = self._bar_chain(instrument, generated=False)
        answer = await self._fetch_daily(instrument, chain, previous, previous, PRIORITY_POLLING)
        if answer.value is None:
            return
        close = float(answer.value.close[-1])
        self._prev_close[instrument.symbol] = (day, day, close)
        quote = self._quotes.get(instrument.symbol)
        if quote is None or quote.prev_close is not None or quote.source == SYNTHETIC:
            return
        if quote.ts.astimezone(self.calendar_for(instrument).tz).date() == day:
            self._quotes[instrument.symbol] = self._dirty[instrument.id] = replace(quote, prev_close=close)

    async def _ingest_quotes(self, accepted: Sequence[tuple[InstrumentRef, QuoteData]]) -> list[QuoteData]:
        updated: list[QuoteData] = []
        for instrument, fresh in accepted:
            quote = await self._accepted(instrument, fresh)
            if quote is None:
                continue
            if quote.ts == fresh.ts and self._tells_close(instrument, quote):
                self._closing[instrument.symbol] = quote  # as it came, before it is merged with another one
            current = self._quotes.get(instrument.symbol)
            same_kind = current is not None and (current.source == SYNTHETIC) == (quote.source == SYNTHETIC)
            if current is not None and same_kind and quote.ts < current.ts:
                # An older market time from a slower source: keep the newer price, note the observation.
                quote = replace(current, observed_at=max(current.observed_at, quote.observed_at))
            self._quotes[instrument.symbol] = quote
            self._dirty[instrument.id] = quote
            updated.append(quote)
        return updated

    async def _notify(self, quotes: Sequence[QuoteData]) -> None:
        for listener in list(self._listeners):
            try:
                result = listener(quotes)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("a quote listener failed")

    def add_quote_listener(self, listener: QuoteListener) -> None:
        self._listeners.append(listener)

    # ------------------------------------------------------------------ watch registry and poller

    def _prune_watch(self, now: datetime) -> None:
        expired = [s for s, interest in self._watch.items() if not interest.is_hot(now) and not interest.is_warm(now)]
        for symbol in expired:
            del self._watch[symbol]

    def _register(self, symbols: Iterable[str], tier: str, ttl: float) -> None:
        now = self._now()
        self._prune_watch(now)
        until = now + timedelta(seconds=max(0.0, ttl))
        hot = sum(1 for interest in self._watch.values() if interest.is_hot(now))
        for symbol in symbols:
            interest = self._watch.setdefault(symbol, _Interest())
            # Beyond the cap a symbol is still kept fresh, at the warm rate.
            if tier == TIER_HOT and (interest.is_hot(now) or hot < self._settings.market_max_hot_symbols):
                hot += 0 if interest.is_hot(now) else 1
                interest.hot_until = until if interest.hot_until is None else max(interest.hot_until, until)
            else:
                interest.warm_until = until if interest.warm_until is None else max(interest.warm_until, until)

    def watch(self, symbols: Iterable[str], *, tier: str = TIER_HOT, ttl: float = 180.0) -> None:
        if tier not in (TIER_HOT, TIER_WARM):
            raise ValueError(f"unknown watch tier {tier!r}")
        canonical: list[str] = []
        for symbol in symbols:
            try:
                canonical.append(normalize_symbol(symbol))
            except ValueError:
                continue
        self._register(canonical, tier, ttl)

    def watched(self, tier: str | None = None) -> list[str]:
        """Symbols with unexpired interest: all of them, or those polled at the ``hot`` / ``warm`` rate."""
        now = self._now()
        self._prune_watch(now)
        if tier is None:
            return sorted(self._watch)
        return sorted(s for s, interest in self._watch.items() if interest.is_hot(now) == (tier == TIER_HOT))

    async def poll_once(self) -> int:
        """One poller cycle: refreshes the watched symbols whose quote is due (hot symbols every tick,
        warm ones about once a minute, nothing while their market is closed and settled). Returns the
        number of symbols that were due."""
        now = self._now()
        self._prune_watch(now)
        if not self._watch:
            return 0
        instruments, refused = await self._resolve_known(list(self._watch))
        hot_age = max(1.0, self._settings.live_tick_seconds) * 0.5
        due: list[InstrumentRef] = []
        for symbol, interest in list(self._watch.items()):
            instrument = instruments.get(symbol)
            if instrument is None:
                if refused is None:
                    self._watch.pop(symbol, None)  # nobody knows the symbol
                continue
            max_age = hot_age if interest.is_hot(now) else _WARM_POLL_SECONDS
            if not self._is_fresh(instrument, self._quotes.get(symbol), now, max_age):
                due.append(instrument)
        if due:
            await self._refresh_quotes(due, PRIORITY_POLLING)
        return len(due)

    # ------------------------------------------------------------------ loading ahead

    def preload(self, symbols: Iterable[str]) -> None:
        canonical: list[str] = []
        for symbol in symbols:
            with contextlib.suppress(ValueError):
                canonical.append(normalize_symbol(symbol))
        wanted = [symbol for symbol in dict.fromkeys(canonical) if not is_synthetic_symbol(symbol)]
        self._ahead = list(dict.fromkeys([*self._ahead, *wanted]))
        if not wanted or self.mode == MODE_SYNTHETIC or not self._settings.market_poller_enabled:
            return  # while connecting the decision is waited for in the background
        self._preloading.update(wanted)
        self._spawn(self._preload(wanted), "marketdata:preload")

    async def _preload(self, symbols: Sequence[str]) -> None:
        """One instrument after the other, so that a user who opens the last of them waits for at most one
        request of the others. Quotes come first: they are a single batch per source."""
        try:
            if await self.ready() == MODE_SYNTHETIC:
                return
            started = self._now()
            instruments, _ = await self._resolve_known(symbols)
            now = self._now()
            await self._refresh_quotes(
                [ref for ref in instruments.values() if not self._is_fresh(ref, self._quotes.get(ref.symbol), now, 0)],
                PRIORITY_BACKFILL,
            )
            for symbol in symbols:
                if symbol in instruments:
                    await self._preload_bars(symbol)
                self._preloading.discard(symbol)
            logger.info(
                "loaded the market data of %d instruments ahead in %.0f s",
                len(symbols),
                (self._now() - started).total_seconds(),
            )
        except Exception:
            logger.exception("loading market data ahead failed")
        finally:
            self._preloading.difference_update(symbols)

    async def _preload_bars(self, symbol: str) -> None:
        token = idle_work_var.set(IdleWork())
        try:
            await self.bars(symbol, limit=1)
        finally:
            idle_work_var.reset(token)

    def loading(self, symbols: Iterable[str], *, history: bool = False) -> set[str]:
        if history:
            return self._preloading.intersection(symbols)
        if not self._settings.market_poller_enabled:
            return set()  # nothing arrives unasked
        return {symbol for symbol in symbols if self._awaits_quote(symbol)}

    def _awaits_quote(self, symbol: str) -> bool:
        quote = self._quotes.get(symbol)
        if quote is not None and quote.prev_close is None and ("prev_close", symbol) in self._flights:
            return True
        if self._unquoted.has(symbol) or self._unknown.has(symbol):
            return False  # asked for in vain
        if quote is None:
            return True
        # Nobody has looked at it for a while: the next round of the poller replaces the old price.
        instrument = self._instruments.get(symbol)
        return instrument is not None and not self._is_fresh(instrument, quote, self._now(), _OLD_QUOTE_TTL)

    async def _poll_loop(self) -> None:
        tick = max(1.0, self._settings.live_tick_seconds)
        while True:
            try:
                await self.poll_once()
                self._schedule_flush()
            except Exception:
                logger.exception("market data poll cycle failed")
            await asyncio.sleep(tick * random.uniform(0.9, 1.1))  # noqa: S311 - jitter, not a secret

    # ------------------------------------------------------------------ corporate actions

    def _local_today(self, instrument: InstrumentRef) -> date:
        return self._now().astimezone(self.calendar_for(instrument).tz).date()

    def _history_mark(self, instrument: InstrumentRef, key: str) -> tuple[str, datetime | None]:
        """The source that delivered this kind of history and when it was last asked."""
        mark = self._instruments.get(instrument.symbol, instrument).meta.get(key)
        if not isinstance(mark, Mapping):
            return "", None
        return str(mark["source"]), datetime.fromisoformat(mark["checked_at"])

    def _dividends_from(self, instrument: InstrumentRef, series: SeriesCoverage | None) -> date:
        """The first day whose dividends belong to the bars: some readers have asked for older ones than usual."""
        start = self._backfill_start(self._local_today(instrument))
        return start if series is None or series.coverage_start is None else min(start, series.coverage_start)

    def _dividends_known(self, instrument: InstrumentRef, key: str, start: date) -> date | None:
        """The first day that this history of dividends was asked for, if that includes those since ``start``."""
        mark = self._instruments.get(instrument.symbol, instrument).meta.get(key)
        if not isinstance(mark, Mapping):
            return None
        # Marks from before the day was noted belong to the usual history, which began up to a year earlier then.
        usual = self._backfill_start(datetime.fromisoformat(mark["checked_at"]).date()) - 366 * _DAY
        known = date.fromisoformat(mark["from"]) if "from" in mark else usual
        return known if known <= start + _DIVIDENDS_SLACK else None

    def _lacks_dividends(self, instrument: InstrumentRef, series: SeriesCoverage | None) -> bool:
        """Whether the bars reach further back than the dividends that a source has told."""
        key = _GENERATED_DIVIDENDS if self._wants_synthetic(instrument) else _DIVIDEND_HISTORY
        if key not in self._instruments.get(instrument.symbol, instrument).meta:
            return False
        return self._dividends_known(instrument, key, self._dividends_from(instrument, series)) is None

    async def refresh_actions(self, symbol: str, *, since: datetime) -> bool:
        return await self._refresh_actions(await self.resolve(symbol), since=since)

    async def _refresh_actions(
        self, instrument: InstrumentRef, *, since: datetime | None = None, splits_since: datetime | None = None
    ) -> bool:
        """Makes sure the stored actions are current (not older than ``since``, and the split history not older than
        ``splits_since``); False when the sources could not be asked. An index has no corporate actions."""
        if instrument.asset_class == "index":
            return True
        series = await self._series_of(instrument)
        checked = None
        if series is not None and self._kind_fits(instrument.symbol, series.source):
            checked = series.actions_checked_at
        elif (asked := self._actions_asked.get(instrument.id)) and asked[0] == self._mode_for(instrument.symbol):
            checked = asked[1]
        if checked is not None and self._now() - checked < _ACTIONS_TTL and (since is None or checked >= since):
            history_checked = self._history_mark(instrument, _SPLIT_HISTORY)[1]
            current = splits_since is None or (history_checked is not None and history_checked >= splits_since)
            if current and not self._lacks_dividends(instrument, series):
                return True
        if self._attempts.has(("actions", instrument.id)):
            return False
        return await self._single(("actions", instrument.id), lambda: self._fetch_actions(instrument))

    async def splits_between(self, start: date, end: date) -> list[ActionData]:
        """The real splits with an ex-date in ``[start, end]`` that are known by now, of all instruments."""
        return await self._store.splits_between(start, end)

    async def seen_since(self, symbol: str, moment: datetime) -> bool:
        quote = self.cached_quote(symbol)
        seen = quote.ts if quote is not None else await self._store.quoted_at((await self.resolve(symbol)).id)
        return seen is not None and seen >= moment

    async def confirm_split(self, split: ActionData, *, since: datetime) -> ActionData | None:
        """The split of this ex-date as it is known now, ``None`` when it has been put off or given up. One that was
        only announced is asked for again unless its calendar has answered after ``since``."""
        instrument = await self.resolve(split.symbol)

        async def known() -> ActionData | None:
            day = split.ex_date
            found = await self._store.read_actions(
                instrument.id, instrument.symbol, start=day, end=day, kinds=("split",), synthetic=False
            )
            return found[0] if found else None

        stored = await known()
        calendars = {item.name for item in self._providers if not item.complete_split_history}
        if stored is None or stored.source not in calendars:
            return stored
        checked = self._history_mark(instrument, _SPLIT_CALENDAR)[1]
        asked = ("announced", instrument.id, split.ex_date)
        if (checked is not None and checked >= since) or self._attempts.has(asked):
            return stored
        self._attempts.put(asked, True, _RETRY_TTL)
        await self._single(asked, lambda: self._fetch_actions(instrument, due=split.ex_date))
        return await known()

    async def _fetch_actions(self, instrument: InstrumentRef, *, due: date | None = None) -> bool:
        """Asks for splits and dividends and stores what is new, dividends as paid. An announced split that was still
        ahead when its calendar was last asked, or that is ``due`` now, is forgotten when it is not listed any more, and
        so is a dividend that is still ahead."""
        now, mode = self._now(), self._mode_for(instrument.symbol)
        today = self._local_today(instrument)
        backfill_start, end = self._backfill_start(today), today + _ACTIONS_LOOKAHEAD
        marks: dict[str, dict[str, str]] = {}

        async def ask(
            capability: Capability, chain: Sequence[MarketDataProvider], first: date, mark: str
        ) -> tuple[list[ActionData], str, int]:
            """Actions found, the source that answered (empty: none did), and the number of failures."""
            kind = "split" if capability is Capability.SPLITS else "dividend"
            known_source, known_at = self._history_mark(instrument, mark)

            known_from: date | None = first
            if capability is Capability.DIVIDENDS:
                known_from = self._dividends_known(instrument, mark, first)

            async def call(provider: MarketDataProvider) -> list[ActionData]:
                start = first
                if known_at is not None and known_source == provider.name and known_from is not None:
                    start = max(first, known_at.date() - _ACTIONS_OVERLAP)
                if capability is Capability.SPLITS:
                    return await provider.splits(instrument, start, end)
                return await provider.dividends(instrument, start, end)

            answer = await self._first(capability, chain, call, symbol=instrument.symbol)
            if answer.provider is None:
                return [], "", answer.errors
            told = {"source": answer.provider.name, "checked_at": now.isoformat()}
            if capability is Capability.DIVIDENDS:
                since = first if known_from is None or known_source != answer.provider.name else min(known_from, first)
                told["from"] = since.isoformat()
            if answer.provider.name != SYNTHETIC:
                marks[mark] = told
            elif capability is Capability.DIVIDENDS:
                marks[_GENERATED_DIVIDENDS] = told
            found = [
                replace(action, symbol=instrument.symbol, source=action.source or answer.provider.name)
                for action in answer.value or []
                if action.kind == kind and math.isfinite(action.value) and action.value > 0
            ]
            return found, answer.provider.name, answer.errors

        chain = self._chain(Capability.SPLITS, instrument)
        histories = [provider for provider in chain if provider.complete_split_history]
        calendars = [provider for provider in chain if not provider.complete_split_history]
        splits, split_answered, split_errors = await ask(Capability.SPLITS, histories, _SPLITS_START, _SPLIT_HISTORY)
        if split_answered:
            # The calendar only adds announced splits then: not worth waiting for a silent source.
            calendars = [provider for provider in calendars if not self._is_silent(provider.name)]
        announced, announced_answered, announced_errors = await ask(
            Capability.SPLITS, calendars, backfill_start, _SPLIT_CALENDAR
        )
        dividends, dividend_answered, dividend_errors = await ask(
            Capability.DIVIDENDS,
            self._chain(Capability.DIVIDENDS, instrument),
            self._dividends_from(instrument, await self._series_of(instrument)),
            _DIVIDEND_HISTORY,
        )

        stored = await self._store.read_actions(
            instrument.id, instrument.symbol, kinds=("split",), synthetic=self._source_filter(instrument)
        )
        last_source, last_asked = self._history_mark(instrument, _SPLIT_CALENDAR)
        seen = today
        if last_asked is not None and last_source == announced_answered:
            seen = last_asked.astimezone(self.calendar_for(instrument).tz).date()
        listed = {split.ex_date for split in announced}
        put_off = [
            split
            for split in stored
            if announced_answered
            and split.source == announced_answered
            and split.ex_date not in listed
            and (split.ex_date > seen or split.ex_date == due)
        ]
        if put_off:
            await self._forget_splits(instrument, put_off)
            stored = [split for split in stored if split not in put_off]
        told = {provider.name for provider in histories}
        new_splits = without_known_splits(splits, stored)
        announced = without_known_splits(announced, [split for split in stored if split.source not in told])
        dated = [*splits, *(split for split in stored if split.source in told)]
        new_splits += without_known_splits(announced, dated, guessed=False)
        if dividend_answered:
            await self._forget_dividends(instrument, dividend_answered, dividends, after=today, until=end)
        unheard = {split.ex_date for split in new_splits} - {split.ex_date for split in stored}
        await self._add_actions(instrument, [*new_splits, *dividends], unheard)
        self._told_of_day.pop(instrument.id, None)
        if marks:
            current = self._instruments.get(instrument.symbol, instrument)
            updated = await self._store.update_instrument(instrument.id, {"meta": {**current.meta, **marks}})
            if updated is not None:
                self._remember(updated)
        # The simulator looks up the splits of a day when it begins (:meth:`splits_between`): this one came after that.
        # Those of the days before are told with the next price (:meth:`_tell_of_the_day`).
        today = self._local_today(instrument)
        for split in new_splits:
            if split.ex_date == today and today in unheard:
                await self._announce_split(split)
        # The calendar of announced splits only matters when nobody knows the history.
        missing_splits = not split_answered and (split_errors or (not announced_answered and announced_errors))
        # One that is not asked at the moment gives no error either, but the older dividends are still missing then.
        lacks_dividends = self._lacks_dividends(instrument, await self._series_of(instrument))
        if missing_splits or (not dividend_answered and (dividend_errors or lacks_dividends)):
            self._attempts.put(("actions", instrument.id), True, _RETRY_TTL)
            return False
        self._actions_asked.put(instrument.id, (mode, now), _ACTIONS_TTL.total_seconds())
        self._series[instrument.id] = await self._store.set_series(instrument.id, actions_checked_at=now)
        return True

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        return await self._actions(symbol, start=start, end=end, kinds=kinds, moment=None)

    async def _actions(
        self, symbol: str, *, start: date | None, end: date | None, kinds: Sequence[str], moment: datetime | None
    ) -> list[ActionData]:
        """:meth:`actions`, per share as they were given out at ``moment`` (``None``: now)."""
        instrument = await self.resolve(symbol)
        await self._refresh_actions(instrument)
        found = await self._store.read_actions(
            instrument.id,
            instrument.symbol,
            start=start,
            end=end,
            kinds=kinds,
            synthetic=self._source_filter(instrument),
        )
        today, tz = self._local_today(instrument), self.calendar_for(instrument).tz
        if moment is not None:  # the bars of that moment do not carry a split that came after it
            day = moment.astimezone(tz).date()
            found = [action for action in found if action.kind != "split" or _was_carried(action, moment, day)]
        if not any(action.kind == "dividend" for action in found):
            return found
        splits = await self._effective_splits(instrument)
        since = 1.0 if moment is None else _split_since(splits, moment, tz)
        return restate_dividends(found, splits, today, since=since)

    # ------------------------------------------------------------------ news

    def has_news_source(self, instrument: InstrumentRef) -> bool:
        return any(self._is_answering(provider.name) for provider in self._chain(Capability.NEWS, instrument))

    async def news(
        self, symbol: str | None = None, *, limit: int = 20, before: datetime | None = None
    ) -> list[NewsData]:
        if limit <= 0:
            return []
        instrument = None if symbol is None else await self.resolve(symbol)
        await self.ready()
        now = self._now()
        cutoff = None if before is None else ensure_utc(before)
        generated = self.mode == MODE_SYNTHETIC if instrument is None else self._wants_synthetic(instrument)
        if generated:
            # Stored headlines are about the real instrument; generated data never mixes with them.
            answer = await self._first(
                Capability.NEWS,
                self._chain(Capability.NEWS, instrument),
                lambda provider: provider.news(instrument, limit=limit),
                symbol=None if instrument is None else instrument.symbol,
            )
            items = [item for item in answer.value or [] if cutoff is None or ensure_utc(item.published_at) < cutoff]
            return sorted(items, key=lambda item: item.published_at, reverse=True)[:limit]
        key = "" if instrument is None else instrument.symbol
        if (cutoff is None or cutoff > now - _NEWS_RECENT) and not self._news_checked.has(key):
            await self._single(("news", key), lambda: self._refresh_news(instrument, key, limit))
        if instrument is not None:
            return await self._store.read_news(key, limit=limit, before=cutoff)
        seen: set[tuple[str, str]] = set()
        merged: list[NewsData] = []
        for item in await self._store.read_news(None, limit=limit * 3, before=cutoff):
            identity = (item.title.casefold(), item.url)
            if identity not in seen:
                seen.add(identity)
                merged.append(item)
        return merged[:limit]

    async def _refresh_news(self, instrument: InstrumentRef | None, key: str, limit: int) -> None:
        now = self._now()
        fetched_at = await self._store.news_fetched_at(key)
        if fetched_at is not None and (now - fetched_at).total_seconds() < _NEWS_TTL:
            self._news_checked.put(key, True, _NEWS_TTL - (now - fetched_at).total_seconds())
            return
        answer = await self._first(
            Capability.NEWS,
            self._chain(Capability.NEWS, instrument),
            lambda provider: provider.news(instrument, limit=max(limit, 20)),
            symbol=None if instrument is None else key,
        )
        if answer.provider is None:
            self._news_checked.put(key, True, _RETRY_TTL if answer.errors else _NEWS_TTL)
            return
        items: list[NewsData] = []
        for item in answer.value or []:
            title = " ".join(item.title.split())
            published_at = ensure_utc(item.published_at)
            if not title or published_at > now + _FUTURE_TOLERANCE:
                continue
            identity = f"{key}\x1f{item.uid or item.url or title}".encode()
            items.append(
                replace(
                    item,
                    uid=hashlib.blake2b(identity, digest_size=16).hexdigest(),
                    symbol=key,
                    published_at=published_at,
                    title=title,
                    source=item.source or answer.provider.name,
                )
            )
        await self._store.upsert_news(
            items, instrument_id=None if instrument is None else instrument.id, fetched_at=now
        )
        self._news_checked.put(key, True, _NEWS_TTL)

    # ------------------------------------------------------------------ fundamentals

    async def _fundamentals(self, symbol: str, kind: str, capability: Capability, ttl: timedelta) -> dict[str, Any]:
        try:
            instrument = await self.resolve(symbol)
        except NotFound:
            return {}
        record = await self._store.get_fundamentals(instrument.id, kind)
        if record is not None and not self._kind_fits(instrument.symbol, record.source):
            record = None
        if record is not None:
            lifetime = ttl if record.payload else min(ttl, _EMPTY_FUNDAMENTALS_TTL)
            if "as_of" in record.payload:
                lifetime = _FIGURES_TTL
            if self._now() - record.fetched_at < lifetime:
                return dict(record.payload)
        if not self._attempts.has((kind, instrument.id)):
            fetched = await self._single(
                (kind, instrument.id), lambda: self._fetch_fundamentals(instrument, kind, capability)
            )
            if fetched is not None:
                return fetched
        return {} if record is None else dict(record.payload)

    async def _fetch_fundamentals(
        self, instrument: InstrumentRef, kind: str, capability: Capability
    ) -> dict[str, Any] | None:
        async def call(provider: MarketDataProvider) -> dict[str, Any]:
            if capability is Capability.PROFILE:
                return await provider.profile(instrument)
            return await provider.financials(instrument)

        answer = await self._first(capability, self._chain(capability, instrument), call, symbol=instrument.symbol)
        if answer.provider is None:
            if answer.errors:
                self._attempts.put((kind, instrument.id), True, _RETRY_TTL)
                return None
            payload: dict[str, Any] = {}
            source = SYNTHETIC if self._wants_synthetic(instrument) else ""
        else:
            # Whatever the adapter returned becomes plain JSON before it is stored or served.
            payload = json.loads(json.dumps(answer.value or {}, default=str))
            source = answer.provider.name
        await self._store.put_fundamentals(instrument.id, kind, payload, source=source, fetched_at=self._now())
        return payload

    async def profile(self, symbol: str) -> dict[str, Any]:
        return await self._fundamentals(symbol, "profile", Capability.PROFILE, _PROFILE_TTL)

    async def financials(self, symbol: str) -> dict[str, Any]:
        return await self._fundamentals(symbol, "financials", Capability.FINANCIALS, _FINANCIALS_TTL)

    # ------------------------------------------------------------------ risk-free rate

    async def _rates_ref(self) -> InstrumentRef:
        if self._rates_instrument is None:
            self._rates_instrument = await self._store.create_instrument(
                NewInstrument(
                    symbol=RATES_SYMBOL,
                    name="US Treasury 3-month bill rate",
                    exchange=INTERNAL_EXCHANGE,
                    asset_class="index",
                    tradable=False,
                    shortable=False,
                    fractionable=False,
                    meta={"internal": "risk_free_rate"},
                )
            )
        return self._rates_instrument

    async def _load_rates(self) -> None:
        """Fetches the observations since the last stored one (at most once per day) and loads the
        whole history into memory."""
        await self.ready()
        now = self._now()
        today = now.date()
        holder = await self._rates_ref()
        series = await self._store.get_series(holder.id, RATES_TIMEFRAME)
        valid_until = datetime(today.year, today.month, today.day, tzinfo=UTC) + _DAY
        chain = [provider for provider in self._chain(Capability.RATES) if provider.name != SYNTHETIC]
        refreshed_today = series is not None and series.refreshed_at is not None and series.refreshed_at.date() == today
        if chain and not refreshed_today:
            start = self._backfill_start(today)
            if series is not None and series.coverage_end is not None:
                start = series.coverage_end + _DAY
            answer = await self._first(Capability.RATES, chain, lambda provider: provider.rates(start, today))
            if answer.provider is None:
                valid_until = now + _RATES_RETRY
            else:
                rows = [
                    (date_to_epoch(day), rate, rate, rate, rate, 0.0)
                    for day, rate in answer.value or []
                    if start <= day <= today and math.isfinite(rate) and -0.1 < rate < 1.0
                ]
                observations = BarData.from_rows(RATES_SYMBOL, rows, timeframe=RATES_TIMEFRAME)
                await self._store.upsert_bars(holder.id, observations)
                await self._store.set_series(
                    holder.id,
                    RATES_TIMEFRAME,
                    source=answer.provider.name,
                    coverage_start=series.coverage_start if series and series.coverage_start else start,
                    coverage_end=observations.last_date or (series.coverage_end if series else None),
                    refreshed_at=now,
                )
        history = await self._store.read_bars(holder.id, RATES_SYMBOL, timeframe=RATES_TIMEFRAME)
        self._rates = (history.ts, history.close)
        self._rates_valid_until = valid_until

    async def risk_free_rate(self, on: date | None = None) -> float:
        now = self._now()
        if self._rates is None or self._rates_valid_until is None or now >= self._rates_valid_until:
            await self._single(("rates",), self._load_rates)
        if self._rates is None:
            return 0.0
        days, rates = self._rates
        # Forward fill: the last observation on or before the day.
        index = int(np.searchsorted(days, date_to_epoch(on or now.date()), side="right")) - 1
        return float(rates[index]) if index >= 0 else 0.0
