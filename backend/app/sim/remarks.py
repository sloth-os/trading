"""Short factual remarks in the preview of an order.

A remark states what the order does to the user's own account, with the account's own figures, at the moment at which
it can still be changed: the order would make one symbol a large part of the account, it adds to a position that is
losing, it sells a winner while losers have been held much longer, or it follows many round trips whose costs add up.
It never refuses or delays an order. The thresholds are explained in docs/design/03-simulator.md.

:func:`remarks_for` is pure over the account, the prices visible in its world and the newest executions, so a replay
world cannot reveal anything later than its clock. The most relevant remark comes first: what the order itself
changes, the size of the risk before the habits. Showing one of them, and not twice a day, is up to the client.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.money import ZERO
from app.db.models.sim import Fill
from app.engine import book
from app.engine.types import AccountState, OrderRequest, Position, Side
from app.marketdata.api import TradingCalendar
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.synthetic import KIND_ETF, listing
from app.marketdata.types import InstrumentRef
from app.sim.habits import load_executions, trading_costs, whole_trips

__all__ = [
    "Concentration",
    "LosingPosition",
    "ManyRoundTrips",
    "RecentTrading",
    "Remark",
    "WinnerSold",
    "largest_share",
    "recent_trading",
    "remarks_for",
]

#: One company or coin: what organizers of learning games set as the largest position (20 to 25 %).
_SINGLE_SHARE: Final = Decimal("0.20")
#: A fund that holds one sector, theme or kind of asset: many issuers, but one common risk.
_FUND_SHARE: Final = Decimal("0.40")
#: Funds on a whole market (at least five hundred issuers of all sectors): holding one of them is spreading the risk.
_WHOLE_MARKET: Final = frozenset(
    {
        "ACWI", "AGG", "BND", "EFA", "IEFA", "ITOT", "IVV", "IWM", "SCHB", "SCHX", "SPLG", "SPTM", "SPY", "SPYM",
        "SYN-MKTX", "URTH", "VEA", "VEU", "VOO", "VT", "VTI", "VV", "VXUS",
    }
)  # fmt: skip
#: Funds that multiply or reverse the daily move of what they follow carry the risk of a single share.
_GEARED: Final = re.compile(
    r"\b(?:-?[1-4](?:\.\d+)?x|ultra(?:pro|short)*\b(?![- ]?short)|leveraged|inverse|bull|bear)\b", re.IGNORECASE
)
#: A position counts as winning or losing from this distance to its average cost on: less is a day's noise.
_CLEAR_MOVE: Final = Decimal("0.05")
#: A loser has been held "much longer" than the winner: at least four weeks, and three times as long.
_LONG_HELD: Final = timedelta(days=28)
_TIMES_LONGER: Final = 3
_SESSIONS: Final = 20
#: One round trip every second session. With both sides of ten round trips their costs rest on 20 executions.
_MANY_TRIPS: Final = 10
_MIN_EXECUTIONS: Final = 20
_MAX_EXECUTIONS: Final = 1_000


@dataclass(frozen=True, slots=True)
class Concentration:
    """With this order, and the working ones, the position is a large part of the account."""

    symbol: str
    share: float
    #: The share from which on this is remarked for an instrument of its kind.
    threshold: float
    kind: Literal["concentration"] = "concentration"


@dataclass(frozen=True, slots=True)
class LosingPosition:
    """The order enlarges a position that stands at a loss."""

    symbol: str
    #: Loss relative to the average cost, a positive fraction.
    loss: float
    avg_cost: Decimal
    price: Decimal
    kind: Literal["losing_position"] = "losing_position"


@dataclass(frozen=True, slots=True)
class WinnerSold:
    """The order reduces a winner while a loser has been held much longer."""

    symbol: str
    gain: float
    held_days: int
    loser_symbol: str
    loser_loss: float
    loser_held_days: int
    kind: Literal["winner_sold"] = "winner_sold"


@dataclass(frozen=True, slots=True)
class ManyRoundTrips:
    """The account has completed many round trips lately. This one is not about the symbol of the order."""

    sessions: int
    round_trips: int
    #: There were more executions than are looked at, so the figures are lower bounds.
    at_least: bool
    costs: Decimal
    #: Costs relative to the present equity.
    costs_pct: float
    symbol: None = None
    kind: Literal["many_round_trips"] = "many_round_trips"


Remark = Concentration | LosingPosition | WinnerSold | ManyRoundTrips


@dataclass(frozen=True, slots=True)
class RecentTrading:
    """What the account did in the last :data:`_SESSIONS` sessions."""

    round_trips: int
    executions: int
    costs: Decimal
    at_least: bool


async def recent_trading(
    session: AsyncSession, account_id: int, state: AccountState, calendar: TradingCalendar, now: datetime
) -> RecentTrading | None:
    """The trading of the last sessions, the one in progress included; ``None`` for less than the smallest number of
    executions that is remarked, which a single indexed row tells."""
    current = calendar.session_at(now)
    last = calendar.last_completed_session(now) if current is None else current.day
    if last is None:
        return None
    since = day_start(calendar.add_sessions(last, 1 - _SESSIONS))
    probe = await session.scalar(
        select(Fill.ts)
        .where(Fill.account_id == account_id)
        .order_by(Fill.id.desc())
        .offset(_MIN_EXECUTIONS - 1)
        .limit(1)
    )
    if probe is None or ensure_utc(probe) < since:
        return None
    executions = await load_executions(session, account_id, _MAX_EXECUTIONS)
    trips = whole_trips(executions, {symbol: position.qty for symbol, position in state.positions.items()})
    recent = [fill for fill in executions.fills if fill.ts >= since]
    return RecentTrading(
        round_trips=sum(1 for trip in trips if trip.exit_ts is not None and trip.exit_ts >= since),
        executions=len(recent),
        costs=trading_costs(recent, state.settings),
        at_least=not executions.complete and executions.fills[0].ts >= since,
    )


def largest_share(instrument: InstrumentRef) -> Decimal | None:
    """The share of the account from which on a position in ``instrument`` is remarked; ``None``: never."""
    symbol = instrument.symbol
    if symbol in _WHOLE_MARKET:
        return None
    if is_synthetic_symbol(symbol):
        is_fund = listing(symbol).kind == KIND_ETF
    else:
        is_fund = instrument.asset_class == "etf"
    return _FUND_SHARE if is_fund and _GEARED.search(instrument.name) is None else _SINGLE_SHARE


def _gain(position: Position, mark: Decimal | None) -> Decimal | None:
    """Gain (or loss, negative) of a position relative to its average cost."""
    if mark is None or mark <= ZERO or position.avg_cost <= ZERO:
        return None
    change = mark / position.avg_cost - 1
    return change if position.qty > ZERO else -change


def _concentration(
    state: AccountState,
    symbol: str,
    held: Decimal,
    instrument: InstrumentRef,
    side: Side,
    price: Decimal,
    equity: Decimal,
) -> Concentration | None:
    threshold = largest_share(instrument)
    if threshold is None or equity <= ZERO:
        return None
    working = book.working_qty(state, symbol, side, price)
    after = held + working if side is Side.BUY else held - working
    share = abs(after) * price / equity
    if abs(after) <= abs(held) or share <= threshold:
        return None
    return Concentration(symbol, float(share), float(threshold))


def _winner_sold(
    state: AccountState, position: Position, gain: Decimal, marks: Mapping[str, Decimal], now: datetime
) -> WinnerSold | None:
    held_for = now - ensure_utc(position.opened_ts)
    oldest: tuple[timedelta, Position, Decimal] | None = None
    for other in state.positions.values():
        result = _gain(other, marks.get(other.symbol)) if other.symbol != position.symbol else None
        if result is None or result > -_CLEAR_MOVE:
            continue
        age = now - ensure_utc(other.opened_ts)
        if age >= max(_LONG_HELD, _TIMES_LONGER * held_for) and (oldest is None or age > oldest[0]):
            oldest = (age, other, result)
    if oldest is None:
        return None
    age, loser, result = oldest
    return WinnerSold(position.symbol, float(gain), held_for.days, loser.symbol, float(-result), age.days)


def remarks_for(
    state: AccountState,
    request: OrderRequest,
    instrument: InstrumentRef,
    price: Decimal,
    marks: Mapping[str, Decimal],
    now: datetime,
    recent: RecentTrading | None,
) -> list[Remark]:
    """The remarks on ``request``, the most relevant first. ``state`` contains the accepted order as a working one,
    ``price`` is the present price of the instrument."""
    symbol = instrument.symbol
    equity = book.valuation(state, marks).equity
    position = state.positions.get(symbol)
    held = ZERO if position is None else position.qty
    adds = held == ZERO or (held > ZERO) == (request.side is Side.BUY)
    remarks: list[Remark] = []
    if not request.reduce_only:
        concentration = _concentration(state, symbol, held, instrument, request.side, price, equity)
        if concentration is not None:
            remarks.append(concentration)
    if position is not None:
        gain = _gain(position, price)
        if adds and gain is not None and gain <= -_CLEAR_MOVE:
            remarks.append(LosingPosition(symbol, float(-gain), position.avg_cost, price))
        elif not adds and gain is not None and gain >= _CLEAR_MOVE:
            sold = _winner_sold(state, position, gain, marks, now)
            if sold is not None:
                remarks.append(sold)
    if (
        recent is not None
        and equity > ZERO
        and recent.round_trips >= _MANY_TRIPS
        and recent.executions >= _MIN_EXECUTIONS
        and recent.costs > ZERO
    ):
        remarks.append(
            ManyRoundTrips(_SESSIONS, recent.round_trips, recent.at_least, recent.costs, float(recent.costs / equity))
        )
    return remarks
