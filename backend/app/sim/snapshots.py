"""Equity snapshots and the performance report computed from them.

Snapshots are floats for analytics; the exact books live in the ledger. Performance is time-weighted so
that deposits and withdrawals do not distort it: ``r_t = (E_t - F_t) / E_{t-1} - 1`` over consecutive
snapshots, where ``F_t`` is the external cash flow since the previous one. The formula is exact only when
the flow comes at the end of the interval, so the account is also valued at every deposit and withdrawal
(kind ``flow``); the return of a day is the product over its intervals.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import dropwhile, pairwise
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Protocol

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import floor_to
from app.db.models.sim import Account, CashTransaction, EquitySnapshot
from app.engine.types import Valuation
from app.marketdata.types import BarData, date_to_epoch
from app.quant.metrics import MIN_RATIO_TRADES, benchmark_statistics, sharpe_ratio, sortino_ratio, volatility

if TYPE_CHECKING:
    from app.sim.benchmark_since import BenchmarkMark

__all__ = [
    "BenchmarkComparison",
    "BookedDividend",
    "Flows",
    "PerformanceMetrics",
    "PerformanceReport",
    "RoundTrip",
    "SplitMark",
    "TradeStats",
    "booked_after",
    "build_report",
    "compute_metrics",
    "delete_snapshots",
    "flows_since",
    "levels_on",
    "load_snapshots",
    "record_flow",
    "restate",
    "round_trips",
    "session_returns",
    "trade_stats",
    "write_snapshot",
]

FloatArray = NDArray[np.float64]

KIND_EOD: Final = "eod"
KIND_INTRADAY: Final = "intraday"
#: The account right after a deposit or withdrawal. ``net_flow`` is that movement alone; the end-of-day
#: snapshot that follows still carries the whole flow of its day.
KIND_FLOW: Final = "flow"
#: What time-weighted returns are computed from.
PERFORMANCE_KINDS: Final = (KIND_EOD, KIND_FLOW)
_DAYS_PER_YEAR: Final = 365.25
#: Returns of less than a year are not annualized (a good month is not a good year), as in performance reporting.
_MIN_CAGR_YEARS: Final = 365 / _DAYS_PER_YEAR
_ZERO = Decimal("0")
#: Flows are booked in cents; a smaller difference of two sums is rounding noise.
_CENT: Final = 0.005


# --------------------------------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------------------------------


async def booked_after(session: AsyncSession, account_id: int, ts: datetime) -> tuple[Decimal, Decimal | None]:
    """The sum of what was booked on the cash balance after ``ts``, and of the deposits and withdrawals among it
    (``None`` when no money was paid in or out)."""
    rows = await session.execute(
        select(CashTransaction.kind, CashTransaction.amount).where(
            CashTransaction.account_id == account_id, CashTransaction.ts > ts
        )
    )
    entries = [(kind, amount) for kind, amount in rows]
    flows = [amount for kind, amount in entries if kind in ("deposit", "withdrawal")]
    return sum((amount for _, amount in entries), _ZERO), sum(flows, _ZERO) if flows else None


@dataclass(frozen=True, slots=True)
class BookedDividend:
    """A dividend that a close has booked, signed: what the account got, or paid for shares sold short."""

    symbol: str
    amount: Decimal
    #: From when on prices no longer contain it.
    ex_from: datetime


async def restate(
    session: AsyncSession,
    account_id: int,
    closed_at: datetime,
    *,
    financing: Decimal,
    dividends: Sequence[BookedDividend],
    until: datetime,
    shares: tuple[Decimal, Decimal] | None,
    made: Mapping[str, datetime],
) -> None:
    """Add what the close of ``closed_at`` has booked to the earlier valuations that it belongs to.

    ``financing`` was due at the close and belongs to the payments since. A dividend belongs to every value whose prices
    did not contain it any more: some sources publish it on its ex-date or later, and then the closes and payments since
    the shares went ex lack it, unless they have not traded since. Without that, money paid in or out in the meantime
    would thin out or multiply it.

    Shares rest from the close to ``until``, when trading begins again. They had their closing prices all that time,
    although these became known later: ``shares`` is their long and short value (``None`` when it is not known), and
    ``made`` tells when these prices were made. Coins keep the price of the moment.
    """
    of_account = EquitySnapshot.account_id == account_id
    late = [item for item in dividends if item.ex_from <= closed_at and item.amount]
    for item in late:
        since_ex = (of_account, EquitySnapshot.kind.in_((KIND_EOD, KIND_INTRADAY)), EquitySnapshot.ts >= item.ex_from)
        amount = float(item.amount)
        await session.execute(
            update(EquitySnapshot)
            .where(*since_ex, EquitySnapshot.priced_at.is_(None))
            .values(cash=EquitySnapshot.cash + amount, equity=EquitySnapshot.equity + amount)
            .execution_options(synchronize_session=False)
        )
        for point in await session.scalars(
            select(EquitySnapshot).where(*since_ex, EquitySnapshot.priced_at.is_not(None))
        ):
            if not _contains(point, item):
                point.cash += amount
                point.equity += amount
    since = min((closed_at, *(item.ex_from for item in late)))
    payments = await session.scalars(
        select(EquitySnapshot).where(of_account, EquitySnapshot.kind == KIND_FLOW, EquitySnapshot.ts >= since)
    )
    for point in payments:
        rests = closed_at < point.ts < until and shares is not None
        due = float(financing) if point.ts > closed_at else 0.0
        due += sum(float(item.amount) for item in dividends if not _contains(point, item, at_close=rests))
        point.cash += due
        point.equity += due
        if rests and shares is not None:
            long_value, short_value = float(shares[0]), float(shares[1])
            point.equity += (long_value - point.long_value) - (short_value - point.short_value)
            point.long_value, point.short_value = long_value, short_value
            point.priced_at = _moments(made)  # for a dividend that is told later still


def _moments(made: Mapping[str, datetime]) -> dict[str, float]:
    return {symbol: at.timestamp() for symbol, at in sorted(made.items())}


def _contains(point: EquitySnapshot, dividend: BookedDividend, *, at_close: bool = False) -> bool:
    """Whether the account was valued at ``point`` by a price that still contained ``dividend``. ``at_close``: it is
    restated at the closing prices of the last session."""
    if point.ts < dividend.ex_from:
        return True
    made = None if at_close else (point.priced_at or {}).get(dividend.symbol)
    return made is not None and made < dividend.ex_from.timestamp()


async def write_snapshot(
    session: AsyncSession,
    account: Account,
    valuation: Valuation,
    ts: datetime,
    kind: str = KIND_EOD,
    *,
    later_flows: Decimal | None = None,
    older: Mapping[str, datetime] = MappingProxyType({}),
) -> EquitySnapshot:
    """Insert or overwrite the snapshot of ``account`` at ``ts`` (idempotent per timestamp).

    An end-of-day snapshot records the external cash flow since the previous one, derived from the
    account's cumulative net deposits, so it stays correct however often a day is re-processed.

    ``later_flows``, the deposits and withdrawals since ``ts``, are given for a ``valuation`` of that time: the money is
    part of it but not of the day. Without them it is a valuation of now. Payments since ``ts`` are flows of the day
    then, and its snapshot gets a time right after the last of them, because the money has earned nothing before it came.

    ``older``: when the prices of the holdings were made that have not traded in that session (see :func:`restate`).
    """
    net_flow = 0.0
    later = later_flows or _ZERO
    if kind == KIND_EOD:
        booked = await session.scalar(
            select(func.coalesce(func.sum(EquitySnapshot.net_flow), 0.0)).where(
                EquitySnapshot.account_id == account.id, EquitySnapshot.kind == KIND_EOD, EquitySnapshot.ts < ts
            )
        )
        net_flow = float(account.net_deposits - account.starting_cash - later) - float(booked or 0.0)
        if later_flows is None:
            last_flow = await session.scalar(
                select(func.max(EquitySnapshot.ts)).where(
                    EquitySnapshot.account_id == account.id, EquitySnapshot.kind == KIND_FLOW, EquitySnapshot.ts > ts
                )
            )
            if last_flow is not None:
                ts = last_flow + timedelta(microseconds=1)
    row = await session.get(EquitySnapshot, (account.id, ts))
    if row is None:
        row = EquitySnapshot(account_id=account.id, ts=ts)
        session.add(row)
    elif row.kind != KIND_INTRADAY and kind == KIND_INTRADAY:
        return row  # never downgrade a snapshot that performance is computed from
    row.kind = kind
    row.equity = float(valuation.equity - later)
    row.cash = float(valuation.cash - later)
    row.long_value = float(valuation.long_value)
    row.short_value = float(valuation.short_value)
    row.net_flow = net_flow
    row.priced_at = _moments(older) or None
    return row


async def record_flow(
    session: AsyncSession,
    account: Account,
    valuation: Valuation,
    amount: Decimal,
    ts: datetime,
    *,
    shares: tuple[Decimal, Decimal],
    made: Mapping[str, datetime],
) -> None:
    """Value the account right after a deposit (``amount`` > 0) or withdrawal at ``ts``. The row notes the long and the
    short value of the ``shares`` alone, without coins, and when their prices were ``made`` (see :func:`restate`).

    In a replay world the clock stands at the close of the session whose snapshot exists already; the
    movement comes after it, by the smallest step of a timestamp.
    """
    latest = await session.scalar(select(func.max(EquitySnapshot.ts)).where(EquitySnapshot.account_id == account.id))
    if latest is not None and latest >= ts:
        ts = latest + timedelta(microseconds=1)
    session.add(
        EquitySnapshot(
            account_id=account.id,
            ts=ts,
            kind=KIND_FLOW,
            equity=float(valuation.equity),
            cash=float(valuation.cash),
            long_value=float(shares[0]),
            short_value=float(shares[1]),
            net_flow=float(amount),
            priced_at=_moments(made),
        )
    )


async def load_snapshots(
    session: AsyncSession,
    account_id: int,
    *,
    kinds: Collection[str] = (KIND_EOD,),
    start: datetime | None = None,
    limit: int | None = None,
) -> list[EquitySnapshot]:
    """Snapshots in ascending time; with ``limit`` the latest ``limit`` of them."""
    query = select(EquitySnapshot).where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind.in_(kinds))
    if start is not None:
        query = query.where(EquitySnapshot.ts >= start)
    if limit is None:
        return list((await session.scalars(query.order_by(EquitySnapshot.ts))).all())
    rows = (await session.scalars(query.order_by(EquitySnapshot.ts.desc()).limit(limit))).all()
    return list(reversed(rows))


async def delete_snapshots(session: AsyncSession, account_id: int) -> None:
    await session.execute(delete(EquitySnapshot).where(EquitySnapshot.account_id == account_id))


@dataclass(frozen=True, slots=True)
class Flows:
    """What the deposits and withdrawals after some moment did to an account's equity."""

    #: Equity right after them relative to right before them, multiplied over all of them (1.0: none).
    scale: float
    #: When the last of them was valued; the moment itself when there was none.
    until: datetime


async def flows_since(session: AsyncSession, account_id: int, since: datetime) -> Flows | None:
    """The external cash flows after ``since``. A former equity times ``scale`` is comparable with the
    present one. ``None`` when nothing is: the account was reset or had no equity in between."""
    base = await session.scalar(
        select(func.max(EquitySnapshot.ts)).where(
            EquitySnapshot.account_id == account_id, EquitySnapshot.kind == KIND_EOD, EquitySnapshot.ts <= since
        )
    )
    if base is None:
        return None
    scale, valued_flow, until = 1.0, 0.0, since
    for point in await load_snapshots(session, account_id, kinds=PERFORMANCE_KINDS, start=base):
        moved = point.kind == KIND_FLOW
        flow = point.net_flow if moved else point.net_flow - valued_flow
        valued_flow = valued_flow + flow if moved else 0.0
        if point.ts <= since or abs(flow) < _CENT:
            continue
        before = point.equity - flow
        if before <= 0 or point.equity <= 0:
            return None
        scale *= point.equity / before
        until = point.ts
    return Flows(scale, until)


# --------------------------------------------------------------------------------------------------
# Return metrics
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    """Metrics of one return series. Fractions, not percentages; ``None`` when not computable or when the
    series is too short for the figure to mean anything."""

    periods: int
    total_return: float
    #: ``None`` for a history of less than a year.
    cagr: float | None
    volatility: float | None
    sharpe: float | None
    sortino: float | None
    #: Largest peak-to-trough decline as a non-positive fraction (-0.25 = a 25 % drawdown).
    max_drawdown: float
    best_period: float | None
    worst_period: float | None


class SnapshotLike(Protocol):
    """What :func:`session_returns` reads from a snapshot."""

    @property
    def kind(self) -> str: ...
    @property
    def equity(self) -> float: ...
    @property
    def net_flow(self) -> float: ...


def session_returns(points: Sequence[SnapshotLike]) -> FloatArray:
    """Time-weighted returns between consecutive end-of-day snapshots, chained over the snapshots taken at
    the deposits and withdrawals between them.

    ``points`` are ascending and start with an end-of-day snapshot. An interval that starts without equity
    has no defined return and counts as zero. More than everything cannot be lost: who owes money at the end of an
    interval has a return of -100 percent, and nothing that comes later makes up for it.
    """
    returns: list[float] = []
    growth, valued_flow = 1.0, 0.0
    for before, point in pairwise(points):
        flow = point.net_flow if point.kind == KIND_FLOW else point.net_flow - valued_flow
        if before.equity > 0:
            growth *= max(0.0, (point.equity - flow) / before.equity)
        if point.kind == KIND_FLOW:
            valued_flow += flow
        else:
            returns.append(growth - 1.0)
            growth, valued_flow = 1.0, 0.0
    return np.asarray(returns, dtype=np.float64)


def _growth(returns: FloatArray) -> FloatArray:
    """Value of one unit invested at the start, including the starting point."""
    curve: FloatArray = np.concatenate(([1.0], np.cumprod(1.0 + returns)))
    return curve


def compute_metrics(
    returns: FloatArray, *, years: float, risk_free_rate: float = 0.0, periods_per_year: int = 252
) -> PerformanceMetrics:
    """Metrics of period ``returns`` spanning ``years`` calendar years.

    Volatility, Sharpe and Sortino follow :mod:`app.quant.metrics` and need its minimum number of returns.
    """
    count = len(returns)
    if count == 0:
        return PerformanceMetrics(0, 0.0, None, None, None, None, 0.0, None, None)
    curve = _growth(returns)
    total = float(curve[-1] - 1.0)
    cagr = None
    if years >= _MIN_CAGR_YEARS and curve[-1] > 0:
        cagr = float(curve[-1] ** (1.0 / years) - 1.0)
    peaks = np.maximum.accumulate(curve)
    drawdown = float(np.min(curve / peaks - 1.0))

    return PerformanceMetrics(
        periods=count,
        total_return=total,
        cagr=cagr,
        volatility=volatility(returns, periods_per_year),
        sharpe=sharpe_ratio(returns, periods_per_year, risk_free_rate),
        sortino=sortino_ratio(returns, periods_per_year, risk_free_rate),
        max_drawdown=drawdown,
        best_period=float(np.max(returns)),
        worst_period=float(np.min(returns)),
    )


# --------------------------------------------------------------------------------------------------
# Round trips
# --------------------------------------------------------------------------------------------------


class FillLike(Protocol):
    """What :func:`round_trips` reads from a fill (ORM rows and engine fills both qualify)."""

    @property
    def symbol(self) -> str: ...
    @property
    def side(self) -> str: ...
    @property
    def qty(self) -> Decimal: ...
    @property
    def price(self) -> Decimal: ...
    @property
    def commission(self) -> Decimal: ...
    @property
    def realized_pnl(self) -> Decimal: ...
    @property
    def ts(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class RoundTrip:
    """A position from the fill that opened it to the fill that closed it (or still open)."""

    symbol: str
    direction: str  # long | short
    #: Total quantity bought (long) or sold short over the life of the position.
    qty: Decimal
    entry_ts: datetime
    exit_ts: datetime | None
    entry_price: Decimal
    exit_price: Decimal | None
    #: Realized profit before fees.
    realized_pnl: Decimal
    fees: Decimal
    is_open: bool

    @property
    def net_pnl(self) -> Decimal:
        return self.realized_pnl - self.fees

    @property
    def holding_seconds(self) -> float | None:
        return None if self.exit_ts is None else (self.exit_ts - self.entry_ts).total_seconds()


@dataclass(slots=True)
class _OpenTrip:
    symbol: str
    direction: str
    entry_ts: datetime
    position: Decimal = _ZERO  # absolute open quantity
    opened_qty: Decimal = _ZERO
    opened_notional: Decimal = _ZERO
    closed_qty: Decimal = _ZERO
    closed_notional: Decimal = _ZERO
    realized: Decimal = _ZERO
    fees: Decimal = _ZERO

    def finish(self, exit_ts: datetime | None) -> RoundTrip:
        return RoundTrip(
            symbol=self.symbol,
            direction=self.direction,
            qty=self.opened_qty,
            entry_ts=self.entry_ts,
            exit_ts=exit_ts,
            entry_price=self.opened_notional / self.opened_qty,
            exit_price=None if self.closed_qty == 0 else self.closed_notional / self.closed_qty,
            realized_pnl=self.realized,
            fees=self.fees,
            is_open=exit_ts is None,
        )


@dataclass(frozen=True, slots=True)
class SplitMark:
    """A split on the books of an account: fills before ``ts`` count shares on the old basis."""

    symbol: str
    ts: datetime
    ratio: Decimal
    #: The smallest quantity the account could keep; the rest was settled in cash.
    quantum: Decimal
    #: That rest, a signed part of a new share, and the cash posted for it.
    fraction: Decimal = _ZERO
    cash: Decimal = _ZERO
    #: The day of the price that it was settled at, which contains the dividends of later ex-dates.
    priced: date | None = None
    #: Signed new shares that were closed beyond the position before anybody knew of the split, and the cash that was
    #: posted for them. They were settled at the price they were closed at, as if nothing had been.
    beyond: Decimal = _ZERO
    returned: Decimal = _ZERO


def round_trips(fills: Sequence[FillLike], splits: Sequence[SplitMark] = ()) -> list[RoundTrip]:
    """Reconstruct round trips from fills given in execution order and the splits (ascending) between them.

    A fill that takes a position through zero closes one trip and opens the next; its commission is
    split by quantity. Trips still open are returned last-in-order with ``is_open`` set. Quantities and
    prices of a trip that spans a split are on the new basis.
    """
    open_trips: dict[str, _OpenTrip] = {}
    done: list[RoundTrip] = []
    waiting = deque(splits)

    def split_before(ts: datetime | None) -> None:
        while waiting and (ts is None or waiting[0].ts <= ts):
            split = waiting.popleft()
            trip = open_trips.get(split.symbol)
            if trip is None:
                continue
            trip.opened_qty *= split.ratio
            trip.closed_qty *= split.ratio
            trip.position = floor_to(trip.position * split.ratio, split.quantum) + abs(split.beyond)
            trip.realized += split.returned
            if trip.position == 0:
                done.append(trip.finish(split.ts))
                del open_trips[split.symbol]

    for fill in fills:
        split_before(fill.ts)
        remaining = fill.qty
        buy = fill.side == "buy"
        trip = open_trips.get(fill.symbol)
        if trip is not None and (trip.direction == "long") != buy:
            closing = min(remaining, trip.position)
            share = closing / fill.qty
            trip.position -= closing
            trip.closed_qty += closing
            trip.closed_notional += closing * fill.price
            trip.realized += fill.realized_pnl
            trip.fees += fill.commission * share
            remaining -= closing
            if trip.position == 0:
                done.append(trip.finish(fill.ts))
                del open_trips[fill.symbol]
                trip = None
        if remaining > 0:
            if trip is None:
                trip = open_trips[fill.symbol] = _OpenTrip(fill.symbol, "long" if buy else "short", fill.ts)
            trip.position += remaining
            trip.opened_qty += remaining
            trip.opened_notional += remaining * fill.price
            trip.fees += fill.commission * (remaining / fill.qty)
    split_before(None)
    done.extend(trip.finish(None) for trip in open_trips.values())
    return done


@dataclass(frozen=True, slots=True)
class TradeStats:
    closed: int
    open: int
    wins: int
    losses: int
    #: This and the profit factor: ``None`` for fewer than ``MIN_RATIO_TRADES`` closed round trips.
    win_rate: float | None
    #: Gross profit divided by gross loss (``None`` without losing trades).
    profit_factor: float | None
    average_win: float | None
    average_loss: float | None
    average_holding_days: float | None


def trade_stats(trips: Sequence[RoundTrip]) -> TradeStats:
    closed = [trip for trip in trips if not trip.is_open]
    results = [float(trip.net_pnl) for trip in closed]
    wins = [value for value in results if value > 0]
    losses = [value for value in results if value < 0]
    holding = [trip.holding_seconds for trip in closed if trip.holding_seconds is not None]
    enough = len(closed) >= MIN_RATIO_TRADES
    return TradeStats(
        closed=len(closed),
        open=len(trips) - len(closed),
        wins=len(wins),
        losses=len(losses),
        win_rate=len(wins) / len(closed) if enough else None,
        profit_factor=sum(wins) / -sum(losses) if enough and losses else None,
        average_win=sum(wins) / len(wins) if wins else None,
        average_loss=sum(losses) / len(losses) if losses else None,
        average_holding_days=sum(holding) / len(holding) / 86_400 if holding else None,
    )


# --------------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BenchmarkComparison:
    symbol: str
    metrics: PerformanceMetrics
    #: Account return minus benchmark return over the same snapshots.
    excess_return: float
    beta: float | None
    correlation: float | None
    #: Benchmark value indexed to 1.0 at the first snapshot, one entry per snapshot.
    curve: list[float] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PerformanceReport:
    start: datetime | None
    end: datetime | None
    start_equity: float | None
    end_equity: float | None
    #: Deposits minus withdrawals after the first snapshot.
    net_flow: float
    metrics: PerformanceMetrics
    trades: TradeStats
    benchmark: BenchmarkComparison | None
    #: Snapshot timestamps and the account's time-weighted value indexed to 1.0 at the first snapshot.
    timestamps: list[datetime] = field(default_factory=list)
    curve: list[float] = field(default_factory=list)


def _session_day(ts: datetime) -> date:
    return ts.astimezone(UTC).date()


def levels_on(bars: BarData, days: Sequence[date]) -> FloatArray | None:
    """The last close on or before each day; ``None`` unless every day has one."""
    if bars.is_empty:
        return None
    keys = np.asarray([date_to_epoch(day) for day in days], dtype=np.int64)
    index = np.searchsorted(bars.ts, keys, side="right") - 1
    if int(index.min()) < 0:
        return None
    levels: FloatArray = bars.close[index]
    return levels if bool(np.all(levels > 0)) else None


def _compare(
    symbol: str,
    bars: BarData,
    start: BenchmarkMark,
    days: Sequence[date],
    returns: FloatArray,
    account: PerformanceMetrics,
    *,
    years: float,
    risk_free_rate: float,
    periods_per_year: int,
) -> BenchmarkComparison | None:
    levels = levels_on(bars, [start.session, *days])
    if levels is None or len(levels) < 2:
        return None
    levels = np.concatenate((levels[:1] * start.factor, levels[1:]))
    bench_returns: FloatArray = levels[1:] / levels[:-1] - 1.0
    metrics = compute_metrics(
        bench_returns, years=years, risk_free_rate=risk_free_rate, periods_per_year=periods_per_year
    )
    relation = benchmark_statistics(returns, bench_returns, periods_per_year, risk_free_rate)
    return BenchmarkComparison(
        symbol=symbol,
        metrics=metrics,
        excess_return=account.total_return - metrics.total_return,
        beta=relation.beta,
        correlation=relation.correlation,
        curve=[float(value) for value in levels / levels[0]],
    )


def build_report(
    snapshots: Sequence[EquitySnapshot],
    fills: Sequence[FillLike],
    *,
    splits: Sequence[SplitMark] = (),
    benchmark_symbol: str = "",
    benchmark_start: BenchmarkMark | None = None,
    benchmark_bars: BarData | None = None,
    risk_free_rate: float = 0.0,
    periods_per_year: int = 252,
) -> PerformanceReport:
    """The performance report of an account from its end-of-day and flow snapshots (ascending) and its fills.

    ``benchmark_start`` tells where the benchmark stood at the first snapshot. ``benchmark_bars`` are closes with
    dividends reinvested, because the account's equity contains its dividends.
    """
    trades = trade_stats(round_trips(fills, splits))
    points = list(dropwhile(lambda row: row.kind != KIND_EOD, snapshots))
    snapshots = [row for row in points if row.kind == KIND_EOD]
    if not snapshots:
        empty = compute_metrics(np.empty(0, dtype=np.float64), years=0.0)
        return PerformanceReport(None, None, None, None, 0.0, empty, trades, None)

    equity = np.asarray([row.equity for row in snapshots], dtype=np.float64)
    flows = np.asarray([row.net_flow for row in snapshots], dtype=np.float64)
    timestamps = [row.ts for row in snapshots]
    returns = session_returns(points)
    years = (timestamps[-1] - timestamps[0]).total_seconds() / 86_400 / _DAYS_PER_YEAR
    metrics = compute_metrics(returns, years=years, risk_free_rate=risk_free_rate, periods_per_year=periods_per_year)
    benchmark = None
    if benchmark_bars is not None and benchmark_start is not None:
        benchmark = _compare(
            benchmark_symbol,
            benchmark_bars,
            benchmark_start,
            [_session_day(ts) for ts in timestamps[1:]],
            returns,
            metrics,
            years=years,
            risk_free_rate=risk_free_rate,
            periods_per_year=periods_per_year,
        )
    return PerformanceReport(
        start=timestamps[0],
        end=timestamps[-1],
        start_equity=float(equity[0]),
        end_equity=float(equity[-1]),
        net_flow=float(flows[1:].sum()),
        metrics=metrics,
        trades=trades,
        benchmark=benchmark,
        timestamps=timestamps,
        curve=[float(value) for value in _growth(returns)],
    )
