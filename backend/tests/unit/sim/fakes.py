"""Test doubles for the simulator: a scripted market data facade and a small harness.

``FakeMarketData`` implements the :class:`app.marketdata.api.MarketData` protocol on scripted bars,
quotes, corporate actions and news. Like the real facade it never serves the session in progress, and a
quote keeps the observation time of the moment it was fetched.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.core.config import Settings
from app.core.errors import NotFound
from app.core.events import Event, EventBus, Subscription
from app.db.models.identity import User
from app.db.models.market import Instrument
from app.db.session import Database
from app.main import ensure_live_world
from app.marketdata.api import PriceSource, QuoteListener, TradingCalendar
from app.marketdata.calendar import get_calendar
from app.marketdata.types import (
    ActionData,
    BarData,
    ChartBars,
    InstrumentRef,
    NewsData,
    ProviderStatus,
    QuoteData,
    SearchHit,
    date_to_epoch,
)
from app.sim.service import Simulator

OHLCV = tuple[float, float, float, float, float]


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


def flat_bar(price: float, volume: float = 1_000_000.0) -> OHLCV:
    return (price, price, price, price, volume)


class FakeMarketData:
    """Scripted market data. Instruments are real rows, because orders reference them."""

    def __init__(self, db: Database, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._clock = clock
        self._instruments: dict[str, InstrumentRef] = {}
        self._bars: dict[str, dict[date, OHLCV]] = {}
        self._actions: dict[str, list[ActionData]] = {}
        #: What the sources tell when they are asked again (:meth:`refresh_actions`), and not before.
        self.untold: dict[str, list[ActionData]] = {}
        #: Symbols whose corporate actions no source tells at present.
        self.actions_unknown: set[str] = set()
        self._news: list[NewsData] = []
        self._upstream: dict[str, dict[str, Any]] = {}
        self._quotes: dict[str, QuoteData] = {}
        self._split_listeners: list[Callable[[ActionData], Any]] = []
        self.splits_told = 0
        self.mode = "live"
        self.profiles: dict[str, dict[str, Any]] = {}
        self.news_source = True
        self.statements: dict[str, dict[str, Any]] = {}
        self.watched: dict[str, str] = {}
        #: While True the upstream is unreachable: ``quotes`` only returns what is cached.
        self.frozen = False
        #: What the facade says about its sources (``frozen`` alone is a source nobody has noticed to be silent).
        self.sources_answer = True
        #: How long after a session its closing price can be asked for; ``None``: only the daily bar tells it.
        self.closes_after: timedelta | None = timedelta(0)
        #: Symbols whose missing bars may still come.
        self.late_bars: set[str] = set()
        #: No source tells a price of these at present.
        self.silent: set[str] = set()
        #: By symbol, the day of a price that is held back because nobody has told of a split.
        self.doubted: dict[str, date] = {}
        self.quote_calls: list[tuple[tuple[str, ...], float | None]] = []

    # ------------------------------------------------------------------ scripting

    async def add_instrument(
        self,
        symbol: str,
        *,
        asset_class: str = "equity",
        calendar: str = "XNYS",
        shortable: bool = True,
        fractionable: bool = True,
        tradable: bool = True,
    ) -> InstrumentRef:
        async with self._db.write_session() as session:
            row = Instrument(
                symbol=symbol,
                name=f"{symbol} Inc.",
                asset_class=asset_class,
                calendar=calendar,
                shortable=shortable,
                fractionable=fractionable,
                tradable=tradable,
            )
            session.add(row)
            await session.flush()
            ref = InstrumentRef(
                id=row.id,
                symbol=symbol,
                name=row.name,
                asset_class=asset_class,
                calendar=calendar,
                shortable=shortable,
                fractionable=fractionable,
                tradable=tradable,
            )
        self._instruments[symbol] = ref
        self._bars.setdefault(symbol, {})
        return ref

    def set_bar(self, symbol: str, day: date, bar: OHLCV | float) -> None:
        self._bars[symbol][day] = flat_bar(bar) if isinstance(bar, int | float) else bar

    def set_bars(
        self, symbol: str, start: date, bars: Sequence[OHLCV | float], *, calendar: str = "XNYS"
    ) -> list[date]:
        """Script consecutive sessions from ``start`` (snapped forward to a session)."""
        cal = get_calendar(calendar)
        day = cal.session_on_or_after(start)
        days: list[date] = []
        for bar in bars:
            self.set_bar(symbol, day, bar)
            days.append(day)
            day = cal.next_session(day)
        return days

    def add_action(self, symbol: str, ex_date: date, kind: str, value: float) -> ActionData:
        action = ActionData(symbol=symbol, ex_date=ex_date, kind=kind, value=value, source="fake")
        self._actions.setdefault(symbol, []).append(action)
        return action

    def add_news(self, symbol: str, published_at: datetime, title: str) -> None:
        self._news.append(NewsData(uid=f"n{len(self._news)}", symbol=symbol, published_at=published_at, title=title))

    def set_quote(self, symbol: str, price: float, **fields: Any) -> None:
        """Set what the upstream source would answer from now on (``ts`` defaults to the fetch time)."""
        self._upstream[symbol] = {"price": price, **fields}

    async def announce_split(self, action: ActionData) -> None:
        for listener in self._split_listeners:
            await listener(action)
        self.splits_told += 1

    # ------------------------------------------------------------------ MarketData protocol

    async def ready(self) -> str:
        return self.mode

    def answering(self, symbol: str | None = None) -> bool:
        return self.sources_answer and symbol not in self.silent

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def status(self) -> list[ProviderStatus]:
        return []

    def reset_provider(self, name: str) -> None:
        raise NotFound("There is no market data source with this name.", code="unknown_provider")

    def calendar(self, name: str = "XNYS") -> TradingCalendar:
        return get_calendar(name)

    def calendar_for(self, instrument: InstrumentRef) -> TradingCalendar:
        return get_calendar(instrument.calendar)

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        needle = query.upper()
        return [SearchHit(symbol=symbol, known=True) for symbol in sorted(self._instruments) if needle in symbol][
            :limit
        ]

    async def resolve(self, symbol: str) -> InstrumentRef:
        try:
            return self._instruments[symbol.strip().upper()]
        except KeyError:
            raise NotFound("Unknown symbol.", code="unknown_symbol") from None

    async def resolve_many(self, symbols: Sequence[str]) -> dict[str, InstrumentRef]:
        found = {symbol.strip().upper(): self._instruments.get(symbol.strip().upper()) for symbol in symbols}
        return {key: ref for key, ref in found.items() if ref is not None}

    async def instruments_by_id(self, ids: Iterable[int]) -> dict[int, InstrumentRef]:
        wanted = set(ids)
        return {ref.id: ref for ref in self._instruments.values() if ref.id in wanted}

    def _last_completed(self, symbol: str) -> date | None:
        return self.calendar_for(self._instruments[symbol]).last_completed_session(self._clock())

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
        ref = await self.resolve(symbol)
        last = self._last_completed(ref.symbol)
        if timeframe != "1d" or last is None:
            return BarData(symbol=ref.symbol, timeframe=timeframe)
        upper = last if end is None else min(end, last)
        rows = [
            (date_to_epoch(day), *values)
            for day, values in sorted(self._bars[ref.symbol].items())
            if day <= upper and (start is None or day >= start)
        ]
        series = BarData.from_rows(ref.symbol, rows, source="fake")
        return series if limit is None else series.tail(limit)

    async def chart_bars(self, symbol: str, *, end: date | None = None, limit: int | None = None) -> ChartBars:
        return ChartBars(await self.bars(symbol, end=end, limit=limit))

    async def bars_many(
        self,
        symbols: Sequence[str],
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        allow_fetch: bool = True,
    ) -> dict[str, BarData]:
        found = await self.resolve_many(symbols)
        return {ref.symbol: await self.bars(ref.symbol, start=start, end=end) for ref in found.values()}

    def prices_as_of(self, moment: datetime) -> PriceSource:
        return self  # the scripted bars stay as they are

    async def awaited_bars(self, symbols: Iterable[str], day: date) -> set[str]:
        return self.late_bars.intersection(symbols)

    async def intraday(self, symbol: str, *, day: date | None = None) -> BarData:
        return BarData(symbol=(await self.resolve(symbol)).symbol, timeframe="5m")

    async def avg_daily_volume(self, symbol: str, *, end: date | None = None, window: int = 20) -> float | None:
        series = (await self.bars(symbol, end=end)).tail(window)
        return None if series.is_empty else float(series.volume.mean())

    def _observe(self, symbol: str) -> QuoteData | None:
        script = self._upstream.get(symbol)
        if script is None or symbol in self.silent:
            return None
        now = self._clock()
        fields = dict(script)
        state = fields.pop("market_state", None) or self.calendar_for(self._instruments[symbol]).market_state(now)
        quote = QuoteData(
            symbol=symbol,
            ts=fields.pop("ts", now),
            observed_at=now,
            price=fields.pop("price"),
            market_state=state,
            source="fake",
            delayed=False,
            **fields,
        )
        self._quotes[symbol] = quote
        return quote

    async def quotes(
        self, symbols: Sequence[str], *, max_age: float | None = None, at_once: bool = False
    ) -> dict[str, QuoteData]:
        found = sorted(ref.symbol for ref in (await self.resolve_many(symbols)).values())
        self.quote_calls.append((tuple(found), max_age))
        now = self._clock()
        ttl = 15.0 if max_age is None else max_age
        result: dict[str, QuoteData] = {}
        for symbol in found:
            cached = self._quotes.get(symbol)
            age = math.inf if cached is None else (now - cached.observed_at).total_seconds()
            stale = age > (4 * ttl if at_once else ttl) or max_age == 0
            quote = self._observe(symbol) if stale and not self.frozen else cached
            quote = quote or cached
            if quote is not None:
                result[symbol] = quote
        return result

    def cached_quote(self, symbol: str) -> QuoteData | None:
        return self._quotes.get(symbol)

    async def closing_quotes(self, symbols: Sequence[str]) -> dict[str, QuoteData]:
        found: dict[str, QuoteData] = {}
        for symbol in symbols:
            calendar = self.calendar_for(self._instruments[symbol])
            day = calendar.last_completed_session(self._clock())
            session = None if day is None else calendar.session(day)
            if session is None or self.closes_after is None:
                continue
            published = session.close + self.closes_after
            quote = self._quotes.get(symbol)
            late = quote is None or quote.observed_at < published
            if late and self._clock() >= published and self.answering(symbol) and not self.frozen:
                quote = self._observe(symbol)
            if quote is not None and quote.observed_at >= published and not calendar.is_open(quote.observed_at):
                found[symbol] = quote
        return found

    def watch(self, symbols: Iterable[str], *, tier: str = "hot", ttl: float = 180.0) -> None:
        for symbol in symbols:
            self.watched[symbol] = tier

    def preload(self, symbols: Iterable[str]) -> None:
        return None

    def loading(self, symbols: Iterable[str], *, history: bool = False) -> set[str]:
        return set()

    def has_news_source(self, instrument: InstrumentRef) -> bool:
        return self.news_source

    def add_quote_listener(self, listener: QuoteListener) -> None:
        return None

    def add_split_listener(self, listener: Callable[[ActionData], Any]) -> None:
        self._split_listeners.append(listener)

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        ref = await self.resolve(symbol)
        return sorted(
            (
                action
                for action in self._actions.get(ref.symbol, [])
                if action.kind in kinds
                and (start is None or action.ex_date >= start)
                and (end is None or action.ex_date <= end)
            ),
            key=lambda action: action.ex_date,
        )

    async def refresh_actions(self, symbol: str, *, since: datetime) -> bool:
        if symbol in self.actions_unknown:
            return False
        for action in self.untold.pop(symbol, []):
            self.add_action(symbol, action.ex_date, action.kind, action.value)
            if action.kind == "split" and action.ex_date <= self._clock().date():
                await self.announce_split(action)
        return True

    async def splits_between(self, start: date, end: date) -> list[ActionData]:
        return [
            action
            for actions in self._actions.values()
            for action in actions
            if action.kind == "split" and start <= action.ex_date <= end
        ]

    async def seen_since(self, symbol: str, moment: datetime) -> bool:
        quote = self._quotes.get(symbol)
        return quote is not None and quote.ts >= moment

    def awaits_split(self, symbol: str) -> date | None:
        return self.doubted.get(symbol)

    async def confirm_split(self, split: ActionData, *, since: datetime) -> ActionData | None:
        return split

    async def news(
        self, symbol: str | None = None, *, limit: int = 20, before: datetime | None = None
    ) -> list[NewsData]:
        # Deliberately ignores ``before``: WorldMarket must not rely on the source alone.
        items = [item for item in self._news if symbol is None or item.symbol == symbol]
        return sorted(items, key=lambda item: item.published_at, reverse=True)[:limit]

    async def profile(self, symbol: str) -> dict[str, Any]:
        return dict(self.profiles.get(symbol, {}))

    async def financials(self, symbol: str) -> dict[str, Any]:
        return dict(self.statements.get(symbol, {}))

    async def risk_free_rate(self, on: date | None = None) -> float:
        return 0.0


@dataclass
class Harness:
    """A simulator on a temporary database with scripted market data and two users."""

    settings: Settings
    db: Database
    clock: FakeClock
    market: FakeMarketData
    bus: EventBus
    sim: Simulator
    alice: int
    bob: int
    notices: list[tuple[int, str, str, int]] = field(default_factory=list)

    def subscribe(self, user_id: int) -> Subscription:
        return self.bus.subscribe(user_id)


def received(subscription: Subscription) -> list[Event]:
    """Everything delivered to ``subscription`` since the last call."""
    events: list[Event] = []
    while not subscription.queue.empty():
        events.append(subscription.queue.get_nowait())
    return events


async def make_user(db: Database, username: str) -> int:
    async with db.write_session() as session:
        user = User(username=username, password_hash="!")
        session.add(user)
        await session.flush()
        return user.id


async def make_harness(db: Database, settings: Settings, now: datetime) -> Harness:
    """Build a started simulator (without the live loop) at wall time ``now``."""
    clock = FakeClock(now)
    market = FakeMarketData(db, clock)
    bus = EventBus()
    await ensure_live_world(db, settings)
    harness = Harness(
        settings=settings,
        db=db,
        clock=clock,
        market=market,
        bus=bus,
        sim=Simulator(settings, db, market, bus, clock=clock),  # type: ignore[arg-type]
        alice=await make_user(db, "alice"),
        bob=await make_user(db, "bob"),
    )

    async def notify(user_id: int, kind: str, title: str, body: str, account_id: int) -> None:
        harness.notices.append((user_id, kind, title, account_id))

    harness.sim.set_notifier(notify)
    await harness.sim.start(live_loop=False)
    return harness
