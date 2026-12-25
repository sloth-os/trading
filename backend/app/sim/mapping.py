"""The only place where ORM rows and engine values are converted into each other.

:func:`load_state` builds the engine's view of one account inside a transaction; the caller runs engine
functions on it and hands the collected :class:`~app.engine.types.Effects` to :func:`persist`, which
writes everything the engine changed in that same transaction. Exact columns stay ``Decimal`` end to end.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.models.market import Instrument
from app.db.models.sim import Account, CashTransaction, Fill, OrderEvent, Position
from app.db.models.sim import Order as OrderRow
from app.engine import book
from app.engine.types import (
    OPEN_STATUSES,
    AccountSettings,
    AccountState,
    Effects,
    InstrumentInfo,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)
from app.engine.types import Order as EngineOrder
from app.engine.types import Position as EnginePosition
from app.marketdata.types import CALENDAR_24X7, InstrumentRef
from app.sim.hidden import account_visible

__all__ = [
    "AUTOMATION_KEY",
    "BENCHMARK_START_KEY",
    "LOWEST_PRICE",
    "PUBLIC_SINCE_KEY",
    "RECORDS_KEY",
    "RECORD_FROM_KEY",
    "SERVICE_KEYS",
    "AheadBySymbol",
    "AutomationClaim",
    "Held",
    "LoadedAccount",
    "PaidAhead",
    "Persisted",
    "account_settings",
    "account_state",
    "automation_claim",
    "effects_empty",
    "ex_dividend",
    "instrument_info",
    "load_state",
    "order_from_row",
    "paid_ahead",
    "persist",
    "still_contained",
    "with_paid_ahead",
]

#: First placeholder id handed to orders the engine creates; real ids are positive.
_PLACEHOLDER_START = -1_000_000_000
_OPEN_STATUS_VALUES = tuple(status.value for status in OPEN_STATUSES)
_MEMO_MAX = 200
#: A price of zero would count as none.
LOWEST_PRICE = Decimal("0.0001")

#: Key inside ``accounts.settings`` that holds the automation claim (not a trading rule).
AUTOMATION_KEY = "automation"
#: Dividends on the balance that the prices of their shares still contain (:class:`PaidAhead` by symbol).
_PAID_AHEAD_KEY = "paid_ahead"
#: When the owner put the account on the leaderboard: its record there begins with the next close.
PUBLIC_SINCE_KEY = "public_since"
#: The record begins later than that, with the first close from this time on, when the closes before it held prices from
#: before the publication (:func:`app.sim.leaderboard_rules.record_waits`).
RECORD_FROM_KEY = "record_from"
#: How many records of the account have begun on the leaderboard (:mod:`app.sim.leaderboard_rules`).
RECORDS_KEY = "public_records"
#: Where the benchmark stood when the account was opened (:class:`app.sim.benchmark_since.BenchmarkMark`).
BENCHMARK_START_KEY = "benchmark_start"
#: Entries of ``accounts.settings`` that are none of the engine's trading rules.
SERVICE_KEYS = frozenset(
    {AUTOMATION_KEY, _PAID_AHEAD_KEY, PUBLIC_SINCE_KEY, RECORD_FROM_KEY, RECORDS_KEY, BENCHMARK_START_KEY}
)


@dataclass(frozen=True, slots=True)
class AutomationClaim:
    """The automation that currently trades an account (at most one per account)."""

    kind: str
    ref_id: str


def automation_claim(raw: dict[str, Any] | None) -> AutomationClaim | None:
    """The claim stored in ``accounts.settings``, if any."""
    claim = (raw or {}).get(AUTOMATION_KEY)
    if not isinstance(claim, dict) or not claim.get("kind"):
        return None
    return AutomationClaim(kind=str(claim["kind"]), ref_id=str(claim.get("ref_id", "")))


def account_settings(raw: dict[str, Any] | None) -> AccountSettings:
    """The engine's trading rules from ``accounts.settings`` (service-level keys are ignored)."""
    rules = {key: value for key, value in (raw or {}).items() if key not in SERVICE_KEYS}
    return AccountSettings.from_dict(rules)


@dataclass(frozen=True, slots=True)
class PaidAhead:
    """A dividend that is on the balance already although prices still contain it, namely those made before ``ex_from``.
    The close before the ex-date books it, and a share need not trade on that day."""

    ex_from: datetime
    amount: Decimal


#: Dividends booked ahead by symbol. A price contains several of them when the share has not traded for long.
type AheadBySymbol = Mapping[str, Sequence[PaidAhead]]


def paid_ahead(raw: Mapping[str, Any]) -> dict[str, list[PaidAhead]]:
    """What ``accounts.settings`` notes about dividends booked ahead."""
    notes: dict[str, list[PaidAhead]] = {}
    for symbol, items in raw.get(_PAID_AHEAD_KEY, {}).items():
        if isinstance(items[0], str):  # versions before 26 December 2026 noted one sum
            items = [items]
        notes[symbol] = [PaidAhead(datetime.fromisoformat(ex_from), Decimal(amount)) for ex_from, amount in items]
    return notes


def with_paid_ahead(raw: Mapping[str, Any], paid: AheadBySymbol) -> dict[str, Any]:
    """The document ``raw`` with a note about ``paid`` instead of the one of the close before."""
    others = {key: value for key, value in raw.items() if key != _PAID_AHEAD_KEY}
    note = {symbol: [[item.ex_from.isoformat(), str(item.amount)] for item in paid[symbol]] for symbol in paid}
    return {**others, _PAID_AHEAD_KEY: note} if note else others


def still_contained(paid: AheadBySymbol, made: Mapping[str, datetime]) -> dict[str, Decimal]:
    """The sums of those of ``paid`` that prices ``made`` at these times contain as well. One without a time is a close
    before the ex-date."""
    contained = {
        symbol: [item.amount for item in items if symbol not in made or made[symbol] < item.ex_from]
        for symbol, items in paid.items()
    }
    return {symbol: sum(amounts, Decimal(0)) for symbol, amounts in contained.items() if amounts}


class Held(Protocol):
    @property
    def qty(self) -> Decimal: ...


def ex_dividend(
    marks: dict[str, Decimal],
    positions: Mapping[str, Held],
    paid: AheadBySymbol,
    made: Mapping[str, datetime],
) -> dict[str, Decimal]:
    """The prices that ``positions`` are valued at: ``marks``, ``made`` at these times, without the dividends that the
    account has got already."""
    without = {
        symbol: max(marks[symbol] - amount / positions[symbol].qty, LOWEST_PRICE)
        for symbol, amount in still_contained(paid, made).items()
        if symbol in marks and symbol in positions
    }
    return {**marks, **without} if without else marks


def instrument_info(instrument: InstrumentRef | Instrument, avg_daily_volume: float | None = None) -> InstrumentInfo:
    """The engine's description of an instrument.

    Generated instruments that trade around the clock follow the crypto conventions (quantity quantum
    and slippage), like the real instruments they stand in for.
    """
    asset_class = instrument.asset_class
    if asset_class == "synthetic" and instrument.calendar == CALENDAR_24X7:
        asset_class = "crypto"
    return InstrumentInfo(
        symbol=instrument.symbol,
        asset_class=asset_class,
        currency=instrument.currency,
        tradable=instrument.tradable,
        shortable=instrument.shortable,
        fractionable=instrument.fractionable,
        avg_daily_volume=avg_daily_volume,
    )


def order_from_row(row: OrderRow) -> EngineOrder:
    return EngineOrder(
        id=row.id,
        symbol=row.symbol,
        side=Side(row.side),
        type=OrderType(row.type),
        qty=row.qty,
        notional=row.notional,
        limit_price=row.limit_price,
        stop_price=row.stop_price,
        trail_amount=row.trail_amount,
        trail_percent=row.trail_percent,
        tif=TimeInForce(row.tif),
        status=OrderStatus(row.status),
        submitted_ts=row.submitted_ts,
        trail_ref_price=row.trail_ref_price,
        filled_qty=row.filled_qty,
        filled_notional=row.filled_notional,
        avg_fill_price=row.avg_fill_price,
        ref_price=row.ref_price,
        triggered=row.triggered,
        reduce_only=row.reduce_only,
        parent_order_id=row.parent_order_id,
        oco_group=row.oco_group,
        reject_reason=row.reject_reason,
        source=row.source,
        source_ref=row.source_ref,
        note=row.note,
        client_order_id=row.client_order_id,
        meta=dict(row.meta or {}),
        expires_ts=row.expires_ts,
        closed_ts=row.closed_ts,
    )


def _copy_order(row: OrderRow, order: EngineOrder) -> None:
    """Write the engine's order fields to the row (the links are set separately for new orders)."""
    row.symbol = order.symbol
    row.side = order.side.value
    row.type = order.type.value
    row.qty = order.qty
    row.notional = order.notional
    row.limit_price = order.limit_price
    row.stop_price = order.stop_price
    row.trail_amount = order.trail_amount
    row.trail_percent = order.trail_percent
    row.trail_ref_price = order.trail_ref_price
    row.tif = order.tif.value
    row.status = order.status.value
    row.filled_qty = order.filled_qty
    row.filled_notional = order.filled_notional
    row.avg_fill_price = order.avg_fill_price
    row.ref_price = order.ref_price
    row.triggered = order.triggered
    row.reduce_only = order.reduce_only
    row.reject_reason = order.reject_reason
    row.source = order.source
    row.source_ref = order.source_ref
    row.note = order.note
    row.client_order_id = order.client_order_id
    row.meta = dict(order.meta)
    row.submitted_ts = order.submitted_ts
    row.expires_ts = order.expires_ts
    row.closed_ts = order.closed_ts


@dataclass(slots=True)
class LoadedAccount:
    """One account as the engine sees it, together with the rows it was loaded from."""

    account: Account
    state: AccountState
    #: Engine instruments by symbol: those of the positions and open orders, plus what the caller added.
    instruments: dict[str, InstrumentInfo]
    instrument_ids: dict[str, int]
    order_rows: dict[int, OrderRow] = field(default_factory=dict)
    position_rows: dict[str, Position] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.account.status == "active"

    def add_instrument(self, ref: InstrumentRef, avg_daily_volume: float | None = None) -> InstrumentInfo:
        """Make an instrument known before an engine call that needs it (a new order's symbol)."""
        info = instrument_info(ref, avg_daily_volume)
        self.instruments[ref.symbol] = info
        self.instrument_ids[ref.symbol] = ref.id
        return info

    def remember_prices(self, marks: Mapping[str, Decimal]) -> None:
        """Note the prices of a snapshot on the positions: they value the account while it stands still."""
        for symbol, row in self.position_rows.items():
            price = marks.get(symbol)
            if price is not None and price != row.last_price:
                row.last_price = price

    @property
    def holds_coins(self) -> bool:
        """Whether something goes on trading after the close of the exchanges."""
        return len(self.shares) < len(self.state.positions)

    @property
    def shares(self) -> dict[str, EnginePosition]:
        """The positions that rest after the close of the exchanges: all but coins."""
        coins = {symbol for symbol, info in self.instruments.items() if info.is_crypto}
        return {symbol: item for symbol, item in self.state.positions.items() if symbol not in coins}

    def value_of_shares(self, marks: Mapping[str, Decimal]) -> tuple[Decimal, Decimal]:
        """The long and the short value of :attr:`shares` at ``marks``."""
        valued = book.valuation(replace(self.state, positions=self.shares, orders={}), marks, exact=True)
        return valued.long_value, valued.short_value

    def symbols(self) -> set[str]:
        """Symbols of the positions and open orders."""
        return set(self.state.positions) | {order.symbol for order in self.state.orders.values() if order.is_open}


@dataclass(slots=True)
class Persisted:
    """What :func:`persist` wrote, for the events published after the commit."""

    account_id: int
    user_id: int
    world_id: int
    #: New and changed order rows (new ones first, with their real ids).
    orders: list[OrderRow] = field(default_factory=list)
    new_orders: list[OrderRow] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    notices: list[tuple[str, str]] = field(default_factory=list)
    #: Cash, margin state or positions changed.
    account_changed: bool = False
    #: The account is closed, possibly by this mutation.
    closed: bool = False

    @property
    def empty(self) -> bool:
        return not (self.orders or self.fills or self.notices or self.account_changed)


def effects_empty(effects: Effects) -> bool:
    """True when an engine call changed nothing, so there is nothing to persist."""
    return not (
        effects.fills
        or effects.cash
        or effects.events
        or effects.new_orders
        or effects.touched_orders
        or effects.touched_symbols
        or effects.account_changed
        or effects.notices
    )


def account_state(account: Account, position_rows: Iterable[Position], order_rows: Iterable[OrderRow]) -> AccountState:
    """The engine's view of an account from its row, its positions and its open orders."""
    return AccountState(
        kind=account.kind,
        cash=account.cash,
        settings=account_settings(account.settings),
        currency=account.currency,
        realized_pnl=account.realized_pnl,
        fees_paid=account.fees_paid,
        dividends=account.dividends,
        financing=account.financing,
        net_deposits=account.net_deposits,
        margin_call_since_ts=account.margin_call_since_ts,
        blown_up_count=account.blown_up_count,
        positions={
            row.symbol: EnginePosition(row.symbol, row.qty, row.cost_basis, row.realized_pnl, row.opened_ts)
            for row in position_rows
        },
        orders={row.id: order_from_row(row) for row in order_rows},
        next_order_id=_PLACEHOLDER_START,
    )


async def load_state(session: AsyncSession, account_id: int, *, user_id: int | None = None) -> LoadedAccount:
    """Load an account with its positions and open orders.

    With ``user_id`` the account must belong to that user; another user's account answers 404 like a
    missing one.
    """
    account = await session.get(Account, account_id)
    if (
        account is None
        or (user_id is not None and account.user_id != user_id)
        or not await account_visible(session, account_id, account.world_id)
    ):
        raise NotFound("Account not found.", code="account_not_found")

    position_rows = (
        await session.scalars(
            select(Position).where(Position.account_id == account_id).order_by(Position.instrument_id)
        )
    ).all()
    order_rows = (
        await session.scalars(
            select(OrderRow)
            .where(OrderRow.account_id == account_id, OrderRow.status.in_(_OPEN_STATUS_VALUES))
            .order_by(OrderRow.id)
        )
    ).all()

    instrument_ids = {row.instrument_id for row in position_rows} | {row.instrument_id for row in order_rows}
    instruments: dict[str, InstrumentInfo] = {}
    ids_by_symbol: dict[str, int] = {}
    if instrument_ids:
        for instrument in await session.scalars(select(Instrument).where(Instrument.id.in_(instrument_ids))):
            instruments[instrument.symbol] = instrument_info(instrument)
            ids_by_symbol[instrument.symbol] = instrument.id

    return LoadedAccount(
        account=account,
        state=account_state(account, position_rows, order_rows),
        instruments=instruments,
        instrument_ids=ids_by_symbol,
        order_rows={row.id: row for row in order_rows},
        position_rows={row.symbol: row for row in position_rows},
    )


async def persist(session: AsyncSession, loaded: LoadedAccount, effects: Effects) -> Persisted:
    """Write what the engine changed: orders, events, fills, positions, ledger rows, account columns.

    Call it once per transaction with the merged effects of every engine call made on ``loaded``. Orders
    the engine created carry placeholder ids until their rows are flushed; afterwards the state and the
    effects hold the real ids.
    """
    account = loaded.account
    state = loaded.state
    result = Persisted(account_id=account.id, user_id=account.user_id, world_id=account.world_id)

    new_rows: list[OrderRow] = []
    for order in effects.new_orders:
        row = OrderRow(
            account_id=account.id,
            user_id=account.user_id,
            instrument_id=loaded.instrument_ids[order.symbol],
        )
        _copy_order(row, order)
        session.add(row)
        new_rows.append(row)
    if new_rows:
        await session.flush()
        book.remap_order_ids(
            state, effects, {order.id: row.id for order, row in zip(effects.new_orders, new_rows, strict=True)}
        )
        for order, row in zip(effects.new_orders, new_rows, strict=True):
            row.parent_order_id = order.parent_order_id
            row.oco_group = order.oco_group
            loaded.order_rows[row.id] = row
    result.new_orders = new_rows
    result.orders = list(new_rows)

    new_ids = {row.id for row in new_rows}
    for order_id in sorted(effects.touched_orders):
        row = loaded.order_rows[order_id]
        _copy_order(row, state.orders[order_id])
        row.parent_order_id = state.orders[order_id].parent_order_id
        row.oco_group = state.orders[order_id].oco_group
        if order_id not in new_ids:
            result.orders.append(row)

    for event in effects.events:
        session.add(OrderEvent(order_id=event.order_id, ts=event.ts, kind=event.kind, data=dict(event.data)))

    for fill in effects.fills:
        fill_row = Fill(
            order_id=fill.order_id,
            account_id=account.id,
            instrument_id=loaded.instrument_ids[fill.symbol],
            symbol=fill.symbol,
            side=fill.side.value,
            qty=fill.qty,
            price=fill.price,
            notional=fill.notional,
            commission=fill.commission,
            realized_pnl=fill.realized_pnl,
            ts=fill.ts,
            market_ts=fill.market_ts,
        )
        session.add(fill_row)
        result.fills.append(fill_row)

    for entry in effects.cash:
        session.add(
            CashTransaction(
                account_id=account.id,
                ts=entry.ts,
                kind=entry.kind,
                amount=entry.amount,
                balance_after=entry.balance_after,
                ref_type=entry.ref_type,
                ref_id=entry.ref_id,
                memo=entry.memo[:_MEMO_MAX],
            )
        )

    for symbol in effects.touched_symbols:
        position = state.positions.get(symbol)
        position_row = loaded.position_rows.get(symbol)
        if position is None or position.qty == 0:
            if position_row is not None:
                await session.delete(position_row)
                del loaded.position_rows[symbol]
        elif position_row is None:
            position_row = Position(
                account_id=account.id,
                instrument_id=loaded.instrument_ids[symbol],
                symbol=symbol,
                qty=position.qty,
                cost_basis=position.cost_basis,
                realized_pnl=position.realized_pnl,
                opened_ts=position.opened_ts,
            )
            session.add(position_row)
            loaded.position_rows[symbol] = position_row
        else:
            position_row.qty = position.qty
            position_row.cost_basis = position.cost_basis
            position_row.realized_pnl = position.realized_pnl
            position_row.opened_ts = position.opened_ts

    for fill in effects.fills:
        if (position_row := loaded.position_rows.get(fill.symbol)) is not None:
            position_row.last_price = fill.price

    account.cash = state.cash
    account.realized_pnl = state.realized_pnl
    account.fees_paid = state.fees_paid
    account.dividends = state.dividends
    account.financing = state.financing
    account.net_deposits = state.net_deposits
    account.margin_call_since_ts = state.margin_call_since_ts
    account.blown_up_count = state.blown_up_count
    account.version += 1

    await session.flush()
    result.notices = list(effects.notices)
    result.closed = account.status != "active"
    result.account_changed = bool(effects.account_changed or effects.touched_symbols or effects.fills)
    return result
