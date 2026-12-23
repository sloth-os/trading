"""Start and end of competitions.

Orders are accepted by the clock alone (:mod:`app.sim.competition_rules`); what happens here is the housekeeping
that follows: telling the members, and at the end freezing the accounts and storing the final standings. The
live cycle asks after every tick (:meth:`CompetitionClock.sweep`), the stepper after every step of a
competition's world, so an end that passed while the server was off is settled soon after the next start.

A competition whose accounts stand still (:mod:`app.sim.price_kind`) is neither started nor settled. A live one that
ends at the close of a session, or after it, waits for the closing prices (:mod:`app.sim.closes`); the prices of what
trades on, coins for example, are taken at the end. As long as sources do not answer, it waits for them.

A settlement can be interrupted at any point. It proceeds in steps that are each one transaction: first the
closing prices of the competition are stored, then every account is frozen and valued at them, last come the
standings together with the status ``finished``. What was done is found done when it is repeated.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import AppError
from app.db.models.sim import Account, Competition, CompetitionMember, Position, World
from app.engine import book
from app.engine.types import Effects
from app.sim import snapshots
from app.sim.access import announce, market_for
from app.sim.automation import AutomationService
from app.sim.benchmark_since import BenchmarkMark, benchmark_returns, mark_at, noted, with_note
from app.sim.closes import (
    CLOSE_HISTORY,
    quote_is_of_session,
    session_of,
    stored_close,
    traded_until,
    trades_on,
)
from app.sim.competition_rules import CompetitionRules, has_ended, has_started
from app.sim.corporate import new_basis_from
from app.sim.deps import Notifier, SimDeps
from app.sim.events import publish_world
from app.sim.guard import KeyedLocks
from app.sim.mapping import load_state, persist
from app.sim.price_kind import Standstill, competition_kind, standstill
from app.sim.standings import Standing, member_books, rank
from app.sim.worlds import WorldView, build_view

__all__ = ["CompetitionClock"]

log = logging.getLogger(__name__)

#: How long the last sessions and closing prices of a live competition are waited for. They are there twenty minutes
#: after the close, and a source that does not have the daily bar then is asked again a quarter of an hour later.
_PATIENCE: Final = timedelta(minutes=45)


class _NotReady(Exception):
    """Something the settlement needs is missing for the moment."""


@dataclass(slots=True)
class _Ending:
    """What is known of a competition that has ended and waits for its settlement."""

    #: Since when prices are missing although their sources answer.
    waits_since: datetime | None = None
    #: The first prices after the end of what trades on. The later ones are none of the competition's.
    moving: dict[str, Decimal] = field(default_factory=dict)
    benchmark: BenchmarkMark | None = None


class CompetitionClock:
    def __init__(self, deps: SimDeps, automation: AutomationService) -> None:
        self._deps = deps
        self._automation = automation
        #: One lock per competition: its members, its start and its end change under it. It is taken after the
        #: step lock of a world and before the locks of an automation, a world's clock and an account.
        self.locks = KeyedLocks()
        #: ``await notify(user_id, kind, title, body, competition_id)``.
        self.notify: Notifier | None = None
        self._endings: dict[int, _Ending] = {}
        #: Counts the changes of standings that no clock shows (see :class:`CompetitionService`).
        self.changes: dict[int, int] = {}

    def changed(self, competition_id: int) -> None:
        self.changes[competition_id] = self.changes.get(competition_id, 0) + 1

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
                await self._start(competition_id, view)
            if has_ended(competition, view):
                await self._settle(competition, view)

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

    async def _start(self, competition_id: int, view: WorldView) -> None:
        async with self._deps.db.read_session() as session:
            row = await session.get(Competition, competition_id)
            start_at = None if row is None else row.start_at
        # In a replay the first snapshot of an account tells where its member started.
        mark = None if start_at is None else await mark_at(market_for(self._deps, view), ensure_utc(start_at))
        async with self._deps.db.write_session() as session:
            competition = await session.get(Competition, competition_id)
            if competition is None or competition.status != "scheduled":
                return
            competition.status = "running"
            if mark is not None and mark.certain:
                competition.rules = with_note(competition.rules, mark, "start")
            users = await self._audience(session, competition)
        await self.tell(
            competition, users, "competition_started", f"Competition started: {competition.name}", "Orders are open."
        )

    # ------------------------------------------------------------------ the end

    async def _settle(self, competition: Competition, view: WorldView) -> None:
        deps = self._deps
        # The rules refuse orders from the end on, and the live cycle leaves these accounts alone: from here on
        # nothing but this settlement changes them.
        ends_at = view.now if competition.end_at is None else competition.end_at
        try:
            closing = await self._closing_prices(competition, view, ends_at)
        except _NotReady as exc:
            log.info("competition %s waits for its settlement: %s", competition.id, exc)
            return
        async with deps.db.read_session() as session:
            account_ids = list(
                await session.scalars(
                    select(Account.id)
                    .join(CompetitionMember, CompetitionMember.account_id == Account.id)
                    .where(CompetitionMember.competition_id == competition.id, Account.status == "active")
                    .order_by(Account.id)
                )
            )
        for account_id in account_ids:
            await self._automation.stop_on(account_id)
            await self._freeze(account_id, view, closing, ends_at)

        async with deps.db.read_session() as session:
            row = await session.get(Competition, competition.id)
            if row is None:
                return
            books = await member_books(session, row)
        benchmark = await benchmark_returns(market_for(deps, view), row, books, noted(row, "end"))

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
        self._endings.pop(competition.id, None)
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

    async def _freeze(self, account_id: int, view: WorldView, closing: dict[str, Decimal], ends_at: datetime) -> None:
        """Cancel the working orders, record the final value and close the books of one account."""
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
                book.cancel_all(loaded.state, ends_at, effects, reason="competition_ended")
                effects.account_changed = True
                loaded.account.status = "closed"
                persisted = await persist(session, loaded, effects)
                await snapshots.write_snapshot(session, loaded.account, book.valuation(loaded.state, closing), ends_at)
        await announce(deps, persisted)

    async def _closing_prices(self, competition: Competition, view: WorldView, ends_at: datetime) -> dict[str, Decimal]:
        """The prices every account is valued at. They are determined once and stored."""
        deps = self._deps
        if competition.closing_prices is None:
            async with deps.db.read_session() as session:
                of_competition = (
                    select(Account.id, Account.last_bar_ts)
                    .join(CompetitionMember, CompetitionMember.account_id == Account.id)
                    .where(CompetitionMember.competition_id == competition.id, Account.status == "active")
                )
                accounts = (await session.execute(of_competition)).all()
                symbols = sorted(
                    await session.scalars(
                        select(Position.symbol)
                        .where(Position.account_id.in_([account_id for account_id, _ in accounts]))
                        .distinct()
                    )
                )
            await self._note_present(competition.id, view, symbols, ends_at)
            if view.is_live:
                calendar = deps.market_data.calendar(view.calendar)
                last = calendar.last_completed_session(ends_at)
                behind = [
                    account_id
                    for account_id, bar_ts in accounts
                    if last is not None and bar_ts is not None and ensure_utc(bar_ts) < day_start(last)
                ]
                if behind and self._patient(competition.id, symbols):
                    raise _NotReady(f"{len(behind)} accounts lack the close of a session")
                prices = await self._live_prices(competition.id, view, symbols, ends_at)
            else:
                prices = await market_for(deps, view).marks(symbols)
            end = self._ending(competition.id).benchmark
            needed = CompetitionRules.of(competition).rank_by == "excess_return"
            if needed and end is None and self._patient(competition.id, [deps.settings().benchmark_symbol]):
                raise _NotReady("the closing price of the benchmark is missing")
            end = end or await mark_at(market_for(deps, view), ends_at, otherwise="after")
            async with deps.db.write_session() as session:
                row = await session.get(Competition, competition.id)
                if row is None:
                    raise _NotReady("it was deleted")
                kind = await competition_kind(session, row.id)
                if kind is not None and standstill(kind, deps.market_data.mode) is not None:
                    raise _NotReady("the server changed the kind of its prices while they were read")
                if end is not None:
                    row.rules = with_note(row.rules, end, "end")
                row.closing_prices = {symbol: str(price) for symbol, price in prices.items()}
            return prices
        return {symbol: Decimal(price) for symbol, price in competition.closing_prices.items()}

    def forget(self, competition_id: int) -> None:
        """Drop what is in memory about a deleted competition."""
        self.changes.pop(competition_id, None)
        self._endings.pop(competition_id, None)

    def _ending(self, competition_id: int) -> _Ending:
        return self._endings.setdefault(competition_id, _Ending())

    def noted_at_end(self, competition_id: int) -> tuple[Mapping[str, Decimal], BenchmarkMark | None]:
        """What a settlement that still waits has noted: prices of the end, and where the benchmark stood."""
        ending = self._endings.get(competition_id)
        return ({}, None) if ending is None else (ending.moving, ending.benchmark)

    async def _note_present(self, competition_id: int, view: WorldView, symbols: list[str], ends_at: datetime) -> None:
        """Note what the end needs of the present, whatever else is waited for: the prices of what trades on and,
        as soon as it is certain, where the benchmark stood."""
        market, ending = market_for(self._deps, view), self._ending(competition_id)
        mark = ending.benchmark or await mark_at(market, ends_at, otherwise="after")
        moving = [
            symbol
            for symbol, ref in (await market.resolve_many(symbols) if view.is_live else {}).items()
            if symbol not in ending.moving
            and trades_on(market.calendar_for(ref), ends_at, view.now)
            and self._deps.market_data.answering(symbol)
        ]
        prices = await market.marks(moving) if moving else {}
        if (await self.standstill(competition_id)) is not None:
            raise _NotReady("the server changed the kind of its prices while they were read")
        ending.benchmark = mark if mark is not None and mark.certain else None
        ending.moving.update(prices)

    def _patient(self, competition_id: int, symbols: Iterable[str]) -> bool:
        """Whether to go on waiting for prices of ``symbols``. The time that this may take runs while their sources
        answer; as long as one is silent, the wait has no limit."""
        ending = self._ending(competition_id)
        if not all(self._deps.market_data.answering(symbol) for symbol in symbols):
            ending.waits_since = None
            return True
        ending.waits_since = ending.waits_since or self._deps.clock()
        return self._deps.clock() - ending.waits_since < _PATIENCE

    async def _live_prices(
        self, competition_id: int, view: WorldView, symbols: list[str], ends_at: datetime
    ) -> dict[str, Decimal]:
        """For an end within a session the latest prices while it goes on, else the closing prices of the session of
        the end, on the basis that the positions had then."""
        deps = self._deps
        market = market_for(deps, view)
        known = self._ending(competition_id).moving
        calendars = {symbol: market.calendar_for(ref) for symbol, ref in (await market.resolve_many(symbols)).items()}
        #: Their markets have not traded since the session of the end.
        resting = [
            symbol
            for symbol, calendar in calendars.items()
            if symbol not in known
            and not trades_on(calendar, ends_at, view.now)
            and quote_is_of_session(calendar, session_of(calendar, ends_at), view.now)
        ]
        known = {**known, **(await market.closing_marks(resting) if resting else {})}

        async def price_of(symbol: str) -> tuple[Decimal | None, bool]:
            try:
                calendar = deps.market_data.calendar_for(await market.resolve(symbol))
                if symbol in known:
                    return known[symbol], True
                if trades_on(calendar, ends_at, view.now):
                    return (await market.marks([symbol])).get(symbol), False
                day = session_of(calendar, ends_at)
                bars = await market.bars(symbol, start=day - CLOSE_HISTORY)
                traded = traded_until(deps.market_data, symbol, calendar)
                close = stored_close(bars, calendar, day, last_traded=traded)
                if symbol in resting and not close.certain:
                    # Until the closing price is published the latest one stands in.
                    return (await market.marks([symbol])).get(symbol), False
                if close.price is None:
                    return None, False
                price = close.price
                for split in await market.actions(symbol, start=day + timedelta(days=1), kinds=("split",)):
                    # On its ex-date the bars carry a split from midnight on, before the first trade. The positions
                    # carry it as well when trading on the new basis began before the end.
                    carried = split.ex_date <= view.now.astimezone(calendar.tz).date()
                    if carried and new_basis_from(calendar, split.ex_date) >= ends_at:
                        price *= Decimal(str(split.value))
                return price, close.certain
            except AppError as exc:
                log.warning("no closing price of %s for competition %s: %s", symbol, competition_id, exc.code)
                return None, False

        found = await asyncio.gather(*(price_of(symbol) for symbol in symbols))
        uncertain = [
            symbol for symbol, (price, certain) in zip(symbols, found, strict=True) if price is None or not certain
        ]
        if uncertain and self._patient(competition_id, uncertain):
            raise _NotReady(f"the closing prices of {', '.join(uncertain)} are missing")
        if uncertain:
            log.warning("competition %s ends without certain prices of %s", competition_id, uncertain)
        return {symbol: price for symbol, (price, _) in zip(symbols, found, strict=True) if price is not None}
