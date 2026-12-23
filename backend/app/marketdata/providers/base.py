"""Provider contract: what a market data source adapter looks like.

An adapter is a thin, stateless translation layer for one upstream source. It never paces, retries,
caches or falls back on its own: pacing and failure classification live in the :class:`Fetcher` it is
given, chains and caching live in the service. Adapters therefore only

1. map an :class:`~app.marketdata.types.InstrumentRef` to the source's own symbol
   (:meth:`MarketDataProvider.provider_symbol`),
2. build requests and hand them to the fetcher,
3. parse and validate the response into the value types of ``app.marketdata.types``, raising the
   errors below when the content is unusable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from enum import StrEnum
from typing import Any, ClassVar, Protocol, runtime_checkable

from app.marketdata.types import ActionData, BarData, InstrumentRef, NewsData, QuoteData, SearchHit


class Capability(StrEnum):
    QUOTES = "quotes"
    DAILY_BARS = "daily_bars"
    INTRADAY_BARS = "intraday_bars"
    SEARCH = "search"
    LOOKUP = "lookup"
    UNIVERSE = "universe"
    SPLITS = "splits"
    DIVIDENDS = "dividends"
    PROFILE = "profile"
    FINANCIALS = "financials"
    NEWS = "news"
    RATES = "rates"


#: Request priorities understood by the fetcher. Backfill never starves interactive requests or polling.
PRIORITY_INTERACTIVE = "interactive"
PRIORITY_POLLING = "polling"
PRIORITY_BACKFILL = "backfill"

#: Price basis of a provider's daily bars.
BASIS_SPLIT = "split"  # split-adjusted, not dividend-adjusted: the platform's canonical basis
BASIS_RAW = "raw"  # as traded; the service adjusts it with known splits before storing
BASIS_TOTAL = "total"  # split- and dividend-adjusted; never stored as canonical bars


class ProviderError(Exception):
    """Base class of everything an adapter or the fetcher may raise."""

    def __init__(self, message: str = "", *, provider: str = "") -> None:
        super().__init__(message)
        self.provider = provider


class RateLimitedError(ProviderError):
    """HTTP 429 or a vendor quota message. The host group's circuit opens."""

    def __init__(self, message: str = "", *, provider: str = "", retry_after: float | None = None) -> None:
        super().__init__(message, provider=provider)
        self.retry_after = retry_after


class BlockedError(ProviderError):
    """HTTP 403 / 451 or a challenge page. The circuit opens for hours; nothing is evaded."""


class UnavailableError(ProviderError):
    """Timeout, connection failure or HTTP 5xx."""


class SymbolNotSupportedError(ProviderError):
    """The source does not know this instrument (negative-cached, no circuit penalty)."""


class NoDataError(ProviderError):
    """Valid symbol but an empty answer for this particular request."""


class UnknownBatchSymbolError(NoDataError):
    """A batch was rejected because of an unknown symbol in it, and the source does not say which."""


class SchemaChangedError(ProviderError):
    """The response no longer has the expected shape."""


class NotSupportedError(ProviderError):
    """The adapter does not implement this capability."""


@runtime_checkable
class Fetcher(Protocol):
    """Paced, classified HTTP GET. The only way adapters talk to the network.

    ``group`` is the host group used for pacing and circuit breaking (usually the host name). Both
    methods return only for a 2xx response and otherwise raise :class:`RateLimitedError`,
    :class:`BlockedError` or :class:`UnavailableError`. ``get_json`` raises
    :class:`SchemaChangedError` when the body is not JSON.
    """

    async def get_text(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
        encoding: str | None = None,
    ) -> str: ...

    async def get_json(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
    ) -> Any: ...


@runtime_checkable
class MarketDataProvider(Protocol):
    #: Short stable id: ``nasdaq``, ``tencent``, ``coinbase``, ``treasury``, ``synthetic`` …
    name: ClassVar[str]
    capabilities: ClassVar[frozenset[Capability]]
    #: Asset classes the adapter can serve (``equity``, ``etf``, ``index``, ``crypto``, ``synthetic``).
    asset_classes: ClassVar[frozenset[str]]
    #: Host groups the adapter talks to (for status display and per-provider switches).
    host_groups: ClassVar[tuple[str, ...]]
    max_quote_batch: ClassVar[int]
    #: Basis of :meth:`daily_bars` (``BASIS_*``).
    bar_basis: ClassVar[str]
    requires_key: ClassVar[bool]
    #: True when quotes are delayed by the source (about 15 minutes for most free sources).
    delayed: ClassVar[bool]
    #: How long after a session its quotes have come to rest at the closing price, where they stay until the next one.
    #: ``None`` when they follow the trades after hours: they do not tell the closing price then.
    closes_after: ClassVar[timedelta | None]
    #: True when :meth:`splits` knows the whole history of an instrument; False for a calendar of recent
    #: and announced splits. As-traded bars and old dividends need a complete history to be converted.
    complete_split_history: ClassVar[bool]

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        """The source's symbol for the instrument, or ``None`` when it cannot serve it."""
        ...

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        """Quotes keyed by canonical symbol; instruments without a usable price are omitted."""
        ...

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        """Completed daily bars with session date in ``[start, end]`` on :attr:`bar_basis`."""
        ...

    async def newest_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData | None:
        """The last part of :meth:`daily_bars`, as much as one request brings; ``None`` when one request
        brings all of it anyway. Asking for the whole range afterwards must not repeat the request."""
        ...

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        """Intraday bars of one session (the latest when ``day`` is ``None``)."""
        ...

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]: ...

    async def lookup(self, symbol: str) -> SearchHit | None:
        """Exact lookup of a canonical symbol (used when a symbol is seen for the first time)."""
        ...

    async def listings(self, symbols: Sequence[str]) -> dict[str, SearchHit]:
        """Reference data with English names of several canonical symbols from one request; what the source
        does not know is omitted. Needed only of sources whose :meth:`search` answers in another language."""
        ...

    async def universe(self) -> list[SearchHit]:
        """The source's full listing (used to seed the local instrument table)."""
        ...

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]: ...

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        """Cash dividends per share **as paid** on the ex-date; the service restates them for later splits."""
        ...

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]: ...

    async def financials(self, instrument: InstrumentRef) -> dict[str, Any]: ...

    async def news(self, instrument: InstrumentRef | None, *, limit: int = 20) -> list[NewsData]: ...

    async def rates(self, start: date, end: date) -> list[tuple[date, float]]:
        """Annualized short-term risk-free rate observations as fractions (0.045 = 4.5 %)."""
        ...


class BaseProvider:
    """Convenience base class: every capability raises :class:`NotSupportedError` until overridden."""

    name: ClassVar[str] = ""
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    asset_classes: ClassVar[frozenset[str]] = frozenset({"equity", "etf"})
    host_groups: ClassVar[tuple[str, ...]] = ()
    max_quote_batch: ClassVar[int] = 20
    bar_basis: ClassVar[str] = BASIS_SPLIT
    requires_key: ClassVar[bool] = False
    delayed: ClassVar[bool] = True
    closes_after: ClassVar[timedelta | None] = None
    complete_split_history: ClassVar[bool] = True

    def _unsupported(self, what: str) -> NotSupportedError:
        return NotSupportedError(f"{self.name} does not provide {what}", provider=self.name)

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return instrument.symbol if instrument.asset_class in self.asset_classes else None

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        raise self._unsupported("quotes")

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        raise self._unsupported("daily bars")

    async def newest_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData | None:
        return None

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        raise self._unsupported("intraday bars")

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        raise self._unsupported("search")

    async def lookup(self, symbol: str) -> SearchHit | None:
        raise self._unsupported("lookup")

    async def listings(self, symbols: Sequence[str]) -> dict[str, SearchHit]:
        raise self._unsupported("reference data in batches")

    async def universe(self) -> list[SearchHit]:
        raise self._unsupported("a universe listing")

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        raise self._unsupported("splits")

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        raise self._unsupported("dividends")

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]:
        raise self._unsupported("profiles")

    async def financials(self, instrument: InstrumentRef) -> dict[str, Any]:
        raise self._unsupported("financials")

    async def news(self, instrument: InstrumentRef | None, *, limit: int = 20) -> list[NewsData]:
        raise self._unsupported("news")

    async def rates(self, start: date, end: date) -> list[tuple[date, float]]:
        raise self._unsupported("rates")
