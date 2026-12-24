"""When trading agents run.

*Live world*: an agent's schedule is turned into wall-clock instants with the market calendar
(:func:`next_run_at`); the due instant is stored on the agent and :meth:`AgentAutomation.tick`, called by
a periodic task, starts the runs that are due. *Replay worlds*: :class:`AgentAutomation` is registered
with the simulator's automation registry as an ``async`` runner. After each completed bar the world is
``settling`` while the agents that are due on that bar run; the world settles when they have finished or
timed out, so auto-play never runs ahead of an agent.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.errors import NotFound
from app.db.models import Account, Agent, User
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.marketdata.api import TradingCalendar
from app.sim.automation import AutomationContext
from app.sim.competition_rules import ended_live_accounts
from app.sim.price_kind import trades_at

if TYPE_CHECKING:
    from app.ai.agents import AgentService
    from app.ai.proposals import ProposalService

__all__ = [
    "AFTER_CLOSE_GRACE",
    "AUTOMATION_KIND",
    "MIN_INTERVAL_MINUTES",
    "AgentAutomation",
    "Schedule",
    "bars_due",
    "next_run_at",
]

log = logging.getLogger(__name__)

AUTOMATION_KIND: Final = "agent"
MIN_INTERVAL_MINUTES: Final = 5
#: An ``after_close`` run starts this long after the closing bell: real closing prices settle twenty minutes after it,
#: and the daily bar and the end-of-day bookkeeping follow.
AFTER_CLOSE_GRACE: Final = timedelta(minutes=25)
_MAX_SESSION_MINUTES: Final = 389
_SESSIONS_AHEAD: Final = 12
_CLOCK_TIME: Final = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

ScheduleKind = Literal["after_close", "market_open", "market_close", "interval", "daily"]


class Schedule(BaseModel):
    """When an agent runs.

    In the live world ``kind`` decides: ``after_close`` (once after each session close),
    ``market_open`` (``minutes`` after the open), ``market_close`` (``minutes`` before the close),
    ``interval`` (every ``minutes``, by default only while the regular session is open) and ``daily``
    (at ``time``, ``HH:MM`` UTC, every calendar day). In a replay world an agent runs after every
    ``every_bars``-th completed bar, whatever the kind.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ScheduleKind = "after_close"
    minutes: int = Field(default=0, ge=0, le=24 * 60)
    time: str | None = Field(default=None, description="HH:MM in UTC, for kind 'daily'.")
    session_only: bool = True
    every_bars: int = Field(default=1, ge=1, le=60)

    @model_validator(mode="after")
    def _consistent(self) -> Schedule:
        if self.kind == "interval" and self.minutes < MIN_INTERVAL_MINUTES:
            raise ValueError(f"an interval schedule needs at least {MIN_INTERVAL_MINUTES} minutes")
        if self.kind in ("market_open", "market_close") and self.minutes > _MAX_SESSION_MINUTES:
            raise ValueError(f"the offset may be at most {_MAX_SESSION_MINUTES} minutes")
        if self.kind == "daily" and (self.time is None or _CLOCK_TIME.match(self.time) is None):
            raise ValueError("a daily schedule needs time as HH:MM (UTC)")
        return self


def _session_instant(schedule: Schedule, calendar: TradingCalendar, day: date) -> datetime | None:
    session = calendar.session(day)
    if session is None:
        return None
    if schedule.kind == "market_open":
        return min(session.open + timedelta(minutes=schedule.minutes), session.close)
    if schedule.kind == "market_close":
        return max(session.close - timedelta(minutes=schedule.minutes), session.open)
    return session.close + AFTER_CLOSE_GRACE


def next_run_at(schedule: Schedule, calendar: TradingCalendar, after: datetime) -> datetime:
    """The first instant strictly after ``after`` at which a live-world agent with ``schedule`` runs."""
    if schedule.kind == "daily":
        match = _CLOCK_TIME.match(schedule.time or "")
        hour, minute = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        candidate = datetime.combine(after.astimezone(UTC).date(), time(hour, minute), tzinfo=UTC)
        return candidate if candidate > after else candidate + timedelta(days=1)
    if schedule.kind == "interval":
        candidate = after + timedelta(minutes=schedule.minutes)
        if schedule.session_only and not calendar.is_open(candidate):
            return calendar.next_open(after)
        return candidate
    day = calendar.session_on_or_after(after.astimezone(calendar.tz).date() - timedelta(days=1))
    for _ in range(_SESSIONS_AHEAD):
        instant = _session_instant(schedule, calendar, day)
        if instant is not None and instant > after:
            return instant
        day = calendar.next_session(day)
    raise ValueError(f"calendar {calendar.name} has no session after {after.isoformat()}")


def bars_due(schedule: Schedule, calendar: TradingCalendar, last_run: datetime | None, bar_day: date) -> bool:
    """Whether a replay-world agent runs on the bar of ``bar_day``: it never ran, or at least
    ``every_bars`` sessions have completed since the bar of its last run."""
    if last_run is None:
        return True
    last_day = last_run.astimezone(calendar.tz).date()
    if bar_day <= last_day:
        return False
    return len(calendar.sessions_between(last_day + timedelta(days=1), bar_day)) >= schedule.every_bars


class AgentAutomation:
    """The scheduler side of the agents: the replay-world automation runner and the live-world tick."""

    def __init__(
        self,
        agents: AgentService,
        db: Database,
        *,
        proposals: ProposalService | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._agents = agents
        self._db = db
        self._proposals = proposals
        self._clock = clock

    @property
    def mode(self) -> Literal["sync", "async"]:
        return "async"

    async def on_bar(self, ctx: AutomationContext) -> None:
        """Automation hook. In a replay world: run every active agent that is due on the completed bar
        and return when all of them have finished (each run has its own time budget). Live-world agents
        follow their wall-clock schedules through :meth:`tick` instead."""
        if ctx.world.is_live or not ctx.account_ids:
            return
        async with self._db.read_session() as session:
            rows = list(
                await session.scalars(
                    select(Agent)
                    .where(Agent.account_id.in_(ctx.account_ids), Agent.status == "active")
                    .order_by(Agent.id)
                )
            )
        calendar = self._agents.calendar(ctx.world)
        due = [
            row.id
            for row in rows
            if bars_due(self._agents.config_of(row).schedule, calendar, row.last_world_ts, ctx.bar_ts.date())
        ]
        # One after the other, in a stable order: the agents of a world share their owner's model
        # concurrency, and a replay must not depend on which of them happened to be faster.
        for agent_id in due:
            try:
                await self._agents.run_to_completion(agent_id, "replay")
            except NotFound:  # deleted meanwhile, perhaps with its owner
                continue
            except DatabaseUnavailable:
                raise  # the world repeats the bar
            except Exception:
                log.exception("agent %s failed in world %s", agent_id, ctx.world.id)

    async def tick(self, now: datetime | None = None) -> list[int]:
        """Start the runs of live-world agents whose schedule is due at ``now`` (default: the clock) and
        expire outdated trade proposals. Returns the ids of the runs started or recorded as skipped.

        The next due instant is stored before a run starts, so a failing run can never be re-triggered
        in a loop; an agent that was due while the application was down, or while its account stood still,
        runs once.
        """
        moment = now or self._clock()
        async with self._db.read_session() as session:
            rows = list(
                await session.scalars(
                    select(Agent)
                    .join(User, User.id == Agent.user_id)
                    .join(Account, Account.id == Agent.account_id)
                    .where(
                        Agent.status == "active",
                        User.status == "active",  # the agents of a disabled user rest
                        trades_at(self._agents.market_mode),
                        Agent.next_run_at.is_not(None),
                        Agent.next_run_at <= moment,
                    )
                    .order_by(Agent.next_run_at, Agent.id)
                )
            )
            # The model would be asked for orders that nobody takes; the settlement stops these agents.
            ended = await ended_live_accounts(session, moment)
        rows = [row for row in rows if row.account_id not in ended]
        started: list[int] = []
        for row in rows:
            try:
                # Once the next instant is stored nobody starts this run any more: a lost database is waited for.
                await self._db.persistently(functools.partial(self._agents.reschedule, row.id, after=moment))
                run = await self._db.persistently(functools.partial(self._agents.launch, row.id, "schedule"))
            except Exception:
                log.exception("scheduled run of agent %s could not be started", row.id)
                continue
            started.append(run.id)
        if self._proposals is not None:
            await self._proposals.expire_due()
        return started
