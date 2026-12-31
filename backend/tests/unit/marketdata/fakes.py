"""Test doubles for the market data service: virtual time, a settable clock and scripted providers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.marketdata.calendar import get_calendar
from app.marketdata.providers.base import (
    BASIS_RAW,
    BASIS_SPLIT,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    BaseProvider,
    Capability,
)
from app.marketdata.types import (
    ActionData,
    BarData,
    InstrumentRef,
    NewsData,
    QuoteData,
    SearchHit,
    date_to_epoch,
)


class VirtualTime:
    """A monotonic clock for tests.

    With ``auto`` (the default) a sleeper moves the clock itself, which suits sequential code. Without
    it sleepers wait until the test calls :meth:`advance`, which makes interleavings explicit.
    """

    def __init__(self, start: float = 0.0, *, auto: bool = True) -> None:
        self.now = start
        self.auto = auto
        self._tick = asyncio.Event()

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
        tick, self._tick = self._tick, asyncio.Event()
        tick.set()

    async def sleep(self, seconds: float) -> None:
        if self.auto:
            self.now += seconds
            await asyncio.sleep(0)
            return
        deadline = self.now + seconds
        while self.now < deadline:
            await self._tick.wait()


async def wait_until(condition: Callable[[], bool], limit: float = 5.0) -> None:
    """Yields to the event loop until ``condition`` holds (work that involves real I/O, such as a
    database read, needs more than a few loop iterations). Fails after ``limit`` seconds."""
    async with asyncio.timeout(limit):
        while not condition():  # noqa: ASYNC110 - the condition is arbitrary state, not an event
            await asyncio.sleep(0.001)


async def settle(rounds: int = 20) -> None:
    """Lets every ready task run."""
    for _ in range(rounds):
        await asyncio.sleep(0)


class FakeClock:
    """A settable wall clock (UTC)."""

    def __init__(self, now: datetime) -> None:
        self.now = now.astimezone(UTC)

    def __call__(self) -> datetime:
        return self.now

    def set(self, now: datetime) -> None:
        self.now = now.astimezone(UTC)

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def price_on(day: date, base: float = 100.0) -> float:
    """A deterministic, strictly positive closing price for ``day``."""
    return round(base + (day.toordinal() % 97) * 0.25, 2)


def synthetic_history(
    symbol: str,
    start: date,
    end: date,
    *,
    base: float = 100.0,
    calendar: str = "XNYS",
    divisor: float = 1.0,
    source: str = "",
) -> BarData:
    """Daily bars for every session in ``[start, end]``; ``divisor`` rewrites the whole history the way
    an upstream source does after a split."""
    rows = []
    for day in get_calendar(calendar).sessions_between(start, end):
        close = price_on(day, base) / divisor
        rows.append((date_to_epoch(day), close * 0.99, close * 1.02, close * 0.98, close, 1_000_000.0 * divisor))
    return BarData.from_rows(symbol, rows, source=source)


class FakeProvider(BaseProvider):
    """A scripted source. Every capability records its calls and can be told to fail.

    ``errors[capability]`` holds an exception instance (raised on every call) or a list of outcomes that
    is consumed call by call (``None`` = answer normally).
    """

    def __init__(
        self,
        name: str,
        capabilities: Sequence[Capability],
        *,
        clock: Callable[[], datetime],
        asset_classes: Sequence[str] = ("equity", "etf"),
        known: Sequence[str] | None = None,
        base_price: float = 100.0,
        bar_basis: str = BASIS_SPLIT,
        max_quote_batch: int = 20,
        delayed: bool = True,
        host_groups: Sequence[str] = (),
    ) -> None:
        self.name = name  # type: ignore[misc]
        self.capabilities = frozenset(capabilities)  # type: ignore[misc]
        self.asset_classes = frozenset(asset_classes)  # type: ignore[misc]
        self.bar_basis = bar_basis  # type: ignore[misc]
        self.max_quote_batch = max_quote_batch  # type: ignore[misc]
        self.delayed = delayed  # type: ignore[misc]
        self.host_groups = tuple(host_groups)  # type: ignore[misc]
        self.clock = clock
        #: Symbols the source knows; ``None`` = every symbol.
        self.known = None if known is None else set(known)
        self.base_price = base_price
        #: Divisor applied to the whole bar history (set to 2.0 to simulate a 2-for-1 split upstream).
        self.divisor = 1.0
        #: Sessions after this date are not published yet (``None`` = everything up to the clock).
        self.published_until: date | None = None
        #: There are no daily bars from before this day.
        self.listed_since: date | None = None
        #: Return bars up to the clock's date even when the caller asked for less (a source that
        #: already shows the session in progress).
        self.overshoot = False
        self.quote_overrides: dict[str, dict[str, Any]] = {}
        self.split_list: list[ActionData] = []
        self.dividend_list: list[ActionData] = []
        self.news_list: list[NewsData] = []
        self.profile_payload: dict[str, Any] = {"name": "Example Corp", "sector": "Technology"}
        self.financials_payload: dict[str, Any] = {"revenue": {"2025": 1.0}}
        self.rate_list: list[tuple[date, float]] = []
        self.errors: dict[str, BaseException | list[BaseException | None]] = {}
        self.calls: dict[str, list[Any]] = {}
        self.gate: asyncio.Event | None = None

    # ------------------------------------------------------------------ scripting helpers

    def count(self, capability: str) -> int:
        return len(self.calls.get(capability, []))

    async def _enter(self, capability: str, detail: Any) -> None:
        self.calls.setdefault(capability, []).append(detail)
        if self.gate is not None:
            await self.gate.wait()
        else:
            await asyncio.sleep(0)
        scripted = self.errors.get(capability)
        if isinstance(scripted, list):
            outcome = scripted.pop(0) if scripted else None
            if outcome is not None:
                raise outcome
        elif scripted is not None:
            raise scripted

    def _knows(self, symbol: str) -> bool:
        return self.known is None or symbol in self.known

    # ------------------------------------------------------------------ capabilities

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return instrument.symbol if instrument.asset_class in self.asset_classes else None

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        await self._enter("quotes", [instrument.symbol for instrument in instruments])
        now = self.clock()
        out: dict[str, QuoteData] = {}
        for instrument in instruments:
            if not self._knows(instrument.symbol):
                continue
            calendar = get_calendar(instrument.calendar)
            previous = calendar.previous_session(now.astimezone(calendar.tz).date())
            fields: dict[str, Any] = {
                "symbol": instrument.symbol,
                "ts": now,
                "observed_at": now,
                "price": self.base_price + len(self.calls["quotes"]),
                "prev_close": price_on(previous, self.base_price) / self.divisor,
                "market_state": "regular",
                "source": self.name,
                "delayed": self.delayed,
            }
            fields.update(self.quote_overrides.get(instrument.symbol, {}))
            out[instrument.symbol] = QuoteData(**fields)
        return out

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        await self._enter("daily_bars", (instrument.symbol, start, end, priority))
        if not self._knows(instrument.symbol):
            return BarData(symbol=instrument.symbol, source=self.name)
        today = self.clock().date()
        last = min(end, today if self.published_until is None else self.published_until)
        if self.overshoot:
            last = today
        return synthetic_history(
            instrument.symbol,
            max(start, self.listed_since or start),
            last,
            base=self.base_price,
            calendar=instrument.calendar,
            divisor=self.divisor,
            source=self.name,
        )

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        await self._enter("intraday_bars", (instrument.symbol, day))
        start = int(self.clock().timestamp()) // 60 * 60 - 600
        rows = [(start + 60 * i, 10.0, 10.5, 9.5, 10.2, 100.0) for i in range(30)]
        return BarData.from_rows(instrument.symbol, rows, timeframe="1m", source=self.name)

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        await self._enter("search", query)
        symbols = sorted(self.known or [])
        return [SearchHit(symbol=s, name=f"{s} Inc") for s in symbols if s.startswith(query.upper())][:limit]

    async def lookup(self, symbol: str) -> SearchHit | None:
        await self._enter("lookup", symbol)
        if not self._knows(symbol):
            return None
        asset_class = "crypto" if "crypto" in self.asset_classes else "equity"
        return SearchHit(symbol=symbol, name=f"{symbol} Inc", exchange="XNAS", asset_class=asset_class)

    async def universe(self) -> list[SearchHit]:
        await self._enter("universe", None)
        return [SearchHit(symbol=s, name=f"{s} Inc", exchange="XNAS") for s in sorted(self.known or [])]

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        await self._enter("splits", (instrument.symbol, start, end))
        return [a for a in self.split_list if a.symbol == instrument.symbol and start <= a.ex_date <= end]

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        await self._enter("dividends", (instrument.symbol, start, end))
        return [a for a in self.dividend_list if a.symbol == instrument.symbol and start <= a.ex_date <= end]

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]:
        await self._enter("profile", instrument.symbol)
        return dict(self.profile_payload)

    async def financials(self, instrument: InstrumentRef) -> dict[str, Any]:
        await self._enter("financials", instrument.symbol)
        return dict(self.financials_payload)

    async def news(self, instrument: InstrumentRef | None, *, limit: int = 20) -> list[NewsData]:
        await self._enter("news", None if instrument is None else instrument.symbol)
        return list(self.news_list)[:limit]

    async def rates(self, start: date, end: date) -> list[tuple[date, float]]:
        await self._enter("rates", (start, end))
        return [(day, rate) for day, rate in self.rate_list if start <= day <= end]


class TradedProvider(FakeProvider):
    """Bars as traded: prices drop on the ex-date of a split, history is never rewritten. From the opening of the
    ex-date on its quotes come at the new price, with the previous close restated for the split."""

    def __init__(self, name: str, capabilities: Sequence[Capability], *, clock: Callable[[], datetime]) -> None:
        super().__init__(name, capabilities, clock=clock, bar_basis=BASIS_RAW)
        self.traded_splits: list[tuple[date, float]] = []
        #: When not at the opening, its quotes come per new share from then on, also those of the session before.
        self.restates: datetime | None = None
        #: From then on its history is adjusted for the splits, whether or not their ex-date has come. Until then the
        #: bars are as traded, although the source says otherwise.
        self.rewrites: datetime | None = None
        #: The previous close of its quotes stays per old share on the ex-date.
        self.forgets_previous_close = False
        #: When not at once, it lists its splits from then on.
        self.lists_splits_from: datetime | None = None

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        bars = await super().daily_bars(instrument, start, end, priority=priority)
        everywhere = self.rewrites is not None and self.clock() >= self.rewrites
        for ex_date, ratio in self.traded_splits:
            after = (bars.ts >= date_to_epoch(ex_date)) | everywhere
            for column in (bars.open, bars.high, bars.low, bars.close):
                column[after] /= ratio
            bars.volume[after] *= ratio
        return bars

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        listed = await super().splits(instrument, start, end, priority=priority)
        return [] if self.lists_splits_from is not None and self.clock() < self.lists_splits_from else listed

    def rewrites_history(self, since: datetime) -> None:
        self.bar_basis, self.rewrites = BASIS_SPLIT, since  # type: ignore[misc]

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        found = await super().quotes(instruments, priority=priority)
        for ex_date, ratio in self.traded_splits:
            session = get_calendar("XNYS").session(ex_date)
            assert session is not None
            if self.clock() >= (self.restates or session.open):
                for symbol, quote in found.items():
                    assert quote.prev_close is not None
                    before = quote.prev_close if self.forgets_previous_close else quote.prev_close / ratio
                    found[symbol] = replace(quote, price=quote.price / ratio, prev_close=before)
        return found
