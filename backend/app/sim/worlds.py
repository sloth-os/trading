"""Worlds and their clocks.

World 1 is the live world: wall clock, visible to everyone, controlled by nobody. A replay world belongs
to a user, or to a competition whose organizer moves its clock, and has a virtual clock: its present is the
close of the last completed session (``worlds.cursor_ts`` holds that session's bar key).
:func:`authorize_world` is the one place that decides who may read a world and who may move its clock. :class:`WorldView` is the immutable "as of"
description every reader works with; :class:`~app.sim.market_view.WorldMarket` uses it to keep market
data behind the world clock.
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.text import day_text
from app.db.models.identity import User
from app.db.models.sim import Account, Competition, World
from app.engine.costs import to_price
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.mode import MODE_SYNTHETIC
from app.marketdata.types import CALENDAR_24X7, CALENDAR_XNYS, QuoteData
from app.sim.deps import SimDeps
from app.sim.hidden import world_visible

__all__ = [
    "DATA_MODES",
    "LISTS_EVENT",
    "MAX_SPEED",
    "MIN_SPEED",
    "SCENARIOS",
    "SPLITS_DUE_KEY",
    "Scenario",
    "SplitBasis",
    "WorldCompetition",
    "WorldCreate",
    "WorldService",
    "WorldUpdate",
    "WorldView",
    "authorize_world",
    "bases_by",
    "book_price",
    "build_view",
    "quote_of_books",
    "session_close",
    "split_bases",
    "split_bases_change",
    "split_booked",
    "split_note",
    "split_note_change",
    "with_basis",
    "world_competition",
    "world_user_ids",
]

#: Tells the open pages of a user that a world or a competition of theirs was created, renamed or deleted, or that
#: they or, for the organizer, somebody else joined or left: which worlds, accounts and competitions there are.
LISTS_EVENT: Final = "lists"
DATA_MODES: Final = ("market", "synthetic")
CALENDARS: Final = (CALENDAR_XNYS, CALENDAR_24X7)
MIN_SPEED: Final = 0.1
MAX_SPEED: Final = 50.0
#: Earliest start of a replay world (the generator and the calendar data begin in 1990).
EARLIEST_START: Final = date(1990, 1, 2)
_NAME_MAX = 100
_SPLIT_BASES_KEY: Final = "split_bases"
#: In the settings of the live world: the splits that wait for their ex-date, or on some ``accounts``. The books of these
#: count old shares, and so do ``orders`` accepted before that moment.
SPLITS_DUE_KEY: Final = "splits_due"
_SPLIT_BASES_KEPT: Final = 200
#: A price can be older than several splits of a symbol, but not than many.
_SPLITS_PER_SYMBOL: Final = 4


@dataclass(frozen=True, slots=True)
class Scenario:
    """A named historical window offered when a replay world is created."""

    key: str
    name: str
    start: date
    end: date
    description: str


SCENARIOS: Final[tuple[Scenario, ...]] = (
    Scenario(
        "dotcom_bust",
        "Dot-com bust",
        date(2000, 3, 1),
        date(2002, 10, 31),
        "The technology bubble deflates over two and a half years.",
    ),
    Scenario(
        "financial_crisis_2008",
        "2008 financial crisis",
        date(2007, 10, 1),
        date(2009, 6, 30),
        "From the 2007 peak through the banking panic to the first months of the recovery.",
    ),
    Scenario(
        "pandemic_crash_2020",
        "2020 pandemic crash",
        date(2020, 1, 2),
        date(2020, 12, 31),
        "The fastest bear market on record and the rebound that followed.",
    ),
    Scenario(
        "bear_market_2022",
        "2022 bear market",
        date(2021, 11, 1),
        date(2023, 1, 31),
        "Rising rates end the growth-stock rally.",
    ),
    Scenario(
        "bull_run_2017",
        "2017 low-volatility rally",
        date(2017, 1, 3),
        date(2018, 3, 29),
        "A calm, steady advance that ends with the February 2018 volatility shock.",
    ),
)


@dataclass(frozen=True, slots=True)
class SplitBasis:
    """A split that was applied to the books of the live world."""

    #: When trading on the new basis began: earlier prices are on the old one.
    since: datetime
    ratio: float


def split_bases(settings: Mapping[str, Any]) -> dict[str, tuple[SplitBasis, ...]]:
    """By symbol, the splits recorded in the live world's settings (see :func:`split_bases_change`)."""
    return {
        symbol: tuple(SplitBasis(datetime.fromisoformat(since), ratio) for since, ratio in itertools.batched(pairs, 2))
        for symbol, pairs in settings.get(_SPLIT_BASES_KEY, {}).items()
    }


def with_basis(bases: Iterable[SplitBasis], basis: SplitBasis) -> tuple[SplitBasis, ...]:
    """The latest splits of a symbol, ``basis`` included, oldest first."""
    since = {item.since: item for item in (*bases, basis)}
    return tuple(since[moment] for moment in sorted(since)[-_SPLITS_PER_SYMBOL:])


def split_bases_change(settings: Mapping[str, Any], symbol: str, basis: SplitBasis) -> dict[str, Any]:
    """The change to the live world's settings that records ``basis`` as a split of ``symbol``."""
    others = [item for item in settings.get(_SPLIT_BASES_KEY, {}).items() if item[0] != symbol]
    recent = dict(others[-(_SPLIT_BASES_KEPT - 1) :])
    bases = with_basis(split_bases(settings).get(symbol, ()), basis)
    pairs = [value for item in bases for value in (item.since.isoformat(), item.ratio)]
    return {_SPLIT_BASES_KEY: {**recent, symbol: pairs}}


def _unsplit(settings: Mapping[str, Any]) -> dict[int, dict[str, float]]:
    """By account and symbol, how many shares take the place of one by the splits that wait on the account."""
    waiting: defaultdict[int, dict[str, float]] = defaultdict(dict)
    for item in settings.get(SPLITS_DUE_KEY, []):
        for account_id in item.get("accounts", []):
            ratios = waiting[account_id]
            ratios[item["symbol"]] = ratios.get(item["symbol"], 1.0) * item["ratio"]
    return dict(waiting)


def _due(settings: Mapping[str, Any], now: datetime) -> dict[str, list[SplitBasis]]:
    """By symbol, the announced splits that no books carry although trading on the new basis has begun. The next pass
    of the live cycle books them."""
    due: defaultdict[str, list[SplitBasis]] = defaultdict(list)
    for item in settings.get(SPLITS_DUE_KEY, []):
        if "accounts" not in item and (since := datetime.fromisoformat(item["from"])) <= now:
            due[item["symbol"]].append(SplitBasis(since, item["ratio"]))
    return dict(due)


def bases_by(settings: Mapping[str, Any], now: datetime) -> dict[str, tuple[SplitBasis, ...]]:
    """By symbol, the latest splits up to ``now``: :func:`split_bases`, and those that wait to be booked."""
    bases = split_bases(settings)
    for item in settings.get(SPLITS_DUE_KEY, []):
        if (since := datetime.fromisoformat(item["from"])) <= now:
            bases[item["symbol"]] = with_basis(bases.get(item["symbol"], ()), SplitBasis(since, item["ratio"]))
    return bases


def split_note(settings: Mapping[str, Any], symbol: str, ex_date: date) -> dict[str, Any] | None:
    """What the live world's settings note about a split that is not on all books yet."""
    own = (symbol, ex_date.isoformat())
    return next(
        (dict(item) for item in settings.get(SPLITS_DUE_KEY, []) if (item["symbol"], item["ex_date"]) == own), None
    )


def split_note_change(
    settings: Mapping[str, Any], symbol: str, ex_date: date, note: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The change to the live world's settings after which they note ``note`` about this split, or nothing any more."""
    own = (symbol, ex_date.isoformat())
    others = [item for item in settings.get(SPLITS_DUE_KEY, []) if (item["symbol"], item["ex_date"]) != own]
    return {SPLITS_DUE_KEY: others if note is None else [*others, dict(note)]}


def split_booked(settings: Mapping[str, Any], symbol: str, ex_date: date, account_id: int) -> dict[str, Any]:
    """The live world's settings once the split that waits on some accounts is on the books of ``account_id``."""

    def rest(item: Mapping[str, Any]) -> Mapping[str, Any]:
        if item["symbol"] != symbol or item["ex_date"] != ex_date.isoformat() or "accounts" not in item:
            return item
        return {**item, "accounts": [other for other in item["accounts"] if other != account_id]}

    return {**settings, SPLITS_DUE_KEY: [rest(item) for item in settings.get(SPLITS_DUE_KEY, [])]}


def quote_of_books(quote: QuoteData, bases: Mapping[str, Iterable[SplitBasis]]) -> QuoteData:
    """The quote on the basis of the books: one made before splits that the books already carry (the previous close, until
    the first trade of the ex-date) is restated."""
    ratio = math.prod(item.ratio for item in bases.get(quote.symbol, ()) if quote.ts < item.since)
    return quote if ratio == 1 else quote.per_new_share(ratio)


def book_price(quote: QuoteData, bases: Mapping[str, Iterable[SplitBasis]]) -> Decimal | None:
    """The quote as a valuation price on the basis of the books."""
    return to_price(quote_of_books(quote, bases).price)


@dataclass(frozen=True, slots=True)
class WorldCompetition:
    """The competition a replay world exists for."""

    id: int
    #: Who moves the clock, besides the administrators.
    organizer_id: int | None


@dataclass(frozen=True, slots=True)
class WorldView:
    """A world as of one instant. Everything a reader may see lies at or before ``now``."""

    id: int
    kind: str  # live | replay
    #: The world's present: the wall clock (live) or the close of the last completed session (replay).
    now: datetime
    #: The last completed session of the world's calendar; daily bars after it are invisible.
    last_session: date | None
    data_mode: str  # market | synthetic
    calendar: str
    status: str  # running | paused | finished
    phase: str  # idle | stepping | settling
    name: str = ""
    owner_user_id: int | None = None
    #: Replay: bar key of the last completed session.
    cursor_ts: datetime | None = None
    start: date | None = None
    end: date | None = None
    speed: float = 1.0
    #: A replay world counts in shares of this moment, whatever has been split since (:func:`app.sim.market_view.price_source`).
    created_at: datetime | None = None
    #: Live world: the latest splits the books carry, by symbol.
    split_bases: Mapping[str, Sequence[SplitBasis]] = field(default_factory=dict)
    #: The accounts whose books do not carry all of them yet, with the ratio that is missing by symbol.
    unsplit: Mapping[int, Mapping[str, float]] = field(default_factory=dict)
    #: By symbol, those of the splits that are missing on all books, for the moment until they are booked.
    due: Mapping[str, Sequence[SplitBasis]] = field(default_factory=dict)
    #: Set on views made for a reader (:meth:`WorldService.view`, :meth:`WorldService.list`).
    competition: WorldCompetition | None = None
    #: Secret seed of a generated market that exists in this world only.
    market_seed: str | None = field(default=None, repr=False)

    @property
    def is_live(self) -> bool:
        return self.kind == "live"

    @property
    def is_replay(self) -> bool:
        return self.kind == "replay"

    @property
    def finished(self) -> bool:
        return self.status == "finished"

    @property
    def synthetic_only(self) -> bool:
        """A replay world on generated data: only generated instruments (``SYN-…``) exist in it.

        The live world is not restricted: when the whole installation runs on generated data, its
        stand-ins for real tickers are that installation's market.
        """
        return self.kind == "replay" and self.data_mode == "synthetic"

    def missing(self, account_id: int, end_at: datetime | None = None) -> dict[str, float]:
        """By symbol, how many shares take the place of one on the books of the account by the splits that they lack.
        Its competition ends at ``end_at``: a split after that never comes on them."""
        lacking = self.due
        if end_at is not None and (end := ensure_utc(end_at)) <= self.now:
            lacking = {
                symbol: [
                    *(split for split in self.due.get(symbol, ()) if split.since < end),
                    *(split for split in splits if split.since >= end),
                ]
                for symbol, splits in self.split_bases.items()
            }
        ratios = dict(self.unsplit.get(account_id, {}))
        for symbol, splits in lacking.items():
            if splits:
                ratios[symbol] = ratios.get(symbol, 1.0) * math.prod(split.ratio for split in splits)
        return ratios

    def basis(self, account_id: int, symbols: Iterable[str]) -> dict[str, tuple[Sequence[SplitBasis], float]]:
        """What the prices of ``symbols`` on the books of the account depend on besides the market."""
        missing = self.missing(account_id)
        return {symbol: (self.split_bases.get(symbol, ()), missing.get(symbol, 1.0)) for symbol in symbols}

    def on_books(
        self, account_id: int, marks: Mapping[str, Decimal], end_at: datetime | None = None
    ) -> dict[str, Decimal]:
        """``marks`` on the basis of the books of the account: per old share while a split waits on it, and for good
        when its competition has ended at ``end_at`` before the split."""
        missing = self.missing(account_id, end_at)
        return {
            symbol: price if symbol not in missing else to_price(float(price) * missing[symbol]) or price
            for symbol, price in marks.items()
        }


@dataclass(frozen=True, slots=True)
class WorldCreate:
    start: date | None = None
    end: date | None = None
    name: str = ""
    data_mode: str = "market"
    calendar: str = CALENDAR_XNYS
    #: Bars per second while playing.
    speed: float = 1.0
    #: Key of a preset in :data:`SCENARIOS`; supplies ``start`` and ``end`` when they are not given.
    scenario: str | None = None


@dataclass(frozen=True, slots=True)
class WorldUpdate:
    name: str | None = None
    speed: float | None = None
    end: date | None = None
    #: Remove the end date (the world then runs up to the present).
    clear_end: bool = False


def session_close(calendar: TradingCalendar, day: date) -> datetime:
    """The instant a replay world shows after completing session ``day``.

    A round-the-clock session ends at the very instant the next one opens; the replay clock then stops
    one second earlier, so that an order placed "now" is accepted before the next open and takes part in
    the next bar.
    """
    session = calendar.session(day)
    if session is None:
        raise ValueError(f"{day} is not a session of calendar {calendar.name}")
    close = session.close
    following = calendar.session(calendar.next_session(day))
    if following is not None and close >= following.open:
        close = following.open - timedelta(seconds=1)
    return close


def build_view(
    world: World, market_data: MarketData, now: datetime, *, competition: WorldCompetition | None = None
) -> WorldView:
    """The view of ``world`` at wall time ``now`` (which only matters for the live world)."""
    calendar = market_data.calendar(world.calendar)
    common: dict[str, Any] = {
        "id": world.id,
        "kind": world.kind,
        "data_mode": world.data_mode,
        "calendar": world.calendar,
        "name": world.name,
        "owner_user_id": world.owner_user_id,
        "speed": world.speed,
        "created_at": world.created_at,
        "competition": competition,
        "market_seed": world.market_seed,
    }
    if world.kind == "live":
        # At generated prices nothing is split, and what is held at real ones stands still.
        real = market_data.mode != MODE_SYNTHETIC
        return WorldView(
            now=now,
            last_session=calendar.last_completed_session(now),
            status="running",
            phase="idle",
            split_bases=bases_by(world.settings, now) if real else split_bases(world.settings),
            unsplit=_unsplit(world.settings),
            due=_due(world.settings, now) if real else {},
            **common,
        )
    if world.cursor_ts is None:
        raise RuntimeError(f"replay world {world.id} has no cursor")
    day = ensure_utc(world.cursor_ts).date()
    return WorldView(
        now=session_close(calendar, day),
        last_session=day,
        status=world.status,
        phase=world.phase,
        cursor_ts=world.cursor_ts,
        start=None if world.start_ts is None else ensure_utc(world.start_ts).date(),
        end=None if world.end_ts is None else ensure_utc(world.end_ts).date(),
        **common,
    )


async def world_user_ids(session: AsyncSession, world: World) -> set[int]:
    """Users who are told about a world's clock: its owner or organizer and everyone with an account in it."""
    users = set(await session.scalars(select(Account.user_id).where(Account.world_id == world.id).distinct()))
    competition = await world_competition(session, world)
    controller = world.owner_user_id if competition is None else competition.organizer_id
    if controller is not None:
        users.add(controller)
    return users


async def world_competition(session: AsyncSession, world: World) -> WorldCompetition | None:
    """The competition a replay world belongs to. Such a world has no owner, so nobody can take it away."""
    if world.kind == "live" or world.owner_user_id is not None:
        return None
    row = (
        await session.execute(select(Competition.id, Competition.created_by).where(Competition.world_id == world.id))
    ).first()
    return None if row is None else WorldCompetition(id=row.id, organizer_id=row.created_by)


async def _is_admin(session: AsyncSession, user_id: int) -> bool:
    return bool(
        await session.scalar(select(exists().where(User.id == user_id, User.role == "admin", User.status == "active")))
    )


async def authorize_world(session: AsyncSession, user_id: int | None, world_id: int, *, control: bool = False) -> World:
    """The world row if ``user_id`` may read it (``control``: may move its clock or change it).

    ``user_id=None`` is the system itself (the stepper, the live cycle). A replay world is read by its owner and
    by whoever has an account in it, which in another person's world only a competition gives (a member who
    withdrew keeps the account, and with it the view). The world of a competition is also read and controlled by
    its organizer and by administrators. To everybody else it does not exist. A hidden world
    (:mod:`app.sim.hidden`) exists for the task that works in it and for nobody else, the system included.
    """
    world = await session.get(World, world_id)
    if world is None or not world_visible(world):
        raise NotFound("World not found.", code="world_not_found")
    if world.kind == "live":
        if control:
            raise Forbidden("The live world follows the wall clock and cannot be changed.", code="live_world")
        return world
    if user_id is None or world.owner_user_id == user_id:
        return world
    competition = await world_competition(session, world)
    if competition is not None and (competition.organizer_id == user_id or await _is_admin(session, user_id)):
        return world
    is_member = await session.scalar(select(exists().where(Account.world_id == world_id, Account.user_id == user_id)))
    if not is_member:
        raise NotFound("World not found.", code="world_not_found")
    if control:
        raise Forbidden("Only the owner of a world controls its clock.", code="not_world_owner")
    return world


def _invalid(field: str, message: str, code: str) -> ValidationFailed:
    return ValidationFailed(
        message, code=code, details={"fields": [{"field": field, "message": message, "type": code}]}
    )


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if len(cleaned) > _NAME_MAX:
        raise _invalid("name", f"The name may have at most {_NAME_MAX} characters.", "invalid_name")
    return cleaned


def _checked_speed(speed: float) -> float:
    if not (speed == speed and MIN_SPEED <= speed <= MAX_SPEED):
        raise _invalid("speed", f"Speed must be between {MIN_SPEED} and {MAX_SPEED} bars per second.", "invalid_speed")
    return float(speed)


class WorldService:
    """The live world and the replay worlds of each user."""

    def __init__(self, deps: SimDeps) -> None:
        self._deps = deps

    # ------------------------------------------------------------------ reading

    @staticmethod
    def scenarios() -> tuple[Scenario, ...]:
        return SCENARIOS

    async def authorize(
        self, session: AsyncSession, user_id: int | None, world_id: int, *, control: bool = False
    ) -> World:
        """See :func:`authorize_world`."""
        return await authorize_world(session, user_id, world_id, control=control)

    def _view(self, world: World, competition: WorldCompetition | None = None) -> WorldView:
        return build_view(world, self._deps.market_data, self._deps.clock(), competition=competition)

    async def view(self, user_id: int | None, world_id: int) -> WorldView:
        """The world as of now. Another user's replay world answers 404."""
        async with self._deps.db.read_session() as session:
            world = await self.authorize(session, user_id, world_id)
            competition = await world_competition(session, world)
        return self._view(world, competition)

    async def get(self, user_id: int, world_id: int) -> WorldView:
        return await self.view(user_id, world_id)

    async def list(self, user_id: int) -> list[WorldView]:
        """The live world, then the user's replay worlds (owned, organized or joined), newest first."""
        async with self._deps.db.read_session() as session:
            joined = select(Account.world_id).where(Account.user_id == user_id)
            organized = select(Competition.world_id).where(Competition.created_by == user_id)
            rows = (
                await session.scalars(
                    select(World)
                    .where(
                        World.trial_id.is_(None),
                        (World.kind == "live")
                        | (World.owner_user_id == user_id)
                        | World.id.in_(joined)
                        | World.id.in_(organized),
                    )
                    .order_by(World.id.desc())
                )
            ).all()
            views = [self._view(world, await world_competition(session, world)) for world in rows]
        return sorted(views, key=lambda view: 0 if view.is_live else 1)

    # ------------------------------------------------------------------ writing

    def _last_available(self, calendar: TradingCalendar) -> date:
        last = calendar.last_completed_session(self._deps.clock())
        if last is None:
            raise Conflict("No completed session is available yet.", code="no_market_history")
        return last

    async def create(self, user_id: int, data: WorldCreate) -> WorldView:
        """Create a replay world whose present is the close of the session on or before ``start``."""
        start, end, name = data.start, data.end, _clean_name(data.name)
        if data.scenario is not None:
            scenario = next((item for item in SCENARIOS if item.key == data.scenario), None)
            if scenario is None:
                raise _invalid("scenario", "Unknown scenario.", "unknown_scenario")
            start = start or scenario.start
            end = end or scenario.end
            name = name or scenario.name
        if start is None:
            raise _invalid("start", "A start date is required.", "invalid_start")
        if data.data_mode not in DATA_MODES:
            raise _invalid("data_mode", "The data mode must be 'market' or 'synthetic'.", "invalid_data_mode")
        if data.calendar not in CALENDARS:
            raise _invalid("calendar", "The calendar must be 'XNYS' or '24x7'.", "invalid_calendar")
        speed = _checked_speed(data.speed)

        calendar = self._deps.market_data.calendar(data.calendar)
        last = self._last_available(calendar)
        if start < EARLIEST_START:
            raise _invalid("start", f"The start date must not be before {EARLIEST_START}.", "invalid_start")
        if start >= last:
            raise _invalid("start", "The start date must lie before the last completed session.", "invalid_start")
        cursor_day = calendar.session_on_or_before(start)
        if end is not None:
            if end <= cursor_day:
                raise _invalid("end", "The end date must be after the start date.", "invalid_end")
            if end > last:
                # The window may reach into the present; the world then simply ends where history ends.
                end = last

        limit = self._deps.settings().max_worlds_per_user
        async with self._deps.db.write_session() as session:
            owned = await session.scalar(
                select(func.count()).select_from(World).where(World.owner_user_id == user_id, World.kind == "replay")
            )
            if (owned or 0) >= limit:
                raise Conflict(
                    f"At most {limit} replay worlds are allowed."
                    if limit
                    else "Historical replay is turned off on this server.",
                    code="world_limit_reached",
                )
            world = World(
                kind="replay",
                name=name or f"Replay from {day_text(cursor_day)}",
                owner_user_id=user_id,
                data_mode=data.data_mode,
                calendar=data.calendar,
                timeframe="1d",
                start_ts=day_start(cursor_day),
                end_ts=None if end is None else day_start(end),
                cursor_ts=day_start(cursor_day),
                status="paused",
                phase="idle",
                speed=speed,
                seed=self._deps.settings().synthetic_seed,
                settings={} if data.scenario is None else {"scenario": data.scenario},
                created_at=self._deps.clock(),
            )
            session.add(world)
            await session.flush()
        self._deps.bus.emit(LISTS_EVENT, user_id)
        return self._view(world)

    async def update(self, user_id: int, world_id: int, data: WorldUpdate) -> WorldView:
        async with self._deps.guard.clock(world_id), self._deps.db.write_session() as session:
            world = await self.authorize(session, user_id, world_id, control=True)
            competition = await world_competition(session, world)
            if competition is not None and (data.name is not None or data.end is not None or data.clear_end):
                raise Conflict(
                    "The name and the end date of this world follow from its competition.", code="competition_world"
                )
            if data.name is not None:
                name = _clean_name(data.name)
                if not name:
                    raise _invalid("name", "The name must not be empty.", "invalid_name")
                world.name = name
            if data.speed is not None:
                world.speed = _checked_speed(data.speed)
            if data.clear_end or data.end is not None:
                self._change_end(world, None if data.clear_end else data.end)
            await session.flush()
        self._deps.bus.emit(LISTS_EVENT, user_id)
        return self._view(world, competition)

    def _change_end(self, world: World, end: date | None) -> None:
        if world.cursor_ts is None:
            raise RuntimeError(f"replay world {world.id} has no cursor")
        cursor_day = ensure_utc(world.cursor_ts).date()
        if end is None:
            world.end_ts = None
        else:
            if end <= cursor_day:
                raise _invalid("end", "The end date must be after the world's current date.", "invalid_end")
            last = self._last_available(self._deps.market_data.calendar(world.calendar))
            world.end_ts = day_start(min(end, last))
        if world.status == "finished":
            world.status = "paused"

    async def delete(self, user_id: int, world_id: int) -> None:
        """Delete a replay world together with its accounts. The clock must be stopped first."""
        guard = self._deps.guard
        async with guard.step(world_id), guard.clock(world_id), self._deps.db.write_session() as session:
            world = await self.authorize(session, user_id, world_id, control=True)
            if await world_competition(session, world) is not None:
                raise Conflict("This world belongs to a competition: delete the competition.", code="competition_world")
            if world.status == "running":
                raise Conflict("Pause the world before deleting it.", code="world_running")
            accounts = list(await session.scalars(select(Account.id).where(Account.world_id == world_id)))
            await session.delete(world)
        for account_id in accounts:  # their pages, and those of their bots and agents, may be open elsewhere
            self._deps.bus.emit("account", user_id, account_id=account_id, listed=True)
        self._deps.bus.emit(LISTS_EVENT, user_id)
