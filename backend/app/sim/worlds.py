"""Worlds and their clocks.

World 1 is the live world: wall clock, visible to everyone, controlled by nobody. A replay world belongs
to a user and has a virtual clock: its present is the close of the last completed session
(``worlds.cursor_ts`` holds that session's bar key). :class:`WorldView` is the immutable "as of"
description every reader works with; :class:`~app.sim.market_view.WorldMarket` uses it to keep market
data behind the world clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db.models.sim import Account, World
from app.engine.costs import to_price
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.types import CALENDAR_24X7, CALENDAR_XNYS, QuoteData
from app.sim.deps import SimDeps

__all__ = [
    "DATA_MODES",
    "MAX_SPEED",
    "MIN_SPEED",
    "SCENARIOS",
    "Scenario",
    "SplitBasis",
    "WorldCreate",
    "WorldService",
    "WorldUpdate",
    "WorldView",
    "book_price",
    "build_view",
    "session_close",
    "split_bases",
    "split_bases_change",
    "world_user_ids",
]

DATA_MODES: Final = ("market", "synthetic")
CALENDARS: Final = (CALENDAR_XNYS, CALENDAR_24X7)
MIN_SPEED: Final = 0.1
MAX_SPEED: Final = 50.0
#: Earliest start of a replay world (the generator and the calendar data begin in 1990).
EARLIEST_START: Final = date(1990, 1, 2)
_NAME_MAX = 100
_SPLIT_BASES_KEY: Final = "split_bases"
_SPLIT_BASES_KEPT: Final = 200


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


def split_bases(settings: Mapping[str, Any]) -> dict[str, SplitBasis]:
    """The splits recorded in the live world's settings (see :func:`split_bases_change`)."""
    stored = settings.get(_SPLIT_BASES_KEY, {})
    return {symbol: SplitBasis(datetime.fromisoformat(since), ratio) for symbol, (since, ratio) in stored.items()}


def split_bases_change(settings: Mapping[str, Any], symbol: str, basis: SplitBasis) -> dict[str, Any]:
    """The change to the live world's settings that records ``basis`` as the latest split of ``symbol``."""
    others = [item for item in settings.get(_SPLIT_BASES_KEY, {}).items() if item[0] != symbol]
    recent = dict(others[-(_SPLIT_BASES_KEPT - 1) :])
    return {_SPLIT_BASES_KEY: {**recent, symbol: [basis.since.isoformat(), basis.ratio]}}


def book_price(quote: QuoteData, bases: Mapping[str, SplitBasis]) -> Decimal | None:
    """The quote as a valuation price on the basis of the books: a price made before a split that the books
    already carry (the previous close, until the first trade of the ex-date) is restated."""
    basis = bases.get(quote.symbol)
    restated = basis is not None and quote.ts < basis.since
    return to_price(quote.price / basis.ratio if basis is not None and restated else quote.price)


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
    created_at: datetime | None = None
    #: Live world: the latest split the books carry, by symbol.
    split_bases: Mapping[str, SplitBasis] = field(default_factory=dict)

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


def build_view(world: World, market_data: MarketData, now: datetime) -> WorldView:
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
    }
    if world.kind == "live":
        return WorldView(
            now=now,
            last_session=calendar.last_completed_session(now),
            status="running",
            phase="idle",
            split_bases=split_bases(world.settings),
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
    """Users who are told about a world's clock: its owner and everyone with an account in it."""
    users = set(await session.scalars(select(Account.user_id).where(Account.world_id == world.id).distinct()))
    if world.owner_user_id is not None:
        users.add(world.owner_user_id)
    return users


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
        """The world row if ``user_id`` may read it (``control``: may move its clock or change it).

        ``user_id=None`` is the system itself (the stepper, the live cycle).
        """
        world = await session.get(World, world_id)
        if world is None:
            raise NotFound("World not found.", code="world_not_found")
        if world.kind == "live":
            if control:
                raise Forbidden("The live world follows the wall clock and cannot be changed.", code="live_world")
            return world
        if user_id is None or world.owner_user_id == user_id:
            return world
        is_member = await session.scalar(
            select(exists().where(Account.world_id == world_id, Account.user_id == user_id))
        )
        if not is_member:
            raise NotFound("World not found.", code="world_not_found")
        if control:
            raise Forbidden("Only the owner of a world controls its clock.", code="not_world_owner")
        return world

    def _view(self, world: World) -> WorldView:
        return build_view(world, self._deps.market_data, self._deps.clock())

    async def view(self, user_id: int | None, world_id: int) -> WorldView:
        """The world as of now. Another user's replay world answers 404."""
        async with self._deps.db.read_session() as session:
            world = await self.authorize(session, user_id, world_id)
        return self._view(world)

    async def get(self, user_id: int, world_id: int) -> WorldView:
        return await self.view(user_id, world_id)

    async def list(self, user_id: int) -> list[WorldView]:
        """The live world, then the user's replay worlds (owned or joined), newest first."""
        async with self._deps.db.read_session() as session:
            joined = select(Account.world_id).where(Account.user_id == user_id)
            rows = (
                await session.scalars(
                    select(World)
                    .where((World.kind == "live") | (World.owner_user_id == user_id) | World.id.in_(joined))
                    .order_by(World.id.desc())
                )
            ).all()
        views = [self._view(world) for world in rows]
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
        cursor_day = calendar.session_on_or_before(start)
        if cursor_day >= last:
            raise _invalid("start", "The start date must lie before the last completed session.", "invalid_start")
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
                raise Conflict(f"At most {limit} replay worlds are allowed.", code="world_limit_reached")
            world = World(
                kind="replay",
                name=name or f"Replay from {cursor_day.isoformat()}",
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
            )
            session.add(world)
            await session.flush()
        return self._view(world)

    async def update(self, user_id: int, world_id: int, data: WorldUpdate) -> WorldView:
        async with self._deps.guard.clock(world_id), self._deps.db.write_session() as session:
            world = await self.authorize(session, user_id, world_id, control=True)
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
        return self._view(world)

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
            if world.status == "running":
                raise Conflict("Pause the world before deleting it.", code="world_running")
            await session.delete(world)
