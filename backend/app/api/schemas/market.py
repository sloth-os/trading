"""Request and response models of the market data and watchlist routes.

Market data and analytics are JSON numbers (they are not exact). Bar times ``t`` are epoch seconds in UTC
(a daily bar is keyed by its session date at 00:00 UTC); other instants are ISO 8601 strings.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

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
    "MarketSourceOut",
    "MoverOut",
    "NewsOut",
    "OverviewOut",
    "PresetUniverseIn",
    "QuoteOut",
    "QuotesOut",
    "ScreenColumnIn",
    "ScreenExpressionOut",
    "ScreenIn",
    "ScreenOut",
    "ScreenRowOut",
    "SearchHitOut",
    "SkippedSymbolOut",
    "SymbolsUniverseIn",
    "WatchlistCreateIn",
    "WatchlistItemOut",
    "WatchlistItemsIn",
    "WatchlistOut",
    "WatchlistUniverseIn",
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
    #: ``null`` while no history is stored: it is downloaded when bars are asked for.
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
    preliminary: bool = Field(
        description="The splits of these bars have not been checked: prices before a split may be too high. "
        "Only with `preliminary=true`; for looking at, not for calculating."
    )
    loading: bool = Field(description="Checked or older bars are on their way: ask again in a few seconds.")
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


# --- screener ---------------------------------------------------------------------------------------


class SymbolsUniverseIn(RequestModel):
    kind: Literal["symbols"]
    symbols: Annotated[list[SymbolText], Field(min_length=1, max_length=200)]


class WatchlistUniverseIn(RequestModel):
    """One of the caller's watchlists."""

    kind: Literal["watchlist"]
    watchlist_id: int


class PresetUniverseIn(RequestModel):
    """``broad_market``: index, bond, gold and bitcoin proxies (generated ones in a synthetic world);
    ``sector_funds``: the US sector funds; ``synthetic``: the instruments of the built-in synthetic market;
    ``watchlists``: every symbol on the caller's watchlists."""

    kind: Literal["preset"]
    preset: Literal["broad_market", "sector_funds", "synthetic", "watchlists"]


ExpressionText = Annotated[str, Field(min_length=1, max_length=2000)]


class ScreenColumnIn(RequestModel):
    #: Heading echoed in the response.
    label: Annotated[str, Field(min_length=1, max_length=40)]
    #: A numeric strategy-language expression.
    expr: ExpressionText


class ScreenIn(RequestModel):
    """A filter, a rank or both are required."""

    world_id: int = 1
    universe: Annotated[SymbolsUniverseIn | WatchlistUniverseIn | PresetUniverseIn, Field(discriminator="kind")]
    #: A condition, for example ``close > sma(close, 200)``: only symbols for which it holds are returned.
    filter: ExpressionText | None = None
    #: A number to order the rows by, for example ``roc(close, 126)``.
    rank: ExpressionText | None = None
    direction: Literal["asc", "desc"] = "desc"
    columns: Annotated[list[ScreenColumnIn], Field(max_length=6)] = Field(default_factory=list)
    limit: Annotated[int, Field(ge=1, le=200)] = 50

    @model_validator(mode="after")
    def _has_an_expression(self) -> ScreenIn:
        if self.filter is None and self.rank is None:
            raise ValueError("give a filter, a rank or both")
        return self


class ScreenExpressionOut(ApiModel):
    """How one expression of the request was understood."""

    role: Literal["filter", "rank", "column"]
    label: str
    expr: str
    ok: bool
    type: Literal["series", "bool", "number"] | None = None
    #: Bars the expression needs before its first value.
    warmup: int | None = None
    error: ExpressionErrorOut | None = None


class ScreenRowOut(ApiModel):
    symbol: str
    name: str
    asset_class: str
    #: The daily bar the row was computed on: the last completed one visible in the world.
    bar_date: date
    close: float
    change: float | None
    #: A fraction: 0.012 = +1.2 %.
    change_pct: float | None
    rank: float | None
    #: One value per requested column; ``null`` where it is undefined.
    values: list[float | None]
    source: str


class SkippedSymbolOut(ApiModel):
    symbol: str
    reason: Literal["unknown_symbol", "not_loaded", "no_data", "insufficient_history", "evaluation_error", "time_limit"]
    message: str


class ScreenOut(ApiModel):
    world_id: int
    #: The world's present; no bar after it was used.
    as_of_ts: UtcDateTime
    last_session: date | None
    #: Name of the universe.
    universe: str
    #: Symbols in the universe.
    requested: int
    #: Symbols the filter and the rank were computed for.
    evaluated: int
    #: Symbols that passed the filter; ``rows`` holds at most ``limit`` of them.
    passed: int
    #: Symbols whose history is still being fetched in the background: ask again for complete results.
    loading: int
    #: Data source labels of the evaluated bars, for example ``nasdaq`` or ``synthetic``.
    sources: list[str]
    #: Filter, rank and columns in this order. With an invalid filter or rank nothing is evaluated.
    expressions: list[ScreenExpressionOut]
    rows: list[ScreenRowOut]
    skipped: list[SkippedSymbolOut]


class NewsOut(ApiModel):
    """A headline from an external source; the text is untrusted and must be rendered as plain text."""

    uid: str
    symbol: str
    published_at: UtcDateTime
    title: str
    url: str
    source: str
    summary: str


MissingDetail = Literal["sector", "description", "statements", "headlines"]


class FundamentalsOut(ApiModel):
    symbol: str
    world_id: int
    profile: dict[str, Any]
    financials: dict[str, Any]
    #: Why figures are missing in a replay world (they are not stored point in time).
    withheld: list[str]
    #: What no source that answers at the moment offers for this instrument.
    missing: list[MissingDetail]


class MoverOut(ApiModel):
    symbol: str
    name: str
    price: float
    change_pct: float | None
    ts: UtcDateTime | None


class OverviewOut(ApiModel):
    world_id: int
    now_ts: UtcDateTime
    #: The main indices and a fixed list of broad-market proxies; entries without a cached price are left out.
    indices: list[MoverOut]
    #: The caller's watchlist symbols, biggest moves first.
    watchlist: list[MoverOut]
    #: Entries of both lists whose first prices are still being loaded: ask again soon.
    loading: int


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


class MarketSourceOut(ApiModel):
    """Health of one market data source, for administrators."""

    name: str
    enabled: bool
    capabilities: list[str]
    ok_count: int
    error_count: int
    last_ok_at: UtcDateTime | None
    last_error_at: UtcDateTime | None
    last_error: str
    #: Set while the source is not asked after failures, a rate limit or a block.
    cooldown_until: UtcDateTime | None
    requires_key: bool
    note: str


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


class WatchlistItemsIn(RequestModel):
    """Symbols to add to a watchlist."""

    symbols: Annotated[list[SymbolText], Field(min_length=1, max_length=200)]


class WatchlistUpdateIn(RequestModel):
    name: Annotated[str | None, Field(min_length=1, max_length=64)] = None
    #: Place among the caller's watchlists (0 = first).
    position: Annotated[int | None, Field(ge=0, le=1000)] = None
    #: The complete new order of the list's symbols.
    symbols: Annotated[list[SymbolText] | None, Field(max_length=200)] = None
