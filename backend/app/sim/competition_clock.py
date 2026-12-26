"""Start and end of competitions.

Orders are accepted by the clock alone (:mod:`app.sim.competition_rules`); what happens here is the housekeeping
that follows: telling the members, and at the end freezing the accounts and storing the final standings. The
live cycle asks after every tick (:meth:`CompetitionClock.sweep`), the stepper after every step of a
competition's world, so an end that passed while the server was off is settled soon after the next start.

A competition whose accounts stand still (:mod:`app.sim.price_kind`) is neither started nor settled. A live one that
ends at the close of a session, or after it, waits for the closing prices (:mod:`app.sim.closes`), that of the benchmark
included; the prices of what trades on, coins for example, are noted at the end. As long as sources do not answer, it
waits for them.

A settlement can be interrupted at any point. It proceeds in steps that are each one transaction: first the
closing prices of the competition are stored, then every account is frozen and valued at them, last come the
standings together with the status ``finished``. What was done is found done when it is repeated.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start
from app.core.errors import AppError, NotFound
from app.core.money import D
from app.db.models.sim import Account, Competition, CompetitionMember, Fill, Position, World
from app.engine import book
from app.engine.types import Effects
from app.marketdata.types import ActionData
from app.sim import snapshots
from app.sim.access import announce, market_for, stored_marks
from app.sim.automation import AutomationService
from app.sim.benchmark_since import (
    BenchmarkMark,
    benchmark_returns,
    first_mark,
    mark_at,
    noted,
    with_note,
    without_start,
)
from app.sim.closes import (
    CLOSE_HISTORY,
    quote_is_of_session,
    session_of,
    stored_close,
    traded_until,
    trades_on,
)
from app.sim.competition_rules import (
    CompetitionRules,
    has_ended,
    has_started,
    outdated_at_end,
    prices_at_end,
    untraded_at_end,
    with_prices_at_end,
)
from app.sim.corporate import (
    ACTION_LOOKBACK,
    action_key,
    actions_between,
    new_basis_from,
    on_basis_of_books,
    pay_dividends,
    splits_in_effect,
)
from app.sim.deps import Notifier, SimDeps
from app.sim.events import publish_world
from app.sim.guard import KeyedLocks
from app.sim.live import LiveCycle
from app.sim.mapping import LOWEST_PRICE, automation_claim, load_state, persist
from app.sim.market_view import WorldMarket
from app.sim.price_kind import Standstill, competition_kind, standstill
from app.sim.snapshots import SplitMark
from app.sim.standings import Standing, member_books, rank
from app.sim.worlds import WorldView, build_view

__all__ = ["CompetitionClock"]

log = logging.getLogger(__name__)

#: How long the last sessions and closing prices of a live competition are waited for. They are there twenty minutes
#: after the close, and a source that does not have the daily bar then is asked again a quarter of an hour later.
_PATIENCE: Final = timedelta(minutes=45)
#: How long the settlement waits for the splits and dividends of the last day before it lets the live cycle go on.
_ANSWERS_AT_ONCE: Final = 2.0


class _NotReady(Exception):
    """Something the settlement needs is missing for the moment."""


@dataclass(frozen=True, slots=True)
class _Payouts:
    """What :func:`app.sim.corporate.pay_dividends` needs to know, for the members of a competition."""

    upto: date
    actions: Mapping[str, Sequence[ActionData]]
    ex_from: Mapping[str, datetime]
    in_effect: Sequence[SplitMark]


async def _latest(market: WorldMarket, symbols: Sequence[str], ends_at: datetime) -> dict[str, Decimal]:
    """The latest prices for an end at ``ends_at``."""
    return await _ex_dividends(market, *await market.marks_and_times(symbols), ends_at)


async def _untraded(market: WorldMarket, made: Mapping[str, datetime], ends_at: datetime) -> dict[str, datetime]:
    """Those of prices ``made`` at these times that are from before the session of an end at ``ends_at``."""
    calendars = {symbol: market.calendar_for(await market.resolve(symbol)) for symbol in made}
    return {
        symbol: at
        for symbol, at in made.items()
        if at < new_basis_from(calendars[symbol], session_of(calendars[symbol], ends_at))
    }


async def _ex_dividends(
    market: WorldMarket, prices: Mapping[str, Decimal], made: Mapping[str, datetime], ends_at: datetime
) -> dict[str, Decimal]:
    """``prices``, ``made`` at these times, for an end at ``ends_at``. That of a share which has not traded since it
    went ex still contains the dividend, although whoever holds it has got that already."""
    result = dict(prices)
    for symbol, at in (await _untraded(market, made, ends_at)).items():
        calendar = market.calendar_for(await market.resolve(symbol))
        since, last = at.astimezone(calendar.tz).date(), session_of(calendar, ends_at)
        for item in await market.actions(symbol, start=since, end=last, kinds=("dividend",)):
            if at < new_basis_from(calendar, item.ex_date):
                result[symbol] = max(result[symbol] - D(item.value), LOWEST_PRICE)
    return result


class CompetitionClock:
    def __init__(self, deps: SimDeps, automation: AutomationService, live: LiveCycle) -> None:
        self._deps = deps
        self._automation = automation
        self._live = live
        #: One lock per competition: its members, its start and its end change under it. It is taken after the
        #: step lock of a world and before the locks of an automation, a world's clock and an account.
        self.locks = KeyedLocks()
        #: ``await notify(user_id, kind, title, body, competition_id)``.
        self.notify: Notifier | None = None
        #: Since when the settlement of a competition waits for prices although their sources answer.
        self._waits_since: dict[int, datetime] = {}
        #: What the log has told last of the settlements that wait.
        self._waits_for: dict[int, str] = {}
        #: Asks the sources for the splits and dividends of the last day of a competition, and tells the symbols that
        #: none of them answers for.
        self._asking: dict[int, asyncio.Task[list[str]]] = {}
        #: Counts the changes of standings that no clock shows (see :class:`CompetitionService`).
        self.changes: dict[int, int] = {}

    def changed(self, competition_id: int) -> None:
        self.changes[competition_id] = self.changes.get(competition_id, 0) + 1

    async def stop(self) -> None:
        tasks = list(self._asking.values())
        self._asking.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ following the clocks

    async def sweep(self) -> None:
        """Start and settle every competition whose time has come. One that fails is tried again by the next
        call and does not hold up the others."""
        async with self._deps.db.read_session() as session:
            pending = list(
                await session.scalars(
                    select(Competition.id).where(Competition.status != "finished").order_by(Competition.id)
                )
            )
        for competition_id in pending:
            await self._follow_safely(competition_id)

    async def follow_world(self, world_id: int) -> None:
        """The stepper has completed a session in the world of a competition."""
        async with self._deps.db.read_session() as session:
            competition_id = await session.scalar(select(Competition.id).where(Competition.world_id == world_id))
        if competition_id is not None:
            self.changed(competition_id)
            await self._follow_safely(competition_id)

    async def _follow_safely(self, competition_id: int) -> None:
        try:
            await self.follow(competition_id)
        except Exception:
            log.exception("competition %s could not follow its clock", competition_id)

    async def follow(self, competition_id: int) -> None:
        async with self.locks.hold(competition_id):
            async with self._deps.db.read_session() as session:
                found = await self._read(session, competition_id)
            if found is None or found[0].status == "finished":
                return
            competition, view = found
            if (await self.standstill(competition.id)) is not None:
                return  # neither the start nor the end is known at prices of another kind; it follows later
            if competition.status == "scheduled" and has_started(competition, view):
                await self._start(competition_id)
            if has_ended(competition, view):
                await self._settle(competition, view)
            elif view.is_live and has_started(competition, view):
                await self._note_starts(competition, view)

    async def standstill(self, competition_id: int) -> Standstill | None:
        """Set while the accounts of the competition stand still."""
        async with self._deps.db.read_session() as session:
            kind = await competition_kind(session, competition_id)
        return None if kind is None else standstill(kind, await self._deps.market_data.ready())

    async def _read(self, session: AsyncSession, competition_id: int) -> tuple[Competition, WorldView] | None:
        competition = await session.get(Competition, competition_id)
        world = None if competition is None else await session.get(World, competition.world_id)
        if competition is None or world is None:
            return None
        return competition, build_view(world, self._deps.market_data, self._deps.clock())

    async def tell(self, competition: Competition, user_ids: Iterable[int], kind: str, title: str, body: str) -> None:
        """Best effort, after the commit: a notice that cannot be stored changes nothing in the game."""
        if self.notify is None:
            return
        for user_id in sorted(set(user_ids)):
            try:
                await self.notify(user_id, kind, title, body, competition.id)
            except Exception:
                log.exception("could not deliver the %s notice of competition %s", kind, competition.id)

    async def _audience(self, session: AsyncSession, competition: Competition) -> set[int]:
        """The members who are still in, and the organizer."""
        users = set(
            await session.scalars(
                select(CompetitionMember.user_id).where(
                    CompetitionMember.competition_id == competition.id, CompetitionMember.withdrawn_at.is_(None)
                )
            )
        )
        return users if competition.created_by is None else users | {competition.created_by}

    async def _start(self, competition_id: int) -> None:
        async with self._deps.db.write_session() as session:
            competition = await session.get(Competition, competition_id)
            if competition is None or competition.status != "scheduled":
                return
            competition.status = "running"
            users = await self._audience(session, competition)
        await self.tell(
            competition, users, "competition_started", f"Competition started: {competition.name}", "Orders are open."
        )

    async def _note_starts(self, competition: Competition, view: WorldView) -> None:
        """Note where the benchmark stands for everybody who has started and waits for its next price."""
        members = select(CompetitionMember.account_id, CompetitionMember.joined_at).where(
            CompetitionMember.competition_id == competition.id, CompetitionMember.withdrawn_at.is_(None)
        )
        async with self._deps.db.read_session() as session:
            joined = {account_id: joined_at for account_id, joined_at in await session.execute(members)}
        market = market_for(self._deps, view)
        waiting = without_start(competition, joined, market.mode)
        mark = await first_mark(market) if waiting else None
        if mark is None:
            return
        async with self._deps.db.write_session() as session:
            row = await session.get(Competition, competition.id)
            if row is None:
                return
            for name, account_id in waiting:
                row.rules = with_note(row.rules, mark, name, account_id)
        self.changed(competition.id)

    # ------------------------------------------------------------------ the end

    async def _settle(self, competition: Competition, view: WorldView) -> None:
        deps = self._deps
        # The rules refuse orders from the end on, and the live cycle leaves these accounts alone: from here on
        # nothing but this settlement changes them.
        ends_at = view.now if competition.end_at is None else competition.end_at
        async with deps.db.read_session() as session:
            accounts = list(
                await session.scalars(
                    select(Account)
                    .join(CompetitionMember, CompetitionMember.account_id == Account.id)
                    .where(CompetitionMember.competition_id == competition.id, Account.status == "active")
                    .order_by(Account.id)
                )
            )
        for account in accounts:  # an agent would go on asking its model while closing prices are awaited
            if automation_claim(account.settings) is not None:
                await self._automation.stop_on(account.id)
        try:
            closing = await self._closing_prices(competition, accounts, view, ends_at)
        except _NotReady as exc:
            if self._waits_for.get(competition.id) != str(exc):
                self._waits_for[competition.id] = str(exc)
                log.info("competition %s waits for its settlement: %s", competition.id, exc)
            return
        paid = await self._paid_on_the_last_day(accounts, view, ends_at) if view.is_live else None
        for account in accounts:
            with contextlib.suppress(NotFound):  # deleted since the settlement began
                await self._freeze(account.id, view, closing, ends_at, paid)

        async with deps.db.read_session() as session:
            row = await session.get(Competition, competition.id)
            if row is None:
                return
            books = await member_books(session, row)
        market = market_for(deps, view)
        benchmark = await benchmark_returns(market, row, books, noted(row, "end"))

        async def store() -> tuple[Competition, World, list[Standing], set[int]] | None:
            async with deps.db.write_session() as session:
                row = await session.get(Competition, competition.id)
                world = await session.get(World, competition.world_id)
                if row is None or world is None:
                    return None
                # Who deleted their account meanwhile is not part of the result, which nobody could correct any more.
                left = set(
                    await session.scalars(
                        select(CompetitionMember.account_id).where(CompetitionMember.competition_id == row.id)
                    )
                )
                standings = rank(row, [item for item in books if item.member.account_id in left], closing, benchmark)
                row.final_standings = [item.to_dict() for item in standings]
                row.status = "finished"
                row.finished_at = deps.clock()
                return row, world, standings, await self._audience(session, row)

        # Nobody returns to a finished competition: the result is told now or never, also after a lost connection.
        stored = await deps.db.persistently(store)
        if stored is None:
            return
        row, world, standings, users = stored
        self._stop_waiting(competition.id)
        self.changed(competition.id)
        if view.is_replay:
            publish_world(deps, world, users)
        results = {item.user_id: item for item in standings if item.rank is not None}
        too_few = {item.user_id: item for item in standings if item.unranked == "too_few_trades"}
        for user_id in sorted(users):
            own = results.get(user_id)
            body = "The final standings are in."
            if own is None and user_id in too_few:
                missing = too_few[user_id].trades_missing
                body += f" You have no rank: {missing} more executed {'order was' if missing == 1 else 'orders were'} "
                body += "needed."
            if own is not None:
                body = f"You finished in place {own.rank} of {len(results)} with a return of {own.return_pct:+.2%}."
            await self.tell(row, [user_id], "competition_finished", f"Competition ended: {row.name}", body)

    async def _paid_on_the_last_day(self, accounts: Sequence[Account], view: WorldView, ends_at: datetime) -> _Payouts:
        """The dividends up to the session of the end. The close before it has booked those that were known by then, and
        some sources tell a dividend on its ex-date only."""
        market_data = self._deps.market_data
        day = session_of(market_data.calendar(view.calendar), ends_at)
        start = day - ACTION_LOOKBACK
        actions, ex_from = await actions_between(market_data, start, day, await self._traded(accounts, start))
        unbooked = {key for key, effective in ex_from.items() if effective >= ends_at}
        today = {
            symbol: view.now.astimezone(market_data.calendar_for(await market_data.resolve(symbol)).tz).date()
            for symbol in actions
        }
        return _Payouts(
            upto=day,
            actions=on_basis_of_books(actions, unbooked, today),
            ex_from=ex_from,
            in_effect=splits_in_effect(actions, ex_from, unbooked),
        )

    async def _traded(self, accounts: Sequence[Account], since: date) -> set[str]:
        """What ``accounts`` hold, and what they have traded since the day ``since``."""
        members = [account.id for account in accounts]
        async with self._deps.db.read_session() as session:
            held = select(Position.symbol).where(Position.account_id.in_(members))
            traded = select(Fill.symbol).where(Fill.account_id.in_(members), Fill.ts >= day_start(since))
            return set(await session.scalars(held.union(traded)))

    async def _ask_again(
        self, competition: Competition, accounts: Sequence[Account], view: WorldView, ends_at: datetime
    ) -> None:
        """Have the sources asked for splits and dividends after the end, because some tell them on the ex-date only.
        At their pace that takes minutes for many shares, and the live cycle waits for every settlement: it goes on in
        the background."""
        day = session_of(self._deps.market_data.calendar(view.calendar), ends_at)
        symbols = await self._traded(accounts, day - ACTION_LOOKBACK)

        async def ask() -> list[str]:
            silent = []
            for symbol in sorted(symbols):
                try:
                    answered = await self._deps.market_data.refresh_actions(symbol, since=ends_at)
                except AppError as exc:
                    log.warning("corporate actions of %s are unavailable: %s", symbol, exc.code)
                    answered = False
                if not answered:
                    silent.append(symbol)
            return silent

        task = self._asking.get(competition.id)
        if task is None:
            task = self._asking[competition.id] = asyncio.create_task(ask(), name="competition-actions")
            await asyncio.wait({task}, timeout=_ANSWERS_AT_ONCE)
        if not task.done():
            raise _NotReady("the sources are asked for the splits and dividends of the last day")
        if task.exception() is not None or task.result():
            del self._asking[competition.id]  # the next pass asks again
        silent = task.result()
        if silent and self._patient(competition.id, silent):
            raise _NotReady(f"the splits and dividends of {', '.join(silent)} are not known")

    async def _unbooked_splits(self, accounts: Sequence[Account], view: WorldView, ends_at: datetime) -> set[str]:
        """The symbols with a split that took effect before the end and that the books of ``accounts`` lack: it may have
        been told a moment ago, when the sources were asked. The next pass of the live cycle books it."""
        market_data = self._deps.market_data
        calendar = market_data.calendar(view.calendar)
        day = session_of(calendar, ends_at)
        start = day - ACTION_LOOKBACK
        # New shares trade before the session opens: an end at night may be on the ex-date already.
        upto = calendar.next_session(day)
        actions, ex_from = await actions_between(market_data, start, upto, await self._traded(accounts, start))
        splits = (
            action
            for action in itertools.chain.from_iterable(actions.values())
            if action.kind == "split" and ex_from[action_key(action.symbol, action.ex_date)] < ends_at
        )
        return await self._live.unbooked(splits, [account.id for account in accounts])

    async def _freeze(
        self,
        account_id: int,
        view: WorldView,
        closing: dict[str, Decimal],
        ends_at: datetime,
        paid: _Payouts | None,
    ) -> None:
        """Cancel the working orders, book the last dividends, record the final value and close the books of one
        account."""
        deps = self._deps
        async with contextlib.AsyncExitStack() as stack:
            if view.is_replay:
                await stack.enter_async_context(deps.guard.clock(view.id))
            await stack.enter_async_context(deps.guard.account(account_id))
            async with deps.db.write_session() as session:
                loaded = await load_state(session, account_id)
                if not loaded.active:
                    return
                effects = Effects()
                if paid is not None:
                    await pay_dividends(
                        session,
                        loaded,
                        paid.actions,
                        ex_from=paid.ex_from,
                        in_effect=paid.in_effect,
                        upto=paid.upto,
                        ts=ends_at,
                        effects=effects,
                    )
                book.cancel_all(loaded.state, ends_at, effects, reason="competition_ended")
                effects.account_changed = True
                loaded.account.status = "closed"
                persisted = await persist(session, loaded, effects)
                await snapshots.write_snapshot(session, loaded.account, book.valuation(loaded.state, closing), ends_at)
        await announce(deps, persisted)

    async def _closing_prices(
        self, competition: Competition, accounts: Sequence[Account], view: WorldView, ends_at: datetime
    ) -> dict[str, Decimal]:
        """The prices every account is valued at. They are determined once and stored."""
        if competition.closing_prices is not None:
            return prices_at_end(competition.rules, competition.closing_prices)
        deps = self._deps
        async with deps.db.read_session() as session:
            symbols = sorted(
                await session.scalars(
                    select(Position.symbol)
                    .where(Position.account_id.in_([account.id for account in accounts]))
                    .distinct()
                )
            )
        market = market_for(deps, view)
        if view.is_live:
            if unsplit := view.unsplit.keys() & {account.id for account in accounts}:
                raise _NotReady(f"a split is missing on the books of {len(unsplit)} accounts")
            competition, end = await self._note_present(competition, view, symbols, ends_at)
            await self._ask_again(competition, accounts, view, ends_at)
            last = deps.market_data.calendar(view.calendar).last_completed_session(ends_at)
            behind = sum(
                last is not None and account.last_bar_ts is not None and account.last_bar_ts < day_start(last)
                for account in accounts
            )
            if behind and self._patient(competition.id, symbols):
                raise _NotReady(f"{behind} accounts lack the close of a session")
            prices = await self._live_prices(competition, accounts, view, symbols, ends_at)
            # Without any price of it, the benchmark is waited for only where it decides.
            expected = end is not None or CompetitionRules.of(competition).rank_by == "excess_return"
            if expected and (end is None or not end.certain):
                if self._patient(competition.id, [market.benchmark_symbol]):
                    raise _NotReady("the closing price of the benchmark is missing")
                log.warning("competition %s ends without a certain price of the benchmark", competition.id)
            if unbooked := await self._unbooked_splits(accounts, view, ends_at):
                raise _NotReady(f"a split of {', '.join(sorted(unbooked))} is missing on the books")
        else:
            prices = await market.marks(symbols)
            end = await mark_at(market, ends_at)
        async with deps.db.write_session() as session:
            row = await self._unsettled(session, competition.id)
            if end is not None:
                row.rules = with_note(row.rules, end, "end")
            row.closing_prices = {symbol: str(price) for symbol, price in prices.items()}
        return prices

    async def _unsettled(self, session: AsyncSession, competition_id: int) -> Competition:
        """The row of a competition, to store prices in that have just been read."""
        row = await session.get(Competition, competition_id)
        if row is None:
            raise _NotReady("it was deleted")
        kind = await competition_kind(session, row.id)
        if kind is not None and standstill(kind, self._deps.market_data.mode) is not None:
            raise _NotReady("the server changed the kind of its prices while they were read")
        return row

    def forget(self, competition_id: int) -> None:
        """Drop what is in memory about a deleted competition."""
        self.changes.pop(competition_id, None)
        self._stop_waiting(competition_id)

    def _stop_waiting(self, competition_id: int) -> None:
        self._waits_since.pop(competition_id, None)
        self._waits_for.pop(competition_id, None)
        if (asking := self._asking.pop(competition_id, None)) is not None:
            asking.cancel()

    async def _note_present(
        self, competition: Competition, view: WorldView, symbols: list[str], ends_at: datetime
    ) -> tuple[Competition, BenchmarkMark | None]:
        """Store what the end needs of the present, whatever else is waited for: the prices of what trades on and, as
        soon as it is certain, where the benchmark stood. Returns the row, and the benchmark as it is known."""
        market = market_for(self._deps, view)
        basis = {
            symbol: max(before)
            for symbol, splits in view.split_bases.items()
            if (before := [split.since for split in splits if split.since < ends_at])
        }
        outdated = outdated_at_end(competition.rules, basis)
        known = prices_at_end(competition.rules, None).keys() - outdated
        noted_mark = noted(competition, "end")
        mark = noted_mark or await mark_at(market, ends_at)
        moving = [
            symbol
            for symbol, ref in (await market.resolve_many(symbols)).items()
            if symbol not in known
            and trades_on(market.calendar_for(ref), ends_at, view.now)
            and market.answering(symbol)
        ]
        quoted, made = await market.marks_and_times(moving)
        prices = await _ex_dividends(market, quoted, made, ends_at)
        untraded = {symbol: (quoted[symbol], at) for symbol, at in (await _untraded(market, made, ends_at)).items()}
        fresh = mark if noted_mark is None and mark is not None and mark.certain else None
        if prices or outdated or fresh is not None:
            async with self._deps.db.write_session() as session:
                competition = await self._unsettled(session, competition.id)
                competition.rules = with_prices_at_end(competition.rules, prices, basis, untraded)
                if fresh is not None:
                    competition.rules = with_note(competition.rules, fresh, "end")
            self.changed(competition.id)
        return competition, mark

    def _patient(self, competition_id: int, symbols: Iterable[str]) -> bool:
        """Whether to go on waiting for prices of ``symbols``. The time that this may take runs while their sources
        answer; as long as one is silent, or a price is held back, the wait has no limit."""
        md = self._deps.market_data
        if any(not md.answering(symbol) or md.awaits_split(symbol) is not None for symbol in symbols):
            self._waits_since.pop(competition_id, None)
            return True
        now = self._deps.clock()
        return now - self._waits_since.setdefault(competition_id, now) < _PATIENCE

    async def _live_prices(
        self,
        competition: Competition,
        accounts: Sequence[Account],
        view: WorldView,
        symbols: list[str],
        ends_at: datetime,
    ) -> dict[str, Decimal]:
        """For an end within a session the latest prices while it goes on, else the closing prices of the session of
        the end, on the basis that the positions had then."""
        deps = self._deps
        market = market_for(deps, view)
        known = prices_at_end(competition.rules, None)
        known |= await _ex_dividends(market, *untraded_at_end(competition.rules), ends_at)
        calendars = {symbol: market.calendar_for(ref) for symbol, ref in (await market.resolve_many(symbols)).items()}
        #: Their markets have not traded since the session of the end.
        resting = [
            symbol
            for symbol, calendar in calendars.items()
            if symbol not in known
            and not trades_on(calendar, ends_at, view.now)
            and quote_is_of_session(calendar, session_of(calendar, ends_at), view.now)
        ]
        if resting:
            known |= await _ex_dividends(market, *await market.closing_marks_and_times(resting), ends_at)

        async def price_of(symbol: str) -> tuple[Decimal | None, bool]:
            try:
                calendar = deps.market_data.calendar_for(await market.resolve(symbol))
                if symbol in known:
                    return known[symbol], True
                if trades_on(calendar, ends_at, view.now):
                    return (await _latest(market, [symbol], ends_at)).get(symbol), False
                day = session_of(calendar, ends_at)
                bars = await market.bars(symbol, start=day - CLOSE_HISTORY)
                traded = traded_until(deps.market_data, symbol, calendar)
                close = stored_close(bars, calendar, day, last_traded=traded)
                if (doubted := deps.market_data.awaits_split(symbol)) is not None and doubted <= day:
                    # The bars show a crash, and nobody has told yet whether it is a split.
                    return (await _latest(market, [symbol], ends_at)).get(symbol), False
                if symbol in resting and not close.certain:
                    # Until the closing price is published the latest one stands in.
                    return (await _latest(market, [symbol], ends_at)).get(symbol), False
                if close.price is None:
                    return None, False
                price = close.price
                if close.made is not None:
                    price = (await _ex_dividends(market, {symbol: price}, {symbol: close.made}, ends_at))[symbol]
                for split in await market.actions(symbol, start=day + timedelta(days=1), kinds=("split",)):
                    # On its ex-date the bars carry a split from midnight on, before the first trade. The positions
                    # carry it as well when trading on the new basis began before the end.
                    carried = split.ex_date <= view.now.astimezone(calendar.tz).date()
                    if carried and new_basis_from(calendar, split.ex_date) >= ends_at:
                        price *= Decimal(str(split.value))
                return price, close.certain
            except AppError as exc:
                log.warning("no closing price of %s for competition %s: %s", symbol, competition.id, exc.code)
                return None, False

        found = await asyncio.gather(*(price_of(symbol) for symbol in symbols))
        uncertain = [
            symbol for symbol, (price, certain) in zip(symbols, found, strict=True) if price is None or not certain
        ]
        if uncertain and self._patient(competition.id, uncertain):
            raise _NotReady(f"the closing prices of {', '.join(uncertain)} are missing")
        if uncertain:
            log.warning("competition %s ends without certain prices of %s", competition.id, uncertain)
        async with deps.db.read_session() as session:  # what no source tells any more counts as it was valued last
            last = await stored_marks(session, [account.id for account in accounts])
        prices = {symbol: price for symbol, (price, _) in zip(symbols, found, strict=True) if price is not None}
        return {symbol: price for symbol, price in last.items() if symbol in symbols} | prices
