"""The live cycle: quotes in, fills out, and the daily housekeeping of live accounts.

:meth:`LiveCycle.tick` is idempotent and crash-safe. Quotes are fetched first; then each account is
matched inside its guard in one short transaction, where the engine only lets a quote fill an order that
is still working and was accepted before the quote was observed. Session-close maintenance runs before
the matching and records its progress per account (``accounts.last_bar_ts``) and for the world
(``worlds.settings``), so a tick that dies half-way is simply completed by the next one. Sessions that
ended while the server was off are closed the same way, one after the other, from the stored daily bars.

The accounts of a competition stand still from its end on: no quote, session or split after it touches them. So do
accounts that were opened at another kind of prices than the present one (:mod:`app.sim.price_kind`), until it
returns; only a split of the shares they hold is booked, as it changes no value. While the sources of an instrument
are silent, nothing is valued or closed at its last price.

An account is closed at the closing prices of its holdings, which are known some time after the bell
(:mod:`app.sim.closes`). An account without holdings, or whose prices are known, does not wait for the others.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import logging
import math
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import AppError, NotFound
from app.core.events import Event
from app.core.money import D
from app.db.models.market import Instrument
from app.db.models.sim import LIVE_WORLD_ID, Account, CashTransaction, Competition, Fill, Position, World
from app.db.models.sim import Order as OrderRow
from app.db.postgres import DatabaseUnavailable
from app.engine import book
from app.engine.types import WORKING_STATUSES, Effects
from app.marketdata.api import TradingCalendar
from app.marketdata.mode import GENERATED, MIXED, MODE_SYNTHETIC, REAL
from app.marketdata.types import CALENDAR_24X7, ActionData, BarData, QuoteData
from app.sim import corporate, leaderboard_rules, snapshots
from app.sim.access import announce, market_for
from app.sim.automation import AutomationService
from app.sim.closes import (
    CLOSE_HISTORY,
    SessionClose,
    has_closed,
    last_close,
    quote_is_of_session,
    session_of,
    stored_close,
    traded_until,
)
from app.sim.competition_rules import LiveEnd, ended_live_accounts
from app.sim.deps import SimDeps
from app.sim.events import quote_event
from app.sim.mapping import (
    PUBLIC_SINCE_KEY,
    RECORD_FROM_KEY,
    LoadedAccount,
    PaidAhead,
    Persisted,
    effects_empty,
    ex_dividend,
    load_state,
    paid_ahead,
    persist,
    with_paid_ahead,
)
from app.sim.offers import engine_quote
from app.sim.price_kind import held_kinds, standstill, trades_at
from app.sim.snapshots import SplitMark
from app.sim.worlds import (
    SPLITS_DUE_KEY,
    SplitBasis,
    WorldView,
    bases_by,
    book_price,
    build_view,
    quote_of_books,
    split_bases,
    split_bases_change,
    split_booked,
    split_note,
    split_note_change,
    with_basis,
)

__all__ = ["LiveCycle", "TickReport"]

log = logging.getLogger(__name__)

#: A margin call that persists this long leads to liquidation (or the next session open, if earlier).
MARGIN_CALL_GRACE: Final = timedelta(minutes=60)
_WORKING_VALUES: Final = tuple(status.value for status in WORKING_STATUSES)
_MAINTAINED_KEY: Final = "maintained_session"
#: The last UTC day the automations were called for: the daily bar of round-the-clock instruments.
_UTC_DAY_KEY: Final = "automated_utc_day"
_SPLITS_DONE_KEY: Final = "splits_done"
_SPLITS_REMEMBERED: Final = 500
#: The closing prices of real markets have settled before this time is over. Until then it is no reason for concern that
#: one is missing, and the accounts that need it go on: their shares do not trade anyway.
_CLOSES_SETTLED: Final = timedelta(minutes=25)
#: How long the closing price of a missed session is waited for before the session is closed without a snapshot.
_CLOSE_PATIENCE: Final = timedelta(minutes=15)
_NEVER: Final = datetime.min.replace(tzinfo=UTC)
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
    #: The last completed session, when its close maintenance ran first in this tick.
    session_closed: date | None
    snapshots: int
    splits: int


@dataclass(slots=True)
class _Hot:
    """What the live accounts need prices for, read at the start of a tick."""

    users: dict[int, int] = field(default_factory=dict)  # account id -> user id
    working: dict[int, set[str]] = field(default_factory=dict)
    holdings: dict[int, set[str]] = field(default_factory=dict)
    #: Latest acceptance time among the working orders of a symbol, and of a user in a symbol.
    newest_order: dict[str, datetime] = field(default_factory=dict)
    newest_own: dict[tuple[int | None, str], datetime] = field(default_factory=dict)
    #: Accounts with a working order that has reached its expiry.
    expiring: set[int] = field(default_factory=set)
    calendars: dict[str, str] = field(default_factory=dict)

    def order_symbols(self) -> set[str]:
        return set().union(*self.working.values()) if self.working else set()

    def position_symbols(self) -> set[str]:
        return set().union(*self.holdings.values()) if self.holdings else set()


def _made_before(since: datetime, loaded: LoadedAccount, made: Mapping[str, datetime]) -> dict[str, datetime]:
    """The shares of the account whose price is from before ``since``, and when it was made."""
    return {symbol: made[symbol] for symbol in loaded.shares if symbol in made and made[symbol] < since}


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
        #: The latest splits the books carry, by symbol (from the world's settings, refreshed by every tick).
        self._split_bases: dict[str, tuple[SplitBasis, ...]] = {}
        #: Due splits that some accounts do not carry yet (``None``: no account does). The quotes of these
        #: symbols are on another basis than those books, which are neither matched nor valued meanwhile.
        self._overdue: dict[str, frozenset[int] | None] = {}
        #: The UTC day the automations have been called for, as stored in the world's settings.
        self._utc_day: date | None = None
        #: Accounts may still lack the close of a session: its prices have not settled yet, one failed, or a previous
        #: process ended.
        self._closes_missing = True
        #: The mode in which the present tick reads its prices.
        self._mode = ""
        #: The accounts known to lack one that should be there. They are neither matched nor valued meanwhile.
        self._behind: frozenset[int] = frozenset()
        #: Since when a closing price is waited for.
        self._price_missing_since: datetime | None = None
        #: What the log tells once: accounts wait for closing prices, the database is away.
        self._waiting_told = False
        self._absence_told = False
        #: Whether the database was away during the present pass.
        self._absent = False
        #: The day, and the kind of prices, whose known splits have been looked up.
        self._splits_looked_up: tuple[date, str] | None = None
        #: When a tick last asked for each of the hot symbols.
        self._asked: dict[str, datetime] = {}
        #: When each user last had a turn: a tick asked for a symbol because of them.
        self._turns: dict[int, datetime] = {}
        self._holders: dict[str, frozenset[int]] = {}
        self._subscribers: dict[str, dict[int | None, datetime]] = {}
        self._listening = False
        #: Accounts of competitions that have ended, with the end, as of the current tick.
        self._ended: dict[int, LiveEnd] = {}
        #: Called by the loop after every tick: competitions start and end by the wall clock.
        self.after_tick: Callable[[], Awaitable[None]] | None = None

    # ------------------------------------------------------------------ lifecycle

    async def start(self, *, run_loop: bool = True) -> None:
        """Subscribe to split announcements, note the splits that nobody has told of (the pages are read before the first
        tick) and, with ``run_loop``, start the periodic tick."""
        if not self._listening:
            add_listener = getattr(self._deps.market_data, "add_split_listener", None)
            if callable(add_listener):
                add_listener(self._on_split)
            self._listening = True
        for split in await self._stored_splits(self._deps.clock()):
            try:
                await self._on_split(split)
            except Exception:  # the first tick notes and books it
                log.exception("the split of %s on %s could not be noted", split.symbol, split.ex_date)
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

    def _mode_now(self) -> str:
        return self._deps.market_data.mode

    def prices_changed(self) -> None:
        """The market data has another mode: accounts that stood still go on and lack the sessions in between."""
        self._closes_missing = True
        self._last_snapshot = None
        self._price_missing_since = None
        self.kick()

    def kick(self) -> None:
        """Ask for a tick soon (an order was accepted and should see a fresh quote)."""
        self._wake.set()

    async def _run(self) -> None:
        await self._deps.market_data.ready()
        while True:
            self._absent = False
            try:
                await self.tick()
                if self.after_tick is not None:
                    await self.after_tick()
            except asyncio.CancelledError:
                raise
            except DatabaseUnavailable as exc:
                self._waits_for_database("tick", exc)
            except Exception:
                log.exception("live tick failed")
            self._absence_told = self._absent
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
            await asyncio.wait(tuple(self._background))  # gather() would not let the callback of a finished task run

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
            try:
                return await self._tick()
            except BaseException:
                # What this pass saw as new was perhaps not matched: the next one takes every quote and order for new.
                self._seen.clear()
                self._orders_seen.clear()
                raise

    async def _tick(self) -> TickReport:
        self._mode = await self._deps.market_data.ready()
        hot = await self._read_hot(self._deps.clock())
        symbols, others = self._register(hot, self._deps.clock())
        quotes = await self._fetch_quotes(hot, symbols)
        # A price that arrives later may be on the basis of a split that this pass does not book any more.
        cached = {symbol: self._deps.market_data.cached_quote(symbol) for symbol in {*symbols, *others} - quotes.keys()}
        quotes |= {symbol: quote for symbol, quote in cached.items() if quote is not None}
        # Everything booked by this tick is stamped after the quotes were fetched.
        now = self._deps.clock()
        async with self._deps.db.read_session() as session:
            self._ended = await ended_live_accounts(session, now)
        splits = await self._due_splits(now)  # before anything trades on the new basis
        changed = self._publish_quotes(quotes)
        closed, more_splits = await self._maintain_sessions(hot, quotes, now)
        await self._end_utc_day(now)
        marks, made = await self._marks(hot, quotes)
        matched, fills = await self._match(hot, quotes, changed | self._new_order_symbols(hot), marks, made, now)
        taken = await self._intraday(hot, marks, made, now)
        return TickReport(now, len(symbols), len(changed), matched, fills, closed, taken, splits + more_splits)

    def _new_order_symbols(self, hot: _Hot) -> set[str]:
        """Symbols with a working order accepted since the previous tick: they are matched even when
        their quote did not change, and the engine decides whether that quote is new enough."""
        fresh = {symbol for symbol, accepted in hot.newest_order.items() if self._orders_seen.get(symbol) != accepted}
        self._orders_seen = dict(hot.newest_order)
        return fresh

    async def _read_hot(self, now: datetime) -> _Hot:
        """The live accounts that trade at present. One that stands still needs no price."""
        hot = _Hot()
        live = (Account.world_id == LIVE_WORLD_ID, Account.status == "active", trades_at(self._mode))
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
                hot.newest_order[symbol] = max(submitted_ts, hot.newest_order.get(symbol, _NEVER))
                own = (user_id, symbol)
                hot.newest_own[own] = max(submitted_ts, hot.newest_own.get(own, _NEVER))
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

    def _register(self, hot: _Hot, now: datetime) -> tuple[list[str], list[str]]:
        """Register the symbols of the accounts and of the open pages with the market data poller. Returns those that
        this tick asks for itself, at most as many as configured, and the others: for them the quotes of the poller
        have to do. When there are more, the users take turns, each with the symbol that has waited longest. Whoever
        has orders on many symbols waits longer for them, and nobody else does."""
        own: dict[int, dict[str, None]] = {}
        for by_account in (hot.working, hot.holdings):
            for account_id, symbols in by_account.items():
                own.setdefault(hot.users[account_id], {}).update(dict.fromkeys(sorted(symbols)))
        limit = max(1, self._deps.settings().market_max_hot_symbols)
        # Who had a turn longest ago comes first.
        own = dict(sorted(own.items(), key=lambda item: self._turns.get(item[0], _NEVER)))
        holders: dict[str, set[int]] = {}
        for user_id, needed in own.items():
            for symbol in needed:
                holders.setdefault(symbol, set()).add(user_id)
        self._holders = {symbol: frozenset(users) for symbol, users in holders.items()}
        shown = sorted(self._subscribed(now) - holders.keys())

        def asked(symbol: str, user_id: int | None = None) -> datetime:
            """When it was last asked for. A new order waits as if that had never happened, but not for the others who
            need the symbol: they would lose their turns to it."""
            last = self._asked.get(symbol, _NEVER)
            return last if last >= hot.newest_own.get((user_id, symbol), _NEVER) else _NEVER

        queues = [sorted(own[user_id], key=lambda symbol: asked(symbol, user_id)) for user_id in own]
        chosen: dict[str, None] = {}
        for round_ in itertools.zip_longest(*queues):
            for user_id, symbol in zip(own, round_, strict=True):
                if symbol is not None:
                    if len(chosen) < limit:
                        self._turns[user_id] = now
                    chosen[symbol] = None
        self._turns = {user_id: turn for user_id, turn in self._turns.items() if user_id in own}
        wanted = [*chosen, *sorted(shown, key=asked)]
        asking, others = wanted[:limit], wanted[limit:]
        self._asked = {symbol: self._asked[symbol] for symbol in others if symbol in self._asked}
        self._asked |= dict.fromkeys(asking, now)

        ttl = max(_WATCH_TTL_SECONDS, 3 * self._deps.settings().live_tick_seconds)
        if holders:
            self._deps.market_data.watch([symbol for symbol in wanted if symbol in holders], tier="hot", ttl=ttl)
        if shown:
            self._deps.market_data.watch(shown, tier="warm", ttl=ttl)
        return asking, others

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

    async def _marks(
        self, hot: _Hot, quotes: Mapping[str, QuoteData]
    ) -> tuple[dict[str, Decimal], dict[str, datetime]]:
        """Valuation prices of the quoted symbols and of every holding, and when they were made. A holding without a
        new quote keeps its latest known price: at cost, a position that has gained or lost would falsify the margin
        test."""
        md = self._deps.market_data
        held = hot.position_symbols()
        marks: dict[str, Decimal] = {}
        made: dict[str, datetime] = {}
        for symbol in sorted(quotes.keys() | held):
            quote = quotes.get(symbol)
            price = None if quote is None else book_price(quote, self._split_bases)
            if quote is not None and price is not None:
                marks[symbol], made[symbol] = price, quote.ts
            elif symbol in held:
                bars = await md.bars(symbol, limit=1, allow_fetch=False)
                close = last_close(bars, self._calendar(hot, symbol))
                if close is not None:
                    marks[symbol], made[symbol] = close
        return marks, made

    def _publish_quotes(self, quotes: Mapping[str, QuoteData]) -> set[str]:
        changed = {symbol for symbol, quote in quotes.items() if self._seen.get(symbol) != quote.observed_at}
        for symbol in sorted(changed):
            self._deps.bus.publish(quote_event(quote_of_books(quotes[symbol], self._split_bases)))
        self._seen = {symbol: quote.observed_at for symbol, quote in quotes.items()}
        return changed

    def _calendar(self, hot: _Hot, symbol: str) -> TradingCalendar:
        return self._deps.market_data.calendar(hot.calendars.get(symbol, "XNYS"))

    async def _match(
        self,
        hot: _Hot,
        quotes: Mapping[str, QuoteData],
        symbols: set[str],
        marks: dict[str, Decimal],
        made: Mapping[str, datetime],
        now: datetime,
    ) -> tuple[int, int]:
        """Match the working orders on ``symbols`` (new quote or new order) account by account. What an account can
        afford is judged by its holdings at ``marks``, ``made`` at these times, like its value."""
        usable = {
            symbol: converted
            for symbol in quotes
            if (converted := engine_quote(quotes[symbol], self._calendar(hot, symbol), now)).in_session
        }

        async def match(session: AsyncSession, account_id: int, relevant: list[str]) -> Persisted | None:
            loaded = await load_state(session, account_id)
            if not loaded.active:
                return None
            effects = Effects()
            book.expire_orders(loaded.state, now, effects)
            latest = marks
            behind = {symbol: marks[symbol] for symbol in self._unsplit(account_id) if symbol in marks}
            if behind and (world := await session.get(World, LIVE_WORLD_ID)) is not None:
                latest = marks | build_view(world, self._deps.market_data, now).on_books(account_id, behind)
            prices = ex_dividend(latest, loaded.state.positions, paid_ahead(loaded.account.settings), made)
            for symbol in relevant:
                instrument = loaded.instruments.get(symbol)
                if instrument is not None:
                    book.process_quote(loaded.state, instrument, usable[symbol], prices, now, effects)
            return None if effects_empty(effects) else await persist(session, loaded, effects)

        matched = fills = 0
        for account_id in sorted(hot.working.keys() - self._behind - self._ended.keys()):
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
        priced: bool = True,
        unless: Callable[[], bool] = lambda: False,
    ) -> Persisted | None:
        """Run one account's share of the tick inside its guard, in one transaction, and announce it.

        A failure is logged and confined to that account: the tick goes on with the others. With
        ``retry`` the account is noted there until its work succeeds again. ``priced`` work is left to the next tick
        when the mode has changed during this one: its prices may be of two kinds. So is any work ``unless`` speaks
        against when its transaction begins.
        """
        deps = self._deps
        try:
            async with deps.guard.account(account_id), deps.db.write_session() as session:
                outdated = (priced and self._mode_now() != self._mode) or unless()
                persisted = None if outdated else await work(session)
        except Exception as exc:
            if isinstance(exc, NotFound) and exc.code == "account_not_found":
                return None  # deleted since the tick has read the accounts
            if isinstance(exc, DatabaseUnavailable):
                self._waits_for_database(what, exc)
            else:
                log.exception("live %s failed for account %s", what, account_id)
            if retry is not None:
                retry.add(account_id)
            return None
        self._absence_told = False
        if retry is not None:
            (retry.add if outdated else retry.discard)(account_id)
        if persisted is not None:
            await announce(deps, persisted)
        return persisted

    def _waits_for_database(self, what: str, exc: DatabaseUnavailable) -> None:
        self._absent = True
        if not self._absence_told:
            log.warning("live %s waits for the database: %s", what, exc)
            self._absence_told = True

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

    async def _change_world_settings(self, change: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> None:
        """``change`` tells which entries take the place of the present ones, that others have changed meanwhile."""
        async with self._deps.db.write_session() as session:
            world = await session.get(World, LIVE_WORLD_ID)
            if world is not None:
                world.settings = {**world.settings, **change(world.settings)}

    async def _store_marker(self, key: str, day: date) -> None:
        """Until it is certain that it was stored: the automations of ``day`` are called after this or never."""
        store = functools.partial(self._update_world_settings, **{key: day.isoformat()})
        await self._deps.db.persistently(store)

    @staticmethod
    def _liquidation_due(since: datetime | None, now: datetime, calendar: TradingCalendar) -> bool:
        """Whether a margin call has outlasted its grace: 60 minutes or the next session open."""
        if since is None:
            return False
        return now - since >= MARGIN_CALL_GRACE or calendar.next_open(since) <= now

    async def _maintain_sessions(
        self, hot: _Hot, quotes: Mapping[str, QuoteData], now: datetime
    ) -> tuple[date | None, int]:
        """Close every completed session of the live world's calendar once per account, in order. An account whose
        share failed or has to wait is taken up again by the next ticks."""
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
                return None, await self._close_sessions(last, calendar, hot, quotes, now)
            return None, 0
        splits = await self._close_sessions(last, calendar, hot, quotes, now)
        await self._store_marker(_MAINTAINED_KEY, last)
        view = build_view(world, deps.market_data, now)
        self._run_automations(view, last)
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
            await self._store_marker(_UTC_DAY_KEY, day)
        self._utc_day = day
        if marker is not None and date.fromisoformat(marker) < day:
            view = build_view(world, self._deps.market_data, now)
            self._run_automations(view, day, round_the_clock=True)

    def _run_automations(self, view: WorldView, day: date, *, round_the_clock: bool = False) -> None:
        """In the background. Nobody calls them for this day again, so they wait for a database that is away."""
        run = functools.partial(self._automation.run_bar, view, day_start(day), round_the_clock=round_the_clock)
        kind = "utc-" if round_the_clock else ""
        self._spawn(self._deps.db.persistently(run), f"sim-live-automation-{kind}{day.isoformat()}")

    async def _close_sessions(
        self, last: date, calendar: TradingCalendar, hot: _Hot, quotes: Mapping[str, QuoteData], now: datetime
    ) -> int:
        """Close the sessions up to ``last`` for every account that lacks some. Returns the number of accounts
        that were adjusted for a split."""
        deps = self._deps
        held: set[str] = set()
        ordered: set[str] = set()
        traded: set[str] = set()
        cashed: dict[int, dict[str, datetime]] = {}
        lookback = last - corporate.ACTION_LOOKBACK
        async with deps.db.read_session() as session:
            rows = await session.execute(
                select(Account.id, Account.last_bar_ts)
                .where(
                    Account.world_id == LIVE_WORLD_ID,
                    Account.status == "active",
                    trades_at(self._mode),
                    or_(Account.last_bar_ts.is_(None), Account.last_bar_ts < day_start(last)),
                )
                .order_by(Account.id)
            )
            missing: dict[int, list[date]] = {}
            for account_id, last_bar_ts in rows:
                closed = None if last_bar_ts is None else ensure_utc(last_bar_ts).date()
                sessions = [last] if closed is None else calendar.sessions_between(closed + timedelta(days=1), last)
                if account_id in self._ended:
                    final = calendar.last_completed_session(self._ended[account_id].at)
                    sessions = [day for day in sessions if final is not None and day <= final]
                if not sessions:
                    continue
                missing[account_id] = sessions
                lookback = lookback if closed is None else min(lookback, closed)
            if missing:
                held, ordered, traded = [
                    set(await session.scalars(query.distinct()))
                    for query in (
                        select(Position.symbol).where(Position.account_id.in_(missing)),
                        select(OrderRow.symbol).where(
                            OrderRow.account_id.in_(missing), OrderRow.status.in_(("held", *_WORKING_VALUES))
                        ),
                        # Shares sold since they went ex are still entitled to a dividend published late.
                        select(Fill.symbol).where(Fill.account_id.in_(missing), Fill.ts >= day_start(lookback)),
                    )
                ]
                # What a split has turned into cash altogether was part of the closes before it.
                cashed = await corporate.split_into_cash(session, missing, after=day_start(lookback))
                held.update(*cashed.values())
            world = await session.get(World, LIVE_WORLD_ID)
        if world is None or not missing:
            self._closes_missing, self._behind, self._price_missing_since = False, frozenset(), None
            self._waiting_told = False
            return 0

        days = sorted(set().union(*missing.values()))
        quoted = await self._closing_quotes(held, last, hot, now)
        # Loading the bars may reveal a split, and the dividends are stated on the basis of all known splits.
        splits, following = 0, calendar.next_session(last)
        while True:
            known = self._pending_splits[:]
            bars = await self._bars_since(days[0], held, quoted.keys(), hot, now)
            actions, ex_from = await corporate.actions_between(
                deps.market_data, lookback, following, held | ordered | traded
            )
            booked = 0
            for symbol in sorted(actions):
                for action in actions[symbol]:
                    if action.kind == "split":
                        booked += await self.apply_split(action)
            told = any(split not in known for split in self._pending_splits)
            splits += booked + (await self._due_splits(now) if told else 0)
            if not (booked or told):
                break  # otherwise what was read is on another basis than the books

        def told_since() -> bool:
            """Whether a split was told after all this was read. Its note takes the dividends that are booked from then
            on for right (:meth:`_note_split`), so what is left to close waits until the next tick has booked it."""
            return any(split not in known for split in self._pending_splits)

        # On its ex-date the bars and dividends carry a split from midnight on, the books from the first trade on.
        local_day = {symbol: now.astimezone(self._calendar(hot, symbol).tz).date() for symbol in actions}
        coming = {
            symbol
            for symbol, items in actions.items()
            for action in items
            if action.kind == "split"
            and action.ex_date <= local_day[symbol]
            and ex_from[corporate.action_key(symbol, action.ex_date)] > now
        }

        marks, made = await self._marks(hot, quotes)
        unquoted = held - marks.keys()
        if unquoted:
            market = market_for(deps, build_view(world, deps.market_data, now))
            others, times = await market.marks_and_times(unquoted)
            marks |= others
            made |= times
        silent = {symbol for symbol in held if not deps.market_data.answering(symbol)}
        # From the day of a split that nobody has told of the bars show a crash.
        doubted = {symbol: day for symbol in held if (day := deps.market_data.awaits_split(symbol)) is not None}
        last_traded = {symbol: traded_until(deps.market_data, symbol, self._calendar(hot, symbol)) for symbol in held}
        closing = {symbol: book_price(quote, self._split_bases) for symbol, quote in quoted.items()}

        def is_doubted(symbol: str, day: date) -> bool:
            return symbol in doubted and doubted[symbol] <= day

        def price_of(symbol: str, day: date) -> SessionClose:
            if is_doubted(symbol, day):
                return SessionClose(marks.get(symbol), certain=False)
            own = self._calendar(hot, symbol)
            rests = quote_is_of_session(own, day, now)
            if rests and not has_closed(own, day, now):
                # Its market trades on: the latest price, unless the sources are silent. It may be hours old then.
                return SessionClose(marks.get(symbol), certain=symbol not in silent, made=made.get(symbol))
            if rests and (price := closing.get(symbol)) is not None:
                return SessionClose(price, certain=True, made=quoted[symbol].ts)
            stored = stored_close(bars[symbol], own, day, last_traded=last_traded[symbol])
            # Until its closing price is known the latest one stands in.
            return SessionClose(marks.get(symbol), certain=False) if rests and not stored.certain else stored

        prices = {day: {symbol: price_of(symbol, day) for symbol in held} for day in days}

        ended = calendar.session(last)
        unsettled = ended is not None and now < ended.close + _CLOSES_SETTLED
        patient = self._price_missing_since is None or now - self._price_missing_since < _CLOSE_PATIENCE
        expecting = False
        waiting: set[int] = set()
        overdue = False
        failed: set[int] = set()
        blocked = False
        unvalued: defaultdict[date, dict[int, list[str]]] = defaultdict(dict)
        for account_id, sessions in missing.items():
            if told_since():
                failed.add(account_id)
                continue
            symbols = hot.holdings.get(account_id, set()) | hot.working.get(account_id, set())
            symbols |= cashed.get(account_id, {}).keys()
            # The books of an ended competition never follow a split after the end: bars and dividends go back for them.
            # Those of everybody else follow it when trading on the new basis begins.
            end = self._ended.get(account_id)
            unbooked = {key for key, start in ex_from.items() if (start > now if end is None else start >= end.at)}
            left_out: dict[str, Decimal] = {}
            if end is not None:
                ratios = {
                    symbol: corporate.ratio_of(symbol, items, unbooked, local_day[symbol])
                    for symbol, items in actions.items()
                }
                left_out = {symbol: ratio for symbol, ratio in ratios.items() if ratio != 1}
            if symbols & (self._unsplit(account_id) | (coming - left_out.keys())):
                blocked = True  # the closes follow the split; the other instruments of the account trade on
                continue
            on_books = corporate.on_basis_of_books(actions, unbooked, local_day)
            in_effect = corporate.splits_in_effect(actions, ex_from, unbooked)
            for day in sessions:
                info = calendar.session(day)
                closes = prices[day]
                if end is not None:  # what trades on counts at the end of the competition, whenever the day is booked
                    closes = {
                        symbol: replace(item, price=end.prices[symbol], certain=True, stored=False)
                        if symbol in end.prices and not has_closed(self._calendar(hot, symbol), day, end.at)
                        else item
                        for symbol, item in closes.items()
                    }
                valued = set(hot.holdings.get(account_id, ())) | {
                    symbol for symbol, ts in cashed.get(account_id, {}).items() if info is not None and ts > info.close
                }
                uncertain = [symbol for symbol in sorted(valued) if symbol in closes and not closes[symbol].certain]
                if uncertain and day == last and unsettled:
                    expecting = True
                    break
                # Patience is for a source that answers without having the price yet, not for its silence.
                unheard = any(symbol in silent or is_doubted(symbol, day) for symbol in uncertain)
                if uncertain and (patient or unheard):
                    waiting.add(account_id)
                    overdue = overdue or not unheard
                    break
                if uncertain:
                    unvalued[day][account_id] = uncertain
                work = functools.partial(
                    self._close,
                    account_id=account_id,
                    day=day,
                    calendar=calendar,
                    actions=on_books,
                    ex_from=ex_from,
                    in_effect=in_effect,
                    closes={
                        symbol: item.price * left_out.get(symbol, 1) if item.stored else item.price
                        for symbol, item in closes.items()
                        if item.price is not None
                    },
                    priced={symbol: item.made for symbol, item in closes.items() if item.made is not None},
                    marks=marks if day == last and account_id not in self._ended else None,
                    made=made,
                    now=now,
                    certain=not uncertain,
                )
                await self._in_account(account_id, work, "session close", retry=failed, unless=told_since)
                if account_id in failed:
                    break  # the following sessions build on this one
        for day, unknown in sorted(unvalued.items()):
            symbols = set().union(*unknown.values())
            log.warning(
                "%d accounts have no value of %s: the closes of %s are unknown", len(unknown), day, sorted(symbols)
            )
        if waiting and not self._waiting_told:
            log.warning("%d accounts wait for the closing prices of missed sessions", len(waiting))
        self._waiting_told = bool(waiting)
        self._price_missing_since = (self._price_missing_since or now) if overdue else None
        self._behind = frozenset(waiting | failed)
        self._closes_missing = blocked or expecting or bool(self._behind)
        return splits

    async def _closing_quotes(self, held: Iterable[str], last: date, hot: _Hot, now: datetime) -> dict[str, QuoteData]:
        """The settled closing prices of the holdings whose market rests since its session of ``last``."""
        resting = [
            symbol
            for symbol in sorted(held)
            if has_closed(own := self._calendar(hot, symbol), last, now) and quote_is_of_session(own, last, now)
        ]
        try:
            return await self._deps.market_data.closing_quotes(resting) if resting else {}
        except AppError as exc:
            log.warning("closing prices unavailable for %d symbols: %s", len(resting), exc.code)
            return {}

    async def _bars_since(
        self, first: date, held: Iterable[str], quoted: Collection[str], hot: _Hot, now: datetime
    ) -> dict[str, BarData]:
        """Daily bars of the holdings whose session of ``first`` is over, but not of those whose market has not
        traded since and whose closing price is ``quoted``."""
        md = self._deps.market_data

        async def load(symbol: str) -> BarData:
            own = self._calendar(hot, symbol)
            if quote_is_of_session(own, first, now) and (symbol in quoted or not has_closed(own, first, now)):
                return BarData(symbol=symbol)
            try:
                return await md.bars(symbol, start=first - CLOSE_HISTORY)
            except AppError as exc:
                log.warning("daily bars of %s unavailable for the missed sessions: %s", symbol, exc.code)
                return BarData(symbol=symbol)

        symbols = sorted(held)
        return dict(zip(symbols, await asyncio.gather(*(load(symbol) for symbol in symbols)), strict=True))

    async def _close(
        self,
        session: AsyncSession,
        *,
        account_id: int,
        day: date,
        calendar: TradingCalendar,
        actions: Mapping[str, Sequence[ActionData]],
        ex_from: Mapping[str, datetime],
        in_effect: Sequence[SplitMark],
        closes: dict[str, Decimal],
        priced: Mapping[str, datetime],
        marks: dict[str, Decimal] | None,
        made: Mapping[str, datetime],
        now: datetime,
        certain: bool,
    ) -> Persisted | None:
        """Close the session of ``day`` on one account.

        ``closes`` are the prices of that session, for what trades on the latest ones, ``priced`` when they were made at the
        earliest.
        ``marks``, given for the last
        completed session only, are the present prices, ``made`` at these times: a margin call is about the present, not
        about a price the account has left behind.
        The value of the day is that at the close, without what the owner has paid in or out since then. Only an
        account that has traded since, or holds coins, is valued as it is now, payments included. When the
        close is made up after the market has traded again, there is no value then: the positions of that time are gone.
        Interest is due on the balance at the close in any case. Dividends and financing are booked up to the next
        session, but not beyond the end of the competition the account takes part in. The dividends of the next session
        are on the balance from then on, and the prices still contain them: until a share has traded without, the account
        is valued without (:func:`ex_dividend`). No snapshot is written without ``certain`` prices.
        """
        key = day_start(day)
        loaded = await load_state(session, account_id)
        account = loaded.account
        if not loaded.active or (account.last_bar_ts is not None and account.last_bar_ts >= key):
            return None
        if loaded.symbols() & self._unsplit(account_id):
            raise RuntimeError("a due split is missing on the books")
        upto = calendar.next_session(day)
        if account.competition_id is not None:
            competition = await session.get(Competition, account.competition_id)
            if competition is not None and competition.end_at is not None:
                # The closing prices of the last session still contain what the shares pay on the next one.
                upto = min(upto, session_of(calendar, competition.end_at))
        info = calendar.session(day)
        close_ts = now if info is None else info.close
        made_up = not quote_is_of_session(calendar, day, now)
        ts = close_ts if made_up else now
        since, moved = await snapshots.booked_after(session, account_id, close_ts)
        has_traded = select(exists().where(Fill.account_id == account_id, Fill.ts > close_ts))
        traded = (made_up or moved is not None) and bool(await session.scalar(has_traded))
        certain = certain and not (made_up and traded)
        moved_on = traded or loaded.holds_coins
        # Financing up to ``settled`` was booked by earlier closes (or precedes the account).
        settled = day
        if account.last_bar_ts is not None:
            settled = calendar.next_session(ensure_utc(account.last_bar_ts).date())
        state = loaded.state
        effects = Effects()
        book.expire_orders(state, ts, effects)
        dividends = await corporate.pay_dividends(
            session, loaded, actions, ex_from=ex_from, in_effect=in_effect, upto=upto, ts=ts, effects=effects
        )
        ahead: dict[str, list[PaidAhead]] = {}
        notes: dict[str, list[PaidAhead]] = {}
        # A share that went ex but has not traded since has a price that still contains the dividend. When the latest
        # price is older than the closing one, because the sources of quotes are silent, the pages need the note.
        for symbol, items in paid_ahead(account.settings).items():
            oldest = min(priced.get(symbol, now), made.get(symbol, now))
            if symbol in state.positions and (rest := [item for item in items if oldest < item.ex_from]):
                notes[symbol] = rest
        for symbol, ex_date, amount in dividends:
            item = PaidAhead(ex_from[corporate.action_key(symbol, ex_date)], amount)
            if ex_date > day:
                ahead.setdefault(symbol, []).append(item)
            elif symbol in state.positions and min(priced.get(symbol, now), made.get(symbol, now)) < item.ex_from:
                notes.setdefault(symbol, []).append(item)
        closes = ex_dividend(closes, state.positions, notes, priced)
        noted = {symbol: [*notes.get(symbol, []), *ahead.get(symbol, [])] for symbol in notes.keys() | ahead.keys()}
        account.settings = with_paid_ahead(account.settings, noted)
        public_since = account.settings.get(PUBLIC_SINCE_KEY)
        if public_since is not None and leaderboard_rules.record_waits(
            datetime.fromisoformat(public_since), [priced.get(symbol, now) for symbol in state.positions], close_ts
        ):
            following = corporate.new_basis_from(calendar, calendar.next_session(day))
            account.settings = {**account.settings, RECORD_FROM_KEY: following.isoformat()}
        # Fractions of a share that a later split has turned into cash were still shares at this close.
        cashed: list[SplitMark] = []
        if made_up:
            marked = await corporate.split_marks(session, account_id, after=close_ts)
            cashed = corporate.with_unrecorded(marked, (mark for mark in in_effect if mark.ts > close_ts))
        in_lieu = sum((mark.cash for mark in cashed), Decimal(0))
        with corporate.with_fractions(state, cashed):
            days = (upto - settled).days
            book.accrue_financing(state, closes, days, ts, effects, later_flows=since)
            valuation = book.valuation(state, ex_dividend(closes, state.positions, ahead, {}), exact=True)
            shares = loaded.value_of_shares(closes)
        valuation = replace(valuation, cash=valuation.cash - in_lieu, equity=valuation.equity - in_lieu)
        booked = sum((entry.amount for entry in effects.cash), Decimal(0))
        if marks is not None:
            due = self._liquidation_due(state.margin_call_since_ts, now, calendar)
            present = ex_dividend(marks, state.positions, paid_ahead(account.settings), made)
            book.evaluate_margin(state, loaded.instruments, present, now, effects, liquidate=due)
        effects.account_changed |= certain  # the value of the day is new, whether money was booked or not
        persisted = await persist(session, loaded, effects)
        account.last_bar_ts = key
        if moved is not None or any(ex_date <= day for _, ex_date, _ in dividends):
            paid = [
                snapshots.BookedDividend(symbol, amount, ex_from[corporate.action_key(symbol, ex_date)])
                for symbol, ex_date, amount in dividends
            ]
            await snapshots.restate(
                session,
                account_id,
                close_ts,
                financing=booked - sum((item.amount for item in paid), Decimal(0)),
                dividends=paid,
                until=corporate.new_basis_from(calendar, calendar.next_session(day)),
                shares=shares if certain else None,
                made={symbol: priced[symbol] for symbol in loaded.shares if symbol in priced},
            )
        loaded.remember_prices(ex_dividend(closes, state.positions, ahead, {}))
        if certain:
            later = moved or Decimal(0) if made_up or not moved_on else None
            older = _made_before(corporate.new_basis_from(calendar, day), loaded, priced)
            await snapshots.write_snapshot(session, account, valuation, close_ts, later_flows=later, older=older)
        return persisted

    # ------------------------------------------------------------------ intraday snapshots and margin

    async def _intraday(self, hot: _Hot, marks: dict[str, Decimal], made: Mapping[str, datetime], now: datetime) -> int:
        """Every five minutes: value the accounts with positions in an open market, check margin and
        record an intraday snapshot. An account with a holding whose sources are silent waits for its price."""
        if self._last_snapshot is not None and now - self._last_snapshot < self._snapshot_interval:
            return 0
        self._last_snapshot = now
        step = int(self._snapshot_interval.total_seconds())
        stamp = datetime.fromtimestamp(int(now.timestamp()) // step * step, tz=now.tzinfo)
        deps = self._deps
        world_calendar = deps.market_data.calendar("XNYS")
        session = session_of(world_calendar, now)
        if not quote_is_of_session(world_calendar, session, now):  # before the opening
            session = world_calendar.next_session(session)
        session_from = corporate.new_basis_from(world_calendar, session)
        taken = 0

        async def snapshot(session: AsyncSession, account_id: int) -> Persisted | None:
            nonlocal taken
            loaded = await load_state(session, account_id)
            if not loaded.active or not loaded.state.positions or loaded.symbols() & self._unsplit(account_id):
                return None
            state = loaded.state
            prices = ex_dividend(marks, state.positions, paid_ahead(loaded.account.settings), made)
            effects = Effects()
            due = self._liquidation_due(state.margin_call_since_ts, now, world_calendar)
            book.evaluate_margin(state, loaded.instruments, prices, now, effects, liquidate=due)
            persisted = None if effects_empty(effects) else await persist(session, loaded, effects)
            loaded.remember_prices(prices)
            await snapshots.write_snapshot(
                session,
                loaded.account,
                book.valuation(state, prices),
                stamp,
                snapshots.KIND_INTRADAY,
                older=_made_before(session_from, loaded, made),
            )
            taken += 1
            return persisted

        answering = {symbol for symbol in hot.position_symbols() if deps.market_data.answering(symbol)}
        for account_id in sorted(hot.holdings.keys() - self._behind - self._ended.keys()):
            if hot.holdings[account_id] <= answering and any(
                self._calendar(hot, symbol).is_open(now) for symbol in hot.holdings[account_id]
            ):
                await self._in_account(account_id, functools.partial(snapshot, account_id=account_id), "valuation")
        return taken

    # ------------------------------------------------------------------ splits

    async def _on_split(self, action: ActionData) -> None:
        """Split listener of the market data service: the next tick books the split. It is noted at once, because the
        first price on the new basis follows, and whoever reads an account counts with the note."""
        if action not in self._pending_splits:
            self._pending_splits.append(action)
        self._wake.set()
        await self._note_split(action)

    async def _note_split(self, action: ActionData) -> dict[str, Any] | None:
        """Note in the settings of the world a split that is not on the books yet. Once trading on the new basis has
        begun, the note names the ``accounts`` whose books lack it. Returns the note, ``None`` for a split that is
        booked already."""
        deps, symbol, ex_date = self._deps, action.symbol, action.ex_date
        key = corporate.action_key(symbol, ex_date)
        if action.kind != "split" or action.value <= 0 or action.value == 1:
            return None
        new_basis = corporate.new_basis_from(
            deps.market_data.calendar_for(await deps.market_data.resolve(symbol)), ex_date
        )
        seen = deps.clock() >= new_basis and await deps.market_data.seen_since(symbol, new_basis)
        async with deps.db.write_session() as session:
            now = deps.clock()  # whoever has written before has ordered at the old price as well
            world = await session.get(World, LIVE_WORLD_ID)
            if world is None or key in world.settings.get(_SPLITS_DONE_KEY, []):
                return None
            known = split_note(world.settings, symbol, ex_date)
            note = {
                "symbol": symbol,
                "ex_date": ex_date.isoformat(),
                "ratio": action.value,
                "from": new_basis.isoformat(),
                # The newest row of the ledger when the split was told.
                "ledger": await session.scalar(select(func.max(CashTransaction.id))) or 0,
            }
            if known is not None:
                note["ledger"] = known.get("ledger", 0)
            if now >= new_basis:
                # A split that is told late: orders given before were made for the old price as long as there was no other.
                ordered = new_basis if known is not None or seen else now
                note["orders"] = (known or {}).get("orders", ordered.isoformat())
                _, lacking = await self._concerned(session, action, note, world.settings, now)
                note["accounts"] = sorted(lacking)
            world.settings = {**world.settings, **split_note_change(world.settings, symbol, ex_date, note)}
        return note

    async def _stored_splits(self, now: datetime) -> list[ActionData]:
        """The splits of the last days that not all books have followed. Older ones are told with the first price."""
        md = self._deps.market_data
        today = now.astimezone(md.calendar("XNYS").tz).date()
        done = (await self._world_settings()).get(_SPLITS_DONE_KEY, [])
        return [
            split
            for split in await md.splits_between(today - corporate.ACTION_LOOKBACK, today)
            if corporate.action_key(split.symbol, split.ex_date) not in done
        ]

    async def _due_splits(self, now: datetime) -> int:
        """Apply the announced splits and those whose ex-date has come. A split stays queued until it is
        applied, so an error only delays it to the next tick. When a day begins, and after a start, the stored splits
        are looked up: a source may have told one after the last close, and since then others have ordered."""
        md = self._deps.market_data
        day = (now.astimezone(md.calendar("XNYS").tz).date(), self._mode)
        if self._splits_looked_up != day:
            if self._mode != MODE_SYNTHETIC:  # what is held at real prices stands still
                stored = await self._stored_splits(now)
                self._pending_splits += [split for split in stored if split not in self._pending_splits]
            self._splits_looked_up = day
        settings = await self._world_settings()
        due = [
            ActionData(item["symbol"], date.fromisoformat(item["ex_date"]), "split", item["ratio"])
            for item in settings.get(SPLITS_DUE_KEY, [])
            if datetime.fromisoformat(item["from"]) <= now
        ]
        noted = {(action.symbol, action.ex_date) for action in due}
        told = [action for action in self._pending_splits if (action.symbol, action.ex_date) not in noted]
        self._pending_splits = told[:]
        self._split_bases = bases_by(settings, now)
        applied = 0
        for action in sorted((*due, *told), key=lambda action: action.ex_date):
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

    async def unbooked(self, splits: Iterable[ActionData], accounts: Iterable[int]) -> set[str]:
        """The symbols of those ``splits``, all of them in effect, that the books of ``accounts`` lack. The next tick
        books them."""
        own, missing = set(accounts), set[str]()
        for split in splits:
            if split.value == 1:
                continue
            settings = await self._world_settings()
            if corporate.action_key(split.symbol, split.ex_date) in settings.get(_SPLITS_DONE_KEY, []):
                continue
            note = split_note(settings, split.symbol, split.ex_date)
            if note is None or "accounts" not in note:
                await self._on_split(split)
            elif not own & set(note["accounts"]):
                continue
            missing.add(split.symbol)
        return missing

    def _unsplit(self, account_id: int) -> set[str]:
        """Symbols whose due split is missing on the books of the account."""
        return {symbol for symbol, accounts in self._overdue.items() if accounts is None or account_id in accounts}

    async def awaiting_split(self, account_id: int, symbols: Iterable[str]) -> set[str]:
        """Those of ``symbols`` with a split that the bars carry and the books of the account do not: from midnight
        of the ex-date until trading on the new basis begins, and as long as the split is not booked. One that is
        found here and that nobody has told the books of is booked by the next tick."""
        md = self._deps.market_data
        now = self._deps.clock()
        wanted = set(symbols)
        settings = await self._world_settings()
        done = set(settings.get(_SPLITS_DONE_KEY, []))
        announced = [(item["symbol"], date.fromisoformat(item["ex_date"])) for item in settings.get(SPLITS_DUE_KEY, [])]
        announced += [(action.symbol, action.ex_date) for action in self._pending_splits]
        async with self._deps.db.read_session() as session:
            rows = await session.execute(
                select(Position.symbol, Position.opened_ts).where(Position.account_id == account_id)
            )
            held_since = {symbol: ensure_utc(opened_ts) for symbol, opened_ts in rows}
        waiting = wanted & self._unsplit(account_id)
        for symbol in sorted(wanted - self._overdue.keys()):
            calendar = md.calendar_for(await md.resolve(symbol))
            today = now.astimezone(calendar.tz).date()
            stored = await md.actions(symbol, start=today - corporate.ACTION_LOOKBACK, end=today)
            due = {ex_date for name, ex_date in announced if name == symbol and ex_date <= today}
            for action in stored:
                if action.kind != "split" or action.value == 1:
                    continue
                new_basis = corporate.new_basis_from(calendar, action.ex_date)
                if now < new_basis:
                    waiting.add(symbol)
                elif corporate.action_key(symbol, action.ex_date) not in done and action.ex_date not in due:
                    await self._on_split(action)
                    if symbol in held_since and held_since[symbol] < new_basis:
                        waiting.add(symbol)
            if any(corporate.action_key(symbol, ex_date) not in done for ex_date in due):
                waiting.add(symbol)
        return waiting

    async def _price_before(self, split: ActionData, bases: Iterable[SplitBasis]) -> tuple[Decimal, date] | None:
        """The close before the ex-date per new share and the day it is from, ``None`` while it is not known: what a
        fraction of a share is worth does not depend on when the split is booked. Without a bar of that day it is the
        present price."""
        md = self._deps.market_data
        calendar = md.calendar_for(await md.resolve(split.symbol))
        day = calendar.previous_session(split.ex_date)
        today = self._deps.clock().astimezone(calendar.tz).date()
        try:
            bars = await md.bars(split.symbol, start=day - CLOSE_HISTORY)
            later = await md.actions(split.symbol, start=split.ex_date + timedelta(days=1), end=today, kinds=("split",))
        except AppError as exc:
            log.warning("no price before the split of %s: %s", split.symbol, exc.code)
            return None
        # Bars and the present price carry the later splits as well.
        ratio = D(math.prod(action.value for action in later))
        close = stored_close(bars, calendar, day, last_traded=traded_until(md, split.symbol, calendar))
        if close.price is not None and close.certain:
            made = day if close.made is None else close.made.astimezone(calendar.tz).date()
            return close.price * ratio, made
        cached = md.cached_quote(split.symbol)
        if cached is None or not md.answering(split.symbol):
            return None
        present = [SplitBasis(corporate.new_basis_from(calendar, item.ex_date), item.value) for item in (split, *later)]
        price = book_price(cached, {split.symbol: functools.reduce(with_basis, present, tuple(bases))})
        return None if price is None else (price * ratio, cached.ts.astimezone(calendar.tz).date())

    @staticmethod
    def _takes_split(symbol: str, settings: Mapping[str, Any]) -> ColumnElement[bool]:
        """The accounts that a split of ``symbol`` concerns: those that hold it at real prices, whether they stand
        still or not. Generated prices know no splits."""
        at_real_prices = [REAL] if held_kinds(settings).get(symbol) == GENERATED else [REAL, MIXED]
        return Account.price_kind.in_(at_real_prices)

    async def apply_split(self, action: ActionData) -> int:
        """Apply a split, and before it those of the same symbol that were missed. Returns the number of accounts
        adjusted. When nobody has ever ordered the symbol, the sources are not asked for what only the books need."""
        instrument = await self._deps.market_data.resolve(action.symbol)
        ordered = (
            select(OrderRow.id)
            .join(Account, Account.id == OrderRow.account_id)
            .where(OrderRow.instrument_id == instrument.id, Account.world_id == LIVE_WORLD_ID)
        )
        async with self._deps.db.read_session() as session:
            on_books = await session.scalar(ordered.limit(1)) is not None
        adjusted = 0
        for split in (*(await self._missed_before(action) if on_books else ()), action):
            adjusted += await self._book_split(split, on_books=on_books)
        return adjusted

    async def _missed_before(self, action: ActionData) -> list[ActionData]:
        """The splits before ``action`` that have not been booked on all accounts: nobody has announced them, or the
        process ended meanwhile. What a split leaves of a share depends on their order."""
        md = self._deps.market_data
        world = await self._world_settings()
        done = set(world.get(_SPLITS_DONE_KEY, []))
        today = self._deps.clock().astimezone(md.calendar_for(await md.resolve(action.symbol)).tz).date()
        if action.ex_date > today or corporate.action_key(action.symbol, action.ex_date) in done:
            return []
        start = action.ex_date - corporate.ACTION_LOOKBACK
        if (maintained := world.get(_MAINTAINED_KEY)) is not None:
            start = min(start, date.fromisoformat(maintained))
        end = action.ex_date - timedelta(days=1)
        splits = await md.actions(action.symbol, start=start, end=end, kinds=("split",))
        return [split for split in splits if corporate.action_key(split.symbol, split.ex_date) not in done]

    async def _concerned(
        self,
        session: AsyncSession,
        action: ActionData,
        note: Mapping[str, Any],
        settings: Mapping[str, Any],
        now: datetime,
    ) -> tuple[set[int], set[int]]:
        """The accounts that a split in effect may change, and those of them whose books count old shares."""
        new_basis, ordered = datetime.fromisoformat(note["from"]), datetime.fromisoformat(note["orders"])
        live = (
            Account.world_id == LIVE_WORLD_ID,
            Account.status == "active",
            self._takes_split(action.symbol, settings),
        )
        ended = await ended_live_accounts(session, now)
        frozen = {account_id for account_id, end in ended.items() if end.at <= new_basis}
        holders = await session.execute(
            select(Position.account_id, Position.opened_ts)
            .join(Account, Account.id == Position.account_id)
            .where(*live, Position.symbol == action.symbol)
        )
        with_orders = await session.execute(
            select(OrderRow.account_id, OrderRow.submitted_ts)
            .join(Account, Account.id == OrderRow.account_id)
            .where(*live, OrderRow.symbol == action.symbol, OrderRow.status.in_(("held", *_WORKING_VALUES)))
        )
        old = {account_id: ensure_utc(opened) < new_basis for account_id, opened in holders}
        for account_id, submitted in with_orders:
            old[account_id] = old.get(account_id, False) or ensure_utc(submitted) < ordered
        # Who sold everything since then sold too little: the split left more shares.
        traders = await session.scalars(
            select(Fill.account_id)
            .join(Account, Account.id == Fill.account_id)
            .where(*live, Fill.symbol == action.symbol, Fill.ts >= new_basis)
        )
        lacking = {account_id for account_id, before in old.items() if before} - frozen
        lacking -= await corporate.with_split(session, corporate.action_key(action.symbol, action.ex_date), lacking)
        return {*old, *traders} - frozen, lacking

    async def _book_split(self, action: ActionData, *, on_books: bool) -> int:
        """Apply one split to every live account with a position or open order in the instrument.

        A split whose ex-date is still ahead is remembered and applied when trading on the new basis
        starts, unless it has been put off by then. Idempotent: each account carries a ledger marker for the
        split, and the world remembers the splits it has completed. Returns the number of accounts adjusted.
        """
        deps, symbol, ex_date = self._deps, action.symbol, action.ex_date
        note = await self._note_split(action)
        if note is None or "accounts" not in note:
            return 0
        new_basis = datetime.fromisoformat(note["from"])
        confirmed = await deps.market_data.confirm_split(action, since=new_basis)
        if confirmed is None:
            log.warning("the split of %s on %s does not take place that day", symbol, ex_date)
            self._overdue.pop(symbol, None)
            await self._change_world_settings(lambda settings: split_note_change(settings, symbol, ex_date, None))
            return 0
        action = confirmed
        note["ratio"] = action.value
        key = corporate.action_key(symbol, ex_date)
        instrument = await deps.market_data.resolve(symbol)
        now = deps.clock()
        basis = SplitBasis(new_basis, action.value)
        mode = self._mode_now()
        world = await self._world_settings()
        before = await self._price_before(action, split_bases(world).get(symbol, ())) if on_books else None
        async with deps.db.read_session() as session:
            account_ids, unsplit = await self._concerned(session, action, note, world, now)

        # Where the price is missing that a fraction of a share is settled at, the split waits for it, and the later
        # splits of the symbol wait for this one.
        behind: frozenset[int] | None = frozenset()
        if any(
            item["symbol"] == symbol and item["ex_date"] < note["ex_date"] for item in world.get(SPLITS_DUE_KEY, [])
        ):
            behind = self._overdue.get(symbol, behind)
        postponed = set(account_ids if behind is None else behind)

        def waits_on(accounts: Iterable[int]) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
            rest = {**note, "accounts": sorted(accounts)}
            return lambda settings: (
                split_bases_change(settings, symbol, basis) | split_note_change(settings, symbol, ex_date, rest)
            )

        # From here on the prices are per new share, and it is known at every moment which books are not yet.
        if unsplit | postponed:
            await self._change_world_settings(waits_on(unsplit | postponed))

        async def adjust(session: AsyncSession, account_id: int) -> Persisted | None:
            if await corporate.already_applied(session, account_id, corporate.SPLIT_REF_TYPE, [key]):
                return None
            loaded = await load_state(session, account_id)
            still = standstill(loaded.account.price_kind, self._mode_now())
            effects = Effects()
            try:
                changed = await corporate.apply_split(
                    session,
                    loaded,
                    instrument,
                    action,
                    deps.market_data.calendar_for(instrument),
                    new_basis=new_basis,
                    ordered_before=datetime.fromisoformat(note["orders"]),
                    ts=now,
                    effects=effects,
                    last_price=before if still is None and self._mode_now() == mode else None,
                    untold=note["ledger"],
                )
            except corporate.PriceUnknown:
                postponed.add(account_id)
                return None
            persisted = await persist(session, loaded, effects) if changed else None
            if (row := await session.get(World, LIVE_WORLD_ID)) is not None:
                row.settings = split_booked(row.settings, symbol, ex_date, account_id)
            return persisted

        adjusted = 0
        failed: set[int] = set()
        for account_id in sorted(account_ids - postponed):
            work = functools.partial(adjust, account_id=account_id)
            if await self._in_account(account_id, work, "split", retry=failed, priced=False) is not None:
                adjusted += 1
        self._split_bases[symbol] = with_basis(self._split_bases.get(symbol, ()), basis)
        if failed or postponed:
            self._overdue[symbol] = frozenset(failed | postponed)
            await self._change_world_settings(waits_on(failed | postponed))
        else:
            self._overdue.pop(symbol, None)
            await self._change_world_settings(
                lambda settings: (
                    split_bases_change(settings, symbol, basis)
                    | split_note_change(settings, symbol, ex_date, None)
                    | {_SPLITS_DONE_KEY: [*settings.get(_SPLITS_DONE_KEY, []), key][-_SPLITS_REMEMBERED:]}
                )
            )
        return adjusted
