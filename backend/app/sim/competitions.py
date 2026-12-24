"""Competitions: a game among the users of the installation on equal terms.

Everybody starts with the same simulated cash under the same rules in the same market and is ranked by return. The
market is the live world, or a replay world that is created with the competition and belongs to it: real history,
or a generated market with a secret seed of its own. Only the organizer (or an administrator) moves the clock of
such a world.

Rules are checked by :mod:`app.sim.competition_rules`, start and end are the business of
:mod:`app.sim.competition_clock`, and the ranking is computed by :mod:`app.sim.standings`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import Row, Select, and_, bindparam, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.clock import day_start, ensure_utc
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.money import ZERO
from app.core.security import constant_time_equals, hash_join_code, new_join_code
from app.db.models.identity import User
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, CompetitionMember, World
from app.engine import book
from app.engine.types import Effects
from app.marketdata.api import TradingCalendar
from app.marketdata.private import EARLIEST_SECRET_SESSION, new_market_seed
from app.marketdata.symbols import is_synthetic_symbol
from app.sim.access import announce, last_valued, market_for, mutation
from app.sim.accounts import checked_cash, open_books, validate_settings
from app.sim.automation import AutomationService
from app.sim.benchmark_since import BenchmarkMark, benchmark_returns, mark_at, noted, with_note
from app.sim.competition_clock import CompetitionClock
from app.sim.competition_rules import CompetitionRules, RankBy, has_ended, has_started, prices_at_end
from app.sim.deps import SimDeps
from app.sim.events import account_event
from app.sim.mapping import load_state, persist
from app.sim.price_kind import Standstill, competition_kind, standstill
from app.sim.replay import ReplayService
from app.sim.standings import Standing, equity_line, member_books, rank, ranked_by, valued_within_the_day
from app.sim.worlds import CALENDARS, EARLIEST_START, LISTS_EVENT, WorldView, build_view

__all__ = [
    "MARKETS",
    "MAX_LIVE_DAYS",
    "MAX_MIN_TRADES",
    "MAX_REPLAY_DAYS",
    "MAX_SYMBOLS",
    "CompetitionCreate",
    "CompetitionService",
    "CompetitionUpdate",
    "CompetitionView",
    "EquityLine",
    "Standings",
]

#: ``live``: the live world; ``history``: a replay of real history; ``generated``: a generated market of its own.
MARKETS: Final = ("live", "history", "generated")
MAX_LIVE_DAYS: Final = 366
MAX_REPLAY_DAYS: Final = 5 * 366
MAX_SYMBOLS: Final = 50
MAX_MIN_TRADES: Final = 100
#: Bounds of the largest position: smaller ones leave no room to trade, 100 % rules out borrowing for one symbol.
_POSITION_SHARE: Final = (Decimal("0.05"), Decimal("1"))
_MAX_MIN_PRICE: Final = Decimal("10000")
_MIN_LIVE: Final = timedelta(hours=1)
_MAX_LEAD: Final = timedelta(days=90)
_MAX_NAME: Final = 100
_MAX_DESCRIPTION: Final = 2000
#: Equity lines of this many leaders are part of the standings.
_LEADERS: Final = 5
_STANDINGS_TTL_SECONDS: Final = 10.0
_MAX_CACHED: Final = 256

State = Literal["scheduled", "running", "settling", "finished"]


@dataclass(frozen=True, slots=True)
class CompetitionCreate:
    name: str
    market: str
    description: str = ""
    visibility: str = "public"
    #: Live: the window in wall time.
    start_at: datetime | None = None
    end_at: datetime | None = None
    #: Replay: the first and the last session (dates between sessions move into the window).
    start: date | None = None
    end: date | None = None
    calendar: str = "XNYS"
    account_kind: str = "cash"
    starting_cash: Decimal | None = None
    settings: dict[str, Any] = field(default_factory=dict)
    symbols: Sequence[str] | None = None
    allow_bots: bool = True
    allow_agents: bool = True
    late_join: bool = False
    #: See :class:`app.sim.competition_rules.CompetitionRules`.
    max_position_pct: Decimal | None = None
    min_price: Decimal | None = None
    min_trades: int = 0
    rank_by: RankBy = "return"


@dataclass(frozen=True, slots=True)
class CompetitionUpdate:
    """``None`` keeps a value. The window of a live competition can move until it starts."""

    name: str | None = None
    description: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CompetitionView:
    """A competition as one user sees it."""

    competition: Competition
    rules: CompetitionRules
    world: WorldView
    market: str
    state: State
    #: Members who have not withdrawn.
    members: int
    max_members: int
    organizer: str | None
    is_organizer: bool
    #: Whether the user may change it and move its clock: the organizer and administrators.
    can_manage: bool
    #: The user's own membership.
    account_id: int | None
    withdrawn: bool

    #: The first session of a replay: the one after the day its clock is created at.
    first_session: date | None

    @property
    def is_member(self) -> bool:
        return self.account_id is not None


@dataclass(frozen=True, slots=True)
class EquityLine:
    #: Position of the member in :attr:`Standings.entries`.
    entry: int
    points: list[tuple[datetime, float]]


@dataclass(frozen=True, slots=True)
class Standings:
    competition_id: int
    state: State
    #: The moment the figures are of, by the clock of the competition's world.
    as_of: datetime
    entries: list[Standing]
    #: What the ranks go by, and the benchmark of the comparison.
    ranked_by: RankBy
    benchmark: str
    #: The equity of the leaders and of the reader.
    lines: list[EquityLine]
    #: Set while the accounts stand still: the figures are the last stored ones.
    still: Standstill | None = None


def _invalid(name: str, message: str, code: str) -> ValidationFailed:
    return ValidationFailed(message, code=code, details={"fields": [{"field": name, "message": message, "type": code}]})


def _not_found() -> NotFound:
    return NotFound("Competition not found.", code="competition_not_found")


def _checked_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not 1 <= len(cleaned) <= _MAX_NAME:
        raise _invalid("name", f"The name must have 1 to {_MAX_NAME} characters.", "invalid_name")
    return cleaned


def _checked_description(text: str) -> str:
    if len(text) > _MAX_DESCRIPTION:
        raise _invalid(
            "description", f"The description must have at most {_MAX_DESCRIPTION} characters.", "invalid_description"
        )
    return text.strip()


def _competitions() -> Select[Any]:
    """Everything that :meth:`CompetitionService._view` needs, for any number of competitions."""
    own, organizer = aliased(CompetitionMember), aliased(User)
    members = (
        select(func.count())
        .select_from(CompetitionMember)
        .where(CompetitionMember.competition_id == Competition.id, CompetitionMember.withdrawn_at.is_(None))
        .scalar_subquery()
    )
    return (
        select(
            Competition,
            World,
            own.account_id,
            own.withdrawn_at,
            organizer.display_name,
            organizer.username,
            members.label("members"),
            _IS_ADMIN.label("is_admin"),
        )
        .join(World, World.id == Competition.world_id)
        .outerjoin(own, and_(own.competition_id == Competition.id, own.user_id == bindparam("reader")))
        .outerjoin(organizer, organizer.id == Competition.created_by)
    )


# Statements of every request of a competition's page. They are made once: to build them takes longer than to run them.
_IS_ADMIN: Final = exists().where(User.id == bindparam("reader"), User.role == "admin", User.status == "active")
_COMPETITIONS: Final = _competitions()
_ONE_COMPETITION: Final = _COMPETITIONS.where(Competition.id == bindparam("competition"))


def _state(competition: Competition, view: WorldView) -> State:
    if competition.status == "finished":
        return "finished"
    if has_ended(competition, view):
        return "settling"
    return "running" if has_started(competition, view) else "scheduled"


@dataclass(frozen=True, slots=True)
class _Kept:
    """Standings that were computed a moment ago."""

    #: Monotonic time at which the computation began, and until when its result is good for others.
    began: float
    until: float
    key: tuple[Any, ...]
    standings: Standings


class CompetitionService:
    def __init__(self, deps: SimDeps, replay: ReplayService, automation: AutomationService) -> None:
        self._deps = deps
        self._replay = replay
        self._automation = automation
        self.clock = CompetitionClock(deps, automation)
        replay.on_competition_step = self.clock.follow_world
        self._cache: dict[int, _Kept] = {}
        self._generation = 0

    def _calendar(self, view: WorldView) -> TradingCalendar:
        return self._deps.market_data.calendar(view.calendar)

    # ------------------------------------------------------------------ access

    def _view(self, user_id: int, row: Row[Any], *, as_admin: bool = True) -> CompetitionView:
        """One row of ``_COMPETITIONS``. Without ``as_admin`` an administrator is treated like everybody else."""
        competition: Competition = row.Competition
        view = build_view(row.World, self._deps.market_data, self._deps.clock())
        is_organizer = competition.created_by == user_id
        return CompetitionView(
            competition=competition,
            rules=CompetitionRules.of(competition),
            world=view,
            market="live" if view.is_live else "generated" if view.market_seed is not None else "history",
            state=_state(competition, view),
            members=row.members,
            max_members=self._deps.settings().max_competition_members,
            organizer=None if row.username is None else row.display_name.strip() or row.username,
            is_organizer=is_organizer,
            can_manage=is_organizer or (as_admin and row.is_admin),
            account_id=row.account_id,
            withdrawn=row.withdrawn_at is not None,
            first_session=None if view.start is None else self._calendar(view).next_session(view.start),
        )

    async def _any(self, session: AsyncSession, user_id: int, competition_id: int) -> CompetitionView:
        """The competition as ``user_id`` sees it, whether or not it may be shown to that user. Being an administrator
        does not count."""
        row = (await session.execute(_ONE_COMPETITION, {"reader": user_id, "competition": competition_id})).first()
        if row is None:
            raise _not_found()
        return self._view(user_id, row, as_admin=False)

    async def _visible(self, session: AsyncSession, user_id: int, competition_id: int) -> CompetitionView:
        """The competition if the user may see it. A private one exists only for its organizer, its members and
        administrators."""
        row = (await session.execute(_ONE_COMPETITION, {"reader": user_id, "competition": competition_id})).first()
        if row is None:
            raise _not_found()
        view = self._view(user_id, row)
        if view.competition.visibility != "public" and not (view.can_manage or view.is_member):
            raise _not_found()
        return view

    async def _managed(self, session: AsyncSession, user_id: int, competition_id: int) -> CompetitionView:
        view = await self._visible(session, user_id, competition_id)
        if not view.can_manage:
            raise Forbidden("Only the organizer manages a competition.", code="not_organizer")
        return view

    async def get(self, user_id: int, competition_id: int) -> CompetitionView:
        async with self._deps.db.read_session() as session:
            return await self._visible(session, user_id, competition_id)

    async def page(
        self, user_id: int, *, mine: bool = False, limit: int = 50, before_id: int | None = None
    ) -> tuple[Sequence[CompetitionView], int | None]:
        """Competitions the user can see, newest first; ``mine``: only those organized or joined."""
        joined = select(CompetitionMember.competition_id).where(CompetitionMember.user_id == user_id)
        own = or_(Competition.created_by == user_id, Competition.id.in_(joined))
        async with self._deps.db.read_session() as session:
            query = _COMPETITIONS
            if mine:
                query = query.where(own)
            else:
                query = query.where(or_(Competition.visibility == "public", own, _IS_ADMIN))
            if before_id is not None:
                query = query.where(Competition.id < before_id)
            rows = (
                await session.execute(query.order_by(Competition.id.desc()).limit(limit + 1), {"reader": user_id})
            ).all()
            views = [self._view(user_id, row) for row in rows[:limit]]
        return views, views[-1].competition.id if len(rows) > limit else None

    # ------------------------------------------------------------------ creating

    async def create(self, user_id: int, data: CompetitionCreate) -> tuple[CompetitionView, str | None]:
        """Create a competition and, for a private one, its join code, which cannot be shown again."""
        deps = self._deps
        limits = deps.settings()
        name, description = _checked_name(data.name), _checked_description(data.description)
        if data.market not in MARKETS:
            raise _invalid("market", f"The market must be one of {', '.join(MARKETS)}.", "invalid_market")
        if data.visibility not in ("public", "private"):
            raise _invalid("visibility", "The visibility must be 'public' or 'private'.", "invalid_visibility")
        if data.account_kind not in ("cash", "margin"):
            raise _invalid("account_kind", "The account kind must be 'cash' or 'margin'.", "invalid_kind")
        starting_cash = checked_cash(data.starting_cash, limits.default_starting_cash)
        is_live = data.market == "live"
        settings = validate_settings(data.settings, kind=data.account_kind, limits=limits).to_dict()
        if is_live:
            settings["liquidity_guard"] = True
        rules = CompetitionRules(
            settings=settings,
            symbols=await self._checked_symbols(data),
            allow_bots=data.allow_bots,
            allow_agents=data.allow_agents,
            late_join=data.late_join,
            **self._checked_limits(data),
        )
        world: World | None = None
        if is_live:
            self._check_live_window(data.start_at, data.end_at)
        else:
            world = self._new_world(name, data)
        code = new_join_code() if data.visibility == "private" else None
        async with deps.db.write_session() as session:
            organized = await session.scalar(
                select(func.count())
                .select_from(Competition)
                .where(Competition.created_by == user_id, Competition.status != "finished")
            )
            if (organized or 0) >= limits.max_competitions_per_user:
                raise Conflict(
                    f"At most {limits.max_competitions_per_user} unfinished competitions are allowed per organizer.",
                    code="competition_limit_reached",
                )
            if world is not None:
                session.add(world)
                await session.flush()
            competition = Competition(
                name=name,
                description=description,
                world_id=LIVE_WORLD_ID if world is None else world.id,
                created_by=user_id,
                starting_cash=starting_cash,
                account_kind=data.account_kind,
                rules=rules.to_dict(),
                start_at=data.start_at if is_live else None,
                end_at=data.end_at if is_live else None,
                visibility=data.visibility,
                join_code_hash="" if code is None else hash_join_code(code),
                status="scheduled",
            )
            session.add(competition)
            await session.flush()
        self._lists_changed(user_id)
        return await self.get(user_id, competition.id), code

    @staticmethod
    def _checked_limits(data: CompetitionCreate) -> dict[str, Any]:
        """The rules about positions, prices, activity and the score."""
        share, price = data.max_position_pct, data.min_price
        low, high = _POSITION_SHARE
        if share is not None and not (share.is_finite() and low <= share <= high):
            message = f"The largest position must be between {low:.0%} and {high:.0%} of the account."
            raise _invalid("max_position_pct", message, "invalid_max_position")
        if price is not None and not (price.is_finite() and ZERO < price <= _MAX_MIN_PRICE):
            message = f"The lowest price must be above 0 and at most {_MAX_MIN_PRICE}."
            raise _invalid("min_price", message, "invalid_min_price")
        if not 0 <= data.min_trades <= MAX_MIN_TRADES:
            message = f"The minimum number of trades must be between 0 and {MAX_MIN_TRADES}."
            raise _invalid("min_trades", message, "invalid_min_trades")
        if data.rank_by not in ("return", "excess_return"):
            raise _invalid("rank_by", "The ranking is by 'return' or 'excess_return'.", "invalid_rank_by")
        if data.rank_by == "excess_return" and not data.late_join:
            message = "Ranking by the difference to the benchmark needs members who can join after the start."
            raise _invalid("rank_by", message, "invalid_rank_by")
        return {
            "max_position_pct": share,
            "min_price": price,
            "min_trades": data.min_trades,
            "rank_by": data.rank_by,
        }

    def _check_live_window(self, start_at: datetime | None, end_at: datetime | None) -> None:
        now = self._deps.clock()
        if start_at is None:
            raise _invalid("start_at", "A live competition needs a start.", "invalid_start")
        if end_at is None:
            raise _invalid("end_at", "A live competition needs an end.", "invalid_end")
        if not now < ensure_utc(start_at) <= now + _MAX_LEAD:
            raise _invalid(
                "start_at", f"The start must be in the future, at most {_MAX_LEAD.days} days ahead.", "invalid_start"
            )
        if not _MIN_LIVE <= ensure_utc(end_at) - ensure_utc(start_at) <= timedelta(days=MAX_LIVE_DAYS):
            raise _invalid(
                "end_at",
                f"The competition must last at least one hour and at most {MAX_LIVE_DAYS} days.",
                "invalid_end",
            )

    def _new_world(self, name: str, data: CompetitionCreate) -> World:
        """The replay world of a competition. It stands at the close before the first session and has no owner,
        so it outlives the account of the organizer."""
        deps = self._deps
        generated = data.market == "generated"
        if data.start is None:
            raise _invalid("start", "A first day is required.", "invalid_start")
        if data.end is None:
            raise _invalid("end", "A last day is required.", "invalid_end")
        if data.calendar not in CALENDARS:
            raise _invalid("calendar", "The calendar must be 'XNYS' or '24x7'.", "invalid_calendar")
        # The seed does not change where generated prices stand on this date, so every earlier present would
        # tell the members where the market is heading.
        earliest = EARLIEST_SECRET_SESSION + timedelta(days=1) if generated else EARLIEST_START
        if data.start < earliest:
            raise _invalid("start", f"The first day must not be before {earliest}.", "invalid_start")
        calendar = deps.market_data.calendar(data.calendar)
        last = calendar.last_completed_session(deps.clock())
        if last is None or data.end > last:
            raise _invalid("end", f"The last day must not be after {last}, the last completed session.", "invalid_end")
        if data.end < data.start or (data.end - data.start).days > MAX_REPLAY_DAYS:
            raise _invalid(
                "end", f"The last day must follow the first one within {MAX_REPLAY_DAYS} days.", "invalid_end"
            )
        first, final = calendar.session_on_or_after(data.start), calendar.session_on_or_before(data.end)
        if final < first:
            raise _invalid("end", "There is no trading session between these days.", "invalid_end")
        present = calendar.previous_session(first)
        return World(
            kind="replay",
            name=name,
            owner_user_id=None,
            data_mode="synthetic" if generated else "market",
            calendar=data.calendar,
            timeframe="1d",
            start_ts=day_start(present),
            end_ts=day_start(final),
            cursor_ts=day_start(present),
            status="paused",
            phase="idle",
            speed=1.0,
            market_seed=new_market_seed() if generated else None,
            settings={},
        )

    async def _checked_symbols(self, data: CompetitionCreate) -> tuple[str, ...] | None:
        """The canonical symbols of the list, each of which must exist in the market of the competition."""
        if data.symbols is None:
            return None
        if not 1 <= len(data.symbols) <= MAX_SYMBOLS:
            raise _invalid("symbols", f"The list must have 1 to {MAX_SYMBOLS} symbols.", "invalid_symbols")
        found: dict[str, None] = {}
        for symbol in data.symbols:
            try:
                instrument = await self._deps.market_data.resolve(symbol)
            except NotFound:
                instrument = None
            if instrument is None or (data.market == "generated" and not is_synthetic_symbol(instrument.symbol)):
                raise _invalid("symbols", f"{symbol[:32]} does not exist in this market.", "invalid_symbols")
            if not instrument.tradable:
                raise _invalid("symbols", f"{instrument.symbol} cannot be traded.", "invalid_symbols")
            found[instrument.symbol] = None
        return tuple(found)

    # ------------------------------------------------------------------ managing

    async def update(self, user_id: int, competition_id: int, data: CompetitionUpdate) -> CompetitionView:
        """Rename a competition that has not ended, or move the window of a live one that has not started."""
        async with self.clock.locks.hold(competition_id), self._deps.db.write_session() as session:
            view = await self._managed(session, user_id, competition_id)
            competition = view.competition
            if view.state in ("settling", "finished"):
                raise Conflict("The competition has ended.", code="competition_ended")
            if data.name is not None:
                competition.name = _checked_name(data.name)
                if view.world.is_replay:
                    world = await session.get(World, competition.world_id)
                    if world is not None:
                        world.name = competition.name
            if data.description is not None:
                competition.description = _checked_description(data.description)
            if data.start_at is not None or data.end_at is not None:
                if not view.world.is_live:
                    raise _invalid("start_at", "The window of a replay is fixed.", "window_fixed")
                if view.state != "scheduled":
                    raise Conflict("The window is fixed once the competition has started.", code="window_fixed")
                start_at, end_at = data.start_at or competition.start_at, data.end_at or competition.end_at
                self._check_live_window(start_at, end_at)
                competition.start_at, competition.end_at = start_at, end_at
            members = await self._member_ids(session, competition_id)
        self._lists_changed(user_id, competition.created_by, *members)
        return await self.get(user_id, competition_id)

    async def new_code(self, user_id: int, competition_id: int) -> str:
        """Replace the join code; the previous one stops working at once."""
        code = new_join_code()
        async with self._deps.db.write_session() as session:
            view = await self._managed(session, user_id, competition_id)
            if view.competition.visibility != "private":
                raise Conflict("Public competitions have no join code.", code="public_competition")
            view.competition.join_code_hash = hash_join_code(code)
        return code

    async def delete(self, user_id: int, competition_id: int) -> None:
        """Delete a competition with its accounts and its world.

        The organizer may do that before the start and as long as nobody else takes part: afterwards the game
        belongs to the members, too, and only an administrator can delete it.
        """
        deps = self._deps
        async with deps.db.read_session() as session:
            view = await self._managed(session, user_id, competition_id)
            await self._check_deletable(session, user_id, view)
            accounts = await self._account_ids(session, competition_id)
        if view.world.is_replay:
            await self._replay.pause(None, view.world.id)
        for account_id in accounts:
            await self._automation.stop_on(account_id)
        async with contextlib.AsyncExitStack() as stack:
            if view.world.is_replay:
                await stack.enter_async_context(deps.guard.step(view.world.id))
            await stack.enter_async_context(self.clock.locks.hold(competition_id))
            if view.world.is_replay:
                await stack.enter_async_context(deps.guard.clock(view.world.id))
            session = await stack.enter_async_context(deps.db.write_session())
            view = await self._managed(session, user_id, competition_id)
            await self._check_deletable(session, user_id, view)
            members = await self._member_ids(session, competition_id)
            accounts = await self._account_ids(session, competition_id)
            await session.execute(delete(Account).where(Account.id.in_(accounts)))
            await session.execute(delete(Competition).where(Competition.id == competition_id))
            if view.world.is_replay:
                await session.execute(delete(World).where(World.id == view.world.id))
        self._cache.pop(competition_id, None)
        self.clock.forget(competition_id)
        self._lists_changed(user_id, view.competition.created_by, *members)
        await self.clock.tell(
            view.competition,
            members - {user_id},
            "competition_deleted",
            f"Competition deleted: {view.competition.name}",
            "The competition and its accounts no longer exist.",
        )

    def _lists_changed(self, *user_ids: int | None) -> None:
        """Whoever sees another list or, while a competition runs, another ranking than before."""
        for user_id in {item for item in user_ids if item is not None}:
            self._deps.bus.emit(LISTS_EVENT, user_id)

    @staticmethod
    async def _member_ids(session: AsyncSession, competition_id: int) -> set[int]:
        members = select(CompetitionMember.user_id).where(CompetitionMember.competition_id == competition_id)
        return set(await session.scalars(members))

    @staticmethod
    async def _account_ids(session: AsyncSession, competition_id: int) -> list[int]:
        return list(
            await session.scalars(
                select(CompetitionMember.account_id).where(CompetitionMember.competition_id == competition_id)
            )
        )

    async def _check_deletable(self, session: AsyncSession, user_id: int, view: CompetitionView) -> None:
        if view.state == "scheduled" or await session.scalar(select(_IS_ADMIN), {"reader": user_id}):
            return
        others = await session.scalar(
            select(func.count())
            .select_from(CompetitionMember)
            .where(CompetitionMember.competition_id == view.competition.id, CompetitionMember.user_id != user_id)
        )
        if others:
            raise Conflict(
                "Others have taken part since the start; only an administrator can delete the competition.",
                code="competition_has_members",
            )

    # ------------------------------------------------------------------ joining and leaving

    async def _with_code(self, digest: str) -> int:
        """The private competition with this code. A wrong code has one answer, whatever competitions there are."""
        async with self._deps.db.read_session() as session:
            rows = await session.execute(
                select(Competition.id, Competition.join_code_hash).where(Competition.visibility == "private")
            )
            matches: list[int] = [row.id for row in rows if constant_time_equals(row.join_code_hash, digest)]
        if not matches:
            raise NotFound("This join code is not valid.", code="invalid_join_code")
        return matches[0]

    async def find_with_code(self, user_id: int, code: str) -> CompetitionView:
        """The private competition that ``code`` opens, so that its rules can be read before joining."""
        competition_id = await self._with_code(hash_join_code(code))
        async with self._deps.db.read_session() as session:
            return await self._any(session, user_id, competition_id)

    async def join_with_code(self, user_id: int, code: str) -> CompetitionView:
        """Join a private competition."""
        digest = hash_join_code(code)
        return await self._join(user_id, await self._with_code(digest), digest)

    async def join(self, user_id: int, competition_id: int) -> CompetitionView:
        """Join a competition the user sees without a code: a public one, or one's own."""
        return await self._join(user_id, competition_id, None)

    async def _join(self, user_id: int, competition_id: int, code_hash: str | None) -> CompetitionView:
        deps = self._deps
        limit = deps.settings().max_competition_members
        mark = await self._joining_mark(competition_id)
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(self.clock.locks.hold(competition_id))
            async with deps.db.read_session() as session:
                world_id = await session.scalar(select(Competition.world_id).where(Competition.id == competition_id))
            if world_id is None:
                raise _not_found()
            if world_id != LIVE_WORLD_ID:
                await stack.enter_async_context(deps.guard.clock(world_id))
            session = await stack.enter_async_context(deps.db.write_session())
            view = await self._any(session, user_id, competition_id)
            competition = view.competition
            if code_hash is None or not constant_time_equals(competition.join_code_hash, code_hash):
                view = await self._visible(session, user_id, competition_id)
            if view.is_member:
                if view.withdrawn:
                    raise Conflict("You have withdrawn from this competition.", code="competition_withdrawn")
                raise Conflict("You already take part in this competition.", code="already_member")
            if view.state in ("settling", "finished"):
                raise Conflict("The competition has ended.", code="competition_ended")
            if view.state == "running" and not view.rules.late_join:
                raise Conflict("The competition has started and takes no more members.", code="competition_started")
            kind = await competition_kind(session, competition_id)
            still = standstill(kind, deps.market_data.mode)
            if still is not None:
                raise still.refusal()
            if view.members >= limit:
                raise Conflict(f"The competition is full ({limit} members).", code="competition_full")
            account = Account(
                user_id=user_id,
                competition_id=competition_id,
                name=competition.name,
                kind=competition.account_kind,
                starting_cash=competition.starting_cash,
                settings=dict(view.rules.settings),
                price_kind=kind,
                is_public=False,
            )
            await open_books(session, account, view.world)
            session.add(
                CompetitionMember(
                    competition_id=competition_id, user_id=user_id, account_id=account.id, joined_at=deps.clock()
                )
            )
            if mark is not None and mark.certain and view.state == "running":
                competition.rules = with_note(competition.rules, mark, "joined", account.id)
            others = await self._member_ids(session, competition_id) if view.state == "running" else set()
        self.clock.changed(competition_id)
        deps.bus.publish(account_event(user_id, account.id))
        self._lists_changed(user_id, competition.created_by, *others)
        return await self.get(user_id, competition_id)

    async def _joining_mark(self, competition_id: int) -> BenchmarkMark | None:
        """Where the benchmark stands while somebody joins a live competition that may be running. Read before any
        lock is taken; the snapshots of a replay account tell the same."""
        async with self._deps.db.read_session() as session:
            competition = await session.get(Competition, competition_id)
            if competition is None or competition.start_at is None or not CompetitionRules.of(competition).late_join:
                return None
            world = await session.get(World, competition.world_id)
        if world is None:
            return None
        view = build_view(world, self._deps.market_data, self._deps.clock())
        return await mark_at(market_for(self._deps, view), view.now)

    async def leave(self, user_id: int, competition_id: int) -> None:
        """Before the start: remove the member and the account. Later: withdraw for good. The account is closed,
        stays readable for its owner and is listed without a rank."""
        deps = self._deps
        async with self.clock.locks.hold(competition_id):
            async with deps.db.read_session() as session:
                view = await self._visible(session, user_id, competition_id)
            if view.account_id is None:
                raise Conflict("You do not take part in this competition.", code="not_a_member")
            if view.withdrawn:
                raise Conflict("You have already withdrawn.", code="competition_withdrawn")
            account_id = view.account_id
            await self._automation.stop_on(account_id)
            persisted, others = None, set[int]()
            async with (
                # What the account is worth now stays in the standings for good.
                mutation(deps, user_id, account_id, while_still=True, at_once=False) as context,
                deps.db.write_session() as session,
            ):
                competition = await session.get(Competition, competition_id)
                member = await session.get(CompetitionMember, (competition_id, user_id))
                if competition is None or member is None:
                    raise _not_found()
                if has_ended(competition, context.world):
                    raise Conflict("The competition has ended.", code="competition_ended")
                if not has_started(competition, context.world):
                    await session.delete(member)
                    await session.flush()
                    await session.execute(delete(Account).where(Account.id == account_id))
                else:
                    loaded = await load_state(session, account_id, user_id=user_id)
                    effects = Effects()
                    book.cancel_all(loaded.state, context.world.now, effects, reason="competition_left")
                    effects.account_changed = True
                    loaded.account.status = "closed"
                    member.withdrawn_at = deps.clock()
                    member.withdrawn_equity = book.valuation(loaded.state, context.marks).equity
                    persisted = await persist(session, loaded, effects)
                    loaded.remember_prices(context.marks)
                    others = await self._member_ids(session, competition_id)
        self.clock.changed(competition_id)
        if persisted is None:
            deps.bus.publish(account_event(user_id, account_id))
        else:
            await announce(deps, persisted)
        self._lists_changed(user_id, competition.created_by, *others)

    # ------------------------------------------------------------------ standings

    async def standings(self, user_id: int, competition_id: int) -> Standings:
        """The ranking, for those who take part, the organizer and administrators."""
        asked = time.monotonic()
        view = await self.get(user_id, competition_id)
        if not (view.can_manage or view.is_member):
            raise Forbidden("Only the members of a competition see its standings.", code="not_a_member")
        # The view was read a moment ago: what is kept for exactly this state of the competition is the answer.
        shared = self._cached(competition_id, self._key(view)) or await self._shared_standings(competition_id, asked)
        own = next((index for index, item in enumerate(shared.entries) if item.user_id == user_id), None)
        if own is None or any(line.entry == own for line in shared.lines):
            return shared
        async with self._deps.db.read_session() as session:
            line = await self._line(session, view, shared, own)
        return dataclasses.replace(shared, lines=[*shared.lines, line])

    async def _shared_standings(self, competition_id: int, asked: float) -> Standings:
        """What every reader gets, computed at most once per change or every few seconds. All who asked before a
        computation began and waited for it share its result."""
        async with self.clock.locks.hold(competition_id):
            found = self._cache.get(competition_id)
            if found is not None and found.began >= asked and found.key[-1] == self._generation:
                return found.standings
            key = await self._version(competition_id)
            cached = self._cached(competition_id, key)
            if cached is not None:
                return cached
            began = time.monotonic()
            result = await self._compute(competition_id)
            while len(self._cache) >= _MAX_CACHED:
                self._cache.pop(next(iter(self._cache)))
            self._cache[competition_id] = _Kept(began, time.monotonic() + _STANDINGS_TTL_SECONDS, key, result)
            return result

    def invalidate(self) -> None:
        """Forget the cached standings of all competitions (a user was deleted, whose name they may show)."""
        self._generation += 1
        self._cache.clear()

    def _cached(self, competition_id: int, key: tuple[Any, ...]) -> Standings | None:
        found = self._cache.get(competition_id)
        return found.standings if found is not None and found.until > time.monotonic() and found.key == key else None

    async def _version(self, competition_id: int) -> tuple[Any, ...]:
        async with self._deps.db.read_session() as session:
            return self._key(await self._any(session, 0, competition_id))

    def _key(self, view: CompetitionView) -> tuple[Any, ...]:
        """What the standings depend on. While nothing of it changes, they are the same for a few seconds."""
        return (
            view.competition.status,
            view.world.cursor_ts,
            view.world.status,
            self.clock.changes.get(view.competition.id, 0),
            self._deps.market_data.mode,
            self._generation,
        )

    async def _compute(self, competition_id: int) -> Standings:
        deps = self._deps
        async with contextlib.AsyncExitStack() as stack:
            async with deps.db.read_session() as session:
                world_id = await session.scalar(select(Competition.world_id).where(Competition.id == competition_id))
            if world_id is not None and world_id != LIVE_WORLD_ID:
                # Not between two accounts of a step: everybody is valued at the same close.
                await stack.enter_async_context(deps.guard.clock(world_id))
            async with deps.db.read_session() as session:
                view = await self._any(session, 0, competition_id)
                competition = view.competition
                market = market_for(deps, view.world, at_once=True)
                books = [] if competition.final_standings is not None else await member_books(session, competition)
            still = None if competition.closing_prices is not None else await self.clock.standstill(competition_id)
            as_of = self._as_of(view)
            if competition.final_standings is not None:
                entries = [Standing.from_dict(raw) for raw in competition.final_standings]
            else:
                made: dict[str, datetime] | None = None
                at_end = prices_at_end(competition.rules, competition.closing_prices)
                if competition.closing_prices is not None:
                    marks = at_end
                elif still is not None:
                    async with deps.db.read_session() as session:
                        accounts = [item.member.account_id for item in books]
                        marks = at_end
                        as_of = await last_valued(session, accounts) or as_of
                    still = dataclasses.replace(still, as_of=as_of)
                else:
                    held = {
                        symbol for item in books if item.member.withdrawn_at is None for symbol in item.state.positions
                    }
                    latest, made = await market.marks_and_times(held)
                    marks = latest | at_end
                    made |= dict.fromkeys(at_end, as_of)
                returns: dict[int, float] = {}
                if still is None:
                    end = noted(competition, "end") or await mark_at(market, as_of, otherwise="after")
                    returns = await benchmark_returns(market, competition, books, end)
                entries = rank(competition, books, marks, returns, made=made, still=still is not None)
            result = Standings(
                competition_id=competition_id,
                state=view.state,
                as_of=as_of,
                entries=entries,
                ranked_by=ranked_by(view.rules, entries),
                benchmark=market.benchmark_symbol,
                lines=[],
                still=still,
            )
            async with deps.db.read_session() as session:
                for index in range(min(_LEADERS, sum(1 for item in entries if not item.withdrawn))):
                    result.lines.append(await self._line(session, view, result, index))
        return result

    @staticmethod
    def _as_of(view: CompetitionView) -> datetime:
        end_at = view.competition.end_at
        return view.world.now if end_at is None else min(view.world.now, end_at)

    async def _line(self, session: AsyncSession, view: CompetitionView, standings: Standings, index: int) -> EquityLine:
        entry = standings.entries[index]
        intraday = valued_within_the_day(view.competition)
        points = await equity_line(session, entry.account_id, intraday=intraday, until=standings.as_of)
        if not entry.withdrawn and (not points or points[-1][0] < standings.as_of):
            points.append((standings.as_of, float(entry.equity)))
        return EquityLine(entry=index, points=points)
