"""Request and response models of the market data and watchlist routes.

Market data and analytics are JSON numbers (they are not exact). Bar times ``t`` are epoch seconds in UTC
(a daily bar is keyed by its session date at 00:00 UTC); other instants are ISO 8601 strings.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import Field

from app.api.schemas.common import ApiModel, RequestModel, UtcDateTime

__all__ = [
    "BarOut",
    "BarsOut",
    "ClockOut",
    "CoverageOut",
    "ExpressionErrorOut",
    "FundamentalsOut",
    "IndicatorIn",
    "IndicatorOut",
    "IndicatorsIn",
    "IndicatorsOut",
    "InstrumentOut",
    "MoverOut",
    "NewsOut",
    "OverviewOut",
    "QuoteOut",
    "QuotesOut",
    "SearchHitOut",
    "WatchlistCreateIn",
    "WatchlistItemOut",
    "WatchlistOut",
    "WatchlistUpdateIn",
]

Timeframe = Literal["1d", "5m", "1m"]
Basis = Literal["split", "total"]
SymbolText = Annotated[str, Field(min_length=1, max_length=32)]


class SearchHitOut(ApiModel):
    symbol: str
    name: str
    exchange: str
    asset_class: str
    currency: str
    #: True when the instrument is already in the local catalogue.
    known: bool


class CoverageOut(ApiModel):
    """The daily history visible in the world."""

    timeframe: Timeframe
    first_date: date | None
    last_date: date | None
    bars: int
    source: str


class InstrumentOut(ApiModel):
    symbol: str
    name: str
    exchange: str
    asset_class: str
    currency: str
    timezone: str
    calendar: str
    tradable: bool
    shortable: bool
    fractionable: bool
    #: True for generated instruments and for stand-in data of an installation in synthetic mode.
    synthetic: bool
    world_id: int
    #: ``null`` when the history could not be loaded right now.
    coverage: CoverageOut | None


class QuoteOut(ApiModel):
    symbol: str
    price: float
    bid: float | None
    ask: float | None
    open: float | None
    high: float | None
    low: float | None
    prev_close: float | None
    volume: float | None
    change: float | None
    #: A fraction: 0.012 = +1.2 %.
    change_pct: float | None
    #: Market time of the price (world time).
    ts: UtcDateTime
    observed_at: UtcDateTime
    market_state: Literal["pre", "regular", "post", "closed"]
    source: str
    delayed: bool


class QuotesOut(ApiModel):
    world_id: int
    quotes: list[QuoteOut]
    #: Requested symbols that are unknown in this world or have no price.
    missing: list[str]


class BarOut(ApiModel):
    t: int
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float


class BarsOut(ApiModel):
    symbol: str
    timeframe: Timeframe
    basis: Basis
    world_id: int
    source: str
    bars: list[BarOut]


class IndicatorIn(RequestModel):
    #: Label echoed in the response (a legend entry).
    name: Annotated[str, Field(min_length=1, max_length=64)]
    #: A strategy-language expression, for example ``sma(close, 50)``.
    expr: Annotated[str, Field(min_length=1, max_length=2000)]


class IndicatorsIn(RequestModel):
    symbol: SymbolText
    world_id: int = 1
    timeframe: Timeframe = "1d"
    start: date | None = None
    end: date | None = None
    #: The last ``limit`` bars of the window are returned.
    limit: Annotated[int, Field(ge=1, le=5000)] = 500
    expressions: Annotated[list[IndicatorIn], Field(min_length=1, max_length=8)]
    #: Values for parameter names used by the expressions.
    params: Annotated[dict[str, float], Field(max_length=32)] = Field(default_factory=dict)


class ExpressionErrorOut(ApiModel):
    message: str
    #: Zero-based character offset in the expression, when one place is responsible.
    position: int | None


class IndicatorOut(ApiModel):
    name: str
    expr: str
    ok: bool
    #: ``series`` (numbers), ``bool`` (conditions, as 1 / 0) or ``number`` (a constant, repeated).
    type: Literal["series", "bool", "number"] | None = None
    #: Bars the expression needs before its first value.
    warmup: int | None = None
    #: One value per entry of ``t``; ``null`` where the indicator is undefined.
    values: list[float | None] | None = None
    error: ExpressionErrorOut | None = None


class IndicatorsOut(ApiModel):
    symbol: str
    timeframe: Timeframe
    world_id: int
    t: list[int]
    series: list[IndicatorOut]


class NewsOut(ApiModel):
    """A headline from an external source; the text is untrusted and must be rendered as plain text."""

    uid: str
    symbol: str
    published_at: UtcDateTime
    title: str
    url: str
    source: str
    summary: str


class FundamentalsOut(ApiModel):
    symbol: str
    world_id: int
    profile: dict[str, Any]
    financials: dict[str, Any]
    #: Why figures are missing in a replay world (they are not stored point in time).
    withheld: list[str]


class MoverOut(ApiModel):
    symbol: str
    name: str
    price: float
    change_pct: float | None
    ts: UtcDateTime | None


class OverviewOut(ApiModel):
    world_id: int
    now_ts: UtcDateTime
    #: A fixed list of broad-market proxies; entries without a cached price are left out.
    indices: list[MoverOut]
    #: The caller's watchlist symbols, biggest moves first.
    watchlist: list[MoverOut]


class ClockOut(ApiModel):
    world_id: int
    kind: Literal["live", "replay"]
    now_ts: UtcDateTime
    #: ``pre`` | ``regular`` | ``post`` | ``closed``; a replay world always stands at a close.
    state: Literal["pre", "regular", "post", "closed"]
    last_session: date | None
    next_open_ts: UtcDateTime | None
    next_close_ts: UtcDateTime | None
    status: Literal["running", "paused", "finished"]
    phase: str
    calendar: str


# --- watchlists -------------------------------------------------------------------------------------


class WatchlistItemOut(ApiModel):
    symbol: str
    name: str
    asset_class: str
    position: int
    added_at: UtcDateTime


class WatchlistOut(ApiModel):
    id: int
    name: str
    position: int
    created_at: UtcDateTime
    items: list[WatchlistItemOut]


class WatchlistCreateIn(RequestModel):
    name: Annotated[str, Field(min_length=1, max_length=64)]
    symbols: Annotated[list[SymbolText], Field(max_length=100)] = Field(default_factory=list)


class WatchlistUpdateIn(RequestModel):
    name: Annotated[str | None, Field(min_length=1, max_length=64)] = None
    #: Place among the caller's watchlists (0 = first).
    position: Annotated[int | None, Field(ge=0, le=1000)] = None
    #: The complete new order of the list's symbols.
    symbols: Annotated[list[SymbolText] | None, Field(max_length=200)] = None
