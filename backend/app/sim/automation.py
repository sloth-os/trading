"""Automation hooks: strategy bots and LLM agents trading an account.

Other packages register a *runner* per automation kind. After every completed bar of a replay world, and
in the live world after every session close and after every UTC day (the bar of round-the-clock
instruments), each runner is called once with the accounts of that world its kind has claimed. At most one automation may hold an account; the claim is stored on the account, so
it survives restarts.

A ``sync`` runner is awaited inline (strategy bots: the world waits for them). ``async`` runners run
concurrently under a timeout while a replay world is ``settling`` (LLM agents). Orders they submit queue
for the next bar or quote like anybody else's. A runner must not move the clock of the world it is
called for.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.db.models.identity import User
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, World
from app.db.postgres import DatabaseUnavailable
from app.engine import book
from app.engine.types import Effects
from app.sim.access import account_row, announce, mutation
from app.sim.competition_rules import automation_allowed, automation_refused, ended_live_accounts, has_ended
from app.sim.deps import SimDeps
from app.sim.events import account_event
from app.sim.hidden import is_hidden_account
from app.sim.mapping import AUTOMATION_KEY, AutomationClaim, automation_claim, load_state, persist
from app.sim.price_kind import standstill, trades_at
from app.sim.worlds import WorldView, build_view

__all__ = ["AUTOMATION_SOURCES", "AutomationContext", "AutomationRunner", "AutomationService"]

log = logging.getLogger(__name__)

#: Order sources that mark an order as placed by an automation.
AUTOMATION_SOURCES: Final = frozenset({"bot", "agent"})
_MAX_KIND = 32
_MAX_REF = 64


@dataclass(frozen=True, slots=True)
class AutomationContext:
    #: The world right after the bar completed (``world.now`` is that bar's close).
    world: WorldView
    #: Key of the completed bar: its session date at 00:00 UTC.
    bar_ts: datetime
    #: Active accounts of this world claimed by the runner's kind, ascending.
    account_ids: tuple[int, ...]
    #: Live world: the bar is a UTC day of the round-the-clock instruments, not a session of the world's calendar.
    round_the_clock: bool = False


class AutomationRunner(Protocol):
    @property
    def mode(self) -> Literal["sync", "async"]: ...

    async def on_bar(self, ctx: AutomationContext) -> None: ...


@dataclass(frozen=True, slots=True)
class _Registration:
    kind: str
    runner: AutomationRunner
    timeout_seconds: float
    #: ``await stop(user_id, ref_id)`` ends the automation for good and releases its account.
    stop: Callable[[int, str], Awaitable[object]] | None


class AutomationService:
    def __init__(
        self, deps: SimDeps, *, sync_timeout_seconds: float = 60.0, async_timeout_seconds: float = 180.0
    ) -> None:
        self._deps = deps
        self._runners: dict[str, _Registration] = {}
        self._sync_timeout = sync_timeout_seconds
        self._async_timeout = async_timeout_seconds

    # ------------------------------------------------------------------ registry

    def register(
        self,
        kind: str,
        runner: AutomationRunner,
        *,
        timeout_seconds: float | None = None,
        stop: Callable[[int, str], Awaitable[object]] | None = None,
    ) -> None:
        """Register the runner of an automation kind (for example ``bot`` or ``agent``).

        ``timeout_seconds`` bounds one ``on_bar`` call; the default depends on the runner's mode. ``stop`` is
        called with the owner and the reference of a claim when the account stops trading (see :meth:`stop_on`).
        """
        if not kind or len(kind) > _MAX_KIND:
            raise ValueError("an automation kind needs 1 to 32 characters")
        if kind in self._runners:
            raise ValueError(f"automation kind {kind!r} is already registered")
        if runner.mode not in ("sync", "async"):
            raise ValueError("an automation runner's mode is 'sync' or 'async'")
        default = self._sync_timeout if runner.mode == "sync" else self._async_timeout
        self._runners[kind] = _Registration(kind, runner, timeout_seconds or default, stop)

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._runners)

    # ------------------------------------------------------------------ claims

    async def claim(
        self, account_id: int, kind: str, ref_id: str | int, *, user_id: int | None = None
    ) -> AutomationClaim:
        """Reserve the account for one automation.

        Idempotent for the same ``(kind, ref_id)``; raises ``Conflict(code="automation_active")`` when
        another automation holds the account. With ``user_id`` the account must belong to that user.
        """
        wanted = AutomationClaim(kind=kind, ref_id=str(ref_id))
        if not kind or len(kind) > _MAX_KIND or len(wanted.ref_id) > _MAX_REF:
            raise ValueError("invalid automation claim")
        deps = self._deps
        async with deps.guard.account(account_id), deps.db.write_session() as session:
            account = await account_row(session, user_id, account_id)
            if account.status != "active":
                raise Conflict("The account is closed.", code="account_closed")
            current = automation_claim(account.settings)
            if current == wanted:
                return wanted
            still = standstill(account.price_kind, deps.market_data.mode)
            if still is not None:
                raise still.refusal()
            if account.competition_id is not None:
                games = await session.execute(
                    select(Competition, World)
                    .join(World, World.id == Competition.world_id)
                    .where(Competition.id == account.competition_id)
                )
                for competition, world in games:
                    if not automation_allowed(competition, kind):
                        raise automation_refused()
                    if has_ended(competition, build_view(world, deps.market_data, deps.clock())):
                        raise Conflict("The competition has ended.", code="competition_ended")
            if current is not None:
                raise Conflict(
                    "Another automation is active on this account.",
                    code="automation_active",
                    details={"kind": current.kind, "ref_id": current.ref_id},
                )
            account.settings = {**account.settings, AUTOMATION_KEY: {"kind": wanted.kind, "ref_id": wanted.ref_id}}
            account.version += 1
            owner = account.user_id
        if not is_hidden_account(account_id):
            deps.bus.publish(account_event(owner, account_id))
        return wanted

    async def release(self, account_id: int, kind: str, ref_id: str | int) -> bool:
        """Give the account back. Returns False when this automation did not hold it."""
        deps = self._deps
        async with deps.guard.account(account_id), deps.db.write_session() as session:
            account = await session.get(Account, account_id)
            if account is None or automation_claim(account.settings) != AutomationClaim(kind, str(ref_id)):
                return False
            account.settings = {key: value for key, value in account.settings.items() if key != AUTOMATION_KEY}
            account.version += 1
            owner = account.user_id
        if not is_hidden_account(account_id):
            deps.bus.publish(account_event(owner, account_id))
        return True

    async def stop_on(self, account_id: int) -> None:
        """End the automation that holds the account, if any: the account is about to stop trading for good.

        Takes the locks of the automation, so the caller must not hold those of the account or its world's clock.
        """
        async with self._deps.db.read_session() as session:
            account = await session.get(Account, account_id)
        claim = None if account is None else automation_claim(account.settings)
        if account is None or claim is None:
            return
        registration = self._runners.get(claim.kind)
        if registration is not None and registration.stop is not None:
            with contextlib.suppress(NotFound):  # deleted meanwhile
                await registration.stop(account.user_id, claim.ref_id)
        await self.release(account_id, claim.kind, claim.ref_id)

    async def holder(self, account_id: int, *, user_id: int | None = None) -> AutomationClaim | None:
        async with self._deps.db.read_session() as session:
            return automation_claim((await account_row(session, user_id, account_id)).settings)

    async def cancel_automation_orders(
        self, account_id: int, *, user_id: int | None = None, source_ref: str | None = None
    ) -> int:
        """Cancel the open orders an automation placed on the account (optionally only those of one
        ``source_ref``). Returns the number of orders cancelled, bracket legs included."""
        deps = self._deps
        async with (
            mutation(deps, user_id, account_id, while_still=True) as context,
            deps.db.write_session() as session,
        ):
            loaded = await load_state(session, account_id, user_id=user_id)
            effects = Effects()
            for order in list(loaded.state.orders.values()):
                if order.source not in AUTOMATION_SOURCES or not order.is_open:
                    continue
                if source_ref is not None and order.source_ref != source_ref:
                    continue
                book.cancel_order(loaded.state, order.id, context.world.now, effects, reason="automation_stopped")
            persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        return len(persisted.orders)

    # ------------------------------------------------------------------ running

    async def claims_in(self, session: AsyncSession, world_id: int) -> dict[str, list[int]]:
        """Active accounts of a world by the automation kind that holds them. Nothing runs for disabled users and on
        accounts that stand still."""
        rows = await session.execute(
            select(Account.id, Account.settings)
            .join(User, User.id == Account.user_id)
            .where(
                Account.world_id == world_id,
                Account.status == "active",
                User.status == "active",
                trades_at(self._deps.market_data.mode),
            )
            .order_by(Account.id)
        )
        ended = await ended_live_accounts(session, self._deps.clock()) if world_id == LIVE_WORLD_ID else {}
        claims: dict[str, list[int]] = {}
        for account_id, settings in rows:
            claim = automation_claim(settings)
            if claim is not None and account_id not in ended:
                claims.setdefault(claim.kind, []).append(account_id)
        return claims

    def has_work(self, claims: dict[str, list[int]]) -> bool:
        return any(kind in self._runners for kind in claims)

    async def _call(self, registration: _Registration, ctx: AutomationContext) -> None:
        """One runner call. A failing or slow automation never stops the world; without a database the bar is not done."""
        try:
            await asyncio.wait_for(registration.runner.on_bar(ctx), timeout=registration.timeout_seconds)
        except TimeoutError:
            log.warning(
                "automation %s timed out after %.0f s in world %s",
                registration.kind,
                registration.timeout_seconds,
                ctx.world.id,
            )
        except DatabaseUnavailable:
            raise
        except Exception:
            log.exception("automation %s failed in world %s", registration.kind, ctx.world.id)

    async def run_bar(
        self,
        view: WorldView,
        bar_ts: datetime,
        claims: dict[str, list[int]] | None = None,
        *,
        round_the_clock: bool = False,
    ) -> None:
        """Call every registered runner that has claimed accounts in ``view``'s world, once.

        Sync runners first, one after the other in registration order; then the async runners
        together. Returns when all of them have finished or timed out. After a :class:`DatabaseUnavailable`
        the bar has to be repeated: runners skip what they have done.
        """
        if claims is None:
            async with self._deps.db.read_session() as session:
                claims = await self.claims_in(session, view.id)
        pending: list[tuple[_Registration, AutomationContext]] = [
            (registration, AutomationContext(view, bar_ts, tuple(claims[kind]), round_the_clock))
            for kind, registration in self._runners.items()
            if claims.get(kind)
        ]
        for registration, ctx in pending:
            if registration.runner.mode == "sync":
                await self._call(registration, ctx)
        background = [
            self._call(registration, ctx) for registration, ctx in pending if registration.runner.mode == "async"
        ]
        if background:
            for failure in await asyncio.gather(*background, return_exceptions=True):
                if failure is not None:
                    raise failure
