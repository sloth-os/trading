"""Market data as one world sees it.

:class:`WorldMarket` is the only way routers, bots and AI tools read market data for a world. In the live
world it passes requests on to the market data facade. In a replay world it clips everything to the world
clock: bars end at the last completed session, quotes are synthesized from the cursor bar, news and
corporate actions stop at the world's present, and figures that are not stored point in time are withheld.
A replay world keeps the basis of the day it was created: a share that splits today has other prices for all
of its past from then on, but nobody in the world has got new shares for old ones. A world with a generated
market of its own gets its prices from there (:func:`price_source`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from app.core.errors import NotFound
from app.marketdata.api import MarketData, PriceSource, TradingCalendar
from app.marketdata.private import PrivateMarket
from app.marketdata.returns import total_return_closes
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.types import (
    TIMEFRAME_DAILY,
    ActionData,
    BarData,
    ChartBars,
    InstrumentRef,
    NewsData,
    QuoteData,
    SearchHit,
    epoch_to_date,
)
from app.sim.closes import last_close
from app.sim.worlds import WorldView, book_price, quote_of_books, session_close

__all__ = ["SYNTHETIC_BENCHMARK", "WorldClock", "WorldMarket", "price_source"]

#: Benchmark of synthetic worlds: the generated broad-market fund.
SYNTHETIC_BENCHMARK: Final = "SYN-MKTX"
_NEW_YORK: Final = ZoneInfo("America/New_York")

#: Profile entries that describe the instrument itself rather than its present state.
_TIMELESS_PROFILE_KEYS: Final = frozenset(
    {
        "symbol",
        "name",
        "exchange",
        "asset_class",
        "kind",
        "sector",
        "industry",
        "description",
        "currency",
        "calendar",
        "country",
        "website",
        "source",
        "synthetic",
    }
)
_FINANCIALS_WITHHELD: Final = (
    "Financial statements are not stored point in time; they are hidden in replay worlds so that later "
    "figures cannot leak into the past."
)
_PROFILE_WITHHELD: Final = (
    "Present-day key figures, such as market value and ratios, are hidden in replay worlds so that later "
    "figures cannot leak into the past."
)
_NEWS_WITHHELD_LIMIT: Final = 200


@dataclass(frozen=True, slots=True)
class WorldClock:
    """Session state of a world for clock displays."""

    world_id: int
    kind: str
    now: datetime
    #: ``pre`` | ``regular`` | ``post`` | ``closed``. A replay world always stands at a close.
    state: str
    last_session: date | None
    next_open: datetime | None
    next_close: datetime | None
    status: str
    phase: str


def price_source(market_data: MarketData, view: WorldView) -> PriceSource:
    """Where the bars, volumes and corporate actions of a world come from."""
    if view.market_seed is not None:
        return PrivateMarket(market_data, view.market_seed)
    return market_data.prices_as_of(view.created_at) if view.is_replay and view.created_at else market_data


class WorldMarket:
    """Market data clipped to a world's clock."""

    def __init__(
        self, market_data: MarketData, view: WorldView, *, benchmark_symbol: str = "SPY", at_once: bool = False
    ) -> None:
        """``at_once``: live prices for a page or an order ticket, which do not wait for the next ones of the
        source (see :meth:`app.marketdata.api.MarketData.quotes`). What is settled at a price does wait."""
        self._md = market_data
        self._at_once = at_once
        self._prices = price_source(market_data, view)
        self.view = view
        self._benchmark = benchmark_symbol

    # ------------------------------------------------------------------ clock and calendars

    @property
    def calendar(self) -> TradingCalendar:
        return self._md.calendar(self.view.calendar)

    def calendar_for(self, instrument: InstrumentRef) -> TradingCalendar:
        return self._md.calendar_for(instrument)

    @property
    def benchmark_symbol(self) -> str:
        return SYNTHETIC_BENCHMARK if self.view.synthetic_only else self._benchmark

    def clock(self) -> WorldClock:
        view = self.view
        calendar = self.calendar
        if view.is_live:
            session = calendar.session_at(view.now)
            state = calendar.market_state(view.now)
            next_open: datetime | None = calendar.next_open(view.now)
            next_close = session.close if session is not None else None
            if next_close is None and next_open is not None:
                following = calendar.session_at(next_open)
                next_close = None if following is None else following.close
        else:
            state = "closed"
            next_open = next_close = None
            if view.last_session is not None and not view.finished:
                following = calendar.session(calendar.next_session(view.last_session))
                if following is not None:
                    next_open, next_close = following.open, session_close(calendar, following.day)
        return WorldClock(
            world_id=view.id,
            kind=view.kind,
            now=view.now,
            state=state,
            last_session=view.last_session,
            next_open=next_open,
            next_close=next_close,
            status=view.status,
            phase=view.phase,
        )

    def _clip(self, end: date | None) -> date | None:
        """The latest session date a reader may ask for (``None`` = whatever the facade serves)."""
        if self.view.is_live:
            return end
        last = self.view.last_session
        if last is None:
            raise RuntimeError("a replay world always has a last session")
        return last if end is None else min(end, last)

    # ------------------------------------------------------------------ instruments

    def _check_visible(self, instrument: InstrumentRef) -> InstrumentRef:
        if self.view.synthetic_only and not is_synthetic_symbol(instrument.symbol):
            raise NotFound("Only generated instruments (SYN-...) exist in a synthetic world.", code="unknown_symbol")
        return instrument

    async def resolve(self, symbol: str) -> InstrumentRef:
        """The instrument of ``symbol`` in this world; ``NotFound(code="unknown_symbol")`` otherwise."""
        return self._check_visible(await self._md.resolve(symbol))

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]:
        """Instruments keyed by the symbol as given (upper-cased); unknown or invisible ones are omitted."""
        found = await self._md.resolve_many(symbols)
        if not self.view.synthetic_only:
            return found
        return {key: ref for key, ref in found.items() if is_synthetic_symbol(ref.symbol)}

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        if not self.view.synthetic_only:
            return await self._md.search(query, limit=limit)
        hits = await self._md.search(query, limit=max(limit * 4, 40))
        return [hit for hit in hits if is_synthetic_symbol(hit.symbol)][:limit]

    # ------------------------------------------------------------------ bars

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
        """Completed bars up to the world clock (see :meth:`MarketData.bars`)."""
        instrument = await self.resolve(symbol)
        upper = self._clip(end)
        if upper is not None and start is not None and start > upper:
            return BarData(symbol=instrument.symbol, timeframe=timeframe)
        bars = await self._prices.bars(
            instrument.symbol, start=start, end=upper, timeframe=timeframe, limit=limit, allow_fetch=allow_fetch
        )
        if timeframe != TIMEFRAME_DAILY:  # they come as traded
            for split in self.view.split_bases.get(instrument.symbol, ()):
                bars = bars.per_new_share(split.ratio, split.since)
        return bars

    async def chart_bars(self, symbol: str, *, end: date | None = None, limit: int | None = None) -> ChartBars:
        """Daily bars for a chart (see :meth:`MarketData.chart_bars`): in the live world possibly ahead of their
        split check. A replay shows checked bars only."""
        if self.view.is_live and not self.view.synthetic_only:
            return await self._md.chart_bars((await self.resolve(symbol)).symbol, end=end, limit=limit)
        return ChartBars(await self.bars(symbol, end=end, limit=limit))

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        """Daily bars keyed by canonical symbol; unknown or invisible symbols are omitted."""
        visible = sorted({ref.symbol for ref in (await self.resolve_many(symbols)).values()})
        upper = self._clip(end)
        if not visible or (upper is not None and start is not None and start > upper):
            return {}
        return await self._prices.bars_many(visible, start=start, end=upper, allow_fetch=allow_fetch)

    async def avg_daily_volume(self, symbol: str, *, window: int = 20) -> float | None:
        instrument = await self.resolve(symbol)
        return await self._prices.avg_daily_volume(instrument.symbol, end=self._clip(None), window=window)

    # ------------------------------------------------------------------ quotes and prices

    def _bar_quote(self, instrument: InstrumentRef, bars: BarData) -> QuoteData | None:
        """A replay quote: the last visible bar's close, stamped with that session's close."""
        if bars.is_empty:
            return None
        day = epoch_to_date(int(bars.ts[-1]))
        if day == self.view.last_session:
            ts = self.view.now
        else:
            calendar = self._md.calendar_for(instrument)
            ts = min(session_close(calendar, day), self.view.now) if calendar.is_session(day) else self.view.now
        return QuoteData(
            symbol=instrument.symbol,
            ts=ts,
            observed_at=self.view.now,
            price=float(bars.close[-1]),
            open=float(bars.open[-1]),
            high=float(bars.high[-1]),
            low=float(bars.low[-1]),
            prev_close=float(bars.close[-2]) if len(bars) > 1 else None,
            volume=float(bars.volume[-1]),
            market_state="closed",
            source=bars.source,
            delayed=False,
        )

    async def quotes(self, symbols: Sequence[str], *, max_age: float | None = None) -> dict[str, QuoteData]:
        """Latest visible prices keyed by canonical symbol; symbols without a price are omitted.

        Live world: the facade's quotes, per share as the books count. Replay world: synthesized from the cursor bar,
        never newer than the world clock.
        """
        instruments = {ref.symbol: ref for ref in (await self.resolve_many(symbols)).values()}
        if not instruments:
            return {}
        if self.view.is_live:
            latest = await self._md.quotes(sorted(instruments), max_age=max_age, at_once=self._at_once)
            return {symbol: quote_of_books(quote, self.view.split_bases) for symbol, quote in latest.items()}
        ordered = sorted(instruments)
        series = await asyncio.gather(
            *(self._prices.bars(symbol, end=self.view.last_session, limit=2) for symbol in ordered)
        )
        quotes: dict[str, QuoteData] = {}
        for symbol, bars in zip(ordered, series, strict=True):
            quote = self._bar_quote(instruments[symbol], bars)
            if quote is not None:
                quotes[symbol] = quote
        return quotes

    def cached_quote(self, symbol: str) -> QuoteData | None:
        """The latest price in memory, live world only."""
        quote = self._md.cached_quote(symbol) if self.view.is_live else None
        return None if quote is None else quote_of_books(quote, self.view.split_bases)

    async def quote(self, symbol: str) -> QuoteData | None:
        instrument = await self.resolve(symbol)
        return (await self.quotes([instrument.symbol])).get(instrument.symbol)

    async def _last_closes(
        self, instruments: Sequence[InstrumentRef]
    ) -> tuple[dict[str, Decimal], dict[str, datetime]]:
        """The latest closing prices and when they were made, up to a split that nobody has told of."""

        def upto(symbol: str) -> date | None:
            doubted = self._md.awaits_split(symbol) if self.view.is_live else None
            return self._clip(None if doubted is None else doubted - timedelta(days=1))

        series = await asyncio.gather(
            *(self._prices.bars(ref.symbol, end=upto(ref.symbol), limit=1) for ref in instruments)
        )
        closes: dict[str, Decimal] = {}
        made: dict[str, datetime] = {}
        for ref, bars in zip(instruments, series, strict=True):
            close = last_close(bars, self._md.calendar_for(ref))
            if close is not None:
                closes[ref.symbol], made[ref.symbol] = close
        return closes, made

    async def marks(self, symbols: Iterable[str]) -> dict[str, Decimal]:
        """Valuation prices by canonical symbol: the latest quote (live, falling back to the last close)
        or the cursor bar's close (replay). Symbols without any price are omitted."""
        return (await self.marks_and_times(symbols))[0]

    async def marks_and_times(self, symbols: Iterable[str]) -> tuple[dict[str, Decimal], dict[str, datetime]]:
        """:meth:`marks` and when they were made."""
        wanted = {ref.symbol: ref for ref in (await self.resolve_many(sorted(set(symbols)))).values()}
        marks: dict[str, Decimal] = {}
        made: dict[str, datetime] = {}
        if wanted and self.view.is_live:
            for symbol, quote in (await self._md.quotes(sorted(wanted), at_once=self._at_once)).items():
                price = book_price(quote, self.view.split_bases)
                if price is not None:
                    marks[symbol], made[symbol] = price, quote.ts
        missing = [ref for symbol, ref in sorted(wanted.items()) if symbol not in marks]
        if missing:
            closes, closed = await self._last_closes(missing)
            marks |= closes
            made |= closed
        return marks, made

    async def closing_marks(self, symbols: Iterable[str]) -> dict[str, Decimal]:
        """Closing prices of the last session (live world), as far as the sources tell them already: see
        :meth:`app.marketdata.api.MarketData.closing_quotes`."""
        return (await self.closing_marks_and_times(symbols))[0]

    async def closing_marks_and_times(self, symbols: Iterable[str]) -> tuple[dict[str, Decimal], dict[str, datetime]]:
        """:meth:`closing_marks` and when they were made."""
        quotes = await self._md.closing_quotes(sorted(set(symbols)))
        marks: dict[str, Decimal] = {}
        made: dict[str, datetime] = {}
        for symbol, quote in quotes.items():
            price = book_price(quote, self.view.split_bases)
            if price is not None:
                marks[symbol], made[symbol] = price, quote.ts
        return marks, made

    @property
    def mode(self) -> str:
        return self._md.mode

    def answering(self, symbol: str) -> bool:
        """Whether the latest price of ``symbol`` is one of the present: see
        :meth:`app.marketdata.api.MarketData.answering`."""
        return self.view.is_replay or self._md.answering(symbol)

    # ------------------------------------------------------------------ reference data

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        """Corporate actions; in a replay world only those with an ex-date up to the world's date."""
        instrument = await self.resolve(symbol)
        upper = self._clip(end)
        if upper is not None and start is not None and start > upper:
            return []
        return await self._prices.actions(instrument.symbol, start=start, end=upper, kinds=kinds)

    async def news(self, symbol: str | None = None, *, limit: int = 20) -> list[NewsData]:
        """Headlines published before the world's present. A synthetic world has no news."""
        if self.view.synthetic_only:
            return []
        if symbol is not None:
            symbol = (await self.resolve(symbol)).symbol
        limit = max(1, min(limit, _NEWS_WITHHELD_LIMIT))
        if self.view.is_live:
            return await self._md.news(symbol, limit=limit)
        # Sources that only give a date stamp it with midnight in New York; the article may have appeared at
        # any time of that day, so it counts from the next day on.
        today = datetime.combine(self.view.now.astimezone(_NEW_YORK).date(), time(0), tzinfo=_NEW_YORK)
        items = await self._md.news(symbol, limit=limit, before=self.view.now)
        shown = [item for item in items if today != item.published_at < self.view.now]
        if any(item.published_at == today for item in items):
            # The withheld headlines must not take the places of older ones.
            shown = [item for item in shown if item.published_at > today]
            older = await self._md.news(symbol, limit=limit, before=today)
            shown += [item for item in older if item.published_at < today][: limit - len(shown)]
        return shown

    async def profile(self, symbol: str) -> dict[str, Any]:
        """The instrument's profile. Replay worlds keep the timeless entries only; ``withheld`` says when
        others were left out."""
        instrument = await self.resolve(symbol)
        profile = await self._md.profile(instrument.symbol)
        if self.view.is_live:
            return profile
        kept = {key: value for key, value in profile.items() if key in _TIMELESS_PROFILE_KEYS}
        kept["withheld"] = [_PROFILE_WITHHELD] if len(kept) < len(profile) else []
        return kept

    async def financials(self, symbol: str) -> dict[str, Any]:
        """Key financial figures; withheld entirely in replay worlds."""
        instrument = await self.resolve(symbol)
        if self.view.is_live:
            return await self._md.financials(instrument.symbol)
        return {"withheld": [_FINANCIALS_WITHHELD]}

    async def risk_free_rate(self) -> float:
        return await self._md.risk_free_rate(self._clip(None))

    async def benchmark_closes(self, start: date, end: date | None = None) -> BarData:
        """Daily bars of the world's benchmark from ``start`` (an empty series when it is unavailable)."""
        try:
            return await self.bars(self.benchmark_symbol, start=start - timedelta(days=7), end=end)
        except NotFound:
            return BarData(symbol=self.benchmark_symbol)

    async def benchmark_total_return(self, start: date, end: date | None = None) -> BarData:
        """:meth:`benchmark_closes` with the dividends reinvested: comparable with an account, which receives
        its dividends in cash."""
        bars = await self.benchmark_closes(start, end)
        if bars.is_empty:
            return bars
        dividends = await self.actions(bars.symbol, start=bars.first_date, end=end, kinds=("dividend",))
        return replace(bars, close=total_return_closes(bars, dividends))
