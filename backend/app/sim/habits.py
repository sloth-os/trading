"""How an account trades, measured from its own books: turnover and costs, how long gains and losses are held, and
which share of each is realized. The section "Habits" of the performance page shows it, and the remarks of
:mod:`app.sim.remarks` use the figures of the last sessions.

The functions are pure and exact over executions, splits and positions; :func:`load_executions` reads the newest
executions only, so that an account with a long history costs no more than a busy week. Executions of a replay world
lie before its clock by construction, prices of open positions come from the world's own market.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.core.money import ZERO
from app.db.models.market import Instrument
from app.db.models.sim import Fill
from app.db.models.sim import Order as OrderRow
from app.engine.types import AccountSettings, OrderType
from app.sim import corporate
from app.sim.snapshots import RoundTrip, SplitMark, round_trips

if TYPE_CHECKING:
    from app.sim.accounts import PositionView

__all__ = [
    "MIN_OBSERVATIONS",
    "Execution",
    "Executions",
    "Habits",
    "LargestPosition",
    "habits",
    "load_executions",
    "trading_costs",
    "whole_trips",
]

#: A ratio that rests on fewer observations is not given.
MIN_OBSERVATIONS: Final = 20
_BPS: Final = Decimal("10000")
_SECONDS_PER_DAY: Final = 86_400
#: Ledger rows to search for splits: at most two rows per execution, and one a day for forty years.
_LEDGER_ROWS_PER_FILL: Final = 3
_LEDGER_DAILY_ROWS: Final = 10_000


@dataclass(frozen=True, slots=True)
class Execution:
    """A fill with what its cost depends on."""

    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    notional: Decimal
    commission: Decimal
    realized_pnl: Decimal
    ts: datetime
    #: The price of the fill was moved by the account's slippage (every order type but limits).
    slipped: bool = True
    is_crypto: bool = False


@dataclass(frozen=True, slots=True)
class Executions:
    """The newest executions of an account, oldest first, with the splits between them."""

    fills: list[Execution]
    splits: list[SplitMark]
    #: Whether these are all executions of the account.
    complete: bool


async def load_executions(session: AsyncSession, account_id: int, limit: int) -> Executions:
    rows = (
        await session.execute(
            select(
                Fill.symbol,
                Fill.side,
                Fill.qty,
                Fill.price,
                Fill.notional,
                Fill.commission,
                Fill.realized_pnl,
                Fill.ts,
                OrderRow.type,
                Instrument.asset_class,
            )
            .join(OrderRow, OrderRow.id == Fill.order_id)
            .join(Instrument, Instrument.id == Fill.instrument_id)
            .where(Fill.account_id == account_id)
            .order_by(Fill.id.desc())
            .limit(limit + 1)
        )
    ).all()
    splits = await corporate.split_marks(session, account_id, newest=limit * _LEDGER_ROWS_PER_FILL + _LEDGER_DAILY_ROWS)
    fills = [
        Execution(
            symbol=row.symbol,
            side=row.side,
            qty=row.qty,
            price=row.price,
            notional=row.notional,
            commission=row.commission,
            realized_pnl=row.realized_pnl,
            ts=ensure_utc(row.ts),
            slipped=row.type not in (OrderType.LIMIT, OrderType.STOP_LIMIT),
            is_crypto=row.asset_class == "crypto",
        )
        for row in reversed(rows[:limit])
    ]
    return Executions(fills, [mark for mark in splits if fills and mark.ts >= fills[0].ts], len(rows) <= limit)


def _signed(fill: Execution) -> Decimal:
    return fill.qty if fill.side == "buy" else -fill.qty


def _held_before(symbol: str, held: Decimal, executions: Executions) -> tuple[Decimal, Decimal]:
    """The position in ``symbol`` before the first execution, worked out backwards from the one held now, and the
    quantity that the rounding of splits leaves uncertain."""
    tolerance = ZERO
    splits = [mark for mark in executions.splits if mark.symbol == symbol]
    for fill in reversed([fill for fill in executions.fills if fill.symbol == symbol]):
        while splits and splits[-1].ts > fill.ts:
            mark = splits.pop()
            held, tolerance = (held + mark.beyond) / mark.ratio, (tolerance + mark.quantum) / mark.ratio
        held -= _signed(fill)
    for mark in reversed(splits):
        held, tolerance = (held + mark.beyond) / mark.ratio, (tolerance + mark.quantum) / mark.ratio
    return held, tolerance


def _without_head(symbol: str, before: Decimal, executions: Executions) -> list[Execution]:
    """The executions in ``symbol`` from the first moment without a position on: what came earlier belongs to a round
    trip whose beginning is unknown."""
    kept: list[Execution] = []
    splits = [mark for mark in executions.splits if mark.symbol == symbol]
    held, tolerance = before, ZERO
    for fill in (fill for fill in executions.fills if fill.symbol == symbol):
        while held and splits and splits[0].ts <= fill.ts:
            mark = splits.pop(0)
            held, tolerance = held * mark.ratio - mark.beyond, tolerance * mark.ratio + mark.quantum
        if not held:
            kept.append(fill)
            continue
        after = held + _signed(fill)
        if abs(after) <= tolerance:
            held = ZERO
        elif (after > ZERO) != (held > ZERO):
            share = abs(after) / fill.qty
            kept.append(
                replace(
                    fill,
                    qty=abs(after),
                    notional=fill.notional * share,
                    commission=fill.commission * share,
                    realized_pnl=ZERO,
                )
            )
            held = ZERO
        else:
            held = after
    return kept


def whole_trips(executions: Executions, positions: Mapping[str, Decimal]) -> list[RoundTrip]:
    """The round trips that began within ``executions``. ``positions`` are the signed quantities held now."""
    fills = executions.fills
    if not executions.complete:
        fills = []
        for symbol in {fill.symbol for fill in executions.fills}:
            before, tolerance = _held_before(symbol, positions.get(symbol, ZERO), executions)
            fills += _without_head(symbol, ZERO if abs(before) <= tolerance else before, executions)
        # Stable: executions of one symbol keep their order, and nothing depends on the order between symbols.
        fills.sort(key=lambda fill: fill.ts)
    return round_trips(fills, executions.splits)


def trading_costs(fills: Sequence[Execution], settings: AccountSettings) -> Decimal:
    """Commissions, and the slippage by which the simulator moved the price of everything but limit orders."""
    total = ZERO
    for fill in fills:
        total += fill.commission
        if fill.slipped:
            total += fill.notional * (settings.crypto_slippage_bps if fill.is_crypto else settings.slippage_bps) / _BPS
    return total


@dataclass(frozen=True, slots=True)
class LargestPosition:
    symbol: str
    #: Absolute market value, and its share of the equity (``None`` without equity).
    value: Decimal
    share: float | None


@dataclass(frozen=True, slots=True)
class Habits:
    """Counts are always given; a figure that rests on fewer than :data:`MIN_OBSERVATIONS` is ``None``."""

    #: When the first execution considered took place, and whether that is the first one of the account.
    since: datetime | None
    complete: bool
    executions: int
    #: Closed round trips, and those of them that ended with a gain or a loss after commissions.
    closed: int
    winners: int
    losers: int
    #: Open positions that stand at a gain or a loss.
    open_winners: int
    open_losers: int
    largest: LargestPosition | None
    #: Value of all purchases and sales.
    traded_value: Decimal
    costs: Decimal
    #: Traded value and costs relative to the average equity of the period.
    turnover: float | None
    costs_pct: float | None
    #: Median time between the first purchase (or short sale) and the last sale (or purchase to cover).
    winners_held_days: float | None
    losers_held_days: float | None
    #: Closed winners out of all winners, closed and open; the same for losers.
    gains_realized: float | None
    losses_realized: float | None


def _median_days(trips: Sequence[RoundTrip]) -> float | None:
    held = [trip.holding_seconds for trip in trips if trip.holding_seconds is not None]
    return statistics.median(held) / _SECONDS_PER_DAY if held else None


def _share(part: int, others: int) -> float | None:
    return part / (part + others) if part + others >= MIN_OBSERVATIONS else None


def habits(
    executions: Executions,
    positions: Sequence[PositionView],
    settings: AccountSettings,
    *,
    equity: Decimal,
    average_equity: float,
) -> Habits:
    """The measured habits. ``average_equity`` is the average since the first execution considered."""
    closed = [
        trip for trip in whole_trips(executions, {item.symbol: item.qty for item in positions}) if not trip.is_open
    ]
    winners = [trip for trip in closed if trip.net_pnl > 0]
    losers = [trip for trip in closed if trip.net_pnl < 0]
    open_winners = sum(1 for item in positions if item.unrealized_pnl > 0)
    open_losers = sum(1 for item in positions if item.unrealized_pnl < 0)
    traded = sum((fill.notional for fill in executions.fills), ZERO)
    costs = trading_costs(executions.fills, settings)
    enough = len(closed) >= MIN_OBSERVATIONS
    relative = enough and average_equity > 0
    top = max(positions, key=lambda item: abs(item.market_value), default=None)
    return Habits(
        since=executions.fills[0].ts if executions.fills else None,
        complete=executions.complete,
        executions=len(executions.fills),
        closed=len(closed),
        winners=len(winners),
        losers=len(losers),
        open_winners=open_winners,
        open_losers=open_losers,
        largest=None
        if top is None
        else LargestPosition(
            top.symbol, abs(top.market_value), float(abs(top.market_value) / equity) if equity > 0 else None
        ),
        traded_value=traded,
        costs=costs,
        turnover=float(traded) / average_equity if relative else None,
        costs_pct=float(costs) / average_equity if relative else None,
        winners_held_days=_median_days(winners) if enough else None,
        losers_held_days=_median_days(losers) if enough else None,
        gains_realized=_share(len(winners), open_winners) if enough else None,
        losses_realized=_share(len(losers), open_losers) if enough else None,
    )
