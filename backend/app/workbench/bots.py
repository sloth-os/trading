"""Bots: deployments that bind a strategy version, symbols and parameters to a paper account.

An active deployment holds the account's automation slot (kind ``bot``). The simulator calls
:meth:`BotService.on_bar` after every completed bar of a world; each active deployment of that world is
then evaluated once on the bars up to that bar, and the resulting order intents are submitted through
the simulator's order service like anybody else's orders, tagged ``source = bot``.

In the live world two kinds of daily bars end: the sessions of the exchange and the UTC days of
round-the-clock instruments. A bot follows the later one its symbols need, and decides on the bars of the
backtester's master calendar (see :class:`_Timetable`).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, utcnow
from app.core.config import Settings
from app.core.errors import AppError, Conflict, NotFound, ValidationFailed
from app.core.money import ZERO
from app.core.text import counted, day_text
from app.db.models.identity import User
from app.db.models.market import Instrument
from app.db.models.quant import Deployment, DeploymentRun
from app.db.models.sim import LIVE_WORLD_ID, Account, World
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import InstrumentInfo, OrderRequest
from app.marketdata.api import TradingCalendar
from app.marketdata.symbols import normalize_symbol
from app.marketdata.types import CALENDAR_24X7, BarData, SessionInfo, epoch_to_date
from app.quant import (
    Decision,
    OrderIntent,
    Prepared,
    SpecError,
    StrategyRunner,
    closing_marks,
    expected_proceeds,
    portfolio_view,
    to_order_request,
)
from app.quant.expr import EvaluationStopped
from app.sim import corporate
from app.sim.automation import AutomationContext
from app.sim.closes import CLOSE_HISTORY, traded_until
from app.sim.guard import KeyedLocks
from app.sim.mapping import ex_dividend, instrument_info, load_state, paid_ahead
from app.sim.market_view import WorldMarket
from app.sim.orders import OrderRejected
from app.sim.service import Simulator
from app.sim.worlds import WorldView, build_view
from app.workbench.common import spec_error
from app.workbench.data import history_start
from app.workbench.strategies import StrategyService

__all__ = [
    "AUTOMATION_KIND",
    "MAX_CONSECUTIVE_FAILURES",
    "BotService",
    "DeploymentCreate",
    "DeploymentUpdate",
    "source_ref",
]

log = logging.getLogger(__name__)

#: The automation kind bots claim accounts with.
AUTOMATION_KIND: Final = "bot"
MAX_CONSECUTIVE_FAILURES: Final = 3
_FUNDS_REJECTIONS: Final = frozenset({"insufficient_buying_power", "insufficient_funds"})
_LOG_MAX: Final = 8000
#: Live bots evaluated at the same time, and the longest evaluation of one bot's rules.
_LIVE_CONCURRENCY: Final = 4
_EVALUATION_SECONDS: Final = 30.0
#: How long the simulator waits for the bots of a world on one bar: a replay world belongs to one user, whose
#: bots (ten, unless configured otherwise) run one after the other.
_HOOK_SECONDS: Final = 360.0
#: Live bots run on in the background; the live cycle waits for them no longer than this.
_LIVE_HOOK_SECONDS: Final = 60.0
#: A symbol whose last bar is older than this and that has no later price has stopped trading: its next bar is not
#: waited for.
_ENDED_AFTER: Final = timedelta(days=7)

DeploymentStatus = Literal["active", "paused", "stopped"]
Notify = Callable[[int, str, str, str, int], Awaitable[None]]


def source_ref(deployment_id: int) -> str:
    """The ``source_ref`` of every order a deployment places."""
    return f"deployment:{deployment_id}"


@dataclass(frozen=True, slots=True)
class DeploymentCreate:
    name: str
    strategy_id: int
    account_id: int
    #: ``None`` = the strategy's current version.
    version: int | None = None
    #: Overrides the spec's universe when given.
    symbols: Sequence[str] | None = None
    params: Mapping[str, float] | None = None
    #: Start trading at once (claims the account's automation slot); otherwise created paused.
    active: bool = True


@dataclass(frozen=True, slots=True)
class DeploymentUpdate:
    """Fields to change; ``None`` leaves a field alone."""

    name: str | None = None
    status: DeploymentStatus | None = None
    #: Rebind to this version of the deployment's strategy.
    version: int | None = None
    symbols: Sequence[str] | None = None
    params: Mapping[str, float] | None = None
    #: Cancel the bot's working orders (meaningful when pausing or stopping).
    cancel_orders: bool = False


@dataclass(frozen=True, slots=True)
class _Timetable:
    """When a bot of the live world decides, and on which daily bars."""

    exchange: TradingCalendar
    always: TradingCalendar
    #: A symbol the strategy trades or refers to is quoted round the clock: the bars of a date are only
    #: complete when its UTC day has ended. Otherwise they are at the exchange's close.
    round_the_clock: bool
    #: A traded symbol has a bar every day. Otherwise only sessions of the exchange are decision bars.
    every_day: bool

    def decides_on(self, day: date) -> bool:
        return self.every_day or self.exchange.is_session(day)

    def latest(self, now: datetime) -> SessionInfo | None:
        """The last decision bar whose data is complete at ``now``; ``close`` is when it was completed."""
        day = self._completed_on.last_completed_session(now)
        if day is not None and not self.decides_on(day):
            day = self.exchange.session_on_or_before(day)
        return None if day is None else self._completed_on.session(day)

    def completes(self, day: date) -> datetime:
        """When the bars of the decision bar ``day`` were complete."""
        info = self._completed_on.session(day)
        if info is None:
            raise ValueError(f"{day} is no decision bar")
        return info.close

    @property
    def _completed_on(self) -> TradingCalendar:
        return self.always if self.round_the_clock else self.exchange


class _NotReady(Exception):
    """The bars or the books are not complete yet (live world); the message says what is missing."""


@dataclass(slots=True)
class _Outcome:
    status: str
    signals: dict[str, Any]
    order_ids: list[int]
    log: list[str]
    state: dict[str, Any] | None = None


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= 100:
        raise ValidationFailed("A bot name has 1 to 100 characters.", code="invalid_name")
    return name


def _symbols(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or ():
        try:
            symbol = normalize_symbol(str(raw))
        except ValueError:
            raise ValidationFailed(f"{str(raw)[:40]!r} is not a symbol.", code="invalid_symbols") from None
        if symbol and symbol not in out:
            out.append(symbol)
    return out


class BotService:
    """Deployments and the automation runner that evaluates them (mode ``sync``: the world waits)."""

    def __init__(
        self,
        db: Database,
        simulator: Simulator,
        strategies: StrategyService,
        settings_provider: Callable[[], Settings],
        notify: Notify,
        *,
        live_retry_seconds: float = 300.0,
        live_retry_window_seconds: float = 6 * 3600.0,
    ) -> None:
        self._db = db
        self._sim = simulator
        self._strategies = strategies
        self._settings = settings_provider
        self._notify = notify
        self._retry_seconds = live_retry_seconds
        self._retry_window = live_retry_window_seconds
        self._locks = KeyedLocks()
        self._retries: dict[int, asyncio.Task[None]] = {}
        #: Live-world evaluations in progress; they outlive the hook call that started them.
        self._live_runs: set[asyncio.Task[None]] = set()
        self._live_slots = asyncio.Semaphore(_LIVE_CONCURRENCY)

    @property
    def mode(self) -> Literal["sync", "async"]:
        return "sync"

    def attach(self) -> None:
        """Register with the simulator, which calls :meth:`on_bar` from then on."""
        self._sim.automation.register(AUTOMATION_KIND, self, timeout_seconds=_HOOK_SECONDS, stop=self._stop_bot)

    async def _stop_bot(self, user_id: int, ref_id: str) -> None:
        await self.update(user_id, int(ref_id), DeploymentUpdate(status="stopped", cancel_orders=True))

    async def stop(self) -> None:
        """Cancel the live-world evaluations and their pending retries."""
        tasks = [*self._live_runs, *self._retries.values()]
        self._retries.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ reads

    @staticmethod
    async def _owned(session: AsyncSession, user_id: int, deployment_id: int) -> Deployment:
        row = await session.get(Deployment, deployment_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Bot not found.", code="deployment_not_found")
        return row

    async def get(self, user_id: int, deployment_id: int) -> Deployment:
        async with self._db.read_session() as session:
            return await self._owned(session, user_id, deployment_id)

    async def list_deployments(
        self,
        user_id: int,
        *,
        account_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        after: tuple[int, int] | None = None,
    ) -> tuple[list[Deployment], tuple[int, int] | None]:
        """The user's bots: active ones first, stopped ones last, each group newest first.

        ``after`` is the end of the page before, as this method returned it."""
        group = case({"active": 0, "stopped": 2}, value=Deployment.status, else_=1)
        statement = select(Deployment, group).where(Deployment.user_id == user_id)
        if account_id is not None:
            statement = statement.where(Deployment.account_id == account_id)
        if status is not None:
            statement = statement.where(Deployment.status == status)
        if after is not None:
            statement = statement.where(or_(group > after[0], and_(group == after[0], Deployment.id < after[1])))
        async with self._db.read_session() as session:
            rows = (await session.execute(statement.order_by(group, Deployment.id.desc()).limit(limit + 1))).all()
        last, last_group = rows[limit - 1] if len(rows) > limit else (None, 0)
        return [row for row, _group in rows[:limit]], None if last is None else (last_group, last.id)

    async def runs(
        self,
        user_id: int,
        deployment_id: int,
        *,
        status: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[DeploymentRun], int | None]:
        """The evaluation history of a bot, newest first."""
        statement = select(DeploymentRun).where(DeploymentRun.deployment_id == deployment_id)
        if status is not None:
            statement = statement.where(DeploymentRun.status == status)
        if before_id is not None:
            statement = statement.where(DeploymentRun.id < before_id)
        async with self._db.read_session() as session:
            await self._owned(session, user_id, deployment_id)
            rows = list(await session.scalars(statement.order_by(DeploymentRun.id.desc()).limit(limit + 1)))
        return rows[:limit], rows[limit - 1].id if len(rows) > limit else None

    # ------------------------------------------------------------------ writes

    async def _check_binding(
        self,
        user_id: int,
        account_id: int,
        spec: Mapping[str, Any],
        params: Mapping[str, float] | None,
        symbols: Sequence[str] | None,
    ) -> None:
        """The spec must compile with these parameters, and the account's world must know its symbols."""
        try:
            runner = StrategyRunner(spec, params, symbols=symbols or None)
        except SpecError as exc:
            raise spec_error(exc) from None
        except ValueError as exc:
            raise ValidationFailed(str(exc), code="invalid_parameters") from None
        account = await self._sim.accounts.get(user_id, account_id)
        market = self._sim.market(await self._sim.worlds.view(user_id, account.world_id))
        known = await market.resolve_many(list(runner.data_symbols))
        unknown = [symbol for symbol in runner.data_symbols if symbol not in known]
        if unknown:
            raise ValidationFailed(
                "This account's world has no data for: " + ", ".join(unknown),
                code="unknown_symbol",
                details={"symbols": unknown},
            )

    async def create(self, user_id: int, data: DeploymentCreate) -> Deployment:
        """Create a bot. With ``data.active`` it claims the account's automation slot right away
        (409 ``automation_active`` when another automation trades the account)."""
        version = await self._strategies.version(user_id, data.strategy_id, data.version)
        spec = dict(version.spec)
        symbols = _symbols(data.symbols)
        params = dict(data.params or {})
        name = _name(data.name)
        await self._check_binding(user_id, data.account_id, spec, params, symbols)
        limit = self._settings().max_deployments_per_user
        async with self._db.write_session() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Deployment)
                .where(Deployment.user_id == user_id, Deployment.status != "stopped")
            )
            if (count or 0) >= limit:
                raise Conflict(
                    f"You already have {counted(limit, 'bot')}. Stop or delete one first."
                    if limit
                    else "Strategy bots are turned off on this server.",
                    code="deployment_limit_reached",
                    details={"limit": limit},
                )
            row = Deployment(
                user_id=user_id,
                strategy_id=data.strategy_id,
                strategy_version=version.version,
                spec=spec,
                account_id=data.account_id,
                name=name,
                symbols=symbols,
                params=params,
                status="paused",
            )
            session.add(row)
            await session.flush()
            deployment_id = row.id
        if data.active:
            try:
                await self._sim.automation.claim(data.account_id, AUTOMATION_KIND, deployment_id, user_id=user_id)
            except BaseException:
                async with self._db.write_session() as session:
                    await session.delete(await self._owned(session, user_id, deployment_id))
                raise
        started = {"status": "active", "active_since": self._sim.now()}
        return await self._set(user_id, deployment_id, started if data.active else {})

    async def _set(self, user_id: int, deployment_id: int, values: Mapping[str, Any]) -> Deployment:
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, deployment_id)
            for name, value in values.items():
                setattr(row, name, value)
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    async def update(self, user_id: int, deployment_id: int, changes: DeploymentUpdate) -> Deployment:
        """Rename, re-parameterize, rebind, or change the status of a bot.

        Only an ``active`` bot holds the account's automation slot: activating claims it (409
        ``automation_active`` when taken), pausing and stopping give it back. ``cancel_orders`` also
        cancels the orders the bot still has working. A run in progress is waited for, so nothing is
        ordered after the call has returned.
        """
        async with self._lock(deployment_id):
            return await self._update(user_id, deployment_id, changes)

    async def _update(self, user_id: int, deployment_id: int, changes: DeploymentUpdate) -> Deployment:
        row = await self.get(user_id, deployment_id)
        values: dict[str, Any] = {}
        if changes.name is not None:
            values["name"] = _name(changes.name)
        spec = dict(row.spec)
        if changes.version is not None:
            if row.strategy_id is None:
                raise Conflict("The bot's strategy was deleted; it cannot be rebound.", code="strategy_deleted")
            version = await self._strategies.version(user_id, row.strategy_id, changes.version)
            spec = dict(version.spec)
            values.update(spec=spec, strategy_version=version.version, state={})
        if changes.symbols is not None:
            values["symbols"] = _symbols(changes.symbols)
        if changes.params is not None:
            values["params"] = dict(changes.params)
        if {"spec", "symbols", "params"} & set(values):
            await self._check_binding(
                user_id,
                row.account_id,
                spec,
                values.get("params", row.params),
                values.get("symbols", row.symbols),
            )
        status = changes.status
        if status == "active" and row.status != "active":
            await self._sim.automation.claim(row.account_id, AUTOMATION_KIND, row.id, user_id=user_id)
            values.update(status="active", active_since=self._sim.now(), consecutive_failures=0, error="")
        elif status in ("paused", "stopped") and row.status != status:
            await self._sim.automation.release(row.account_id, AUTOMATION_KIND, row.id)
            self._drop_retry(row.id)
            values["status"] = status
        elif status in (None, "active") and row.status == "active" and await self._changes_hours(row, values):
            # Like a start: the present bar of the new hours was complete before, the bar that the old hours
            # wait for is none of the new ones.
            self._drop_retry(row.id)
            values["active_since"] = self._sim.now()
        if changes.cancel_orders:
            await self._sim.automation.cancel_automation_orders(
                row.account_id, user_id=user_id, source_ref=source_ref(row.id)
            )
        return await self._set(user_id, deployment_id, values)

    async def _changes_hours(self, row: Deployment, values: Mapping[str, Any]) -> bool:
        """Whether an edit moves a bot of the live world to other decision hours."""
        if not {"spec", "symbols"} & values.keys():
            return False
        account = await self._sim.accounts.get(row.user_id, row.account_id)
        view = await self._sim.worlds.view(None, account.world_id)
        if not view.is_live:
            return False
        spec, symbols = values.get("spec", row.spec), values.get("symbols", row.symbols)
        return await self._timetable(row, view) != await self._timetable_of(spec, row.params, symbols, view)

    async def delete(self, user_id: int, deployment_id: int, *, cancel_orders: bool = True) -> None:
        """Delete a bot and its run history, giving the account back."""
        async with self._lock(deployment_id):
            row = await self.get(user_id, deployment_id)
            await self._sim.automation.release(row.account_id, AUTOMATION_KIND, row.id)
            self._drop_retry(row.id)
            if cancel_orders:
                await self._sim.automation.cancel_automation_orders(
                    row.account_id, user_id=user_id, source_ref=source_ref(row.id)
                )
            async with self._db.write_session() as session:
                await session.delete(await self._owned(session, user_id, deployment_id))

    def _lock(self, deployment_id: int) -> contextlib.AbstractAsyncContextManager[None]:
        """Held while a bot is evaluated or changed. Taken before any lock of the simulator."""
        return self._locks.hold(deployment_id)

    def _drop_retry(self, deployment_id: int) -> None:
        task = self._retries.pop(deployment_id, None)
        if task is not None:
            task.cancel()

    # ------------------------------------------------------------------ running

    async def run_now(self, user_id: int, deployment_id: int) -> DeploymentRun:
        """Evaluate an active bot on the latest completed bar of its world, now.

        Unlike the scheduled run this does not skip a bar that was already evaluated.
        """
        row = await self.get(user_id, deployment_id)
        if row.status != "active":
            raise Conflict("Only an active bot can be run.", code="deployment_not_active")
        account = await self._sim.accounts.get(user_id, row.account_id)
        view = await self._sim.worlds.view(None, account.world_id)
        day = view.last_session
        if view.is_live:
            latest = (await self._timetable(row, view)).latest(view.now)
            day = None if latest is None else latest.day
        if day is None:
            raise Conflict("The bot's world has no completed bar yet.", code="no_completed_bar")
        run = await self._run(deployment_id, view, day_start(day), manual=True)
        if run is None:
            raise Conflict("The bot is no longer active.", code="deployment_not_active")
        return run

    async def on_bar(self, ctx: AutomationContext) -> None:
        """Automation hook: evaluate every active bot of the world on the bar that just completed."""
        if not ctx.account_ids:
            return
        async with self._db.read_session() as session:
            ids = list(
                await session.scalars(
                    select(Deployment.id)
                    .where(Deployment.account_id.in_(ctx.account_ids), Deployment.status == "active")
                    .order_by(Deployment.id)
                )
            )
        if ctx.world.is_live:
            # The bots of all users: they run on when the simulator stops waiting for this call.
            started = [
                self._start_live(deployment_id, ctx.world, ctx.bar_ts, ctx.round_the_clock) for deployment_id in ids
            ]
            if started:
                await asyncio.wait(started, timeout=_LIVE_HOOK_SECONDS)
            return
        for deployment_id in ids:
            await self._run(deployment_id, ctx.world, ctx.bar_ts, manual=False)

    async def _timetable(self, row: Deployment, view: WorldView) -> _Timetable:
        """When the bot decides in the live world."""
        return await self._timetable_of(row.spec, row.params, row.symbols, view)

    async def _timetable_of(
        self, spec: Mapping[str, Any], params: Mapping[str, float], symbols: Sequence[str], view: WorldView
    ) -> _Timetable:
        """A strategy that cannot be read keeps the exchange's hours: the evaluation then records why it fails."""
        try:
            runner = StrategyRunner(spec, params or None, symbols=symbols or None)
            data_symbols, traded = _symbols(runner.data_symbols), _symbols(runner.traded_symbols)
        except (SpecError, ValueError, ValidationFailed):
            data_symbols, traded = [], []
        async with self._db.read_session() as session:
            always = set(
                await session.scalars(
                    select(Instrument.symbol).where(
                        Instrument.symbol.in_(data_symbols), Instrument.calendar == CALENDAR_24X7
                    )
                )
            )
        calendar = self._sim.market_data.calendar
        return _Timetable(
            exchange=calendar(view.calendar),
            always=calendar(CALENDAR_24X7),
            round_the_clock=bool(always),
            every_day=not always.isdisjoint(traded),
        )

    async def resume_live(self) -> None:
        """After a start: evaluate the last bar of the live world for the active bots that have not been
        evaluated on it: the process ended while they waited for its data, or was off when it was completed."""
        view = await self._sim.worlds.view(None, LIVE_WORLD_ID)
        async with self._db.read_session() as session:
            active = await session.scalars(
                select(Deployment)
                .join(Account, Account.id == Deployment.account_id)
                .where(
                    Account.world_id == LIVE_WORLD_ID,
                    Account.status == "active",
                    Deployment.status == "active",
                )
                .order_by(Deployment.id)
            )
            # Nothing runs for a competition that ended while the server was off.
            called = (await self._sim.automation.claims_in(session, LIVE_WORLD_ID)).get(AUTOMATION_KIND, [])
            rows = [row for row in active if row.account_id in called]
        for row in rows:
            latest = (await self._timetable(row, view)).latest(view.now)
            if latest is not None and (row.last_run_ts is None or row.last_run_ts < day_start(latest.day)):
                self._start_live(row.id, view, day_start(latest.day))

    def _start_live(
        self, deployment_id: int, view: WorldView, bar_ts: datetime, round_the_clock: bool | None = None
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(
            self._live_run(deployment_id, view, bar_ts, round_the_clock), name=f"bot-live-{deployment_id}"
        )
        self._live_runs.add(task)
        task.add_done_callback(self._live_runs.discard)
        return task

    async def _live_run(
        self, deployment_id: int, view: WorldView, bar_ts: datetime, round_the_clock: bool | None
    ) -> None:
        """Evaluate one bot, unless the bar was complete before the bot was started. ``round_the_clock`` names the
        kind of bar that ended; a bot that follows the other kind, or does not decide on this date, is left alone
        (``None``: the caller has checked it)."""
        try:
            async with self._live_slots:
                # Known before anything is retried: the retry takes for granted that the bot decides on this bar.
                follows = functools.partial(self._follows, deployment_id, view, bar_ts, round_the_clock)
                if await self._db.persistently(follows):
                    await self._run(deployment_id, view, bar_ts, manual=False)
        except (_NotReady, DatabaseUnavailable):
            self._schedule_retry(deployment_id, view.id, bar_ts)
        except Exception:
            log.exception("bot %s: the evaluation of %s failed", deployment_id, bar_ts.date())

    async def _follows(
        self, deployment_id: int, view: WorldView, bar_ts: datetime, round_the_clock: bool | None
    ) -> bool:
        async with self._db.read_session() as session:
            row = await session.get(Deployment, deployment_id)
        if row is None:
            return False
        timetable = await self._timetable(row, view)
        if round_the_clock not in (None, timetable.round_the_clock) or not timetable.decides_on(bar_ts.date()):
            return False
        return row.active_since is None or timetable.completes(bar_ts.date()) >= row.active_since

    def _schedule_retry(self, deployment_id: int, world_id: int, bar_ts: datetime) -> None:
        self._drop_retry(deployment_id)
        task = asyncio.create_task(self._retry(deployment_id, world_id, bar_ts), name=f"bot-retry-{deployment_id}")
        self._retries[deployment_id] = task
        task.add_done_callback(lambda done: self._forget_retry(deployment_id, done))

    def _forget_retry(self, deployment_id: int, task: asyncio.Task[None]) -> None:
        if self._retries.get(deployment_id) is task:
            del self._retries[deployment_id]
        if not task.cancelled() and task.exception() is not None:
            log.error("bot %s: the retry for late bars failed", deployment_id, exc_info=task.exception())

    async def _retry(self, deployment_id: int, world_id: int, bar_ts: datetime) -> None:
        """Live world: wait for the final daily bars, then run; give up after the retry window."""
        deadline = asyncio.get_running_loop().time() + self._retry_window
        while True:
            await asyncio.sleep(self._retry_seconds)
            final = asyncio.get_running_loop().time() >= deadline
            try:
                view = await self._sim.worlds.view(None, world_id)
                async with self._live_slots:
                    await self._run(deployment_id, view, bar_ts, manual=False, give_up=final)
                return
            except (_NotReady, DatabaseUnavailable):
                continue

    async def _run(
        self, deployment_id: int, view: WorldView, bar_ts: datetime, *, manual: bool, give_up: bool = False
    ) -> DeploymentRun | None:
        """One evaluation. Returns the stored run, or ``None`` when there was nothing to do.

        Raises :class:`_NotReady` in the live world while the bar of ``bar_ts`` is incomplete, unless
        ``manual`` or ``give_up`` (then the run is recorded as skipped).
        """
        async with self._lock(deployment_id):
            async with self._db.read_session() as session:
                row = await session.get(Deployment, deployment_id)
            if row is None or row.status != "active":
                return None
            if not manual and row.last_run_ts is not None and row.last_run_ts >= bar_ts:
                return None  # a restarted step: this bar was evaluated already
            if not manual and not await self._owner_active(row):
                return None  # disabled since the hook was called, the retry began or the process ended
            still = await self._sim.accounts.standstill(row.account_id)
            if still is not None:
                if manual:
                    raise still.refusal()
                return None  # the bar is not evaluated: its prices are of another kind than those of the account
            started = utcnow()
            failed = False
            try:
                outcome = None
                while outcome is None:
                    outcome = await self._evaluate(
                        row, view, bar_ts, started, manual=manual, wait=not (manual or give_up)
                    )
            except (_NotReady, DatabaseUnavailable):
                raise  # the bar is evaluated later; orders that were placed already are not placed again
            except SpecError as exc:
                failed, outcome = True, _Outcome("failed", {}, [], [spec_error(exc).message])
            except AppError as exc:
                failed, outcome = True, _Outcome("failed", {}, [], [f"{exc.code}: {exc.message}"])
            except Exception as exc:
                log.exception("bot %s failed on bar %s", deployment_id, bar_ts.date())
                failed, outcome = True, _Outcome("failed", {}, [], [f"Internal error ({type(exc).__name__})."])
            if manual:
                outcome.signals["manual"] = True
            run, errored = await self._record(deployment_id, bar_ts, started, outcome, failed=failed, manual=manual)
            if errored:
                await self._sim.automation.release(row.account_id, AUTOMATION_KIND, deployment_id)
        if errored:
            await self._notify(
                row.user_id,
                "bot_error",
                f"Bot {row.name} stopped after {MAX_CONSECUTIVE_FAILURES} failed runs",
                outcome.log[-1] if outcome.log else "",
                deployment_id,
            )
        return run

    async def _owner_active(self, row: Deployment) -> bool:
        async with self._db.read_session() as session:
            return await session.scalar(select(User.status).where(User.id == row.user_id)) == "active"

    async def _record(
        self,
        deployment_id: int,
        bar_ts: datetime,
        started: datetime,
        outcome: _Outcome,
        *,
        failed: bool,
        manual: bool,
    ) -> tuple[DeploymentRun | None, bool]:
        """Store the run and the bot's new state. Returns the run and whether the bot went to ``error``."""
        errored = False
        async with self._db.write_session() as session:
            row = await session.get(Deployment, deployment_id)
            if row is None:
                return None, False
            run = DeploymentRun(
                deployment_id=deployment_id,
                world_ts=bar_ts,
                status=outcome.status,
                signals=outcome.signals,
                order_ids=outcome.order_ids,
                log="\n".join(outcome.log)[:_LOG_MAX],
                started_at=started,
                finished_at=utcnow(),
            )
            session.add(run)
            if failed:
                row.consecutive_failures += 1
                row.error = outcome.log[-1][:2000] if outcome.log else "The run failed."
                if row.consecutive_failures >= MAX_CONSECUTIVE_FAILURES and row.status == "active":
                    row.status, errored = "error", True
            else:
                row.consecutive_failures, row.error = 0, ""
                if outcome.state is not None:
                    row.state = outcome.state
                # A run by hand that came too early leaves the bar to the scheduled run that waits for its data.
                waits = manual and outcome.status == "skipped"
                if not waits and (not manual or row.last_run_ts is None or row.last_run_ts < bar_ts):
                    row.last_run_ts = bar_ts
            await session.flush()
            session.expunge(run)
        return run, errored

    async def _bars(
        self, market: WorldMarket, runner: StrategyRunner, bar_ts: datetime
    ) -> tuple[dict[str, BarData], dict[str, InstrumentInfo], set[str]]:
        """Bars up to the decision bar for every symbol the strategy reads, keyed like the spec, the instruments it
        trades, and which of the symbols trade every day."""
        refs = await market.resolve_many(list(runner.data_symbols))
        start = history_start(bar_ts.date(), runner.decision_bars)
        bars: dict[str, BarData] = {}
        instruments: dict[str, InstrumentInfo] = {}
        for symbol in runner.data_symbols:
            ref = refs.get(symbol)
            if ref is None:
                continue
            series = await market.bars(ref.symbol, start=start, end=bar_ts.date())
            if len(series) < runner.decision_bars:
                # They lie further back: the symbol trades rarely, or has stopped and its last values are carried on.
                series = await market.bars(ref.symbol, end=bar_ts.date(), limit=runner.decision_bars)
            if not series.is_empty:
                bars[symbol] = series if series.symbol == symbol else dataclasses.replace(series, symbol=symbol)
            if symbol in runner.traded_symbols:
                instruments[symbol] = dataclasses.replace(instrument_info(ref), symbol=symbol)
        every_day = {symbol for symbol, ref in refs.items() if ref.calendar == CALENDAR_24X7}
        return bars, instruments, every_day

    async def _late_symbols(
        self, market: WorldMarket, symbols: Sequence[str], bars: Mapping[str, BarData], day: date
    ) -> list[str]:
        """Traded and reference symbols whose market had a session on ``day`` but whose bar is not there."""
        behind = [symbol for symbol in symbols if symbol not in bars or (bars[symbol].last_date or day) < day]
        refs = await market.resolve_many(behind) if behind else {}
        # Nobody else may have asked for the present price of a symbol that the account does not hold.
        ended = [bars[symbol].last_date if symbol in bars else None for symbol in refs]
        if any(last is None or last < day - _ENDED_AFTER for last in ended):
            await self._sim.market_data.quotes([ref.symbol for ref in refs.values()])

        def late(symbol: str) -> bool:
            if symbol not in refs or not (calendar := market.calendar_for(refs[symbol])).is_session(day):
                return False
            last = bars[symbol].last_date if symbol in bars else None
            if last is not None and last >= day - _ENDED_AFTER:
                return True
            # Without recent bars it has stopped trading, unless its sources are silent or have a later price.
            known = traded_until(self._sim.market_data, refs[symbol].symbol, calendar)
            return known is None or known > (last or day - _ENDED_AFTER)

        return sorted(symbol for symbol in behind if late(symbol))

    async def _missing(
        self, account_id: int, market: WorldMarket, runner: StrategyRunner, bars: Mapping[str, BarData], day: date
    ) -> str:
        """What the decision on ``day`` has to wait for in the live world; empty when there is nothing."""
        if late := await self._late_symbols(market, runner.data_symbols, bars, day):
            return "The final daily bar is not available for: " + ", ".join(late)
        traded = await market.resolve_many(list(runner.traded_symbols))
        if split := await self._sim.live.awaiting_split(account_id, {ref.symbol for ref in traded.values()}):
            return f"The split of {', '.join(sorted(split))} is in the bars, but not in the account yet."
        return ""

    async def _other_closes(
        self, account_id: int, market: WorldMarket, symbols: Sequence[str], day: date
    ) -> dict[str, Decimal]:
        """Closing prices of ``day`` for holdings the strategy does not read. No decision waits for them: one whose
        bar is late or carries a split that the account does not carry yet is left out."""
        bars: dict[str, BarData] = {}
        for symbol in symbols:
            try:
                series = await market.bars(symbol, start=day - CLOSE_HISTORY, end=day)
            except AppError as exc:
                log.info("no closing price of %s for the bots of account %s: %s", symbol, account_id, exc.code)
                continue
            if not series.is_empty:
                bars[symbol] = series
        unusable = {*await self._late_symbols(market, list(bars), bars, day)}
        unusable |= await self._sim.live.awaiting_split(account_id, bars.keys())
        closes = {symbol: to_price(float(series.close[-1])) for symbol, series in bars.items()}
        return {symbol: price for symbol, price in closes.items() if price is not None and symbol not in unusable}

    async def _splits_on(self, account_id: int, view: WorldView) -> Any:
        """What the prices on the books of the account depend on besides the market, in the live world."""
        if not view.is_live:
            return None
        async with self._db.read_session() as session:
            world = build_view(await session.get_one(World, view.id), self._sim.market_data, view.now)
        return world.split_bases, world.missing(account_id)

    async def _evaluate(
        self,
        row: Deployment,
        view: WorldView,
        bar_ts: datetime,
        started: datetime,
        *,
        manual: bool,
        wait: bool,
    ) -> _Outcome | None:
        """Decide on a bar and place the orders. ``None``: nothing was decided, because a split was booked on the account
        while its bars and prices were read, and some of them are per old share, others per new one."""
        runner = StrategyRunner(row.spec, row.params or None, symbols=row.symbols or None)
        market = self._sim.market(view)
        splits = await self._splits_on(row.account_id, view)
        bars, instruments, every_day = await self._bars(market, runner, bar_ts)
        day = bar_ts.date()
        if view.is_live:
            missing = await self._missing(row.account_id, market, runner, bars, day)
            if missing and wait:
                raise _NotReady(missing)
            if missing:
                return _Outcome("skipped", {}, [], [missing])
        prepared = await _prepare(runner, bars, every_day)
        index = prepared.index_at_or_before(day)
        if index < 0 or epoch_to_date(int(prepared.ts[index])) != day:
            return _Outcome("skipped", {}, [], [f"No traded symbol has a bar on {day_text(day)}."])

        async with self._db.read_session() as session:
            loaded = await load_state(session, row.account_id, user_id=row.user_id)
            coming: dict[str, Decimal] = {}
            if view.is_live:
                coming = await corporate.dividends_paid_ahead(session, row.account_id, day)
                # The splits that these books carry, and those that still wait on them.
                view = build_view(await session.get_one(World, view.id), self._sim.market_data, view.now)
        # Scheduled runs are idempotent per bar and symbol (a decision has at most one intent per symbol). A
        # manual run gets order ids of its own.
        key = f"bot-{row.id}-{int(bar_ts.timestamp())}"
        if manual:
            key = f"{key}-m{int(started.timestamp())}"
        # A repeated run takes the decision of the interrupted one again: the orders that one has placed must
        # not count as working, or their reserved funds would shrink the orders that are still missing.
        orders = loaded.state.orders
        loaded.state.orders = {
            number: order for number, order in orders.items() if order.client_order_id != f"{key}-{order.symbol}"
        }
        marks = closing_marks(prepared, index, loaded.state.positions.keys() & prepared.data.keys())
        if view.is_live and (others := loaded.state.positions.keys() - marks.keys()):
            marks |= await self._other_closes(row.account_id, market, sorted(others), day)
        if unknown := loaded.state.positions.keys() - marks.keys():
            latest, made = await self._sim.market(view).marks_and_times(unknown)
            noted = paid_ahead(loaded.account.settings)
            marks |= ex_dividend(view.on_books(row.account_id, latest), loaded.state.positions, noted, made)
        if await self._splits_on(row.account_id, view) != splits:
            return None
        portfolio = portfolio_view(loaded.state, book.valuation(loaded.state, marks))
        if ahead := float(sum(amount for symbol, amount in coming.items() if symbol not in unknown)):
            portfolio = dataclasses.replace(portfolio, equity=portfolio.equity - ahead, cash=portfolio.cash - ahead)
        previous = _continued(row.state, loaded.account, portfolio.equity)
        decision = runner.decide(prepared, index, portfolio, previous or None)

        if not await self._owner_active(row):
            return _Outcome("skipped", {}, [], ["The account of the owner was disabled during the evaluation."])
        lines = [
            f"Bar of {day_text(day)}: equity {portfolio.equity:.2f}, {counted(len(decision.intents), 'order intent')}."
        ]
        lines.extend(decision.notes)
        order_ids: list[int] = []
        rejections: list[dict[str, Any]] = []
        accepted_sell = False
        proceeds = ZERO
        for intent in decision.intents:
            request = to_order_request(
                intent,
                instruments.get(intent.symbol) or InstrumentInfo(intent.symbol),
                loaded.state.settings,
                source="bot",
                source_ref=source_ref(row.id),
            )
            result = await self._submit(row, intent, request, f"{key}-{intent.symbol}", proceeds)
            if isinstance(result, int):
                order_ids.append(result)
                accepted_sell = accepted_sell or intent.side == "sell"
                if request is not None and not view.is_live:
                    # The next bar fills sells before buys, as in a backtest. Live quotes arrive symbol by
                    # symbol: a buy could come up before the sale that pays for it, so it may not count on it.
                    proceeds += expected_proceeds(intent, request)
                lines.append(f"{intent.side} {intent.symbol} ({intent.tag}): order {result}.")
            else:
                rejections.append(result)
                lines.append(f"{intent.side} {intent.symbol} ({intent.tag}): refused. {result['message']}")
        state = _next_state(decision, previous, rejections, accepted_sell) | _funding(loaded.account)
        if state.get("last_rebalance_ts") != decision.state.get("last_rebalance_ts"):
            lines.append("The rebalance could not buy before its sales settle; it is repeated on the next bar.")
        signals = {
            "fired": {symbol: list(rules) for symbol, rules in decision.fired.items()},
            "intents": [intent.to_dict() for intent in decision.intents],
            "rejections": rejections,
            "notes": list(decision.notes),
        }
        return _Outcome("done", signals, order_ids, lines, state)

    async def _submit(
        self,
        row: Deployment,
        intent: OrderIntent,
        request: OrderRequest | None,
        client_order_id: str,
        proceeds: Decimal,
    ) -> int | dict[str, Any]:
        """Submit one intent. Returns the order id, or a description of why there is no working order.
        ``proceeds`` of the sells submitted before it may pay for a buy."""
        described: dict[str, Any] = {"symbol": intent.symbol, "side": intent.side, "tag": intent.tag}
        if request is None:
            too_small = "The amount is too small for the smallest quantity the account may trade."
            return {**described, "reason": "quantity_rounds_to_zero", "message": too_small, "order_id": None}
        request.client_order_id = client_order_id
        try:
            result = await self._sim.orders.submit(
                row.user_id, row.account_id, request, expected_proceeds=proceeds if intent.side == "buy" else ZERO
            )
        except OrderRejected as exc:
            return {**described, "reason": exc.reason, "message": exc.message, "order_id": exc.order_id}
        except AppError as exc:
            return {**described, "reason": exc.code, "message": exc.message, "order_id": None}
        return result.order.id


async def _prepare(runner: StrategyRunner, bars: Mapping[str, BarData], round_the_clock: Collection[str]) -> Prepared:
    """Evaluate the strategy's series in a thread, within a time budget: rules can be slow."""
    deadline = time.monotonic() + _EVALUATION_SECONDS
    try:
        return await asyncio.to_thread(
            runner.prepare, bars, round_the_clock=round_the_clock, should_stop=lambda: time.monotonic() > deadline
        )
    except EvaluationStopped:
        raise AppError(
            f"The rules could not be evaluated within {_EVALUATION_SECONDS:.0f} seconds.", code="strategy_too_slow"
        ) from None


def _funding(account: Account) -> dict[str, Any]:
    """What the state of a strategy was reached with: it is no result of the strategy when these change."""
    return {"resets": account.reset_count, "net_deposits": str(account.net_deposits)}


def _continued(state: Mapping[str, Any], account: Account, equity: float) -> dict[str, Any]:
    """The state of the strategy for its next decision. A reset of the account begins it anew. A deposit or a
    withdrawal scales the highest equity, so that the drawdown stop sees gains and losses only."""
    if state.get("resets", account.reset_count) != account.reset_count:
        return {}
    moved = float(account.net_deposits - Decimal(state.get("net_deposits", account.net_deposits)))
    continued = dict(state)
    if moved and equity > 0 and equity - moved > 0 and continued.get("peak_equity"):
        continued["peak_equity"] *= equity / (equity - moved)
    return continued


def _next_state(
    decision: Decision, previous: Mapping[str, Any], rejections: Sequence[Mapping[str, Any]], accepted_sell: bool
) -> dict[str, Any]:
    """The strategy state to persist.

    In the live world a cash account cannot buy with the proceeds of sales that have not filled yet. When
    a rebalance sold something and one of its buys was refused for lack of funds, the rebalance is not
    marked as done, so the next bar repeats it with the proceeds available.
    """
    state = dict(decision.state)
    starved = any(
        item["tag"] == "rebalance" and item["side"] == "buy" and item["reason"] in _FUNDS_REJECTIONS
        for item in rejections
    )
    if starved and accepted_sell:
        state["last_rebalance_ts"] = previous.get("last_rebalance_ts")
    return state
