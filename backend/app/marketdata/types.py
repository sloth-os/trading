"""Value types of the market data layer.

These are plain, picklable values with no I/O. They form the boundary between ``app.marketdata`` and its
consumers: the quant package receives bars as :class:`BarData` arrays, the simulator receives quotes as
:class:`QuoteData`, routers serialize all of them.

Conventions
-----------
* Symbols are canonical and upper case (``AAPL``, ``BRK.B``, ``^SPX``, ``BTC-USD``, ``SYN-ALFA``).
* Bars are **split-adjusted and not dividend-adjusted**; dividends are separate cash events.
* A daily bar is keyed by its session date at 00:00 UTC. ``BarData.ts`` holds epoch seconds (int64).
* Instants are timezone-aware UTC ``datetime`` values.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]

TIMEFRAME_DAILY = "1d"
#: Timeframes the platform stores. Strategies and the simulator use daily bars; intraday bars are a
#: best-effort extra for charts.
TIMEFRAMES = ("1d", "5m", "1m")

ASSET_CLASSES = ("equity", "etf", "index", "crypto", "synthetic")

#: The market data mode until it is decided whether real sources answer.
MODE_CONNECTING = "connecting"

CALENDAR_XNYS = "XNYS"
CALENDAR_24X7 = "24x7"

SECONDS_PER_DAY = 86_400


def date_to_epoch(day: date) -> int:
    """Epoch seconds of ``day`` at 00:00 UTC (the key of a daily bar)."""
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def epoch_to_date(ts: int) -> date:
    return datetime.fromtimestamp(int(ts), tz=UTC).date()


def epoch_to_datetime(ts: int) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=UTC)


@dataclass(frozen=True, slots=True)
class InstrumentRef:
    """An instrument as the rest of the platform sees it (a detached copy of the ``instruments`` row)."""

    id: int
    symbol: str
    name: str = ""
    exchange: str = ""
    asset_class: str = "equity"
    currency: str = "USD"
    timezone: str = "America/New_York"
    calendar: str = CALENDAR_XNYS
    tradable: bool = True
    shortable: bool = True
    fractionable: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def is_crypto(self) -> bool:
        return self.asset_class == "crypto"

    @property
    def is_synthetic(self) -> bool:
        return self.asset_class == "synthetic"

    @property
    def is_24x7(self) -> bool:
        return self.calendar == CALENDAR_24X7


@dataclass(frozen=True, slots=True)
class SearchHit:
    symbol: str
    name: str = ""
    exchange: str = ""
    asset_class: str = "equity"
    currency: str = "USD"
    #: True when the instrument is already in the local reference table.
    known: bool = False


def _empty_f() -> FloatArray:
    return np.empty(0, dtype=np.float64)


def _empty_i() -> IntArray:
    return np.empty(0, dtype=np.int64)


@dataclass(frozen=True, slots=True)
class BarData:
    """A column-oriented OHLCV series of one instrument, ascending by time, without duplicates."""

    symbol: str
    timeframe: str = TIMEFRAME_DAILY
    ts: IntArray = field(default_factory=_empty_i)
    open: FloatArray = field(default_factory=_empty_f)
    high: FloatArray = field(default_factory=_empty_f)
    low: FloatArray = field(default_factory=_empty_f)
    close: FloatArray = field(default_factory=_empty_f)
    volume: FloatArray = field(default_factory=_empty_f)
    #: Provider the series (mostly) came from, for attribution: ``nasdaq``, ``synthetic``, …
    source: str = ""

    def __post_init__(self) -> None:
        n = len(self.ts)
        for name in ("open", "high", "low", "close", "volume"):
            if len(getattr(self, name)) != n:
                raise ValueError(f"BarData column {name!r} has a different length than ts")

    def __len__(self) -> int:
        return len(self.ts)

    @property
    def is_empty(self) -> bool:
        return len(self.ts) == 0

    @property
    def first_date(self) -> date | None:
        return None if self.is_empty else epoch_to_date(int(self.ts[0]))

    @property
    def last_date(self) -> date | None:
        return None if self.is_empty else epoch_to_date(int(self.ts[-1]))

    def window(self, start: date | None = None, end: date | None = None) -> BarData:
        """Bars whose key lies in ``[start, end]`` (both inclusive, either may be ``None``)."""
        lo = 0 if start is None else int(np.searchsorted(self.ts, date_to_epoch(start), side="left"))
        hi = len(self.ts) if end is None else int(np.searchsorted(self.ts, date_to_epoch(end), side="right"))
        if end is not None and self.timeframe != TIMEFRAME_DAILY:
            hi = int(np.searchsorted(self.ts, date_to_epoch(end) + SECONDS_PER_DAY, side="left"))
        return self.slice(lo, hi)

    def slice(self, lo: int, hi: int) -> BarData:
        return BarData(
            symbol=self.symbol,
            timeframe=self.timeframe,
            ts=self.ts[lo:hi],
            open=self.open[lo:hi],
            high=self.high[lo:hi],
            low=self.low[lo:hi],
            close=self.close[lo:hi],
            volume=self.volume[lo:hi],
            source=self.source,
        )

    def tail(self, n: int) -> BarData:
        return self.slice(max(0, len(self.ts) - n), len(self.ts))

    def per_new_share(self, ratio: float, before: datetime) -> BarData:
        """The same with what was traded before ``before`` counted in the shares of a split into ``ratio`` new ones."""
        factor = np.where(self.ts < before.timestamp(), ratio, 1.0)
        return replace(
            self,
            open=self.open / factor,
            high=self.high / factor,
            low=self.low / factor,
            close=self.close / factor,
            volume=self.volume * factor,
        )

    def per_old_share(self, ratio: float) -> BarData:
        """The same counted in shares of which a split makes ``ratio`` new ones, whenever it was."""
        return replace(
            self,
            open=self.open * ratio,
            high=self.high * ratio,
            low=self.low * ratio,
            close=self.close * ratio,
            volume=self.volume / ratio,
        )

    def index_at_or_before(self, day: date) -> int:
        """Index of the last bar keyed on or before ``day``; ``-1`` when there is none."""
        return int(np.searchsorted(self.ts, date_to_epoch(day), side="right")) - 1

    def rows(self) -> list[dict[str, float | int]]:
        """JSON-friendly rows ``{"t", "o", "h", "l", "c", "v"}`` (``t`` in epoch seconds)."""
        return [
            {
                "t": int(self.ts[i]),
                "o": float(self.open[i]),
                "h": float(self.high[i]),
                "l": float(self.low[i]),
                "c": float(self.close[i]),
                "v": float(self.volume[i]),
            }
            for i in range(len(self.ts))
        ]

    @staticmethod
    def from_rows(
        symbol: str,
        rows: list[tuple[int, float, float, float, float, float]],
        *,
        timeframe: str = TIMEFRAME_DAILY,
        source: str = "",
    ) -> BarData:
        """Builds a series from ``(ts, open, high, low, close, volume)`` tuples (sorted, de-duplicated)."""
        if not rows:
            return BarData(symbol=symbol, timeframe=timeframe, source=source)
        dedup = {int(r[0]): r for r in rows}
        ordered = [dedup[k] for k in sorted(dedup)]
        arr = np.asarray([r[1:6] for r in ordered], dtype=np.float64)
        return BarData(
            symbol=symbol,
            timeframe=timeframe,
            ts=np.asarray([r[0] for r in ordered], dtype=np.int64),
            open=arr[:, 0].copy(),
            high=arr[:, 1].copy(),
            low=arr[:, 2].copy(),
            close=arr[:, 3].copy(),
            volume=arr[:, 4].copy(),
            source=source,
        )


@dataclass(frozen=True, slots=True)
class ChartBars:
    """Daily bars to look at, which may be ahead of what may be calculated with."""

    bars: BarData
    #: Bars from before a split may still be on the old price level: the splits have not been checked.
    preliminary: bool = False
    #: Checked bars or older ones are on their way: ask again.
    loading: bool = False


@dataclass(frozen=True, slots=True)
class QuoteData:
    """The latest known price of an instrument.

    ``ts`` is the market time of the price as reported by the source, ``observed_at`` the instant the
    platform fetched it. ``market_state`` is one of ``pre``, ``regular``, ``post``, ``closed`` (24×7
    instruments are always ``regular``).
    """

    symbol: str
    ts: datetime
    observed_at: datetime
    price: float
    bid: float | None = None
    ask: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    volume: float | None = None
    market_state: str = "closed"
    source: str = ""
    #: True when the source is known to delay prices (most free sources: about 15 minutes).
    delayed: bool = True

    @property
    def change(self) -> float | None:
        return None if not self.prev_close else self.price - self.prev_close

    @property
    def change_pct(self) -> float | None:
        return None if not self.prev_close else self.price / self.prev_close - 1.0

    def per_new_share(self, ratio: float) -> QuoteData:
        """The same quote counted in the shares of a split into ``ratio`` new ones."""

        def new(price: float | None) -> float | None:
            return None if price is None else price / ratio

        return replace(
            self,
            price=self.price / ratio,
            bid=new(self.bid),
            ask=new(self.ask),
            open=new(self.open),
            high=new(self.high),
            low=new(self.low),
            prev_close=new(self.prev_close),
            volume=None if self.volume is None else self.volume * ratio,
        )


@dataclass(frozen=True, slots=True)
class ActionData:
    """A corporate action. ``kind`` is ``split`` (``value`` = new shares per old share) or ``dividend``
    (``value`` = cash per share). Sources and the store hold dividends as paid on the ex-date; the facade
    (:meth:`app.marketdata.api.MarketData.actions`) returns them on the split-adjusted basis of the bars."""

    symbol: str
    ex_date: date
    kind: str
    value: float
    source: str = ""
    #: Of a stored split: since when the bars that are given out carry it. ``None``: since its ex-date began.
    carried_from: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class NewsData:
    """A headline from an external source. The text is untrusted."""

    uid: str
    symbol: str
    published_at: datetime
    title: str
    url: str = ""
    source: str = ""
    summary: str = ""


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """One trading session of a calendar."""

    day: date
    open: datetime
    close: datetime
    early_close: bool = False


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    name: str
    enabled: bool
    capabilities: tuple[str, ...] = ()
    ok_count: int = 0
    error_count: int = 0
    last_ok_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str = ""
    cooldown_until: datetime | None = None
    requires_key: bool = False
    note: str = ""
