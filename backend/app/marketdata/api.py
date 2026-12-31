"""The market data facade: the only interface other packages use to read market data.

The implementation (``app.marketdata.service.MarketDataService``) owns provider adapters, pacing,
circuit breakers, the bar cache in the database, the in-memory quote cache and the background poller.
Consumers depend on the protocols below, which makes them easy to fake in tests.

Rules every implementation follows:

* **Users never fan out to upstream sources.** Reads are served from the cache; a cache miss triggers at
  most one shared upstream request per key (single flight), paced per host.
* **Daily bars are split-adjusted and not dividend-adjusted.** ``end`` is an inclusive session date. The
  current, still-forming session is never returned by :meth:`MarketData.bars`.
* **No look-ahead helpers.** Callers that work "as of" a virtual time pass ``end`` (bars), ``before``
  (news) explicitly; nothing here reads the wall clock on their behalf.
* **Synthetic data is labelled.** Instruments of asset class ``synthetic`` and everything served while
  ``mode == "synthetic"`` come from the deterministic generator and carry ``source == "synthetic"``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from app.marketdata.mode import Decision
from app.marketdata.types import (
    ActionData,
    BarData,
    ChartBars,
    InstrumentRef,
    NewsData,
    ProviderStatus,
    QuoteData,
    SearchHit,
    SessionInfo,
)

QuoteListener = Callable[[Sequence[QuoteData]], Awaitable[None] | None]
#: ``await rule(answered, apply)`` calls ``apply`` with the decision of :func:`app.marketdata.mode.decide`, or not at
#: all while there is none. Whoever knows the accounts supplies it and keeps them from changing meanwhile.
ModeRule = Callable[[bool | None, Callable[[Decision], None]], Awaitable[None]]
#: Called when the mode has changed at run time, or real prices have become available or unavailable.
ModeListener = Callable[[], Awaitable[None]]


@runtime_checkable
class TradingCalendar(Protocol):
    """Sessions of one market. Dates are exchange-local session dates, instants are UTC."""

    name: str
    tz: ZoneInfo

    def is_session(self, day: date) -> bool: ...

    def session(self, day: date) -> SessionInfo | None:
        """Open and close instants of ``day``; ``None`` when the market is closed that day."""
        ...

    def sessions_between(self, start: date, end: date) -> list[date]:
        """Session dates in ``[start, end]``, ascending."""
        ...

    def next_session(self, day: date) -> date:
        """First session strictly after ``day``."""
        ...

    def previous_session(self, day: date) -> date:
        """Last session strictly before ``day``."""
        ...

    def session_on_or_after(self, day: date) -> date: ...

    def session_on_or_before(self, day: date) -> date: ...

    def add_sessions(self, day: date, n: int) -> date:
        """The session ``n`` sessions after (``n > 0``) or before (``n < 0``) ``day``; ``day`` itself is
        first snapped forward to a session."""
        ...

    def is_open(self, at: datetime) -> bool:
        """True while the regular session is open at ``at``."""
        ...

    def market_state(self, at: datetime) -> str:
        """``pre`` | ``regular`` | ``post`` | ``closed`` (24×7 calendars are always ``regular``)."""
        ...

    def session_at(self, at: datetime) -> SessionInfo | None:
        """The session whose regular hours contain ``at``."""
        ...

    def next_open(self, at: datetime) -> datetime:
        """The first session open strictly after ``at``."""
        ...

    def last_completed_session(self, at: datetime) -> date | None:
        """The latest session whose close is at or before ``at``."""
        ...


class PriceSource(Protocol):
    """The part of :class:`MarketData` that depends on whose prices they are: those of the server, as of today or of a
    past moment (:meth:`MarketData.prices_as_of`), or those of a generated market with a seed of its own."""

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData: ...

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        allow_fetch: bool = True,
    ) -> dict[str, BarData]: ...

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None: ...

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]: ...


@runtime_checkable
class MarketData(Protocol):
    # ------------------------------------------------------------------ lifecycle and status

    @property
    def mode(self) -> str:
        """Effective mode: ``live`` | ``hybrid`` | ``synthetic``; ``connecting`` while it is not decided yet
        whether real sources answer."""
        ...

    @property
    def splits_told(self) -> int:
        """How many splits the listeners have been told of (:meth:`add_split_listener`). No price of an ex-date is given
        out before: whoever has read shares first and their prices afterwards compares this number, and reads again
        when it has changed."""
        ...

    async def ready(self) -> str:
        """Waits until the effective mode is decided and returns it. Every read that waits for a source does
        this by itself; code that acts on :attr:`mode` calls it first."""
        ...

    def answering(self, symbol: str | None = None) -> bool:
        """Whether a source of prices for ``symbol`` (without one: for US stocks) answered when it was last asked,
        or none has been asked yet. While it is false, prices keep their last value. Never performs I/O."""
        ...

    async def start(self) -> None:
        """Starts background work (quote poller, refresh jobs, self-test) and does not wait for any source.
        Idempotent."""
        ...

    async def stop(self) -> None: ...

    async def status(self) -> list[ProviderStatus]: ...

    def reset_provider(self, name: str) -> None:
        """An operator's override: closes the circuits of the source's hosts, so that it is asked again at
        once. Nothing to do for a disabled source; raises ``NotFound(code="unknown_provider")``."""
        ...

    # ------------------------------------------------------------------ calendars

    def calendar(self, name: str = "XNYS") -> TradingCalendar: ...

    def calendar_for(self, instrument: InstrumentRef) -> TradingCalendar: ...

    # ------------------------------------------------------------------ instruments

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]: ...

    async def resolve(self, symbol: str) -> InstrumentRef:
        """Returns the instrument for a symbol, creating the reference row on first use.

        Accepts common spellings (``brk-b``, ``BRK/B`` → ``BRK.B``; ``^GSPC`` → ``^SPX``). Raises
        ``NotFound(code="unknown_symbol")`` when no enabled source knows the symbol.
        """
        ...

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]:
        """Like :meth:`resolve` for several symbols, keyed by the symbol **as given** (upper-cased).
        Unknown symbols are omitted."""
        ...

    async def instruments_by_id(self, ids: Iterable[int]) -> dict[int, InstrumentRef]: ...

    # ------------------------------------------------------------------ bars

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData:
        """Completed bars keyed in ``[start, end]`` (inclusive); with ``limit``, the last ``limit`` of them.

        Downloads and caches missing history on first use (``allow_fetch=False`` serves the cache only).
        Returns an empty series when nothing is available; raises ``NotFound`` only for unknown symbols.
        """
        ...

    async def chart_bars(self, symbol: str, *, end: date | None = None, limit: int | None = None) -> ChartBars:
        """Daily bars for a chart, for the eye only: at the first use of a symbol the newest ones as soon as they
        are there, before their splits are checked and before the older history has arrived.

        Nothing may be calculated, traded or stored from them; everything else uses :meth:`bars`, which waits.
        """
        ...

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        """Bars for several symbols keyed by canonical symbol. Unknown symbols are omitted."""
        ...

    def prices_as_of(self, moment: datetime) -> PriceSource:
        """The same bars, volumes and corporate actions per share of ``moment``: a split that the bars have come to
        carry since then changes nothing. For whoever keeps shares and prices of that time and has no part in the
        split: with :meth:`bars` they would see all prices jump on its ex-date, those of long ago too."""
        ...

    async def awaited_bars(self, symbols: Iterable[str], day: date) -> set[str]:
        """The symbols whose daily bar of the session ``day`` is missing and may still come: no source has answered since
        its prices settled, or it is the latest session. Without it one cannot tell whether they have traded then.
        Performs no download: ask for the bars first."""
        ...

    async def intraday(self, symbol: str, *, day: date | None = None) -> BarData:
        """Best-effort intraday bars (1- or 5-minute) of one session for charts; may be empty."""
        ...

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None: ...

    # ------------------------------------------------------------------ quotes

    async def quotes(
        self, symbols: Sequence[str], *, max_age: float | None = None, at_once: bool = False
    ) -> dict[str, QuoteData]:
        """Latest quotes keyed by canonical symbol.

        Served from memory when younger than ``max_age`` seconds (default: the configured quote TTL),
        otherwise refreshed in batches. Symbols without any usable price are omitted. Also registers
        interest in the symbols (see :meth:`watch`).

        ``at_once``: for whoever shows the prices. A refresh waits its turn at the source, seconds at times;
        quotes that have only just become too old are returned meanwhile and replaced in the background.
        """
        ...

    def cached_quote(self, symbol: str) -> QuoteData | None:
        """The quote in memory, however old. Never performs I/O."""
        ...

    async def closing_quotes(self, symbols: Sequence[str]) -> dict[str, QuoteData]:
        """Quotes with the closing price of the last completed session of each instrument, by canonical symbol.

        The latest quote does not tell it: right after the close it is from before, and some sources go on with the
        trades after hours. An instrument is left out until its closing price has settled (twenty minutes after the
        close at real prices, at once at generated ones), and when none of the sources that answer rests at it. Then
        only the daily bar tells it. Coins never close.
        """
        ...

    def watch(self, symbols: Iterable[str], *, tier: str = "hot", ttl: float = 180.0) -> None:
        """Asks the poller to keep these symbols fresh for ``ttl`` seconds (``hot`` ≈ every tick,
        ``warm`` ≈ every minute). The simulator re-registers symbols with working orders or positions."""
        ...

    def add_quote_listener(self, listener: QuoteListener) -> None:
        """Calls ``listener`` with every batch of refreshed quotes (after the cache was updated)."""
        ...

    # ------------------------------------------------------------------ loading ahead

    def preload(self, symbols: Iterable[str]) -> None:
        """Loads quotes and daily history of ``symbols`` in the background, after everything somebody waits
        for. Nothing to do in ``synthetic`` mode or without the poller. Returns at once."""
        ...

    def loading(self, symbols: Iterable[str], *, history: bool = False) -> set[str]:
        """Those of ``symbols`` (canonical) that wait for a price: their first one, or a new one because the last
        dates from before the market opened or from minutes ago. With ``history``, those whose daily bars
        :meth:`preload` has not loaded yet. Never performs I/O."""
        ...

    def has_news_source(self, instrument: InstrumentRef) -> bool:
        """Whether a source of headlines about ``instrument`` is in use and has not failed to answer when it
        was last asked. Never performs I/O."""
        ...

    # ------------------------------------------------------------------ corporate actions, reference data

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        """Corporate actions with ex-date in ``[start, end]``, ascending. Dividends are restated for later
        splits, so that amount x split-adjusted position is the cash that was paid."""
        ...

    async def refresh_actions(self, symbol: str, *, since: datetime) -> bool:
        """Ask for the corporate actions of ``symbol`` again unless the sources have told them after ``since``: some
        tell a split or a dividend on its ex-date only. ``False`` when they do not answer."""
        ...

    async def splits_between(self, start: date, end: date) -> list[ActionData]:
        """The real splits with an ex-date in ``[start, end]`` that are known by now, of all instruments, ascending.
        Nobody is asked for others: a split that a source tells on its ex-date goes to the listeners
        (:meth:`add_split_listener`)."""
        ...

    async def seen_since(self, symbol: str, moment: datetime) -> bool:
        """Whether a price of ``symbol`` made at ``moment`` or later has been given out, before the last start too."""
        ...

    def awaits_split(self, symbol: str) -> date | None:
        """The day of the latest price of ``symbol`` while that price is held back: it is on another basis than what is
        stored, and nobody has told of a split yet. The bars from that day on may show a crash that is none."""
        ...

    async def confirm_split(self, split: ActionData, *, since: datetime) -> ActionData | None:
        """The split of this ex-date as it is known now, ``None`` when it has been put off or given up. One that was
        only announced is asked for again unless its calendar has answered after ``since``."""
        ...

    async def news(
        self, symbol: str | None = None, *, limit: int = 20, before: datetime | None = None
    ) -> list[NewsData]:
        """Recent headlines, newest first; with ``before``, only items published earlier."""
        ...

    async def profile(self, symbol: str) -> dict[str, Any]:
        """Company or fund profile (name, sector, industry, description, market cap …); ``{}`` if unknown."""
        ...

    async def financials(self, symbol: str) -> dict[str, Any]:
        """Key financial statement figures by period; ``{}`` when unavailable."""
        ...

    async def risk_free_rate(self, on: date | None = None) -> float:
        """Annualized short-term risk-free rate as a fraction (3-month Treasury bill), ``0.0`` if unknown."""
        ...


@runtime_checkable
class ModeControl(Protocol):
    """How the accounts take part in the choice between real and generated prices (:mod:`app.marketdata.mode`)."""

    @property
    def mode(self) -> str: ...

    @property
    def configured_mode(self) -> str: ...

    @property
    def mode_reason(self) -> str: ...

    @property
    def real_prices_available(self) -> bool:
        """``auto`` serves generated prices although the sources answered when they were last asked."""
        ...

    def answering(self, symbol: str | None = None) -> bool: ...

    def set_mode_rule(self, rule: ModeRule) -> None:
        """Let the accounts take part in the decision of ``auto``. Call it before the start."""
        ...

    def add_mode_listener(self, listener: ModeListener) -> None: ...

    async def use_real_prices(self) -> bool:
        """Repeat the decision after an administrator has chosen real prices. Returns whether the mode changed."""
        ...

    def hold_kinds(self, kinds: Mapping[str, str]) -> None:
        """Hybrid mode: from now on the prices of these symbols are of the given kind (``real`` or ``generated``),
        because accounts hold them. Every other symbol is served by whatever source has it."""
        ...
