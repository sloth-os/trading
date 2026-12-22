"""The live cycle: quotes in, fills out, and the daily housekeeping of live accounts.

:meth:`LiveCycle.tick` is idempotent and crash-safe. Quotes are fetched first; then each account is
matched inside its guard in one short transaction, where the engine only lets a quote fill an order that
is still working and was accepted before the quote was observed. Session-close maintenance records its
progress per account (``accounts.last_bar_ts``) and for the world (``worlds.settings``), so a tick that
dies half-way is simply completed by the next one.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import AppError
from app.core.events import Event
from app.db.models.market import Instrument
from app.db.models.sim import LIVE_WORLD_ID, Account, Fill, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import WORKING_STATUSES, Effects, Quote
from app.marketdata.api import TradingCalendar
from app.marketdata.types import CALENDAR_24X7, ActionData, QuoteData
from app.sim import corporate, snapshots
from app.sim.access import announce, market_for
from app.sim.automation import AutomationService
from app.sim.deps import SimDeps
from app.sim.events import quote_event
from app.sim.mapping import Persisted, effects_empty, load_state, persist
from app.sim.worlds import SplitBasis, book_price, build_view, split_bases, split_bases_change

__all__ = ["LiveCycle", "TickReport", "engine_quote"]

log = logging.getLogger(__name__)

#: A margin call that persists this long leads to liquidation (or the next session open, if earlier).
MARGIN_CALL_GRACE: Final = timedelta(minutes=60)
_WORKING_VALUES: Final = tuple(status.value for status in WORKING_STATUSES)
_MAINTAINED_KEY: Final = "maintained_session"
#: The last UTC day the automations were called for: the daily bar of round-the-clock instruments.
_UTC_DAY_KEY: Final = "automated_utc_day"
_SPLITS_DONE_KEY: Final = "splits_done"
#: Splits that wait for their ex-date, or for a repetition after a failure.
_SPLITS_DUE_KEY: Final = "splits_due"
_SPLITS_REMEMBERED: Final = 500
#: Corporate actions are looked up this many days back at a session close: some sources publish them late.
_ACTION_LOOKBACK_DAYS: Final = 10
_KICK_DELAY_SECONDS: Final = 0.5
_WATCH_TTL_SECONDS: Final = 180.0


@dataclass(frozen=True, slots=True)
class TickReport:
    at: datetime
    #: Hot symbols this tick asked quotes for.
    symbols: int
    #: Quotes with a new observation.
    quotes: int
    accounts_matched: int
    fills: int
    #: The session whose close maintenance ran in this tick.
    session_closed: date | None
    snapshots: int
    splits: int


@dataclass(slots=True)
class _Hot:
    """What the live accounts need prices for, read at the start of a tick."""

    users: dict[int, int] = field(default_factory=dict)  # account id -> user id
    working: dict[int, set[str]] = field(default_factory=dict)
    holdings: dict[int, set[str]] = field(default_factory=dict)
    #: Latest acceptance time among the working orders of a symbol.
    newest_order: dict[str, datetime] = field(default_factory=dict)
    #: Accounts with a working order that has reached its expiry.
    expiring: set[int] = field(default_factory=set)
    calendars: dict[str, str] = field(default_factory=dict)

    def order_symbols(self) -> set[str]:
        return set().union(*self.working.values()) if self.working else set()

    def position_symbols(self) -> set[str]:
        return set().union(*self.holdings.values()) if self.holdings else set()


def engine_quote(quote: QuoteData, calendar: TradingCalendar) -> Quote:
    """The engine's view of a quote.

    A quote counts as in session only when the regular session is open at its observation *and* its
    price was made in that session: a delayed feed still showing yesterday's close just after the open
    must not fill anything.
    """
    session = calendar.session_at(quote.observed_at)
    in_session = quote.market_state == "regular" and session is not None and quote.ts >= session.open
    return Quote(
        ts=quote.ts,
        observed_at=quote.observed_at,
        price=quote.price,
        bid=quote.bid,
        ask=quote.ask,
        in_session=in_session,
        session_open=quote.open if in_session else None,
        session_start=session.open if in_session and session is not None else None,
    )


class LiveCycle:
    def __init__(
        self, deps: SimDeps, automation: AutomationService, *, snapshot_interval_seconds: float = 300.0
    ) -> None:
        self._deps = deps
        self._automation = automation
        self._snapshot_interval = timedelta(seconds=snapshot_interval_seconds)
        self._tick_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._background: set[asyncio.Task[None]] = set()
        self._seen: dict[str, datetime] = {}
        self._orders_seen: dict[str, datetime] = {}
        self._retry: set[int] = set()
        self._last_snapshot: datetime | None = None
        self._pending_splits: list[ActionData] = []
        #: The latest split the books carry, by symbol (from the world's settings, refreshed by every tick).
        self._split_bases: dict[str, SplitBasis] = {}
        #: Due splits that some accounts do not carry yet (``None``: no account does). The quotes of these
        #: symbols are on another basis than those books, which are neither matched nor valued meanwhile.
        self._overdue: dict[str, frozenset[int] | None] = {}
        #: The UTC day the automations have been called for, as stored in the world's settings.
        self._utc_day: date | None = None
        #: Accounts may still lack the last session's close: one failed, or a previous process ended.
        self._closes_missing = True
        self._holders: dict[str, frozenset[int]] = {}
        self._subscribers: dict[str, dict[int | None, datetime]] = {}
        self._listening = False

    # ------------------------------------------------------------------ lifecycle

    async def start(self, *, run_loop: bool = True) -> None:
        """Subscribe to split announcements and, with ``run_loop``, start the periodic tick."""
        if not self._listening:
            add_listener = getattr(self._deps.market_data, "add_split_listener", None)
            if callable(add_listener):
                add_listener(self._on_split)
            self._listening = True
        if run_loop and self._loop_task is None:
            self._loop_task = asyncio.create_task(self._run(), name="sim-live-cycle")

    async def stop(self) -> None:
        tasks = [task for task in (self._loop_task, *self._background) if task is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._loop_task = None
        self._background.clear()

    def kick(self) -> None:
        """Ask for a tick soon (an order was accepted and should see a fresh quote)."""
        self._wake.set()

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("live tick failed")
            interval = max(1.0, self._deps.settings().live_tick_seconds)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=interval)
            if self._wake.is_set():
                self._wake.clear()
                await asyncio.sleep(_KICK_DELAY_SECONDS)  # let a burst of submissions share one tick

    def _spawn(self, coro: Any, name: str) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro, name=name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def wait_background(self) -> None:
        """Wait for work the cycle started in the background (automations after a session close)."""
        while self._background:
            await asyncio.gather(*tuple(self._background), return_exceptions=True)

    # ------------------------------------------------------------------ interest in quotes

    def watch(self, symbols: Iterable[str], *, user_id: int | None = None, ttl: float = _WATCH_TTL_SECONDS) -> None:
        """Keep ``symbols`` among the polled ones for ``ttl`` seconds and, with ``user_id``, deliver
        their ``quote`` events to that user."""
        until = self._deps.clock() + timedelta(seconds=ttl)
        for symbol in symbols:
            self._subscribers.setdefault(symbol.strip().upper(), {})[user_id] = until

    def interested_users(self, symbol: str) -> frozenset[int]:
        """Users who hold the symbol, have a working order on it, or recently asked for it."""
        now = self._deps.clock()
        asked = {
            user_id
            for user_id, until in self._subscribers.get(symbol, {}).items()
            if user_id is not None and until > now
        }
        return self._holders.get(symbol, frozenset()) | asked

    def accepts_event(self, user_id: int, event: Event) -> bool:
        """A broadcast filter for ``AppContext.broadcast_filters``: ``quote`` events only reach
        interested users. The HTTP layer installs it together with its own notion of interest."""
        if event.kind != "quote":
            return True
        return user_id in self.interested_users(str(event.data.get("symbol", "")))

    def _subscribed(self, now: datetime) -> set[str]:
        for symbol in list(self._subscribers):
            alive = {user: until for user, until in self._subscribers[symbol].items() if until > now}
            if alive:
                self._subscribers[symbol] = alive
            else:
                del self._subscribers[symbol]
        return set(self._subscribers)

    # ------------------------------------------------------------------ the tick

    async def tick(self) -> TickReport:
        """One pass of the live cycle (see the module documentation). Safe to call at any time."""
        async with self._tick_lock:
            hot = await self._read_hot(self._deps.clock())
            symbols = self._register(hot, self._deps.clock())
            quotes = await self._fetch_quotes(hot, symbols)
            # Everything booked by this tick is stamped after the quotes were fetched.
            now = self._deps.clock()
            splits = await self._due_splits(now)  # before anything trades on the new basis
            changed = self._publish_quotes(quotes)
            marks = await self._marks(hot, quotes)
            matched, fills = await self._match(hot, quotes, changed | self._new_order_symbols(hot), marks, now)
            closed, more_splits = await self._maintain_sessions(now, marks)
            await self._end_utc_day(now)
            taken = await self._intraday(hot, marks, now)
            return TickReport(now, len(symbols), len(changed), matched, fills, closed, taken, splits + more_splits)

    def _new_order_symbols(self, hot: _Hot) -> set[str]:
        """Symbols with a working order accepted since the previous tick: they are matched even when
        their quote did not change, and the engine decides whether that quote is new enough."""
        fresh = {symbol for symbol, accepted in hot.newest_order.items() if self._orders_seen.get(symbol) != accepted}
        self._orders_seen = dict(hot.newest_order)
        return fresh

    async def _read_hot(self, now: datetime) -> _Hot:
        hot = _Hot()
        live = (Account.world_id == LIVE_WORLD_ID, Account.status == "active")
        async with self._deps.db.read_session() as session:
            orders = await session.execute(
                select(
                    OrderRow.account_id, Account.user_id, OrderRow.symbol, OrderRow.submitted_ts, OrderRow.expires_ts
                )
                .join(Account, Account.id == OrderRow.account_id)
                .where(*live, OrderRow.status.in_(_WORKING_VALUES))
            )
            for account_id, user_id, symbol, submitted_ts, expires_ts in orders:
                hot.users[account_id] = user_id
                hot.working.setdefault(account_id, set()).add(symbol)
                if symbol not in hot.newest_order or submitted_ts > hot.newest_order[symbol]:
                    hot.newest_order[symbol] = submitted_ts
                if expires_ts is not None and expires_ts <= now:
                    hot.expiring.add(account_id)
            positions = await session.execute(
                select(Position.account_id, Account.user_id, Position.symbol)
                .join(Account, Account.id == Position.account_id)
                .where(*live)
            )
            for account_id, user_id, symbol in positions:
                hot.users[account_id] = user_id
                hot.holdings.setdefault(account_id, set()).add(symbol)
            wanted = hot.order_symbols() | hot.position_symbols()
            if wanted:
                rows = await session.execute(
                    select(Instrument.symbol, Instrument.calendar).where(Instrument.symbol.in_(wanted))
                )
                hot.calendars = {symbol: calendar for symbol, calendar in rows}
        return hot

    def _register(self, hot: _Hot, now: datetime) -> list[str]:
        """The hot symbols in priority order (working orders, positions, client subscriptions), capped,
        and registered with the market data poller."""
        holders: dict[str, set[int]] = {}
        for by_account in (hot.working, hot.holdings):
            for account_id, account_symbols in by_account.items():
                for symbol in account_symbols:
                    holders.setdefault(symbol, set()).add(hot.users[account_id])
        self._holders = {symbol: frozenset(users) for symbol, users in holders.items()}

        limit = max(1, self._deps.settings().market_max_hot_symbols)
        ordered: list[str] = []
        for group in (hot.order_symbols(), hot.position_symbols(), self._subscribed(now)):
            ordered.extend(sorted(group - set(ordered)))
        ordered = ordered[:limit]
        own = [symbol for symbol in ordered if symbol in holders]
        ttl = max(_WATCH_TTL_SECONDS, 3 * self._deps.settings().live_tick_seconds)
        if own:
            self._deps.market_data.watch(own, tier="hot", ttl=ttl)
        others = [symbol for symbol in ordered if symbol not in holders]
        if others:
            self._deps.market_data.watch(others, tier="warm", ttl=ttl)
        return ordered

    async def _fetch_quotes(self, hot: _Hot, symbols: list[str]) -> dict[str, QuoteData]:
        """Latest quotes of the hot symbols. A symbol whose newest working order is younger than the
        cached quote needs a fresh observation, because only that can fill the order."""
        md = self._deps.market_data
        fresh: list[str] = []
        for symbol in symbols:
            accepted = hot.newest_order.get(symbol)
            cached = md.cached_quote(symbol) if accepted is not None else None
            if accepted is not None and (cached is None or cached.observed_at < accepted):
                fresh.append(symbol)
        rest = [symbol for symbol in symbols if symbol not in fresh]
        quotes: dict[str, QuoteData] = {}
        for batch, max_age in ((fresh, 0.0), (rest, None)):
            if not batch:
                continue
            try:
                quotes.update(await md.quotes(batch, max_age=max_age))
            except AppError as exc:
                log.warning("live quotes unavailable for %d symbols: %s", len(batch), exc.code)
        return quotes

    async def _marks(self, hot: _Hot, quotes: Mapping[str, QuoteData]) -> dict[str, Decimal]:
        """Valuation prices of the quoted symbols and of every holding. A holding without a new quote keeps
        its latest known price: at cost, a position that has gained or lost would falsify the margin test."""
        md = self._deps.market_data
        bases = self._split_bases
        marks = {symbol: price for symbol, quote in quotes.items() if (price := book_price(quote, bases)) is not None}
        for symbol in sorted(hot.position_symbols() - marks.keys()):
            cached = md.cached_quote(symbol)
            price = None if cached is None else book_price(cached, bases)
            if price is None:
                bars = await md.bars(symbol, limit=1, allow_fetch=False)
                price = None if bars.is_empty else to_price(float(bars.close[-1]))
            if price is not None:
                marks[symbol] = price
        return marks

    def _publish_quotes(self, quotes: Mapping[str, QuoteData]) -> set[str]:
        changed = {symbol for symbol, quote in quotes.items() if self._seen.get(symbol) != quote.observed_at}
        for symbol in sorted(changed):
            self._deps.bus.publish(quote_event(quotes[symbol]))
        self._seen = {symbol: quote.observed_at for symbol, quote in quotes.items()}
        return changed

    def _calendar(self, hot: _Hot, symbol: str) -> TradingCalendar:
        return self._deps.market_data.calendar(hot.calendars.get(symbol, "XNYS"))

    async def _match(
        self, hot: _Hot, quotes: Mapping[str, QuoteData], symbols: set[str], marks: Mapping[str, Decimal], now: datetime
    ) -> tuple[int, int]:
        """Match the working orders on ``symbols`` (new quote or new order) account by account."""
        usable = {
            symbol: converted
            for symbol in quotes
            if (converted := engine_quote(quotes[symbol], self._calendar(hot, symbol))).in_session
        }

        async def match(session: AsyncSession, account_id: int, relevant: list[str]) -> Persisted | None:
            loaded = await load_state(session, account_id)
            if not loaded.active:
                return None
            effects = Effects()
            book.expire_orders(loaded.state, now, effects)
            for symbol in relevant:
                instrument = loaded.instruments.get(symbol)
                if instrument is not None:
                    book.process_quote(loaded.state, instrument, usable[symbol], marks, now, effects)
            return None if effects_empty(effects) else await persist(session, loaded, effects)

        matched = fills = 0
        for account_id in sorted(hot.working):
            # An account whose last matching failed is matched on everything it has working.
            wanted = usable.keys() if account_id in self._retry else symbols & usable.keys()
            relevant = sorted((hot.working[account_id] & wanted) - self._unsplit(account_id))
            if not relevant and account_id not in hot.expiring:
                continue
            work = functools.partial(match, account_id=account_id, relevant=relevant)
            persisted = await self._in_account(account_id, work, "matching", retry=self._retry)
            if persisted is not None:
                matched += 1
                fills += len(persisted.fills)
        self._retry &= hot.working.keys()
        return matched, fills

    async def _in_account(
        self,
        account_id: int,
        work: Callable[[AsyncSession], Awaitable[Persisted | None]],
        what: str,
        *,
        retry: set[int] | None = None,
    ) -> Persisted | None:
        """Run one account's share of the tick inside its guard, in one transaction, and announce it.

        A failure is logged and confined to that account: the tick goes on with the others. With
        ``retry`` the account is noted there until its work succeeds again.
        """
        deps = self._deps
        try:
            async with deps.guard.account(account_id), deps.db.write_session() as session:
                persisted = await work(session)
        except Exception:
            log.exception("live %s failed for account %s", what, account_id)
            if retry is not None:
                retry.add(account_id)
            return None
        if retry is not None:
            retry.discard(account_id)
        if persisted is not None:
            await announce(deps, persisted)
        return persisted

    # ------------------------------------------------------------------ session close

    async def _world_settings(self) -> dict[str, Any]:
        async with self._deps.db.read_session() as session:
            world = await session.get(World, LIVE_WORLD_ID)
            return dict(world.settings) if world is not None else {}

    async def _update_world_settings(self, **changes: Any) -> None:
        async with self._deps.db.write_session() as session:
            world = await session.get(World, LIVE_WORLD_ID)
            if world is not None:
                world.settings = {**world.settings, **changes}

    @staticmethod
    def _liquidation_due(since: datetime | None, now: datetime, calendar: TradingCalendar) -> bool:
        """Whether a margin call has outlasted its grace: 60 minutes or the next session open."""
        if since is None:
            return False
        return now - since >= MARGIN_CALL_GRACE or calendar.next_open(since) <= now

    async def _maintain_sessions(self, now: datetime, marks: Mapping[str, Decimal]) -> tuple[date | None, int]:
        """Run the close maintenance of the live world's last completed session, once per account. An account
        whose share failed is taken up again by the next ticks."""
        deps = self._deps
        async with deps.db.read_session() as session:
            world = await session.get(World, LIVE_WORLD_ID)
        if world is None:
            return None, 0
        calendar = deps.market_data.calendar(world.calendar)
        last = calendar.last_completed_session(now)
        if last is None:
            return None, 0
        marker = world.settings.get(_MAINTAINED_KEY)
        if marker is None:
            # First run on this database: nothing happened before now.
            await self._update_world_settings(**{_MAINTAINED_KEY: last.isoformat()})
            return None, 0
        if last <= date.fromisoformat(marker):
            if self._closes_missing:
                return None, await self._close_session(last, calendar, now, marks)
            return None, 0
        splits = await self._close_session(last, calendar, now, marks)
        await self._update_world_settings(**{_MAINTAINED_KEY: last.isoformat()})
        view = build_view(world, deps.market_data, now)
        self._spawn(self._automation.run_bar(view, day_start(last)), f"sim-live-automation-{last.isoformat()}")
        return last, splits

    async def _end_utc_day(self, now: datetime) -> None:
        """Call the automations once for the UTC day that has ended, the bar of round-the-clock instruments."""
        day = self._deps.market_data.calendar(CALENDAR_24X7).last_completed_session(now)
        if day is None or day == self._utc_day:
            return
        async with self._deps.db.read_session() as session:
            world = await session.get(World, LIVE_WORLD_ID)
        if world is None:
            return
        marker = world.settings.get(_UTC_DAY_KEY)
        if marker is None or date.fromisoformat(marker) < day:
            await self._update_world_settings(**{_UTC_DAY_KEY: day.isoformat()})
        self._utc_day = day
        if marker is not None and date.fromisoformat(marker) < day:
            view = build_view(world, self._deps.market_data, now)
            self._spawn(
                self._automation.run_bar(view, day_start(day), round_the_clock=True),
                f"sim-live-automation-utc-{day.isoformat()}",
            )

    async def _close_session(
        self, day: date, calendar: TradingCalendar, now: datetime, quote_marks: Mapping[str, Decimal]
    ) -> int:
        deps = self._deps
        key = day_start(day)
        next_day = calendar.next_session(day)
        session_info = calendar.session(day)
        close_ts = now if session_info is None else session_info.close
        async with deps.db.read_session() as session:
            account_ids = list(
                await session.scalars(
                    select(Account.id)
                    .where(
                        Account.world_id == LIVE_WORLD_ID,
                        Account.status == "active",
                        or_(Account.last_bar_ts.is_(None), Account.last_bar_ts < key),
                    )
                    .order_by(Account.id)
                )
            )
            held: set[str] = set()
            ordered: set[str] = set()
            traded: set[str] = set()
            lookback = day - timedelta(days=_ACTION_LOOKBACK_DAYS)
            if account_ids:
                since = await session.scalar(select(func.min(Account.last_bar_ts)).where(Account.id.in_(account_ids)))
                if since is not None:
                    lookback = min(lookback, ensure_utc(since).date())
                held, ordered, traded = [
                    set(await session.scalars(query.distinct()))
                    for query in (
                        select(Position.symbol).where(Position.account_id.in_(account_ids)),
                        select(OrderRow.symbol).where(
                            OrderRow.account_id.in_(account_ids), OrderRow.status.in_(("held", *_WORKING_VALUES))
                        ),
                        # Shares sold since they went ex are still entitled to a dividend published late.
                        select(Fill.symbol).where(Fill.account_id.in_(account_ids), Fill.ts >= day_start(lookback)),
                    )
                ]
            world = await session.get(World, LIVE_WORLD_ID)
        if world is None or not account_ids:
            self._closes_missing = False
            return 0

        market = market_for(deps, build_view(world, deps.market_data, now))
        marks = dict(quote_marks)
        missing = held - marks.keys()
        if missing:
            marks.update(await market.marks(missing))
        actions: dict[str, list[ActionData]] = {}
        ex_from: dict[str, datetime] = {}
        for symbol in sorted(held | ordered | traded):
            try:
                actions[symbol] = await deps.market_data.actions(symbol, start=lookback, end=next_day)
                own = deps.market_data.calendar_for(await deps.market_data.resolve(symbol))
            except AppError as exc:
                log.warning("corporate actions of %s unavailable at the session close: %s", symbol, exc.code)
                continue
            for action in actions[symbol]:
                ex_from[corporate.action_key(symbol, action.ex_date)] = corporate.new_basis_from(own, action.ex_date)
        splits = 0
        for symbol in sorted(actions):
            for action in actions[symbol]:
                if action.kind == "split":
                    splits += await self.apply_split(action)
        failed: set[int] = set()

        async def close(session: AsyncSession, account_id: int) -> Persisted | None:
            loaded = await load_state(session, account_id)
            account = loaded.account
            if not loaded.active or (account.last_bar_ts is not None and account.last_bar_ts >= key):
                return None
            if loaded.symbols() & self._unsplit(account_id):
                raise RuntimeError("a due split is missing on the books")
            # Financing up to ``settled`` was booked by earlier closes (or precedes the account).
            settled = day
            if account.last_bar_ts is not None:
                settled = calendar.next_session(ensure_utc(account.last_bar_ts).date())
            state = loaded.state
            effects = Effects()
            book.expire_orders(state, now, effects)
            await corporate.pay_dividends(
                session, loaded, actions, ex_from=ex_from, upto=next_day, ts=now, effects=effects
            )
            book.accrue_financing(state, marks, (next_day - settled).days, now, effects)
            due = self._liquidation_due(state.margin_call_since_ts, now, calendar)
            book.evaluate_margin(state, loaded.instruments, marks, now, effects, liquidate=due)
            persisted = await persist(session, loaded, effects)
            account.last_bar_ts = key
            await snapshots.write_snapshot(session, account, book.valuation(state, marks), close_ts)
            return persisted

        for account_id in account_ids:
            work = functools.partial(close, account_id=account_id)
            await self._in_account(account_id, work, "session close", retry=failed)
        self._closes_missing = bool(failed)
        return splits

    # ------------------------------------------------------------------ intraday snapshots and margin

    async def _intraday(self, hot: _Hot, marks: Mapping[str, Decimal], now: datetime) -> int:
        """Every five minutes: value the accounts with positions in an open market, check margin and
        record an intraday snapshot."""
        if self._last_snapshot is not None and now - self._last_snapshot < self._snapshot_interval:
            return 0
        self._last_snapshot = now
        step = int(self._snapshot_interval.total_seconds())
        stamp = datetime.fromtimestamp(int(now.timestamp()) // step * step, tz=now.tzinfo)
        deps = self._deps
        world_calendar = deps.market_data.calendar("XNYS")
        taken = 0

        async def snapshot(session: AsyncSession, account_id: int) -> Persisted | None:
            nonlocal taken
            loaded = await load_state(session, account_id)
            if not loaded.active or not loaded.state.positions or loaded.symbols() & self._unsplit(account_id):
                return None
            state = loaded.state
            effects = Effects()
            due = self._liquidation_due(state.margin_call_since_ts, now, world_calendar)
            book.evaluate_margin(state, loaded.instruments, marks, now, effects, liquidate=due)
            persisted = None if effects_empty(effects) else await persist(session, loaded, effects)
            await snapshots.write_snapshot(
                session, loaded.account, book.valuation(state, marks), stamp, snapshots.KIND_INTRADAY
            )
            taken += 1
            return persisted

        for account_id in sorted(hot.holdings):
            if any(self._calendar(hot, symbol).is_open(now) for symbol in hot.holdings[account_id]):
                await self._in_account(account_id, functools.partial(snapshot, account_id=account_id), "valuation")
        return taken

    # ------------------------------------------------------------------ splits

    def _on_split(self, action: ActionData) -> None:
        """Split listener of the market data service: queue the split for the next tick."""
        self._pending_splits.append(action)
        self._wake.set()

    async def _due_splits(self, now: datetime) -> int:
        """Apply the announced splits and those whose ex-date has come. A split stays queued until it is
        applied, so an error only delays it to the next tick."""
        settings = await self._world_settings()
        due = [
            ActionData(item["symbol"], date.fromisoformat(item["ex_date"]), "split", item["ratio"])
            for item in settings.get(_SPLITS_DUE_KEY, [])
            if datetime.fromisoformat(item["from"]) <= now
        ]
        self._split_bases = split_bases(settings)
        announced = tuple(self._pending_splits)
        applied = 0
        for action in (*due, *announced):
            try:
                applied += await self.apply_split(action)
            except AppError as exc:  # the others and the rest of the tick go on
                log.warning("split of %s on %s could not be applied: %s", action.symbol, action.ex_date, exc.code)
                if action in due or action.ex_date <= now.date():
                    self._overdue[action.symbol] = None
                continue
            if action in self._pending_splits:
                self._pending_splits.remove(action)
        return applied

    def _unsplit(self, account_id: int) -> set[str]:
        """Symbols whose due split is missing on the books of the account."""
        return {symbol for symbol, accounts in self._overdue.items() if accounts is None or account_id in accounts}

    async def apply_split(self, action: ActionData) -> int:
        """Apply a split to every live account with a position or open order in the instrument.

        A split whose ex-date is still ahead is remembered and applied when trading on the new basis
        starts. Idempotent: each account carries a ledger marker for the split, and the world remembers the
        splits it has completed. Returns the number of accounts adjusted.
        """
        deps = self._deps
        key = corporate.action_key(action.symbol, action.ex_date)
        world = await self._world_settings()
        done = list(world.get(_SPLITS_DONE_KEY, []))
        if action.kind != "split" or action.value <= 0 or action.value == 1 or key in done:
            return 0
        instrument = await deps.market_data.resolve(action.symbol)
        new_basis = corporate.new_basis_from(deps.market_data.calendar_for(instrument), action.ex_date)
        now = deps.clock()
        waiting = [
            item
            for item in world.get(_SPLITS_DUE_KEY, [])
            if corporate.action_key(item["symbol"], date.fromisoformat(item["ex_date"])) != key
        ]
        due = {
            "symbol": action.symbol,
            "ex_date": action.ex_date.isoformat(),
            "ratio": action.value,
            "from": new_basis.isoformat(),
        }
        if now < new_basis:
            await self._update_world_settings(**{_SPLITS_DUE_KEY: [*waiting, due]})
            return 0
        basis = SplitBasis(new_basis, action.value)
        cached = deps.market_data.cached_quote(action.symbol)
        post_split_price = None if cached is None else book_price(cached, {action.symbol: basis})
        async with deps.db.read_session() as session:
            live = (Account.world_id == LIVE_WORLD_ID, Account.status == "active")
            holders = await session.scalars(
                select(Position.account_id)
                .join(Account, Account.id == Position.account_id)
                .where(*live, Position.symbol == action.symbol)
            )
            with_orders = await session.scalars(
                select(OrderRow.account_id)
                .join(Account, Account.id == OrderRow.account_id)
                .where(*live, OrderRow.symbol == action.symbol, OrderRow.status.in_(("held", *_WORKING_VALUES)))
            )
            # Who sold everything since then sold too little: the split left more shares.
            traders = await session.scalars(
                select(Fill.account_id)
                .join(Account, Account.id == Fill.account_id)
                .where(*live, Fill.symbol == action.symbol, Fill.ts >= new_basis)
            )
            account_ids = sorted({*holders, *with_orders, *traders})

        async def adjust(session: AsyncSession, account_id: int) -> Persisted | None:
            if await corporate.already_applied(session, account_id, corporate.SPLIT_REF_TYPE, [key]):
                return None
            loaded = await load_state(session, account_id)
            effects = Effects()
            changed = await corporate.apply_split(
                session,
                loaded,
                instrument,
                action,
                new_basis=new_basis,
                ts=now,
                effects=effects,
                cash_in_lieu_price=post_split_price,
            )
            return await persist(session, loaded, effects) if changed else None

        adjusted = 0
        failed: set[int] = set()
        for account_id in account_ids:
            work = functools.partial(adjust, account_id=account_id)
            if await self._in_account(account_id, work, "split", retry=failed) is not None:
                adjusted += 1
        self._split_bases[action.symbol] = basis
        changes = split_bases_change(world, action.symbol, basis)
        if failed:
            self._overdue[action.symbol] = frozenset(failed)
            changes[_SPLITS_DUE_KEY] = [*waiting, due]
        else:
            self._overdue.pop(action.symbol, None)
            changes |= {_SPLITS_DONE_KEY: [*done, key][-_SPLITS_REMEMBERED:], _SPLITS_DUE_KEY: waiting}
        await self._update_world_settings(**changes)
        return adjusted
