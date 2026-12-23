"""The strategy runner: a spec becomes aligned series, and series plus a portfolio become order intents.

``prepare`` is pure array computation over all bars. ``decide`` reads only index ``i`` of the prepared
series, a read-only :class:`PortfolioView` and a small JSON-serializable state, and returns order intents.
The backtester calls ``decide`` for every bar, a bot for the latest completed bar; both then hand the
intents to the simulation engine through :func:`submit_intents`, so they follow one decision path.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.core.money import ZERO, D, floor_to, money, mul
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import (
    AccountSettings,
    AccountState,
    BracketLeg,
    Effects,
    InstrumentInfo,
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
    TrailSpec,
    Valuation,
)
from app.marketdata.types import SECONDS_PER_DAY, BarData, date_to_epoch
from app.quant.compiler import RANK_RULE, Compiled, Issue, SpecError, compile_strategy, require_spec
from app.quant.expr import EvalContext, Node, TypeEnv, analyze, evaluate
from app.quant.metrics import periods_per_year
from app.quant.spec import MAX_SYMBOLS, SYMBOL_PATTERN, Rebalance, Risk, StrategySpec

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]
IntArray = NDArray[np.int64]

#: Entries use at most this share of the available buying power, which leaves room for commissions.
BUYING_POWER_HEADROOM = 0.995
#: An entry that buying power would shrink below this share of its intended size is skipped.
MIN_ENTRY_SHARE = 0.5
#: Rebalance differences smaller than this fraction of equity are not traded.
MIN_REBALANCE_FRACTION = 0.0005
#: Longest time an exchange stays closed (after 11 September 2001: six days).
MAX_CLOSURE_DAYS = 7
#: Largest stop distance, as a fraction of the entry price, that a bracket can express.
MAX_BRACKET_PCT = 0.95

TAG_ENTRY_LONG = "entry_long"
TAG_ENTRY_SHORT = "entry_short"
TAG_EXIT_SIGNAL = "exit_signal"
TAG_TIME_STOP = "time_stop"
TAG_DRAWDOWN_STOP = "drawdown_stop"
TAG_REBALANCE = "rebalance"

_SYMBOL_RE = re.compile(SYMBOL_PATTERN)
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


# --------------------------------------------------------------------------------------------------
# Values exchanged with the caller
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PositionView:
    #: Signed quantity: positive long, negative short.
    qty: float
    avg_cost: float
    #: Epoch seconds at which the position was opened.
    opened_ts: int


@dataclass(frozen=True, slots=True)
class WorkingOrderView:
    symbol: str
    side: str
    type: str
    reduce_only: bool
    #: True for an activated bracket leg (stop-loss, take-profit, trailing stop).
    is_bracket_leg: bool = False


@dataclass(frozen=True, slots=True)
class PortfolioView:
    """What a strategy may know about its account when it decides."""

    equity: float
    cash: float
    buying_power: float
    positions: Mapping[str, PositionView] = field(default_factory=dict)
    working: tuple[WorkingOrderView, ...] = ()


@dataclass(frozen=True, slots=True)
class Bracket:
    """Protective exits of an entry. Percentages are distances from the entry's fill price."""

    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    #: Absolute take-profit price, used when the distance is 100 % or more of the entry price.
    take_profit_price: float | None = None
    trailing_pct: float | None = None

    def to_dict(self) -> dict[str, float]:
        names = ("stop_loss_pct", "take_profit_pct", "take_profit_price", "trailing_pct")
        return {name: getattr(self, name) for name in names if getattr(self, name) is not None}


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A market order the strategy wants, to be executed at the next bar's open."""

    symbol: str
    side: str
    qty: float | None = None
    notional: float | None = None
    reduce_only: bool = False
    bracket: Bracket | None = None
    tag: str = ""
    #: Close of the decision bar: the reference price for validation. Zero when it is unknown.
    ref_price: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"symbol": self.symbol, "side": self.side, "tag": self.tag, "ref_price": self.ref_price}
        if self.qty is not None:
            out["qty"] = self.qty
        if self.notional is not None:
            out["notional"] = self.notional
        if self.reduce_only:
            out["reduce_only"] = True
        if self.bracket is not None:
            out["bracket"] = self.bracket.to_dict()
        return out


@dataclass(frozen=True, slots=True)
class Decision:
    #: Sells and closing orders come first, so that a batch frees funds before it uses them.
    intents: list[OrderIntent]
    #: The state to pass to the next call (JSON-serializable).
    state: dict[str, Any]
    #: Rules that fired per symbol on this bar (``long_entry``, ``time_stop``, ``rebalance``, …).
    fired: dict[str, list[str]]
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "intents": [intent.to_dict() for intent in self.intents],
            "state": dict(self.state),
            "fired": {symbol: list(rules) for symbol, rules in self.fired.items()},
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class SymbolData:
    """Everything known about one traded symbol, aligned to the master calendar."""

    symbol: str
    has_bar: BoolArray
    #: The symbol's market held a session. False for an exchange-traded instrument on the weekends and
    #: holidays that only a 24x7 instrument of the same strategy has bars for.
    session: BoolArray
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    volume: FloatArray
    #: Last close carried forward (``NaN`` before the first bar): the mark and reference price.
    mark: FloatArray
    #: The symbol has a bar and every rule series is past its warm-up.
    ready: BoolArray
    #: Conditions by rule key; false during warm-up and where the symbol has no bar.
    rules: dict[str, BoolArray]
    rank: FloatArray | None = None
    atr: FloatArray | None = None
    volatility: FloatArray | None = None
    #: The spec's plotted indicators (conditions as 0/1).
    plots: dict[str, FloatArray] = field(default_factory=dict)
    #: Number of bars the symbol has in the prepared window.
    bars: int = 0


@dataclass(frozen=True, slots=True)
class Prepared:
    """The output of :meth:`StrategyRunner.prepare`."""

    #: Master calendar: epoch seconds of every bar key of the traded symbols, ascending.
    ts: IntArray
    #: The universe that rules and rankings are evaluated on.
    symbols: tuple[str, ...]
    #: The universe plus the rebalance fallback symbol.
    traded: tuple[str, ...]
    data: dict[str, SymbolData]
    warmup_bars: int

    def __len__(self) -> int:
        return len(self.ts)

    def index_on_or_after(self, day: date) -> int:
        """Index of the first bar keyed on or after ``day`` (``len(self)`` when there is none)."""
        return int(np.searchsorted(self.ts, date_to_epoch(day), side="left"))

    def index_at_or_before(self, day: date) -> int:
        """Index of the last bar keyed on or before ``day`` (``-1`` when there is none)."""
        return int(np.searchsorted(self.ts, date_to_epoch(day), side="right")) - 1


# --------------------------------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------------------------------


class StrategyRunner:
    """Evaluates one strategy spec for one set of parameter values.

    Raises :class:`~app.quant.compiler.SpecError` when the spec, the parameter overrides or the symbol
    override are not usable. ``symbols`` replaces the spec's universe.
    """

    def __init__(
        self,
        spec: StrategySpec | Mapping[str, Any],
        params: Mapping[str, float] | None = None,
        *,
        symbols: Sequence[str] | None = None,
    ) -> None:
        self.spec: StrategySpec = require_spec(spec)
        compiled = compile_strategy(self.spec, params)
        if not compiled.ok:
            raise SpecError(compiled.issues)
        self._compiled: Compiled = compiled
        self.params: dict[str, float] = dict(compiled.params)
        universe = _checked_symbols(symbols) if symbols is not None else list(self.spec.universe)
        #: The universe rules and rankings are evaluated on.
        self.symbols: tuple[str, ...] = tuple(universe)
        fallback = self._rebalance.fallback_symbol if self._rebalance is not None else None
        traded = [*universe, *([fallback] if fallback and fallback not in universe else [])]
        #: Symbols the strategy may hold: the universe plus the rebalance fallback symbol.
        self.traded_symbols: tuple[str, ...] = tuple(traded)
        references = [i.symbol for i in compiled.indicators if i.symbol is not None and i.symbol not in traded]
        #: Every symbol whose bars :meth:`prepare` needs.
        self.data_symbols: tuple[str, ...] = tuple(dict.fromkeys([*traded, *references]))
        #: Bars a symbol needs before its first decision.
        self.warmup_bars: int = compiled.warmup_bars
        #: Bars to load before the first decision. With them the value of a bar is the same wherever the
        #: loaded history starts, so a backtest and a bot decide alike on the same bar.
        self.history_bars: int = compiled.history_bars
        #: Bars to load for one decision alone: with those that are counted since a position was opened or since the
        #: last rebalance. A backtest has them, because both happen in its own window.
        self.decision_bars: int = max(self.history_bars, *self._counted_bars())

    @property
    def _rebalance(self) -> Rebalance | None:
        return self.spec.rebalance if self.spec.mode == "rebalance" else None

    def _counted_bars(self) -> tuple[int, int]:
        """The most bars that the time limit of a position and the schedule of the rebalances count."""
        schedule = self._rebalance
        return self.spec.risk.max_holding_bars or 0, (schedule.every_n_bars or 0) if schedule is not None else 0

    # ---- prepare ------------------------------------------------------------------------------------

    def prepare(
        self,
        bars: Mapping[str, BarData],
        *,
        round_the_clock: Collection[str] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> Prepared:
        """Evaluate every indicator and rule on ``bars`` and align the results.

        The master calendar is the sorted union of the traded symbols' bar keys. Each symbol is evaluated
        on its own bars, so a gap in one symbol never distorts a rolling window, and then placed on the
        master calendar. Indicators bound to a fixed symbol are evaluated on that symbol and carried to
        every other symbol by date: a bar sees the latest reference bar keyed at or before it. A symbol
        without bars is kept as an empty series and never trades.

        ``round_the_clock`` names the symbols that trade every day. Without it they are recognized by their weekend
        bars, which takes more than the few days that some rules need.

        When ``should_stop`` returns true the evaluation ends with
        :class:`~app.quant.expr.EvaluationStopped`.
        """
        compiled = self._compiled
        series = {symbol: _checked_bars(symbol, bars.get(symbol)) for symbol in self.data_symbols}
        contexts = {
            symbol: EvalContext.from_bars(data, self.params, should_stop=should_stop) for symbol, data in series.items()
        }
        envs = {symbol: TypeEnv(self.params) for symbol in series}
        plotted: dict[str, dict[str, FloatArray]] = {symbol: {} for symbol in self.traded_symbols}

        def define(symbol: str, name: str, values: NDArray[Any]) -> None:
            contexts[symbol].define(name, values)
            if name in self.spec.plots and symbol in plotted:
                plotted[symbol][name] = np.asarray(values, dtype=np.float64)

        for indicator in compiled.indicators:
            if indicator.symbol is None:
                for symbol, ctx in contexts.items():
                    info = analyze(indicator.node, envs[symbol])
                    define(symbol, indicator.name, _as_series(evaluate(indicator.node, ctx), ctx.size))
                    envs[symbol] = envs[symbol].with_name(indicator.name, info)
                continue
            source = indicator.symbol
            source_info = analyze(indicator.node, envs[source])
            source_values = _as_series(evaluate(indicator.node, contexts[source]), contexts[source].size)
            for symbol in contexts:
                if symbol == source:
                    values, warmup = source_values, source_info.warmup
                else:
                    values, warmup = _carry_by_date(
                        source_values, source_info.warmup, series[source].ts, series[symbol].ts
                    )
                define(symbol, indicator.name, values)
                envs[symbol] = envs[symbol].with_name(indicator.name, replace(source_info, warmup=warmup))

        stamps = [series[symbol].ts for symbol in self.traded_symbols if len(series[symbol])]
        master: IntArray = np.unique(np.concatenate(stamps)).astype(np.int64) if stamps else np.empty(0, dtype=np.int64)
        if round_the_clock is None:
            round_the_clock = {symbol for symbol, item in series.items() if periods_per_year(item.ts) == 365}
        sessions = _sessions(series, master, round_the_clock)
        data = {
            symbol: self._symbol_data(
                series[symbol], contexts[symbol], envs[symbol], master, sessions[symbol], plotted[symbol]
            )
            for symbol in self.traded_symbols
        }
        return Prepared(
            ts=master, symbols=self.symbols, traded=self.traded_symbols, data=data, warmup_bars=self.warmup_bars
        )

    def _symbol_data(
        self,
        bars: BarData,
        ctx: EvalContext,
        env: TypeEnv,
        master: IntArray,
        session: BoolArray,
        plotted: Mapping[str, FloatArray],
    ) -> SymbolData:
        compiled = self._compiled
        size = len(bars)
        total = len(master)
        positions = np.searchsorted(master, bars.ts)
        needed = 0

        rules: dict[str, BoolArray] = {}
        rank: FloatArray | None = None
        for key, rule in compiled.rules.items():
            warmup = min(analyze(rule.node, env).warmup, size)
            needed = max(needed, warmup)
            values = evaluate(rule.node, ctx)
            if key == RANK_RULE:
                numbers = np.array(np.broadcast_to(np.asarray(values, dtype=np.float64), (size,)), dtype=np.float64)
                numbers[:warmup] = np.nan
                rank = _place(numbers, positions, total)
            else:
                flags = np.array(values, dtype=np.bool_)
                flags[:warmup] = False
                rules[key] = _place_flags(flags, positions, total)

        def builtin(node: Node | None) -> FloatArray | None:
            nonlocal needed
            if node is None:
                return None
            needed = max(needed, min(analyze(node, env).warmup, size))
            return _place(np.asarray(evaluate(node, ctx), dtype=np.float64), positions, total)

        atr = builtin(compiled.atr)
        volatility = builtin(compiled.volatility)

        has_bar = np.zeros(total, dtype=np.bool_)
        has_bar[positions] = True
        ready = np.zeros(total, dtype=np.bool_)
        ready[positions[needed:]] = True
        last = np.searchsorted(bars.ts, master, side="right") - 1
        close = np.asarray(bars.close, dtype=np.float64)
        mark = np.where(last >= 0, close[np.maximum(last, 0)], np.nan) if size else np.full(total, np.nan)
        plots = {name: _place(values, positions, total) for name, values in plotted.items()}
        return SymbolData(
            symbol=bars.symbol,
            has_bar=has_bar,
            session=session,
            open=_place(np.asarray(bars.open, dtype=np.float64), positions, total),
            high=_place(np.asarray(bars.high, dtype=np.float64), positions, total),
            low=_place(np.asarray(bars.low, dtype=np.float64), positions, total),
            close=_place(close, positions, total),
            volume=_place(np.asarray(bars.volume, dtype=np.float64), positions, total),
            mark=mark,
            ready=ready,
            rules=rules,
            rank=rank,
            atr=atr,
            volatility=volatility,
            plots=plots,
            bars=size,
        )

    # ---- decide -------------------------------------------------------------------------------------

    def decide(
        self, prepared: Prepared, index: int, portfolio: PortfolioView, state: Mapping[str, Any] | None = None
    ) -> Decision:
        """Decisions at the close of bar ``index``.

        ``state`` is the state returned by the previous call (``None`` or empty at the start):
        ``{"halted", "peak_equity", "last_rebalance_ts"}``.
        """
        if not 0 <= index < len(prepared):
            raise IndexError(f"bar index {index} is outside the prepared window of {len(prepared)} bars")
        previous = dict(state or {})
        halted = bool(previous.get("halted", False))
        peak = max(float(previous.get("peak_equity") or 0.0), portfolio.equity)
        last_rebalance = previous.get("last_rebalance_ts")
        new_state: dict[str, Any] = {
            "halted": halted,
            "peak_equity": peak,
            "last_rebalance_ts": None if last_rebalance is None else int(last_rebalance),
        }
        decision = Decision(intents=[], state=new_state, fired={}, notes=[])

        limit = self.spec.risk.max_drawdown_stop_pct
        if not halted and limit is not None and peak > 0 and portfolio.equity <= peak * (1.0 - limit):
            new_state["halted"] = halted = True
            drawdown = 1.0 - portfolio.equity / peak
            decision.notes.append(
                f"drawdown stop: equity is {drawdown:.1%} below its peak (limit {limit:.1%}); "
                "the strategy closes its positions and stops trading"
            )
        if halted:
            self._flatten(prepared, index, portfolio, decision)
        elif self.spec.mode == "signals":
            self._decide_signals(prepared, index, portfolio, decision)
        else:
            self._decide_rebalance(prepared, index, portfolio, decision)
        return decision

    def _flatten(self, prepared: Prepared, index: int, portfolio: PortfolioView, decision: Decision) -> None:
        closing = _symbols_being_closed(portfolio)
        for symbol in prepared.traded:
            position = portfolio.positions.get(symbol)
            if position is None or position.qty == 0 or symbol in closing:
                continue
            decision.intents.append(_close_intent(symbol, position, prepared.data[symbol], index, TAG_DRAWDOWN_STOP))
            decision.fired[symbol] = [TAG_DRAWDOWN_STOP]

    def _decide_signals(self, prepared: Prepared, index: int, portfolio: PortfolioView, decision: Decision) -> None:
        spec = self.spec
        closing = _symbols_being_closed(portfolio)
        entering = {o.symbol for o in portfolio.working if not o.reduce_only and not o.is_bracket_leg}
        occupied = 0
        candidates: list[tuple[float, int, str, str]] = []
        for order, symbol in enumerate(prepared.traded):
            data = prepared.data[symbol]
            position = portfolio.positions.get(symbol)
            if position is not None and position.qty != 0:
                occupied += 1
                exit_key = "long_exit" if position.qty > 0 else "short_exit"
                reasons = [exit_key] if _flag(data, exit_key, index) else []
                holding_limit = spec.risk.max_holding_bars
                if holding_limit is not None and _bars_held(prepared, data, index, position.opened_ts) >= holding_limit:
                    reasons.append(TAG_TIME_STOP)
                if reasons:
                    decision.fired[symbol] = reasons
                    if symbol not in closing:
                        tag = TAG_EXIT_SIGNAL if reasons[0] == exit_key else TAG_TIME_STOP
                        decision.intents.append(_close_intent(symbol, position, data, index, tag))
                continue
            if symbol in entering:
                occupied += 1
                continue
            if not data.ready[index]:
                continue
            go_long = _flag(data, "long_entry", index) and not _flag(data, "long_exit", index)
            go_short = _flag(data, "short_entry", index) and not _flag(data, "short_exit", index)
            if go_long and go_short:
                decision.notes.append(f"{symbol}: long and short entry are both true; no entry")
                continue
            if go_long or go_short:
                score = float(data.rank[index]) if data.rank is not None else 0.0
                side = "buy" if go_long else "sell"
                candidates.append((score if math.isfinite(score) else -math.inf, order, symbol, side))

        candidates.sort(key=lambda item: (-item[0], item[1]))
        available = max(0.0, portfolio.buying_power) * BUYING_POWER_HEADROOM
        for _score, _order, symbol, side in candidates:
            rule = "long_entry" if side == "buy" else "short_entry"
            if occupied >= spec.sizing.max_positions:
                decision.notes.append(f"{symbol}: {rule} ignored, max_positions ({spec.sizing.max_positions}) reached")
                continue
            intent, problem = self._entry(prepared.data[symbol], index, side, portfolio.equity, available)
            if intent is None:
                decision.notes.append(f"{symbol}: {rule} skipped, {problem}")
                continue
            decision.intents.append(intent)
            decision.fired[symbol] = [rule]
            occupied += 1
            spent = intent.notional if intent.notional is not None else (intent.qty or 0.0) * intent.ref_price
            available = max(0.0, available - spent)

    def _entry(
        self, data: SymbolData, index: int, side: str, equity: float, available: float
    ) -> tuple[OrderIntent | None, str]:
        """Size one entry and attach its protective exits. Returns ``(None, reason)`` when it is skipped."""
        sizing, risk = self.spec.sizing, self.spec.risk
        price = float(data.close[index])
        if not math.isfinite(price) or price <= 0 or equity <= 0:
            return None, "no usable price or equity"
        stop_pct = _stop_distance(risk, data, index, price)
        if risk.atr_stop_multiple is not None and stop_pct is None:
            return None, "the ATR stop distance is undefined on this bar"

        intended_qty: float | None = None
        if sizing.method == "percent_equity":
            target = equity * sizing.value
        elif sizing.method == "fixed_notional":
            target = sizing.value
        elif sizing.method == "fixed_qty":
            intended_qty = sizing.value
            target = sizing.value * price
        else:
            if stop_pct is None or sizing.risk_pct is None:
                return None, "risk_based sizing needs a stop distance"
            target = equity * sizing.risk_pct / stop_pct
        if sizing.max_position_pct is not None:
            target = min(target, equity * sizing.max_position_pct)
        notional = min(target, available)
        if notional <= 0 or notional < target * MIN_ENTRY_SHARE:
            return None, f"not enough buying power (available {available:.2f}, intended position {target:.2f})"
        # A fixed share count stays a quantity order unless a cap or buying power reduced it.
        whole_qty = intended_qty is not None and notional >= intended_qty * price

        take_pct = take_price = None
        if risk.take_profit_pct is not None:
            if risk.take_profit_pct < 1.0:
                take_pct = risk.take_profit_pct
            elif side == "buy":
                take_price = price * (1.0 + risk.take_profit_pct)
        bracket = Bracket(
            stop_loss_pct=stop_pct if risk.trailing_stop_pct is None else None,
            take_profit_pct=take_pct,
            take_profit_price=take_price,
            trailing_pct=risk.trailing_stop_pct,
        )
        return (
            OrderIntent(
                symbol=data.symbol,
                side=side,
                qty=intended_qty if whole_qty else None,
                notional=None if whole_qty else round(notional, 2),
                bracket=bracket if bracket.to_dict() else None,
                tag=TAG_ENTRY_LONG if side == "buy" else TAG_ENTRY_SHORT,
                ref_price=price,
            ),
            "",
        )

    def _decide_rebalance(self, prepared: Prepared, index: int, portfolio: PortfolioView, decision: Decision) -> None:
        rebalance = self._rebalance
        assert rebalance is not None
        state = decision.state
        if not _rebalance_due(prepared, index, rebalance, state.get("last_rebalance_ts")):
            return
        if not all(prepared.data[symbol].session[index] for symbol in prepared.traded):
            return  # a weekend or holiday of an exchange: due on the next bar on which every market is open
        if not any(prepared.data[symbol].ready[index] for symbol in prepared.symbols):
            decision.notes.append("rebalance postponed: no symbol of the universe has enough history yet")
            return
        equity = portfolio.equity
        if equity <= 0:
            decision.notes.append("rebalance skipped: the account has no equity")
            return
        weights = self._target_weights(prepared, index, rebalance, decision.notes)
        state["last_rebalance_ts"] = int(prepared.ts[index])

        # (symbol, held quantity, closing price, target value − current value)
        gaps: list[tuple[str, float, float, float]] = []
        kept = {
            symbol: position.qty * float(prepared.data[symbol].mark[index])
            for symbol, position in portfolio.positions.items()
            if symbol in prepared.data and position.qty > 0 and not prepared.data[symbol].has_bar[index]
        }
        if kept:  # the others share what is left of the invested part
            targets = sum(weight for symbol, weight in weights.items() if symbol not in kept)
            occupied = sum(value for value in kept.values() if math.isfinite(value))
            if not all(map(math.isfinite, kept.values())):
                occupied += _unpriced_value(prepared, index, portfolio)
            room = max(0.0, 1.0 - rebalance.cash_buffer - occupied / equity)
            if targets > room:
                weights = {symbol: weight * room / targets for symbol, weight in weights.items()}
        for symbol in prepared.traded:
            mark = float(prepared.data[symbol].mark[index])
            position = portfolio.positions.get(symbol)
            held = position.qty if position is not None else 0.0
            if held < 0:
                decision.notes.append(f"{symbol}: short position left alone (rebalance mode is long-only)")
            elif symbol in kept:
                decision.notes.append(f"{symbol}: no bar on this date, the position is left for the next rebalance")
            elif math.isfinite(mark) and mark > 0:
                gaps.append((symbol, held, mark, equity * weights.get(symbol, 0.0) - held * mark))

        # A holding that lost its target is always sold; otherwise the largest drift decides.
        dropped = any(held > 0 and weights.get(symbol, 0.0) <= 0 for symbol, held, _mark, _gap in gaps)
        drift = max((abs(gap) for _symbol, _held, _mark, gap in gaps), default=0.0) / equity
        if not dropped and drift < rebalance.drift_threshold:
            decision.notes.append(
                f"rebalance skipped, every weight is within the drift threshold "
                f"(largest drift {drift:.2%}, threshold {rebalance.drift_threshold:.2%})"
            )
            return

        smallest = equity * MIN_REBALANCE_FRACTION
        sells: list[OrderIntent] = []
        funds = max(0.0, portfolio.buying_power)
        for symbol, held, mark, gap in gaps:
            position = portfolio.positions.get(symbol)
            if position is None or held <= 0:
                continue
            if weights.get(symbol, 0.0) <= 0:
                sells.append(_close_intent(symbol, position, prepared.data[symbol], index, TAG_REBALANCE))
                funds += held * mark
            elif gap <= -smallest:
                sells.append(
                    OrderIntent(symbol, "sell", qty=-gap / mark, reduce_only=True, tag=TAG_REBALANCE, ref_price=mark)
                )
                funds -= gap
        # Buys share the available funds proportionally, so a fully invested target keeps its weights.
        wanted: list[tuple[str, float, float]] = []
        for symbol, _held, mark, gap in gaps:
            if gap < smallest:
                continue
            if not prepared.data[symbol].has_bar[index]:
                decision.notes.append(f"{symbol}: no bar on this date, the buy is left for the next rebalance")
                continue
            wanted.append((symbol, mark, gap))
        funds *= BUYING_POWER_HEADROOM
        total = sum(gap for _symbol, _mark, gap in wanted)
        scale = min(1.0, funds / total) if total > 0 else 0.0
        buys: list[OrderIntent] = []
        for symbol, mark, gap in wanted:
            notional = gap * scale
            if notional < smallest:
                decision.notes.append(f"{symbol}: rebalance buy skipped, not enough buying power")
                continue
            buys.append(OrderIntent(symbol, "buy", notional=round(notional, 2), tag=TAG_REBALANCE, ref_price=mark))
        for intent in (*sells, *buys):
            decision.fired[intent.symbol] = [TAG_REBALANCE]
        decision.intents.extend([*sells, *buys])

    def _target_weights(
        self, prepared: Prepared, index: int, rebalance: Rebalance, notes: list[str]
    ) -> dict[str, float]:
        """Target weight per symbol (fractions of equity, summing to at most ``1 − cash_buffer``).

        ``equal`` gives each selected symbol one slot of ``1 / top_n`` (``1 / universe size`` without
        ``top_n``); slots left empty by the filter stay unallocated. ``inverse_volatility`` and ``score``
        split the weight of the filled slots among the selected symbols. Unallocated weight goes to the
        fallback symbol when it can be traded, otherwise it stays in cash.
        """
        universe = prepared.symbols
        eligible: list[str] = []
        for symbol in universe:
            data = prepared.data[symbol]
            if not data.ready[index]:
                continue
            if "filter" in data.rules and not data.rules["filter"][index]:
                continue
            if data.rank is not None and not math.isfinite(float(data.rank[index])):
                continue
            eligible.append(symbol)

        def rank_of(symbol: str) -> float:
            rank = prepared.data[symbol].rank
            return float(rank[index]) if rank is not None else 0.0

        if rebalance.rank_by is not None:
            direction = -1.0 if rebalance.rank_order == "desc" else 1.0
            eligible.sort(key=lambda symbol: direction * rank_of(symbol))
        selected = eligible[: rebalance.top_n] if rebalance.top_n is not None else eligible
        slots = rebalance.top_n if rebalance.top_n is not None else len(universe)
        budget = min(1.0, len(selected) / slots) if slots else 0.0

        weights: dict[str, float] = {}
        if rebalance.weighting == "fixed":
            fixed = rebalance.weights or {}
            missing = sorted(set(fixed) - set(universe))
            if missing:
                notes.append(f"fixed weights for symbols outside the traded universe are ignored: {missing}")
            weights = {symbol: fixed[symbol] for symbol in selected if fixed.get(symbol, 0.0) > 0}
        elif rebalance.weighting == "equal":
            weights = {symbol: 1.0 / slots for symbol in selected}
        else:
            raw: dict[str, float] = {}
            for symbol in selected:
                if rebalance.weighting == "score":
                    value = max(0.0, rank_of(symbol))
                else:
                    volatility = prepared.data[symbol].volatility
                    sigma = float(volatility[index]) if volatility is not None else math.nan
                    value = 1.0 / sigma if math.isfinite(sigma) and sigma > 0 else 0.0
                if value > 0:
                    raw[symbol] = value
            total = sum(raw.values())
            weights = {symbol: budget * value / total for symbol, value in raw.items()} if total > 0 else {}

        invested = 1.0 - rebalance.cash_buffer
        weights = {symbol: min(weight, rebalance.max_weight) * invested for symbol, weight in weights.items()}
        fallback = rebalance.fallback_symbol
        spare = invested - sum(weights.values())
        if fallback is not None and spare > 1e-9 and prepared.data[fallback].has_bar[index]:
            weights[fallback] = weights.get(fallback, 0.0) + spare
        return weights


# --------------------------------------------------------------------------------------------------
# Decision helpers
# --------------------------------------------------------------------------------------------------


def _flag(data: SymbolData, key: str, index: int) -> bool:
    series = data.rules.get(key)
    return bool(series[index]) if series is not None else False


def _symbols_being_closed(portfolio: PortfolioView) -> set[str]:
    """Symbols with a working closing market order (so a second one is not sent)."""
    return {
        o.symbol for o in portfolio.working if o.reduce_only and not o.is_bracket_leg and o.type == OrderType.MARKET
    }


def _unpriced_value(prepared: Prepared, index: int, portfolio: PortfolioView) -> float:
    """What the holdings without a single bar are worth: the part of the equity that neither the cash nor the
    other holdings explain."""
    priced = (
        position.qty * float(prepared.data[symbol].mark[index])
        for symbol, position in portfolio.positions.items()
        if symbol in prepared.data
    )
    return max(0.0, portfolio.equity - portfolio.cash - sum(value for value in priced if math.isfinite(value)))


def _close_intent(symbol: str, position: PositionView, data: SymbolData, index: int, tag: str) -> OrderIntent:
    mark = float(data.mark[index])
    return OrderIntent(
        symbol=symbol,
        side="sell" if position.qty > 0 else "buy",
        qty=abs(position.qty),
        reduce_only=True,
        tag=tag,
        ref_price=mark if math.isfinite(mark) else 0.0,
    )


def _bars_held(prepared: Prepared, data: SymbolData, index: int, opened_ts: int) -> int:
    """Bars of the symbol a position has been held at the close of ``index``, counting the bar it was
    opened on. Dates on which only other symbols have a bar do not count."""
    entry = int(np.searchsorted(prepared.ts, opened_ts, side="right")) - 1
    return int(np.count_nonzero(data.has_bar[max(entry, 0) : index + 1]))


def _stop_distance(risk: Risk, data: SymbolData, index: int, price: float) -> float | None:
    """The protective stop distance as a fraction of the entry price (``None`` when there is none)."""
    if risk.stop_loss_pct is not None:
        return risk.stop_loss_pct
    if risk.atr_stop_multiple is not None and data.atr is not None:
        atr = float(data.atr[index])
        if math.isfinite(atr) and atr > 0:
            return min(risk.atr_stop_multiple * atr / price, MAX_BRACKET_PCT)
    return None


def _rebalance_due(prepared: Prepared, index: int, rebalance: Rebalance, last_ts: int | None) -> bool:
    """True on the first decision ever and on the first bar of each new period after the last rebalance."""
    if last_ts is None:
        return True
    last_index = int(np.searchsorted(prepared.ts, int(last_ts), side="right")) - 1
    if last_index >= index:
        return False
    if rebalance.schedule == "every_n_bars":
        return index - last_index >= (rebalance.every_n_bars or 1)
    return _period_key(int(prepared.ts[index]), rebalance.schedule) != _period_key(int(last_ts), rebalance.schedule)


def _period_key(ts: int, schedule: str) -> int:
    """An integer that changes when a new calendar rebalance period starts."""
    days = ts // SECONDS_PER_DAY
    if schedule == "daily":
        return days
    if schedule == "weekly":
        return (days + 3) // 7  # weeks start on Monday (day 0 of the epoch was a Thursday)
    day = date.fromordinal(_EPOCH_ORDINAL + days)
    months = day.year * 12 + day.month - 1
    return months if schedule == "monthly" else months // 3


# --------------------------------------------------------------------------------------------------
# Array helpers
# --------------------------------------------------------------------------------------------------


def _checked_symbols(symbols: Sequence[str]) -> list[str]:
    values = list(symbols)
    problem = ""
    if not 1 <= len(values) <= MAX_SYMBOLS:
        problem = f"a strategy runs on 1 to {MAX_SYMBOLS} symbols, not {len(values)}"
    elif len(set(values)) != len(values):
        problem = "the symbol list contains duplicates"
    else:
        invalid = [symbol for symbol in values if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol)]
        if invalid:
            problem = f"not valid symbols: {invalid[:5]}"
    if problem:
        raise SpecError([Issue("error", "$.universe", problem)])
    return values


def _checked_bars(symbol: str, bars: BarData | None) -> BarData:
    if bars is None:
        return BarData(symbol=symbol)
    if len(bars) > 1 and not bool(np.all(np.diff(bars.ts) > 0)):
        raise ValueError(f"bars of {symbol} are not strictly ascending by time")
    return bars


def _sessions(
    series: Mapping[str, BarData], master: IntArray, round_the_clock: Collection[str]
) -> dict[str, BoolArray]:
    """The dates of the master calendar on which each symbol's market held a session.

    A symbol that trades ``round_the_clock`` has one every day. The others share the exchange
    calendar: a date on which none of them has a bar is a weekend or holiday, unless their last bar is
    longer ago than any exchange holiday, which means that their data has ended.
    """
    exchange_traded = {
        symbol: bars.ts for symbol, bars in series.items() if len(bars) and symbol not in round_the_clock
    }
    always = np.ones(len(master), dtype=np.bool_)
    if not exchange_traded:
        return dict.fromkeys(series, always)
    calendar = np.unique(np.concatenate(list(exchange_traded.values())))
    latest = np.searchsorted(calendar, master, side="right") - 1
    age = master - calendar[np.maximum(latest, 0)]
    exchange_open = (latest < 0) | (age == 0) | (age > MAX_CLOSURE_DAYS * SECONDS_PER_DAY)
    return {symbol: exchange_open if symbol in exchange_traded else always for symbol in series}


def _as_series(values: Any, size: int) -> NDArray[Any]:
    array = np.asarray(values)
    return array if array.shape == (size,) else np.broadcast_to(array, (size,))


def _carry_by_date(
    values: NDArray[Any], warmup: int, source_ts: IntArray, target_ts: IntArray
) -> tuple[NDArray[Any], int]:
    """Values of a reference symbol on another symbol's bars: the latest reference bar keyed at or
    before each bar. Returns the carried series and its warm-up in the target's bar indices."""
    last = np.searchsorted(source_ts, target_ts, side="right") - 1
    missing = last < 0
    if len(values) == 0:
        fill: Any = False if values.dtype == np.bool_ else np.nan
        return np.full(len(target_ts), fill, dtype=values.dtype), len(target_ts)
    carried = values[np.maximum(last, 0)]
    carried = np.where(missing, False, carried) if values.dtype == np.bool_ else np.where(missing, np.nan, carried)
    return carried, int(np.searchsorted(last, warmup, side="left"))


def _place(values: FloatArray, positions: NDArray[np.intp], total: int) -> FloatArray:
    out = np.full(total, np.nan, dtype=np.float64)
    out[positions] = values
    return out


def _place_flags(values: BoolArray, positions: NDArray[np.intp], total: int) -> BoolArray:
    out = np.zeros(total, dtype=np.bool_)
    out[positions] = values
    return out


# --------------------------------------------------------------------------------------------------
# Bridge to the simulation engine
# --------------------------------------------------------------------------------------------------


def closing_marks(prepared: Prepared, index: int, symbols: Iterable[str]) -> dict[str, Decimal]:
    """Closing prices of ``symbols`` at ``index``; the last close is carried over a missing bar."""
    out: dict[str, Decimal] = {}
    for symbol in symbols:
        price = to_price(float(prepared.data[symbol].mark[index]))
        if price is not None:
            out[symbol] = price
    return out


def portfolio_view(state: AccountState, valuation: Valuation) -> PortfolioView:
    """The strategy's view of an engine account valued at the decision bar's closing prices."""
    positions = {
        symbol: PositionView(float(p.qty), float(p.avg_cost), int(p.opened_ts.timestamp()))
        for symbol, p in state.positions.items()
        if p.qty != 0
    }
    working = tuple(
        WorkingOrderView(o.symbol, o.side.value, o.type.value, o.reduce_only, o.parent_order_id is not None)
        for o in state.orders.values()
        if o.is_working
    )
    return PortfolioView(
        equity=float(valuation.equity),
        cash=float(valuation.cash),
        buying_power=float(valuation.buying_power),
        positions=positions,
        working=working,
    )


def to_order_request(
    intent: OrderIntent,
    instrument: InstrumentInfo,
    settings: AccountSettings,
    *,
    source: str = "bot",
    source_ref: str = "",
) -> OrderRequest | None:
    """The engine order for ``intent``: a day market order with its bracket legs.

    Quantities are truncated to the instrument's quantity step. Returns ``None`` when nothing is left
    to trade (for example less than one share on an account without fractional shares).
    """
    qty: Decimal | None = None
    notional: Decimal | None = None
    if intent.qty is not None:
        qty = floor_to(D(intent.qty), instrument.qty_quantum(settings))
        if qty <= 0:
            return None
    else:
        notional = money(D(intent.notional or 0.0))
        if notional <= 0:
            return None
    request = OrderRequest(
        symbol=intent.symbol,
        side=Side(intent.side),
        type=OrderType.MARKET,
        qty=qty,
        notional=notional,
        tif=TimeInForce.DAY,
        reduce_only=intent.reduce_only,
        source=source,
        source_ref=source_ref,
        note=intent.tag,
        meta={"tag": intent.tag} if intent.tag else {},
    )
    bracket = intent.bracket
    if bracket is not None and not intent.reduce_only:
        if bracket.stop_loss_pct is not None:
            request.stop_loss = BracketLeg(pct=_fraction(bracket.stop_loss_pct))
        if bracket.take_profit_pct is not None:
            request.take_profit = BracketLeg(pct=_fraction(bracket.take_profit_pct))
        elif bracket.take_profit_price is not None:
            request.take_profit = BracketLeg(price=to_price(bracket.take_profit_price))
        if bracket.trailing_pct is not None:
            request.trailing_stop = TrailSpec(percent=_fraction(bracket.trailing_pct))
    return request


def _fraction(value: float) -> Decimal:
    return D(round(value, 6))


def expected_proceeds(intent: OrderIntent, request: OrderRequest) -> Decimal:
    """What an accepted closing sell should bring in at the decision bar's close (zero for other orders).

    The buys of the same decision may count on it, see :func:`submit_intents`.
    """
    reference = to_price(intent.ref_price)
    if request.side is Side.SELL and request.reduce_only and request.qty and reference:
        return money(mul(request.qty, reference))
    return ZERO


@dataclass(frozen=True, slots=True)
class Submission:
    """What became of one decision: engine orders (accepted or rejected) and intents not submitted."""

    orders: list[tuple[OrderIntent, Order]]
    skipped: list[tuple[OrderIntent, str]]


def submit_intents(
    state: AccountState,
    intents: Iterable[OrderIntent],
    instruments: Mapping[str, InstrumentInfo],
    marks: Mapping[str, Decimal],
    ts: datetime,
    effects: Effects,
    *,
    source: str = "bot",
    source_ref: str = "",
) -> Submission:
    """Submit the intents of one decision to the engine, in order.

    Closing sells that the engine accepts are expected to fill at the same open as the buys that follow
    them (the engine matches sells first), so their expected proceeds count as buying power for those
    buys. This is what lets a fully invested cash account rotate its holdings in one step; the engine's
    funds check at fill time still prevents overspending when the open gaps.
    """
    orders: list[tuple[OrderIntent, Order]] = []
    skipped: list[tuple[OrderIntent, str]] = []
    proceeds = ZERO
    for intent in intents:
        instrument = instruments.get(intent.symbol) or InstrumentInfo(intent.symbol)
        request = to_order_request(intent, instrument, state.settings, source=source, source_ref=source_ref)
        if request is None:
            skipped.append((intent, "the quantity rounds down to zero"))
            continue
        reference = to_price(intent.ref_price)
        order = book.submit_order(
            state,
            request,
            instrument,
            reference,
            marks,
            ts,
            effects,
            extra_buying_power=proceeds if request.side is Side.BUY else ZERO,
        )
        orders.append((intent, order))
        if order.status is not OrderStatus.REJECTED:
            proceeds += expected_proceeds(intent, request)
    return Submission(orders, skipped)
