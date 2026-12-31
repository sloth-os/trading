"""The clock of replay worlds: step, play, pause, run to a date.

One step is "the next day happens" (``docs/design/03-simulator.md`` §1): under the world's locks the
next session's bars are loaded, every account processes that bar in its own transaction (corporate
actions, matching, financing, margin, expiry, end-of-day snapshot), the cursor moves last, and then the
automations run while the world is ``settling``.

A step is restartable: each account records the bar it has processed (``accounts.last_bar_ts``), so a
step that was interrupted between accounts is completed by the next call without processing anybody
twice. The stepper is the only reader that looks one bar past the world clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import Conflict, ValidationFailed
from app.core.text import day_text
from app.db.models.identity import User
from app.db.models.sim import Account, Position, World
from app.db.models.sim import Order as OrderRow
from app.db.postgres import DatabaseUnavailable
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import OPEN_STATUSES, Bar, Effects
from app.marketdata.api import TradingCalendar
from app.marketdata.mode import MODE_SYNTHETIC
from app.marketdata.private import PriceSource
from app.marketdata.providers.common import SETTLED_AFTER
from app.marketdata.types import CALENDAR_24X7, ActionData, BarData, date_to_epoch, epoch_to_datetime
from app.sim import snapshots
from app.sim.access import deliver_notices, publish_change
from app.sim.automation import AutomationService
from app.sim.corporate import apply_dividends
from app.sim.deps import SimDeps
from app.sim.events import publish_world
from app.sim.mapping import Persisted, load_state, persist
from app.sim.market_view import price_source
from app.sim.price_kind import standstill
from app.sim.worlds import (
    MAX_SPEED,
    MIN_SPEED,
    WorldService,
    WorldView,
    build_view,
    session_close,
    world_competition,
    world_user_ids,
)

__all__ = ["MAX_STEPS_PER_CALL", "ReplayService", "StepResult"]

log = logging.getLogger(__name__)

MAX_STEPS_PER_CALL: Final = 260
#: Calendar days of bars loaded before the step's session, to find each symbol's previous close.
_LOOKBACK_DAYS: Final = 30
_RUN_TO_KEY: Final = "run_to"
#: Automation claims of the bar at the cursor, until their runners are done.
_UNSETTLED_KEY: Final = "unsettled"
_OPEN_VALUES: Final = tuple(status.value for status in OPEN_STATUSES)


@dataclass(frozen=True, slots=True)
class StepResult:
    world: WorldView
    #: Sessions completed by this call.
    steps: int
    #: The world reached its end date.
    finished: bool
    #: The world reached the last completed session of the real market; it can continue later.
    at_present: bool


@dataclass(slots=True)
class _Plan:
    world_id: int
    calendar: TradingCalendar
    cursor_day: date
    next_day: date
    #: Fills at the open are stamped ``open_ts``; the session's close is the world's new present.
    open_ts: datetime
    close_ts: datetime
    #: Calendar days of financing booked at this close (up to the following session).
    carry_days: int
    prices: PriceSource
    #: Its prices come from the market, not from the generator.
    real: bool = False
    #: The world exists for a competition or, hidden, for a trial (it has no owner): once its last session is over
    #: there is nothing left to decide.
    competition: bool = False
    hidden: bool = False
    account_ids: list[int] = field(default_factory=list)
    symbols: set[str] = field(default_factory=set)
    held_symbols: set[str] = field(default_factory=set)
    last_step: bool = False

    @property
    def bar_key(self) -> datetime:
        return day_start(self.next_day)


@dataclass(slots=True)
class _MarketStep:
    """The market data of one step, loaded before any account is touched."""

    bars: dict[str, Bar] = field(default_factory=dict)
    previous_closes: dict[str, Decimal] = field(default_factory=dict)
    closes: dict[str, Decimal] = field(default_factory=dict)
    dividends: dict[str, list[ActionData]] = field(default_factory=dict)
    #: Symbols whose own exchange is closed on this date (stocks on a weekend of a round-the-clock world).
    closed: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class _Outcome:
    advanced: bool
    finished: bool = False
    at_present: bool = False


def _split_series(series: BarData, key: int) -> tuple[Bar | None, float | None]:
    """The bar keyed ``key`` (if the instrument traded that session) and the close before it."""
    if series.is_empty:
        return None, None
    last = len(series) - 1
    if int(series.ts[last]) != key:
        return None, float(series.close[last])
    bar = Bar(
        ts=epoch_to_datetime(key),
        open=float(series.open[last]),
        high=float(series.high[last]),
        low=float(series.low[last]),
        close=float(series.close[last]),
        volume=float(series.volume[last]),
    )
    return bar, (float(series.close[last - 1]) if last > 0 else None)


class ReplayService:
    def __init__(self, deps: SimDeps, worlds: WorldService, automation: AutomationService) -> None:
        self._deps = deps
        self._worlds = worlds
        self._automation = automation
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._wake: dict[int, asyncio.Event] = {}
        self._respawn: set[int] = set()
        #: Called with the world of a competition after each of its steps, automations included.
        self.on_competition_step: Callable[[int], Awaitable[None]] | None = None
        #: Told the world after each step of a world that people see. Returns at once; its work goes on by itself.
        self.after_step: Callable[[int], None] | None = None

    # ------------------------------------------------------------------ public controls

    async def step(self, user_id: int | None, world_id: int, n: int = 1) -> StepResult:
        """Advance a paused replay world by up to ``n`` sessions (owner only; ``None`` = the system).

        Returns after the automations of the last step have settled. Stops early at the world's end
        date or at the last session of the real market whose prices are known.
        """
        if not 1 <= n <= MAX_STEPS_PER_CALL:
            raise ValidationFailed(f"n must be between 1 and {MAX_STEPS_PER_CALL}.", code="invalid_steps")
        await self._controlled(user_id, world_id, must_be_paused=True)
        steps = 0
        outcome = _Outcome(advanced=False)
        for _ in range(n):
            outcome = await self._advance(world_id)
            if not outcome.advanced:
                break
            steps += 1
        view = await self._worlds.view(None, world_id)
        return StepResult(world=view, steps=steps, finished=view.finished, at_present=outcome.at_present)

    async def play(self, user_id: int | None, world_id: int, *, speed: float | None = None) -> WorldView:
        """Start auto-play: one step every ``1 / speed`` seconds until paused, finished or at present."""
        if speed is not None and not MIN_SPEED <= speed <= MAX_SPEED:
            raise ValidationFailed(
                f"Speed must be between {MIN_SPEED} and {MAX_SPEED} bars per second.", code="invalid_speed"
            )
        return await self._set_running(user_id, world_id, speed=speed, target=None)

    async def run_to(self, user_id: int | None, world_id: int, target: date) -> WorldView:
        """Advance as fast as possible through every session up to and including ``target``, then pause.

        On a day without a session the last one before it is the end. Runs in the background; :meth:`wait` returns
        when it is done.
        """
        return await self._set_running(user_id, world_id, speed=None, target=target)

    async def pause(self, user_id: int | None, world_id: int) -> WorldView:
        """Stop auto-play. The step in flight completes (including settling) before this returns."""
        deps = self._deps
        async with deps.db.write_session() as session:
            world = await self._worlds.authorize(session, user_id, world_id, control=True)
            changed = world.status == "running"
            if changed:
                world.status = "paused"
            world.settings = {key: value for key, value in world.settings.items() if key != _RUN_TO_KEY}
            users = await world_user_ids(session, world)
        if changed:
            publish_world(deps, world, users)
        event = self._wake.get(world_id)
        if event is not None:
            event.set()
        await self.wait(world_id)
        return await self._worlds.view(None, world_id)

    async def wait(self, world_id: int) -> None:
        """Wait until the auto-play task of a world has ended (returns at once when none is running)."""
        task = self._tasks.get(world_id)
        if task is not None and task is not asyncio.current_task():
            await asyncio.shield(asyncio.wait({task}))

    def is_playing(self, world_id: int) -> bool:
        return world_id in self._tasks

    async def start(self) -> None:
        """After a restart: clear phases left over from an interrupted step."""
        async with self._deps.db.write_session() as session:
            await session.execute(update(World).where(World.phase != "idle").values(phase="idle"))

    async def resume(self) -> None:
        """After a restart, once every automation runner is registered: go on playing the running worlds."""
        async with self._deps.db.read_session() as session:
            running = list(
                await session.scalars(select(World.id).where(World.kind == "replay", World.status == "running"))
            )
        for world_id in running:
            self._spawn(world_id)

    async def stop(self) -> None:
        """Cancel every auto-play task. Running worlds keep their status and resume at the next start."""
        self._respawn.clear()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        self._wake.clear()

    # ------------------------------------------------------------------ auto-play

    async def _controlled(self, user_id: int | None, world_id: int, *, must_be_paused: bool = False) -> World:
        async with self._deps.db.read_session() as session:
            world = await self._worlds.authorize(session, user_id, world_id, control=True)
        if world.status == "finished":
            raise Conflict("This world has finished.", code="world_finished")
        if must_be_paused and (world.status == "running" or world_id in self._tasks):
            raise Conflict("Pause the world before stepping it manually.", code="world_running")
        return world

    def _next_day(self, world: World, cursor: datetime) -> date:
        """The session after the one at which the clock stands."""
        return self._deps.market_data.calendar(world.calendar).next_session(ensure_utc(cursor).date())

    async def _check_kind(self, world_id: int) -> None:
        """A world with an account that stands still does not move: the account could not follow."""
        async with self._deps.db.read_session() as session:
            kinds = set(
                await session.scalars(
                    select(Account.price_kind)
                    .where(Account.world_id == world_id, Account.status == "active", Account.price_kind.is_not(None))
                    .distinct()
                )
            )
        if not kinds:
            return
        mode = await self._deps.market_data.ready()
        for kind in sorted(filter(None, kinds)):
            still = standstill(kind, mode)
            if still is not None:
                raise still.refusal()

    async def _set_running(
        self, user_id: int | None, world_id: int, *, speed: float | None, target: date | None
    ) -> WorldView:
        deps = self._deps
        await self._controlled(user_id, world_id)
        await self._check_kind(world_id)
        async with deps.db.write_session() as session:
            world = await self._worlds.authorize(session, user_id, world_id, control=True)
            if world.status == "finished":
                raise Conflict("This world has finished.", code="world_finished")
            if world.cursor_ts is None:
                raise RuntimeError(f"replay world {world_id} has no cursor")
            settings = {key: value for key, value in world.settings.items() if key != _RUN_TO_KEY}
            if target is not None:
                next_day = self._next_day(world, world.cursor_ts)
                if target < next_day:
                    raise ValidationFailed(
                        f"The next session is on {day_text(next_day)}. Choose that day or a later one.",
                        code="invalid_date",
                    )
                settings[_RUN_TO_KEY] = target.isoformat()
            world.settings = settings
            if speed is not None:
                world.speed = speed
            world.status = "running"
            users = await world_user_ids(session, world)
            competition = await world_competition(session, world)
        publish_world(deps, world, users)
        self._spawn(world_id)
        return build_view(world, deps.market_data, deps.clock(), competition=competition)

    def _spawn(self, world_id: int) -> None:
        """Make sure an auto-play task serves the world."""
        if world_id in self._tasks:
            # The task may be about to end; it is started again in that case (see ``_forget``).
            self._respawn.add(world_id)
            wake = self._wake.get(world_id)
            if wake is not None:
                wake.set()
            return
        self._wake[world_id] = asyncio.Event()
        task = asyncio.create_task(self._autoplay(world_id), name=f"sim-replay-{world_id}")
        self._tasks[world_id] = task
        task.add_done_callback(lambda done: self._forget(world_id, done))

    def _forget(self, world_id: int, task: asyncio.Task[None]) -> None:
        if self._tasks.get(world_id) is task:
            del self._tasks[world_id]
            self._wake.pop(world_id, None)
            if world_id in self._respawn:
                self._respawn.discard(world_id)
                self._spawn(world_id)  # ends at once unless the world is running again

    async def _stop_playing(self, world_id: int, target: str | None) -> None:
        """Auto-play ends on its own: back to ``paused`` unless the world finished meanwhile or its owner
        has just given it another ``target`` (``None`` = play on), which the next task serves."""
        deps = self._deps
        async with deps.db.write_session() as session:
            world = await session.get(World, world_id)
            if world is None or world.settings.get(_RUN_TO_KEY) != target:
                return
            if world.status == "running":
                world.status = "paused"
            world.settings = {key: value for key, value in world.settings.items() if key != _RUN_TO_KEY}
            users = await world_user_ids(session, world)
        publish_world(deps, world, users)

    async def _autoplay(self, world_id: int) -> None:
        """Play until there is a reason to stop. A database that is away is none: the world stays ``running`` in it."""
        await self._deps.db.persistently(lambda: self._play(world_id))

    async def _play(self, world_id: int) -> None:
        loop = asyncio.get_running_loop()
        wake = self._wake[world_id]
        target: str | None = None
        try:
            while True:
                wake.clear()
                self._respawn.discard(world_id)  # requests made up to here are seen by the read below
                async with self._deps.db.read_session() as session:
                    world = await session.get(World, world_id)
                    if world is None or world.status != "running" or world.cursor_ts is None:
                        return
                    owner_status = await session.scalar(select(User.status).where(User.id == world.owner_user_id))
                if owner_status not in (None, "active"):  # disabled: the world waits for its owner
                    break
                target = world.settings.get(_RUN_TO_KEY)
                if target is not None and self._next_day(world, world.cursor_ts) > date.fromisoformat(target):
                    break
                started = loop.time()
                outcome = await self._advance(world_id)
                if not outcome.advanced:
                    if outcome.finished:
                        return
                    break
                if target is None:
                    delay = 1.0 / max(world.speed, MIN_SPEED) - (loop.time() - started)
                    if delay > 0:
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(wake.wait(), timeout=delay)
                else:
                    await asyncio.sleep(0)
            await self._stop_playing(world_id, target)
        except asyncio.CancelledError:
            raise
        except DatabaseUnavailable as exc:
            log.warning("auto-play of world %s waits for the database: %s", world_id, exc)
            raise
        except Conflict as exc:  # the world cannot move for the moment
            log.info("auto-play of world %s stopped: %s", world_id, exc.message)
            await self._stop_playing(world_id, target)
        except Exception:
            log.exception("auto-play of world %s stopped after an error", world_id)
            await self._stop_playing(world_id, target)

    # ------------------------------------------------------------------ one step

    async def _advance(self, world_id: int) -> _Outcome:
        """Complete the next session of a replay world."""
        deps = self._deps
        async with deps.guard.step(world_id):
            await self._check_kind(world_id)
            await self._complete_automations(world_id)
            async with deps.guard.clock(world_id):
                plan, outcome = await self._plan(world_id)
                if plan is None:
                    return outcome
                market = await self._load_market(plan)
                missing = plan.symbols - market.bars.keys() - market.closed
                if missing and plan.real and await deps.market_data.awaited_bars(missing, plan.next_day):
                    return _Outcome(advanced=False, at_present=True)
                changed: list[Persisted] = []
                try:
                    await self._set_phase(world_id, "stepping")
                    for account_id in plan.account_ids:
                        async with deps.guard.account(account_id):
                            persisted = await self._process_account(account_id, plan, market)
                        if persisted is not None:
                            changed.append(persisted)
                            await deliver_notices(deps, persisted)
                    world, users = await self._move_cursor(plan)
                except BaseException:  # a cancelled step must not leave the world "stepping" either
                    # The cursor has not moved: the next call repeats the step for the accounts that
                    # did not get to process this bar.
                    self._publish(changed)
                    await self._set_phase(world_id, "idle")
                    raise
                # Whoever reads after these events finds the fills of the session together with its prices.
                self._publish(changed)
                publish_world(deps, world, users)
            await self._complete_automations(world_id)
            if plan.competition and self.on_competition_step is not None:
                await self.on_competition_step(world_id)
            if not plan.hidden and self.after_step is not None:
                self.after_step(world_id)
            return _Outcome(advanced=True, finished=plan.last_step)

    def _publish(self, changed: Iterable[Persisted]) -> None:
        for persisted in changed:
            publish_change(self._deps, persisted)

    async def _complete_automations(self, world_id: int) -> None:
        """Run the automations of the bar at the cursor that have not finished yet.

        The claims are stored together with the cursor and removed when the runners are done. When the
        process ends in between, the next step first completes the bar, so no automation misses it; the
        runners skip what they have evaluated already.
        """
        deps = self._deps
        try:
            async with deps.db.read_session() as session:
                world = await self._world(session, world_id)
                unsettled = world.settings.get(_UNSETTLED_KEY)
                if unsettled is None or world.cursor_ts is None:
                    return
                claims: dict[str, list[int]] = {}
                for kind, account_ids in (await self._automation.claims_in(session, world_id)).items():
                    if still_held := [item for item in account_ids if item in unsettled.get(kind, ())]:
                        claims[kind] = still_held
                view = build_view(world, deps.market_data, deps.clock())
                bar_key = ensure_utc(world.cursor_ts)
            if world.phase != "settling":  # resumed after an interruption
                await self._set_phase(world_id, "settling", announce_change=True)
            await self._automation.run_bar(view, bar_key, claims)
        except BaseException:
            await self._set_phase(world_id, "idle", announce_change=True)
            raise
        await self._set_phase(world_id, "idle", announce_change=True, settled=True)

    async def _finish(self, world_id: int) -> None:
        deps = self._deps
        async with deps.db.write_session() as session:
            world = await self._world(session, world_id)
            world.status = "finished"
            world.settings = {key: value for key, value in world.settings.items() if key != _RUN_TO_KEY}
            users = await world_user_ids(session, world)
        publish_world(deps, world, users)

    async def _plan(self, world_id: int) -> tuple[_Plan | None, _Outcome]:
        """What the next step has to do, or why there is none."""
        deps = self._deps
        async with deps.db.read_session() as session:
            world = await session.get(World, world_id)
            if world is None or world.kind != "replay" or world.cursor_ts is None:
                raise Conflict("Only replay worlds can be stepped.", code="not_a_replay_world")
            if world.status == "finished":
                return None, _Outcome(advanced=False, finished=True)
            calendar = deps.market_data.calendar(world.calendar)
            cursor_day = ensure_utc(world.cursor_ts).date()
            next_day = calendar.next_session(cursor_day)
            end_day = None if world.end_ts is None else ensure_utc(world.end_ts).date()
            if end_day is None or next_day <= end_day:
                now = deps.clock()
                view = build_view(world, deps.market_data, now)
                real = not view.synthetic_only and deps.market_data.mode != MODE_SYNTHETIC
                # Real closing prices are known some time after the bell, generated ones and those of a UTC day at once.
                delay = SETTLED_AFTER if real and world.calendar != CALENDAR_24X7 else timedelta(0)
                last = calendar.last_completed_session(now - delay)
                if last is None or next_day > last:
                    return None, _Outcome(advanced=False, at_present=True)
                prices = price_source(deps.market_data, view)
                plan = await self._build_plan(session, world_id, calendar, cursor_day, next_day, end_day, prices)
                plan.real = real
                plan.hidden = world.trial_id is not None
                plan.competition = world.owner_user_id is None and not plan.hidden
                return plan, _Outcome(advanced=True)
        await self._finish(world_id)
        return None, _Outcome(advanced=False, finished=True)

    @staticmethod
    async def _build_plan(
        session: AsyncSession,
        world_id: int,
        calendar: TradingCalendar,
        cursor_day: date,
        next_day: date,
        end_day: date | None,
        prices: PriceSource,
    ) -> _Plan:
        session_info = calendar.session(next_day)
        if session_info is None:
            raise RuntimeError(f"{next_day} is not a session of calendar {calendar.name}")
        following = calendar.next_session(next_day)
        plan = _Plan(
            world_id=world_id,
            calendar=calendar,
            cursor_day=cursor_day,
            next_day=next_day,
            open_ts=session_info.open,
            close_ts=session_close(calendar, next_day),
            carry_days=(following - next_day).days,
            prices=prices,
            last_step=end_day is not None and following > end_day,
        )
        plan.account_ids = list(
            await session.scalars(
                select(Account.id)
                .where(
                    Account.world_id == world_id,
                    Account.status == "active",
                    or_(Account.last_bar_ts.is_(None), Account.last_bar_ts < plan.bar_key),
                )
                .order_by(Account.id)
            )
        )
        if plan.account_ids:
            plan.held_symbols = set(
                await session.scalars(
                    select(Position.symbol).where(Position.account_id.in_(plan.account_ids)).distinct()
                )
            )
            working = await session.scalars(
                select(OrderRow.symbol)
                .where(OrderRow.account_id.in_(plan.account_ids), OrderRow.status.in_(_OPEN_VALUES))
                .distinct()
            )
            plan.symbols = plan.held_symbols | set(working)
        return plan

    async def _load_market(self, plan: _Plan) -> _MarketStep:
        """Bars of the step's session and dividends going ex on it, for every symbol in play."""
        market = _MarketStep()
        if not plan.symbols:
            return market
        md = self._deps.market_data
        series = await plan.prices.bars_many(
            sorted(plan.symbols), start=plan.next_day - timedelta(days=_LOOKBACK_DAYS), end=plan.next_day
        )
        key = date_to_epoch(plan.next_day)
        for symbol, bars in series.items():
            bar, previous = _split_series(bars, key)
            previous_price = to_price(previous)
            if previous_price is not None:
                market.previous_closes[symbol] = previous_price
            if bar is not None:
                market.bars[symbol] = bar
                close = to_price(bar.close)
                if close is not None:
                    market.closes[symbol] = close
        held = sorted(plan.held_symbols)
        for symbol in held:
            if symbol not in market.previous_closes:  # it stopped trading long ago: valued at its last close
                older = await plan.prices.bars(symbol, end=plan.cursor_day, limit=1)
                last_price = None if older.is_empty else to_price(float(older.close[-1]))
                if last_price is not None:
                    market.previous_closes[symbol] = last_price
        market.closed = {
            instrument.symbol
            for instrument in (await md.resolve_many(sorted(plan.symbols))).values()
            if not md.calendar_for(instrument).is_session(plan.next_day)
        }
        first_ex = plan.cursor_day + timedelta(days=1)
        actions = await asyncio.gather(
            *(plan.prices.actions(symbol, start=first_ex, end=plan.next_day, kinds=("dividend",)) for symbol in held)
        )
        market.dividends = {symbol: found for symbol, found in zip(held, actions, strict=True) if found}
        return market

    async def _process_account(self, account_id: int, plan: _Plan, market: _MarketStep) -> Persisted | None:
        """One account's share of the step, in one transaction. Skips accounts that already did it."""
        async with self._deps.db.write_session() as session:
            loaded = await load_state(session, account_id)
            account = loaded.account
            if not loaded.active or (account.last_bar_ts is not None and account.last_bar_ts >= plan.bar_key):
                return None
            state = loaded.state
            effects = Effects()
            apply_dividends(
                loaded, market.dividends, after=plan.cursor_day, upto=plan.next_day, ts=plan.open_ts, effects=effects
            )
            bars = {symbol: market.bars[symbol] for symbol in loaded.symbols() if symbol in market.bars}
            book.process_bar(
                state, loaded.instruments, bars, market.previous_closes, plan.open_ts, plan.close_ts, effects
            )
            marks: Mapping[str, Decimal] = {**market.previous_closes, **market.closes}
            book.accrue_financing(state, marks, plan.carry_days, plan.close_ts, effects)
            book.evaluate_margin(state, loaded.instruments, marks, plan.close_ts, effects, liquidate=True)
            book.end_of_bar(state, plan.close_ts, effects, closed=market.closed)
            persisted = await persist(session, loaded, effects)
            account.last_bar_ts = plan.bar_key
            loaded.remember_prices(marks)
            await snapshots.write_snapshot(session, account, book.valuation(state, marks), plan.close_ts)
        return persisted

    async def _move_cursor(self, plan: _Plan) -> tuple[World, set[int]]:
        """The step's last write: the cursor and the automations that have to run on the bar. Returns the world and
        the users to tell about it."""
        deps = self._deps
        async with deps.db.write_session() as session:
            world = await self._world(session, plan.world_id)
            claims = await self._automation.claims_in(session, plan.world_id)
            world.cursor_ts = plan.bar_key
            world.last_advanced_at = deps.clock()
            # No order is accepted, or can be filled, after the last session of a competition or a trial.
            over = plan.last_step and (plan.competition or plan.hidden)
            if self._automation.has_work(claims) and not over:
                world.phase = "settling"
                world.settings = {**world.settings, _UNSETTLED_KEY: claims}
            else:
                world.phase = "idle"
            if plan.last_step:
                world.status = "finished"
                world.settings = {key: value for key, value in world.settings.items() if key != _RUN_TO_KEY}
            return world, await world_user_ids(session, world)

    @staticmethod
    async def _world(session: AsyncSession, world_id: int) -> World:
        world = await session.get(World, world_id)
        if world is None:
            raise Conflict("The world was deleted.", code="world_not_found")
        return world

    async def _set_phase(
        self, world_id: int, phase: str, *, announce_change: bool = False, settled: bool = False
    ) -> None:
        deps = self._deps
        async with deps.db.write_session() as session:
            world = await self._world(session, world_id)
            world.phase = phase
            if settled:
                world.settings = {key: value for key, value in world.settings.items() if key != _UNSETTLED_KEY}
            users = await world_user_ids(session, world) if announce_change else set()
        if announce_change:
            publish_world(deps, world, users)
