"""The kind of the prices an account trades at, and what keeps it.

A real symbol such as AAPL has a real price in ``live`` mode and an invented one in ``synthetic`` mode. An account is
bound to one of these kinds (``accounts.price_kind``) by the first order for a real symbol that it has accepted; a
reset sets it free again. Generated instruments (``SYN-…``) cost the same in every mode and bind nobody.

An account whose kind differs from that of the mode in effect *stands still* (:func:`standstill`): no order, fill,
snapshot, automation or ranking, and it is shown at the prices of its latest snapshot. When the kinds agree again it
goes on, and the live cycle closes the sessions in between.

:class:`PriceKinds` lets the accounts take part in the decision of ``auto`` (:func:`app.marketdata.mode.decide`).
Binding an account and changing the mode exclude each other: both hold the row of the live world.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import ColumnElement, Select, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict
from app.core.events import Event
from app.db.models.market import Instrument, QuoteSnapshot
from app.db.models.sim import LIVE_WORLD_ID, Account, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine.types import OPEN_STATUSES
from app.marketdata.api import ModeControl
from app.marketdata.mode import (
    GENERATED,
    MIXED,
    MODE_AUTO,
    MODE_HYBRID,
    MODE_LIVE,
    MODE_SYNTHETIC,
    REAL,
    Decision,
    KindsInUse,
    decide,
    kind_of_mode,
)
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.types import MODE_CONNECTING
from app.sim.deps import SimDeps
from app.sim.hidden import hidden_accounts

__all__ = [
    "MODE_EVENT",
    "PriceKinds",
    "PriceStatus",
    "Standstill",
    "bind",
    "competition_kind",
    "held_kinds",
    "keep_kind",
    "standstill",
    "trades_at",
]

log = logging.getLogger(__name__)

#: Broadcast when the market data mode has changed: whatever shows prices is to be read again.
MODE_EVENT: Final = "market_mode"
#: Entries of the live world's settings.
_CHOSEN_KEY: Final = "real_prices_chosen"
_OFFERED_KEY: Final = "real_prices_offered"
_HELD_KEY: Final = "held_kinds"
_MODE_KEY: Final = "market_mode"
_OPEN_VALUES: Final = tuple(status.value for status in OPEN_STATUSES)
_NAMES: Final = {REAL: "real prices", GENERATED: "generated prices", MIXED: "a mix of real and generated prices"}


@dataclass(frozen=True, slots=True)
class Standstill:
    """Why an account stands still."""

    #: The kind of its prices, and the one that the server has at present.
    kind: str
    current: str
    #: The time of the prices it is shown at; ``None`` when it was never valued.
    as_of: datetime | None = None

    @property
    def message(self) -> str:
        return (
            f"This account trades at {_NAMES[self.kind]}, but the server runs on {_NAMES[self.current]} now. "
            "It stands still until they are of the same kind again."
        )

    def refusal(self) -> Conflict:
        return Conflict(
            self.message, code="price_kind_mismatch", details={"price_kind": self.kind, "current": self.current}
        )


def standstill(kind: str | None, mode: str) -> Standstill | None:
    """Whether an account of ``kind`` stands still in ``mode``. While the mode is not decided yet, a bound account
    has no prices of its kind either; callers that can wait ask for the mode with ``MarketData.ready``."""
    if kind is None or mode == MODE_CONNECTING:
        return None
    current = kind_of_mode(mode)
    return None if kind == current else Standstill(kind, current)


def trades_at(mode: str) -> ColumnElement[bool]:
    """The condition for accounts that do not stand still in ``mode``."""
    if mode == MODE_CONNECTING:
        return Account.price_kind.is_(None)
    return or_(Account.price_kind.is_(None), Account.price_kind == kind_of_mode(mode))


# ------------------------------------------------------------------------------------------ binding


async def _hold_world(session: AsyncSession) -> World:
    """The row of the live world, locked until the end of the transaction."""
    world = await session.get(World, LIVE_WORLD_ID, with_for_update=True)
    if world is None:
        raise RuntimeError("the live world is missing")
    return world


async def bind(session: AsyncSession, account: Account, symbol: str, mode: str, present: Callable[[], str]) -> None:
    """Bind ``account`` to the kind of the prices at which an order for ``symbol`` was just accepted.

    ``mode`` is the one in which these prices were read. When ``present()`` differs, they are of another kind and
    the order must not be stored. The accounts of a competition are bound together: they play at the same prices.
    """
    if is_synthetic_symbol(symbol):
        return
    if account.price_kind is None:
        await _hold_world(session)
    if present() != mode:
        raise Conflict("The server has just changed its price source. Try again.", code="prices_changed")
    if account.price_kind is not None:
        if (still := standstill(account.price_kind, mode)) is not None:
            raise still.refusal()  # it traded when the request began
        return
    account.price_kind = kind_of_mode(mode)
    if account.competition_id is not None:
        await session.execute(
            update(Account)
            .where(Account.competition_id == account.competition_id, Account.price_kind.is_(None))
            .values(price_kind=account.price_kind)
        )


async def competition_kind(session: AsyncSession, competition_id: int) -> str | None:
    """The kind that the accounts of a competition are bound to."""
    kind: str | None = await session.scalar(
        select(Account.price_kind)
        .where(Account.competition_id == competition_id, Account.price_kind.is_not(None))
        .limit(1)
    )
    return kind


# ------------------------------------------------------------------------- hybrid: one kind per symbol


def held_kinds(settings: Mapping[str, Any]) -> dict[str, str]:
    """The kinds of the prices of the real symbols that ``mixed`` accounts hold, from the live world's settings."""
    return dict(settings.get(_HELD_KEY, {}))


async def _held_by_mixed(session: AsyncSession) -> set[str]:
    mixed = (Account.price_kind == MIXED, Account.status == "active")
    positions = select(Position.symbol).join(Account, Account.id == Position.account_id).where(*mixed)
    orders = (
        select(OrderRow.symbol)
        .join(Account, Account.id == OrderRow.account_id)
        .where(*mixed, OrderRow.status.in_(_OPEN_VALUES))
    )
    found: set[str] = set()
    for query in (positions, orders):
        found |= set(await session.scalars(query.distinct()))
    return {symbol for symbol in found if not is_synthetic_symbol(symbol)}


async def _update_held(session: AsyncSession, served: Mapping[str, str]) -> dict[str, str]:
    """Bring the record up to date. A symbol keeps the kind it was first held at; a new one takes it from
    ``served``, else from the stored quote."""
    world = await _hold_world(session)
    known, held = held_kinds(world.settings), await _held_by_mixed(session)
    kinds = {symbol: known.get(symbol) or served.get(symbol) for symbol in sorted(held)}
    missing = [symbol for symbol, kind in kinds.items() if kind is None]
    if missing:
        rows = await session.execute(
            select(Instrument.symbol, QuoteSnapshot.source)
            .join(QuoteSnapshot, QuoteSnapshot.instrument_id == Instrument.id)
            .where(Instrument.symbol.in_(missing))
        )
        for symbol, source in rows:
            kinds[symbol] = GENERATED if source == MODE_SYNTHETIC else REAL
    result = {symbol: kind or REAL for symbol, kind in kinds.items()}
    if result != known:
        world.settings = {**world.settings, _HELD_KEY: result}
    return result


async def keep_kind(session: AsyncSession, deps: SimDeps, symbol: str, source: str) -> dict[str, str] | None:
    """Hybrid mode: record at which kind of prices ``symbol`` is held after an accepted order; ``source`` delivered
    the price. Returns what :meth:`ModeControl.hold_kinds` has to know after the commit."""
    if deps.market_data.mode != MODE_HYBRID or is_synthetic_symbol(symbol):
        return None
    await session.flush()
    return await _update_held(session, {symbol: GENERATED if source == MODE_SYNTHETIC else REAL})


# --------------------------------------------------------------------------------------- the mode


@dataclass(frozen=True, slots=True)
class PriceStatus:
    """What an administrator needs to know about the kind of the prices."""

    mode: str
    configured: str
    reason: str
    #: Whether real sources of prices for US stocks answered when they were last asked.
    answering: bool
    #: Generated prices are served although real ones could be had.
    real_prices_available: bool
    in_use: KindsInUse
    #: Active accounts that stand still in the present mode.
    standing_still: int


def _in_use() -> Select[str | None, int]:
    """Active accounts by kind. A finished world trades no more, and the accounts of agent trials are temporary."""
    return (
        select(Account.price_kind, func.count())
        .join(World, World.id == Account.world_id)
        .where(
            Account.price_kind.is_not(None),
            Account.status == "active",
            World.status != "finished",
            Account.id.not_in(hidden_accounts()),
        )
        .group_by(Account.price_kind)
    )


class PriceKinds:
    """Connects the accounts with the mode of the market data."""

    def __init__(self, deps: SimDeps, control: ModeControl) -> None:
        self._deps = deps
        self._control = control
        #: ``await tell(title, body)`` reaches every administrator.
        self.tell_administrators: Callable[[str, str], Awaitable[None]] | None = None
        #: Called after the mode has changed.
        self.on_change: Callable[[], None] | None = None
        control.set_mode_rule(self._rule)
        control.add_mode_listener(self._mode_told)

    async def start(self) -> None:
        """Before the market data starts: note a configured mode and, for hybrid mode, what it has to keep."""
        configured = self._control.configured_mode
        if configured == MODE_AUTO:
            return  # noted with its decision
        async with self._deps.db.write_session() as session:
            world = await _hold_world(session)
            if _MODE_KEY not in world.settings and configured == MODE_HYBRID:
                # The first start since kinds are recorded: the accounts of a hybrid installation were recognized
                # by their first order alone.
                await session.execute(update(Account).where(Account.price_kind.is_not(None)).values(price_kind=MIXED))
            world.settings = {**world.settings, _MODE_KEY: configured}
            await session.flush()
            if configured != MODE_HYBRID:
                return
            kinds = await _update_held(session, {})
        self._control.hold_kinds(kinds)

    async def _rule(self, answered: bool | None, apply: Callable[[Decision], None]) -> None:
        async with self._deps.db.write_session() as session:
            world = await _hold_world(session)
            in_use = await self._count(session)
            decision = decide(
                self._control.configured_mode,
                in_use,
                real_chosen=bool(world.settings.get(_CHOSEN_KEY)),
                answered=answered,
            )
            if decision is None:
                return
            changes = {} if world.settings.get(_MODE_KEY) == decision.mode else {_MODE_KEY: decision.mode}
            if decision.mode == MODE_LIVE and _OFFERED_KEY in world.settings:
                changes[_OFFERED_KEY] = ""
            if changes:
                world.settings = {**world.settings, **changes}
            # Still under the lock: no account can be bound to the previous kind any more.
            apply(decision)

    @staticmethod
    async def _count(session: AsyncSession) -> KindsInUse:
        counts = {kind: number for kind, number in (await session.execute(_in_use())).all()}
        return KindsInUse(real=counts.get(REAL, 0), generated=counts.get(GENERATED, 0))

    async def _mode_told(self) -> None:
        if self._control.real_prices_available:
            await self._offer()
            return
        if self._control.mode == MODE_SYNTHETIC:
            return  # the sources have fallen silent again
        self._deps.bus.publish(Event(MODE_EVENT, {"data_mode": self._control.mode}))
        if self.on_change is not None:
            self.on_change()

    async def _offer(self) -> None:
        """Tell the administrators once that real prices can be had."""
        async with self._deps.db.write_session() as session:
            world = await _hold_world(session)
            if world.settings.get(_OFFERED_KEY):
                return
            generated = (await self._count(session)).generated
            world.settings = {**world.settings, _OFFERED_KEY: self._deps.clock().isoformat()}
        if self.tell_administrators is not None:
            accounts = "1 account trades" if generated == 1 else f"{generated} accounts trade"
            await self.tell_administrators(
                "Real prices are available",
                f"The market data sources answer now, but {accounts} at generated prices of real symbols, so the "
                "server keeps generating them. If you change to real prices, these accounts stand still: their "
                "owners can read, close or reset them. The change is made under Administration, Market data.",
            )

    async def status(self) -> PriceStatus:
        mode = self._control.mode
        async with self._deps.db.read_session() as session:
            in_use = await self._count(session)
            still = await session.scalar(
                select(func.count())
                .select_from(Account)
                .where(Account.status == "active", Account.id.not_in(hidden_accounts()), ~trades_at(mode))
            )
        return PriceStatus(
            mode=mode,
            configured=self._control.configured_mode,
            reason=self._control.mode_reason,
            answering=self._control.answering(),
            real_prices_available=self._control.real_prices_available,
            in_use=in_use,
            standing_still=0 if mode == MODE_CONNECTING else still or 0,
        )

    async def use_real_prices(self) -> PriceStatus:
        """An administrator's decision for real prices, kept for the following starts."""
        if self._control.configured_mode != MODE_AUTO:
            raise Conflict(
                "The market data mode is fixed by the setting SQ_MARKET_DATA_MODE.", code="market_mode_configured"
            )
        if self._control.mode != MODE_LIVE:
            if not self._control.real_prices_available:
                raise Conflict("The market data sources do not answer at present.", code="real_prices_unavailable")
            async with self._deps.db.write_session() as session:
                world = await _hold_world(session)
                world.settings = {**world.settings, _CHOSEN_KEY: self._deps.clock().isoformat()}
            await self._control.use_real_prices()
        return await self.status()
