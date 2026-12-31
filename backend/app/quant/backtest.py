"""The event-driven backtester (design ``04-quant.md`` §4).

One loop over the master calendar drives the same engine the simulator uses::

    for each bar t in the tested window:
        pay dividends with ex-date t
        match working orders against bar t          (open first, then intrabar levels; sells before buys)
        mark to market at the close, accrue financing, check margin, record equity
        expire day orders
        decisions = runner.decide(prepared, t, portfolio, state)
        submit the resulting orders                  (they can fill from bar t + 1)

Decisions at the close of ``t`` are stamped with the key of bar ``t`` and the engine only matches orders
accepted before a bar, so nothing decided on a bar can trade on it. Bars before ``config.start`` warm the
indicators up and are never traded. Positions still open at the end are valued at the last close.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import numpy as np

from app.core.money import D, div, money, mul
from app.core.text import counted, day_text
from app.engine import book
from app.engine.types import (
    AccountSettings,
    AccountState,
    Bar,
    Effects,
    Fill,
    InstrumentInfo,
    Order,
    OrderStatus,
    RejectReason,
    Side,
)
from app.marketdata.returns import total_return_closes
from app.marketdata.types import SECONDS_PER_DAY, ActionData, BarData, date_to_epoch, epoch_to_date
from app.quant.expr import EvaluationStopped
from app.quant.metrics import MIN_RATIO_TRADES, compute_metrics, drawdown_series, monthly_returns, short_history_note
from app.quant.results import (
    EXIT_REASONS,
    BacktestResult,
    EquityCurve,
    FillRecord,
    FloatArray,
    IntArray,
    Marker,
    OrderRecord,
    SymbolSeries,
    SymbolSummary,
    Trade,
)
from app.quant.runner import (
    Prepared,
    StrategyRunner,
    closing_marks,
    portfolio_view,
    submit_intents,
)
from app.quant.spec import BacktestConfig, StrategySpec

#: Longest tested window: 30 years of daily bars.
MAX_BARS = 30 * 366
#: Rows of the order, fill and trade logs kept in a result.
MAX_LOG_ROWS = 5000
#: Total number of chart points (all symbols and lines) kept in a result.
SERIES_POINT_BUDGET = 60_000
MAX_MARKERS_PER_SYMBOL = 2000
FEW_TRADES = 30
SURVIVORSHIP_NOTE = (
    "A hand-picked universe of instruments that are listed today carries survivorship bias: companies that "
    "failed or were delisted are missing, so results tend to look better than they would have been in real time."
)
_CANCEL_CHECK_BARS = 32
_NO_SHORT_SALES = (
    "short selling was not allowed in this test. It takes a margin account with “Allow short selling” switched on"
)
#: Why the engine refused orders of a test, in words. The order log keeps the codes.
_REFUSED_BECAUSE: Mapping[str, str] = {
    # Short entries are the only sales that may exceed the position: the runner marks every other one reduce-only.
    RejectReason.INSUFFICIENT_POSITION: _NO_SHORT_SALES,
    RejectReason.NOT_SHORTABLE: "the instrument cannot be sold short",
    RejectReason.INSUFFICIENT_BUYING_POWER: "the buying power did not cover the size of the position",
    RejectReason.TOO_MANY_ORDERS: "the account had as many open orders as it may have",
    RejectReason.LIQUIDITY_GUARD: "the price of the share was below 1.00, or the order too large for the usual volume",
    RejectReason.MARGIN_CALL: "in a margin call only orders that reduce a position are accepted",
    RejectReason.NOT_TRADABLE: "the instrument can only be watched, like every index",
    RejectReason.CURRENCY_MISMATCH: "the instrument is not quoted in the currency of the account",
    RejectReason.NO_MARKET_DATA: "the instrument had no price",
}
#: Why entries that were accepted did not fill at the next open.
_UNFILLED_BECAUSE: Mapping[str, str] = {
    RejectReason.NOTIONAL_TOO_SMALL: "the amount was too small for the smallest quantity the account may trade",
    RejectReason.INSUFFICIENT_FUNDS: "the account could not pay for the smallest quantity it may trade",
}


class BacktestError(ValueError):
    """The backtest cannot run with this configuration or data (for example no bars in the window)."""


class BacktestCancelled(Exception):
    """``should_cancel`` returned true while the backtest was running."""


@dataclass(frozen=True, slots=True)
class ParameterChange:
    """New parameter values that decide from the close of the first bar on or after ``day``.

    Positions and working orders stay as they are. Values that differ from the ones in force restart the
    strategy's own memory (the drawdown stop and the rebalance schedule), like a bot that is moved to a new
    strategy version. ``params=None`` means that the strategy makes no decisions.
    """

    day: date
    params: Mapping[str, float] | None


def run_backtest(
    spec: StrategySpec | Mapping[str, Any],
    config: BacktestConfig,
    bars: Mapping[str, BarData],
    *,
    actions: Iterable[ActionData] | None = None,
    instruments: Mapping[str, InstrumentInfo] | None = None,
    benchmark: BarData | None = None,
    progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    changes: Sequence[ParameterChange] = (),
    log_rows: int = MAX_LOG_ROWS,
) -> BacktestResult:
    """Run ``spec`` over ``[config.start, config.end]`` on ``bars`` (symbol → daily bars).

    ``bars`` should start early enough before ``config.start`` for the indicators to warm up (see
    ``StrategyRunner.warmup_bars``) and must contain every symbol of ``StrategyRunner.data_symbols`` that
    has data. ``actions`` are corporate actions of any symbols; only cash dividends are used (bars are
    split-adjusted). ``instruments`` describes the traded symbols (plain equities when omitted).
    ``benchmark`` is compared as buy-and-hold with dividends reinvested. ``progress`` receives fractions
    in ``[0, 1]``; when ``should_cancel`` returns true the run stops with :class:`BacktestCancelled`.
    ``changes`` replaces the parameters of ``config`` during the run (ascending by day); the charted
    indicators are those of ``config``. The order, fill and trade logs keep at most ``log_rows`` rows.

    Raises :class:`~app.quant.compiler.SpecError` for an unusable spec and :class:`BacktestError` when
    there is nothing to test.
    """
    runner = StrategyRunner(spec, config.params, symbols=config.symbols)
    try:
        prepared = runner.prepare(bars, should_stop=should_cancel)
    except EvaluationStopped:
        raise BacktestCancelled("the backtest was cancelled") from None
    first, last = _window(prepared, config)
    try:
        settings = AccountSettings.from_dict(config.settings)
    except (ValueError, TypeError, AttributeError) as exc:
        raise BacktestError(f"invalid account settings: {exc}") from exc
    capital = money(config.initial_capital)
    state = AccountState(kind=config.account_kind, cash=capital, settings=settings, net_deposits=capital)
    known = dict(instruments or {})
    instrument_map = {symbol: known.get(symbol) or InstrumentInfo(symbol) for symbol in prepared.traded}
    action_list = list(actions or ())
    payouts = _dividends_by_bar(action_list, prepared, first, last)

    count = last - first + 1
    equity = np.empty(count, dtype=np.float64)
    cash = np.empty(count, dtype=np.float64)
    exposure = np.empty(count, dtype=np.float64)
    journal = _Journal(prepared, first)
    strategy_state: dict[str, Any] = {}
    drawdown_stopped = False
    decider: tuple[StrategyRunner, Prepared] | None = (runner, prepared)
    pending = list(changes)
    marks: dict[str, Decimal] = {}
    report_every = max(1, count // 100)

    for index in range(first, last + 1):
        offset = index - first
        if should_cancel is not None and offset % _CANCEL_CHECK_BARS == 0 and should_cancel():
            raise BacktestCancelled("the backtest was cancelled")
        stamp = int(prepared.ts[index])
        ts = datetime.fromtimestamp(stamp, tz=UTC)
        effects = Effects()

        for symbol, per_share in payouts.get(index, ()):
            book.apply_dividend(state, symbol, per_share, ts, effects)

        waiting = _waiting_symbols(prepared, index, state, rotation=runner.spec.mode == "rebalance")
        if state.orders:
            session = _bars_at(prepared, index, ts, {order.symbol for order in state.orders.values()} - waiting)
            book.process_bar(state, instrument_map, session, marks, ts, ts, effects)

        marks = closing_marks(prepared, index, state.positions)
        if state.kind == "margin":
            # Like the simulator: today's close is financed until the next bar.
            days = (int(prepared.ts[index + 1]) - stamp) // SECONDS_PER_DAY if index < last else 0
            book.accrue_financing(state, marks, days, ts, effects)
            valuation = book.evaluate_margin(state, instrument_map, marks, ts, effects, liquidate=True)
        else:
            valuation = book.valuation(state, marks)
        equity[offset] = float(valuation.equity)
        cash[offset] = float(valuation.cash)
        exposure[offset] = float(valuation.gross_value / valuation.equity) if valuation.equity > 0 else 0.0

        seen_events = len(effects.events)
        book.end_of_bar(state, ts, effects, closed=waiting)
        if len(effects.events) != seen_events or effects.new_orders:
            valuation = book.valuation(state, marks)  # expiries and liquidation orders change buying power

        due: ParameterChange | None = None
        while pending and date_to_epoch(pending[0].day) <= stamp:
            due = pending.pop(0)
        if due is not None:
            changed = _decider_for(due, spec, config, bars, decider, should_cancel)
            if changed is not decider:
                decider, strategy_state = changed, {}

        if index < last and decider is not None:
            decision = decider[0].decide(decider[1], index, portfolio_view(state, valuation), strategy_state)
            strategy_state = decision.state
            drawdown_stopped = drawdown_stopped or bool(strategy_state.get("halted"))
            journal.note(decision.notes)
            if decision.intents:
                submission = submit_intents(
                    state, decision.intents, instrument_map, marks, ts, effects, source="backtest"
                )
                journal.note(f"{intent.symbol}: order skipped, {reason}" for intent, reason in submission.skipped)

        journal.record(effects, index, stamp)
        if state.orders:
            state.orders = {key: order for key, order in state.orders.items() if order.is_open}
        if progress is not None and (offset % report_every == 0 or index == last):
            progress((offset + 1) / count)

    window_ts = prepared.ts[first : last + 1]
    final_marks = {symbol: float(mark) for symbol, mark in marks.items()}
    open_trades = journal.open_trades(final_marks, last, int(prepared.ts[last]))
    closed = journal.trades
    bench_curve = benchmark_curve(benchmark, action_list, window_ts, float(capital))
    metrics = compute_metrics(
        window_ts,
        equity,
        exposure=exposure,
        benchmark=bench_curve,
        trade_pnl=[trade.pnl for trade in closed],
        trade_returns=[trade.return_pct for trade in closed],
        trade_bars=[trade.bars_held for trade in closed],
        open_trades=len(open_trades),
        traded_notional=journal.traded_notional,
        fees=float(state.fees_paid),
        dividends=float(state.dividends),
        financing=float(state.financing),
        risk_free=config.risk_free_rate,
    )
    warnings = _warnings(runner, prepared, bars, config, first, last, benchmark, bench_curve, journal, state, log_rows)
    if drawdown_stopped:
        until = " until its parameters changed" if changes else ""
        warnings.append(
            f"The drawdown stop was triggered: the strategy closed its positions and stopped trading{until}."
        )
    if metrics.trades < FEW_TRADES:
        warnings.append(
            f"Only {metrics.trades} closed {'trade' if metrics.trades == 1 else 'trades'}: trade statistics and risk-adjusted ratios of so few trades "
            "are not reliable."
            + ("" if metrics.trades >= MIN_RATIO_TRADES else f" Win rate and profit factor need {MIN_RATIO_TRADES}.")
        )
    warnings.append(SURVIVORSHIP_NOTE)

    all_trades = [*closed, *open_trades]
    return BacktestResult(
        name=runner.spec.name,
        mode=runner.spec.mode,
        symbols=prepared.symbols,
        params=dict(runner.params),
        start=epoch_to_date(int(window_ts[0])),
        end=epoch_to_date(int(window_ts[-1])),
        initial_capital=float(capital),
        account_kind=config.account_kind,
        metrics=metrics,
        equity=EquityCurve(
            ts=np.array(window_ts, dtype=np.int64),
            equity=equity,
            cash=cash,
            exposure=exposure,
            drawdown=drawdown_series(equity),
            benchmark=bench_curve,
        ),
        trades=tuple(all_trades[-log_rows:]),
        orders=tuple(journal.order_records(log_rows)),
        fills=tuple(journal.fills[:log_rows]),
        per_symbol=tuple(journal.per_symbol(all_trades, float(capital))),
        monthly_returns=monthly_returns(window_ts, equity),
        series=_chart_series(prepared, first, last, journal),
        warnings=tuple(warnings),
        orders_total=len(journal.orders),
        fills_total=len(journal.fills),
        final_state=strategy_state,
    )


# --------------------------------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------------------------------


def _window(prepared: Prepared, config: BacktestConfig) -> tuple[int, int]:
    """First and last master-calendar index of the tested window."""
    if len(prepared) == 0:
        raise BacktestError("there is no market data for the strategy's symbols")
    first = prepared.index_on_or_after(config.start)
    last = prepared.index_at_or_before(config.end) if config.end is not None else len(prepared) - 1
    if first > last:
        start, end = day_text(config.start), "the end" if config.end is None else day_text(config.end)
        available = " to ".join(day_text(epoch_to_date(int(prepared.ts[index]))) for index in (0, -1))
        raise BacktestError(f"no bars between {start} and {end}; data covers {available}")
    if last - first + 1 > MAX_BARS:
        raise BacktestError(f"the window has {last - first + 1} bars; the limit is {MAX_BARS} (30 years of daily bars)")
    return first, last


def _decider_for(
    change: ParameterChange,
    spec: StrategySpec | Mapping[str, Any],
    config: BacktestConfig,
    bars: Mapping[str, BarData],
    current: tuple[StrategyRunner, Prepared] | None,
    should_cancel: Callable[[], bool] | None,
) -> tuple[StrategyRunner, Prepared] | None:
    """The runner and its evaluated rules after ``change``; ``current`` itself when nothing differs."""
    if change.params is None:
        return None
    runner = StrategyRunner(spec, {**config.params, **change.params}, symbols=config.symbols)
    if current is not None and runner.params == current[0].params:
        return current
    try:
        return runner, runner.prepare(bars, should_stop=should_cancel)
    except EvaluationStopped:
        raise BacktestCancelled("the backtest was cancelled") from None


def _dividends_by_bar(
    actions: Iterable[ActionData], prepared: Prepared, first: int, last: int
) -> dict[int, list[tuple[str, Decimal]]]:
    """Cash dividends of traded symbols by the bar they are paid on: the first bar keyed on or after
    the ex-date (positions held at the previous close receive them before that bar is matched)."""
    out: dict[int, list[tuple[str, Decimal]]] = {}
    traded = set(prepared.traded)
    for action in actions:
        if action.kind != "dividend" or action.symbol not in traded:
            continue
        if not math.isfinite(action.value) or action.value <= 0:
            continue
        index = prepared.index_on_or_after(action.ex_date)
        if first <= index <= last:
            out.setdefault(index, []).append((action.symbol, D(action.value)))
    return out


def _bars_at(prepared: Prepared, index: int, ts: datetime, symbols: Iterable[str]) -> dict[str, Bar]:
    out: dict[str, Bar] = {}
    for symbol in symbols:
        data = prepared.data[symbol]
        if data.has_bar[index]:
            out[symbol] = Bar(
                ts,
                float(data.open[index]),
                float(data.high[index]),
                float(data.low[index]),
                float(data.close[index]),
                float(data.volume[index]),
            )
    return out


def _waiting_symbols(prepared: Prepared, index: int, state: AccountState, *, rotation: bool) -> set[str]:
    """Symbols whose orders wait on this bar: their market holds no session. With ``rotation`` the buys of a
    rebalance wait together with a sale that cannot be made yet, because it pays for them."""
    waiting = {symbol for symbol in prepared.traded if not prepared.data[symbol].session[index]}
    working = [order for order in state.orders.values() if order.is_working]
    if rotation and any(order.side is Side.SELL and order.symbol in waiting for order in working):
        waiting |= {order.symbol for order in working if order.side is Side.BUY}
    return waiting


def benchmark_curve(
    benchmark: BarData | None, actions: Iterable[ActionData], window_ts: IntArray, capital: float
) -> FloatArray | None:
    """Buy-and-hold of the benchmark with dividends reinvested, indexed to ``capital`` at the first
    window bar that has benchmark data (``NaN`` before it)."""
    if benchmark is None or len(benchmark) == 0:
        return None
    index_level = total_return_closes(benchmark, actions)
    last = np.searchsorted(benchmark.ts, window_ts, side="right") - 1
    level = np.where(last >= 0, index_level[np.maximum(last, 0)], np.nan)
    defined = np.flatnonzero(np.isfinite(level))
    if len(defined) == 0:
        return None
    curve: FloatArray = capital * level / level[defined[0]]
    return curve


# --------------------------------------------------------------------------------------------------
# Journal: logs, round trips, per-symbol figures
# --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Lot:
    """The open part of a position as the trade log sees it."""

    long: bool
    qty: Decimal
    cost: Decimal
    fees: Decimal
    #: Average price of the opening fills.
    price: Decimal
    entry_ts: int
    entry_index: int


class _Journal:
    """Collects what the engine reports while the loop runs."""

    def __init__(self, prepared: Prepared, first: int) -> None:
        self._prepared = prepared
        self._first = first
        self.orders: list[Order] = []
        self._by_id: dict[int, Order] = {}
        self.fills: list[FillRecord] = []
        self.trades: list[Trade] = []
        self.markers: dict[str, list[Marker]] = {}
        self.notes: Counter[str] = Counter()
        self.notices: Counter[str] = Counter()
        self.dividends: defaultdict[str, float] = defaultdict(float)
        self.fees: defaultdict[str, float] = defaultdict(float)
        self.traded_notional = 0.0
        self._lots: dict[str, _Lot] = {}

    def note(self, notes: Iterable[str]) -> None:
        for text in notes:
            # "AAPL: long_entry skipped, … (available 1.00, …)" → count the message without the symbol
            # and without the figures in parentheses.
            prefix, separator, rest = text.partition(": ")
            message = rest if separator and " " not in prefix else text
            self.notes[message.split(" (", 1)[0]] += 1

    def record(self, effects: Effects, index: int, stamp: int) -> None:
        for order in effects.new_orders:
            self.orders.append(order)
            self._by_id[order.id] = order
        for kind, _text in effects.notices:
            self.notices[kind] += 1
        for entry in effects.cash:
            if entry.kind == "dividend":
                self.dividends[entry.ref_id] += float(entry.amount)
        for fill in effects.fills:
            self._on_fill(fill, index, stamp)

    def _reason(self, order_id: int) -> str:
        """Why the order existed: a bracket leg name, ``liquidation``, or the strategy's tag."""
        order = self._by_id.get(order_id)
        if order is None:
            return ""
        if order.meta.get("leg"):
            return str(order.meta["leg"])
        if order.meta.get("liquidation"):
            return "liquidation"
        return str(order.meta.get("tag", ""))

    def _bars_held(self, symbol: str, lot: _Lot, index: int) -> int:
        """Bars of the symbol after the one the position was opened on."""
        return int(np.count_nonzero(self._prepared.data[symbol].has_bar[lot.entry_index + 1 : index + 1]))

    def _on_fill(self, fill: Fill, index: int, stamp: int) -> None:
        reason = self._reason(fill.order_id)
        buy = fill.side is Side.BUY
        self.fills.append(
            FillRecord(
                fill.order_id,
                stamp,
                fill.symbol,
                fill.side.value,
                float(fill.qty),
                float(fill.price),
                float(fill.commission),
                float(fill.realized_pnl),
            )
        )
        self.markers.setdefault(fill.symbol, []).append(
            Marker(stamp, fill.side.value, float(fill.price), float(fill.qty), reason)
        )
        self.traded_notional += float(fill.notional)
        self.fees[fill.symbol] += float(fill.commission)

        lot = self._lots.get(fill.symbol)
        if lot is None or lot.long == buy:
            if lot is None:
                self._lots[fill.symbol] = _Lot(buy, fill.qty, fill.notional, fill.commission, fill.price, stamp, index)
            else:
                lot.price = div(mul(lot.price, lot.qty) + mul(fill.price, fill.qty), lot.qty + fill.qty)
                lot.qty += fill.qty
                lot.cost += fill.notional
                lot.fees += fill.commission
            return
        closing = min(fill.qty, lot.qty)
        whole_fill = closing == fill.qty
        exit_notional = fill.notional if whole_fill else money(mul(closing, fill.price))
        exit_fee = fill.commission if whole_fill else div(mul(fill.commission, closing), fill.qty)
        whole_lot = closing == lot.qty
        entry_cost = lot.cost if whole_lot else money(div(mul(lot.cost, closing), lot.qty))
        entry_fee = lot.fees if whole_lot else div(mul(lot.fees, closing), lot.qty)
        gross = exit_notional - entry_cost if lot.long else entry_cost - exit_notional
        net = gross - entry_fee - exit_fee
        self.trades.append(
            Trade(
                symbol=fill.symbol,
                side="long" if lot.long else "short",
                entry_ts=lot.entry_ts,
                exit_ts=stamp,
                entry_price=float(lot.price),
                exit_price=float(fill.price),
                qty=float(closing),
                pnl=float(net),
                return_pct=float(div(net, entry_cost)) if entry_cost > 0 else 0.0,
                bars_held=self._bars_held(fill.symbol, lot, index),
                exit_reason=reason if reason in EXIT_REASONS else "signal",
                commission=float(entry_fee + exit_fee),
            )
        )
        lot.qty -= closing
        lot.cost -= entry_cost
        lot.fees -= entry_fee
        if lot.qty <= 0:
            del self._lots[fill.symbol]
            rest = fill.qty - closing
            if rest > 0:  # the fill crossed through zero and opened the opposite position
                self._lots[fill.symbol] = _Lot(
                    buy, rest, fill.notional - exit_notional, fill.commission - exit_fee, fill.price, stamp, index
                )

    def open_trades(self, marks: Mapping[str, float], index: int, stamp: int) -> list[Trade]:
        """Positions still held at the end, valued at the last close."""
        out: list[Trade] = []
        for symbol, lot in self._lots.items():
            qty, cost = float(lot.qty), float(lot.cost)
            mark = marks.get(symbol, cost / qty if qty else 0.0)
            gross = qty * mark - cost if lot.long else cost - qty * mark
            net = gross - float(lot.fees)
            out.append(
                Trade(
                    symbol=symbol,
                    side="long" if lot.long else "short",
                    entry_ts=lot.entry_ts,
                    exit_ts=stamp,
                    entry_price=float(lot.price),
                    exit_price=mark,
                    qty=qty,
                    pnl=net,
                    return_pct=net / cost if cost > 0 else 0.0,
                    bars_held=self._bars_held(symbol, lot, index),
                    exit_reason="end_of_test",
                    commission=float(lot.fees),
                    open=True,
                )
            )
        return out

    def order_records(self, limit: int) -> list[OrderRecord]:
        records: list[OrderRecord] = []
        for order in self.orders[:limit]:
            records.append(
                OrderRecord(
                    id=order.id,
                    ts=int(order.submitted_ts.timestamp()),
                    symbol=order.symbol,
                    side=order.side.value,
                    type=order.type.value,
                    qty=None if order.qty is None else float(order.qty),
                    notional=None if order.notional is None else float(order.notional),
                    status=order.status.value,
                    filled_qty=float(order.filled_qty),
                    avg_fill_price=None if order.avg_fill_price is None else float(order.avg_fill_price),
                    limit_price=None if order.limit_price is None else float(order.limit_price),
                    stop_price=None if order.stop_price is None else float(order.stop_price),
                    trail_percent=None if order.trail_percent is None else float(order.trail_percent),
                    parent_id=order.parent_order_id,
                    tag=self._reason(order.id),
                    reason=order.reject_reason,
                    closed_ts=None if order.closed_ts is None else int(order.closed_ts.timestamp()),
                )
            )
        return records

    def rejections(self) -> Counter[str]:
        return Counter(order.reject_reason for order in self.orders if order.status is OrderStatus.REJECTED)

    def unfilled(self) -> Counter[str]:
        """Accepted orders that were given up at the open without a fill, by reason."""
        return Counter(
            order.reject_reason
            for order in self.orders
            if order.status is OrderStatus.CANCELED
            and not order.filled_qty
            and order.reject_reason in _UNFILLED_BECAUSE
        )

    def per_symbol(self, trades: Iterable[Trade], capital: float) -> list[SymbolSummary]:
        closed: Counter[str] = Counter()
        wins: Counter[str] = Counter()
        realized: defaultdict[str, float] = defaultdict(float)
        unrealized: defaultdict[str, float] = defaultdict(float)
        for trade in trades:
            if trade.open:
                unrealized[trade.symbol] += trade.pnl
                continue
            closed[trade.symbol] += 1
            wins[trade.symbol] += 1 if trade.pnl > 0 else 0
            realized[trade.symbol] += trade.pnl
        rows: list[SymbolSummary] = []
        for symbol in self._prepared.traded:
            pnl = realized[symbol] + unrealized[symbol] + self.dividends[symbol]
            rows.append(
                SymbolSummary(
                    symbol=symbol,
                    trades=closed[symbol],
                    wins=wins[symbol],
                    pnl=pnl,
                    realized_pnl=realized[symbol],
                    unrealized_pnl=unrealized[symbol],
                    dividends=self.dividends[symbol],
                    fees=self.fees[symbol],
                    contribution=pnl / capital if capital > 0 else 0.0,
                    bars=int(self._prepared.data[symbol].has_bar[self._first :].sum()),
                )
            )
        return rows


# --------------------------------------------------------------------------------------------------
# Charts and warnings
# --------------------------------------------------------------------------------------------------


def _chart_series(prepared: Prepared, first: int, last: int, journal: _Journal) -> dict[str, SymbolSeries]:
    count = last - first + 1
    lines = sum(1 + len(prepared.data[symbol].plots) for symbol in prepared.traded)
    points = min(1000, max(200, SERIES_POINT_BUDGET // max(lines, 1)))
    step = max(1, math.ceil(count / points))
    picks = np.arange(first, last + 1, step)
    if picks[-1] != last:
        picks = np.append(picks, last)
    out: dict[str, SymbolSeries] = {}
    for symbol in prepared.traded:
        data = prepared.data[symbol]
        out[symbol] = SymbolSeries(
            symbol=symbol,
            ts=np.array(prepared.ts[picks], dtype=np.int64),
            close=data.close[picks],
            indicators={name: values[picks] for name, values in data.plots.items()},
            markers=tuple(journal.markers.get(symbol, [])[-MAX_MARKERS_PER_SYMBOL:]),
        )
    return out


def _warnings(
    runner: StrategyRunner,
    prepared: Prepared,
    bars: Mapping[str, BarData],
    config: BacktestConfig,
    first: int,
    last: int,
    benchmark: BarData | None,
    bench_curve: FloatArray | None,
    journal: _Journal,
    state: AccountState,
    log_rows: int,
) -> list[str]:
    out: list[str] = []
    start_ts, end_ts = int(prepared.ts[first]), int(prepared.ts[last])
    if end_ts - start_ts < 365 * SECONDS_PER_DAY:
        out.append(
            "The test covers less than a year: CAGR and the Calmar ratio project its result onto a whole year. "
            "Judge it by the total return."
        )
    too_short = short_history_note(last - first)
    if too_short is not None:
        out.append(too_short)
    for symbol in prepared.traded:
        series = bars.get(symbol)
        if series is None or len(series) == 0:
            out.append(f"{symbol}: no market data; the symbol was never traded.")
            continue
        own_first, own_last = int(series.ts[0]), int(series.ts[-1])
        history = int(np.searchsorted(series.ts, start_ts, side="left"))
        if own_first > start_ts:
            out.append(f"{symbol}: data starts on {day_text(epoch_to_date(own_first))}, after the start of the test.")
        elif history < runner.warmup_bars:
            out.append(
                f"{symbol}: only {history} bars of history before the start; the indicators need "
                f"{runner.warmup_bars}, so its first decisions come later."
            )
        if own_last < end_ts:
            out.append(f"{symbol}: data ends on {day_text(epoch_to_date(own_last))}, before the end of the test.")
        lo = int(np.searchsorted(prepared.ts, max(own_first, start_ts), side="left"))
        hi = int(np.searchsorted(prepared.ts, min(own_last, end_ts), side="right"))
        missing = (hi - lo) - int(prepared.data[symbol].has_bar[lo:hi].sum()) if hi > lo else 0
        if missing > 0 and missing >= 0.02 * (hi - lo):
            out.append(f"{symbol}: {missing} of {hi - lo} sessions have no bar (gaps); it could not trade on them.")
    for symbol in runner.data_symbols:
        if symbol not in prepared.traded and (bars.get(symbol) is None or len(bars[symbol]) == 0):
            out.append(f"{symbol}: no market data for this reference symbol; indicators that use it never signal.")
    if config.benchmark is not None and benchmark is None:
        out.append(f"No data for the benchmark {config.benchmark}; benchmark statistics are omitted.")
    elif bench_curve is not None and not math.isfinite(float(bench_curve[0])):
        out.append("The benchmark has no data at the start of the test; it is compared from its first bar.")

    for reason, number in journal.rejections().most_common():
        because = _REFUSED_BECAUSE.get(reason) or reason.replace("_", " ")
        out.append(f"{counted(number, 'order')} {'was' if number == 1 else 'were'} refused: {because}.")
    for reason, number in journal.unfilled().most_common():
        out.append(f"{counted(number, 'order')} did not fill: {_UNFILLED_BECAUSE[reason]}.")
    for text, number in journal.notes.most_common(8):
        out.append(f"{number}× {text}")
    if journal.notices["margin_call"]:
        out.append(f"The account received {counted(journal.notices['margin_call'], 'margin call')}.")
    if journal.notices["liquidation"]:
        times = counted(journal.notices["liquidation"], "time")
        out.append(f"Positions were force-liquidated {times} to restore margin.")
    if state.blown_up_count:
        out.append("The account lost more than its equity; the deficit was written off.")
    if len(journal.orders) > log_rows or len(journal.fills) > log_rows:
        out.append(f"The order and fill logs are truncated to their first {log_rows} rows.")
    if len(journal.trades) > log_rows:
        out.append(f"The trade list shows the most recent {log_rows} trades; statistics cover all of them.")
    if not journal.fills:
        out.append("The strategy never traded in this window.")
    return out


def short_sales_note(spec: StrategySpec, config: BacktestConfig) -> str | None:
    """The remark on a strategy with short entries in a test that refuses them; ``None`` for any other."""
    if spec.mode != "signals" or spec.signals is None or spec.signals.short_entry is None:
        return None
    if config.account_kind == "margin" and AccountSettings.from_dict(config.settings).allow_short:
        return None
    return f"The short entries of the strategy were refused: {_NO_SHORT_SALES}."
