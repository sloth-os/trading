"""Walk-forward analysis (design ``04-quant.md`` §6): is choosing parameters by search worth anything?

The sessions of the run are divided into windows of a training part and the test part that follows it. In
each window the search of :mod:`app.quant.optimize` runs on the training part only, and its best parameters
trade the test part. The test parts are adjacent, so together they form one out-of-sample equity curve::

    rolling    [train 1        ][test 1]
                        [train 2        ][test 2]
                                 [train 3        ][test 3]
    anchored   [train 1        ][test 1]
               [train 2                 ][test 2]
               [train 3                          ][test 3]

The curve is **one** continuous backtest whose parameters change at the borders, not a chain of separate
runs: positions and working orders are carried across a border like in an account whose bot gets new
parameters. The first decision with new parameters falls on the close of the last training session and fills,
like every decision, on the next bar: the first one of the test part.
"""

from __future__ import annotations

import itertools
import math
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.core.text import counted
from app.engine.types import InstrumentInfo
from app.marketdata.types import ActionData, BarData, epoch_to_date
from app.quant.backtest import ParameterChange, run_backtest, short_sales_note
from app.quant.compiler import require_spec
from app.quant.metrics import DAYS_PER_YEAR, MIN_RATIO_RETURNS, Metrics, compute_metrics
from app.quant.optimize import (
    OptimizationError,
    SegmentStats,
    Trial,
    TrialBatch,
    chunked,
    objective_surface,
    parameter_grid,
    parameter_sets,
    ran,
    rank_trials,
    run_tasks,
    run_trial_batch,
    search_notes,
    session_window,
    trades_needed,
)
from app.quant.results import BacktestResult, EquityCurve, FloatArray
from app.quant.runner import StrategyRunner
from app.quant.spec import BacktestConfig, OptimizationConfig, StrategySpec, WalkForward
from app.quant.tries import luck_of_run

#: Fewer windows than this say little about how the search does in different markets.
FEW_WINDOWS = 5
LOW_EFFICIENCY = 0.5


class WalkForwardTooShort(OptimizationError):
    """The run has too few sessions for one training part and half a test part."""


# --------------------------------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WindowSlots:
    """The position of one window in the sessions of the run (half-open index ranges)."""

    train_start: int
    #: End of the training part and start of the test part.
    border: int
    test_end: int


@dataclass(frozen=True, slots=True)
class WindowPlan:
    windows: tuple[WindowSlots, ...]
    #: Sessions after the last window: too few of them for another test part.
    unused_bars: int


def plan_windows(sessions: int, options: WalkForward) -> WindowPlan:
    """Divide ``sessions`` into windows; every test part starts where the one before ends.

    An incomplete last test part is kept when it has at least half of ``test_bars``; otherwise its sessions
    are left out. Raises :class:`WalkForwardTooShort` when not even one window fits.
    """
    shortest = (options.test_bars + 1) // 2
    windows: list[WindowSlots] = []
    border = options.train_bars
    while sessions - border >= shortest:
        end = min(border + options.test_bars, sessions)
        windows.append(WindowSlots(0 if options.anchored else border - options.train_bars, border, end))
        border = end
    if not windows:
        raise WalkForwardTooShort(
            f"The period has {sessions} sessions; walk-forward analysis with {options.train_bars} sessions of training "
            f"and {options.test_bars} of testing needs at least {options.train_bars + shortest}. Use a longer period "
            "or shorter parts."
        )
    return WindowPlan(tuple(windows), sessions - windows[-1].test_end)


# --------------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WalkForwardWindow:
    #: First and last session of each part.
    train: tuple[date, date]
    test: tuple[date, date]
    train_bars: int
    test_bars: int
    #: The test part is shorter than requested because the data ends.
    partial: bool
    #: The winner of the search on the training part; ``None`` when no trial was valid.
    best: Trial | None
    valid_trials: int
    #: The parameters that traded the test part (those of an earlier window when ``best`` is ``None``);
    #: ``None`` when the strategy did not trade because no window had found any yet.
    params: dict[str, float] | None
    out_of_sample: SegmentStats
    benchmark_return: float | None

    def to_dict(self, objective: str) -> dict[str, Any]:
        too_short = objective == "cagr" and self.test_bars < MIN_RATIO_RETURNS
        measured = None if too_short else getattr(self.out_of_sample, objective)
        return {
            "train_start": self.train[0].isoformat(),
            "train_end": self.train[1].isoformat(),
            "test_start": self.test[0].isoformat(),
            "test_end": self.test[1].isoformat(),
            "train_bars": self.train_bars,
            "test_bars": self.test_bars,
            "partial": self.partial,
            "params": None if self.params is None else dict(self.params),
            "chosen": self.best is not None,
            "valid_trials": self.valid_trials,
            "in_sample_objective": None if self.best is None else _rounded(self.best.objective),
            "out_of_sample_objective": _rounded(measured),
            "in_sample": None if self.best is None or self.best.in_sample is None else self.best.in_sample.to_dict(),
            "out_of_sample": self.out_of_sample.to_dict(),
            "benchmark_return": _rounded(self.benchmark_return),
        }


@dataclass(frozen=True, slots=True)
class ParameterPath:
    """How one searched parameter moved from window to window."""

    name: str
    low: float
    high: float
    #: The winner of each window (``None`` for a window without a valid trial).
    values: tuple[float | None, ...]
    #: How often the choice differed from the choice before it.
    changes: int
    #: 1 = the choice never moved, 0 = it jumped across the whole range every time; ``None`` with fewer
    #: than two choices.
    stability: float | None
    #: Moves from one end of the range straight to the other (ranges of three values or more).
    edge_jumps: int
    #: Choices at an end of the range (ranges of three values or more).
    at_edge: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "low": self.low,
            "high": self.high,
            "values": list(self.values),
            "changes": self.changes,
            "stability": _rounded(self.stability),
        }


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    objective: str
    #: ``grid`` when every combination was evaluated, ``random`` when the grid was sampled.
    method: str
    grid_size: int
    ranges: dict[str, list[float]]
    options: WalkForward
    trials_per_window: int
    #: Backtests of parameter sets in all windows (invalid sets never ran).
    tries: int
    windows: tuple[WalkForwardWindow, ...]
    unused_bars: int
    #: The out-of-sample account, from the close before the first test session to the last test session.
    curve: EquityCurve
    metrics: Metrics
    benchmark_return: float | None
    #: Yearly growth over all training parts, each with its own winner, chained.
    in_sample_annual: float | None
    #: Yearly growth of the out-of-sample account; ``None`` for fewer than :data:`MIN_RATIO_RETURNS` sessions.
    out_of_sample_annual: float | None
    #: ``out_of_sample_annual / in_sample_annual``; ``None`` when the winners did not even gain in training.
    efficiency: float | None
    parameters: tuple[ParameterPath, ...]
    #: Mean of the parameters' stability.
    stability: float | None
    #: Every trial of the last window, best first.
    last_search: tuple[Trial, ...]
    warnings: tuple[str, ...]

    @property
    def best_params(self) -> dict[str, float] | None:
        """The winner of the last window: what the analysis would trade with now."""
        best = self.windows[-1].best
        return None if best is None else dict(best.params)

    def counted(self, earlier: int) -> dict[str, Any]:
        """The parts of :meth:`to_dict` that depend on how often the strategy was tried before this analysis."""
        luck = luck_of_run(self.metrics.to_dict(), self.tries + earlier)
        return {"luck": None if luck is None else luck.to_dict(), "warnings": list(self.warnings)}

    def to_dict(self) -> dict[str, Any]:
        """The layout of an optimization result, with ``walk_forward`` (the key figures) and
        ``walk_forward_report`` (windows, parameter paths, metrics and curve) in addition."""
        first, last = self.windows[0], self.windows[-1]
        return {
            "objective": self.objective,
            "method": self.method,
            "grid_size": self.grid_size,
            "ranges": {name: list(values) for name, values in self.ranges.items()},
            "trials": [trial.to_dict() for trial in self.last_search],
            "top": [],
            "best_params": self.best_params,
            "in_sample": [last.train[0].isoformat(), last.train[1].isoformat()],
            "out_of_sample": [first.test[0].isoformat(), last.test[1].isoformat()],
            "benchmark_returns": {"out_of_sample": _rounded(self.benchmark_return)},
            "deflated_sharpe": None,
            "surface": objective_surface(self.ranges, self.last_search),
            **self.counted(0),
            "walk_forward": {
                "windows": len(self.windows),
                "trials_per_window": self.trials_per_window,
                "train_bars": self.options.train_bars,
                "test_bars": self.options.test_bars,
                "anchored": self.options.anchored,
                "unused_bars": self.unused_bars,
                "efficiency": _rounded(self.efficiency),
                "stability": _rounded(self.stability),
                "in_sample_annual_return": _rounded(self.in_sample_annual),
                "out_of_sample_annual_return": _rounded(self.out_of_sample_annual),
                "total_return": _rounded(self.metrics.total_return),
                "benchmark_return": _rounded(self.benchmark_return),
                "sharpe": _rounded(self.metrics.sharpe),
                "max_drawdown": _rounded(self.metrics.max_drawdown),
                "trades": self.metrics.trades,
            },
            "walk_forward_report": {
                "windows": [window.to_dict(self.objective) for window in self.windows],
                "parameters": [path.to_dict() for path in self.parameters],
                "metrics": self.metrics.to_dict(),
                "curve": {
                    key: values
                    for key, values in self.curve.to_dict().items()
                    if key in ("t", "equity", "drawdown", "benchmark")
                },
            },
        }


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


# --------------------------------------------------------------------------------------------------
# The analysis
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StitchTask:
    """The out-of-sample backtest with its parameter changes (picklable)."""

    spec: StrategySpec
    config: BacktestConfig
    changes: tuple[ParameterChange, ...]
    bars: Mapping[str, BarData]
    actions: tuple[ActionData, ...] = ()
    instruments: Mapping[str, InstrumentInfo] | None = None
    benchmark: BarData | None = None


def run_stitched(task: StitchTask) -> BacktestResult:
    """Run the test parts as one account, with the complete trade log."""
    return run_backtest(
        task.spec,
        task.config,
        {symbol: series.window(None, task.config.end) for symbol, series in task.bars.items()},
        actions=task.actions,
        instruments=task.instruments,
        benchmark=task.benchmark,
        changes=task.changes,
        log_rows=sys.maxsize,
    )


def run_walk_forward(
    spec: StrategySpec | Mapping[str, Any],
    config: BacktestConfig | None,
    opt: OptimizationConfig,
    bars: Mapping[str, BarData],
    *,
    actions: Iterable[ActionData] | None = None,
    instruments: Mapping[str, InstrumentInfo] | None = None,
    benchmark: BarData | None = None,
    progress: Callable[[float, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    executor: Executor | None = None,
) -> WalkForwardResult:
    """Search the parameters of ``spec`` anew in every window of ``opt.walk_forward`` and trade its test part.

    The arguments are those of :func:`~app.quant.optimize.run_optimization`; ``opt.oos_fraction`` has no
    meaning here. Every window evaluates the same parameter sets. ``progress`` receives the completed
    fraction and a sentence that names the window. A result depends only on the arguments: neither the
    executor nor the order in which trials finish matters.

    Raises :class:`WalkForwardTooShort` when no window fits and otherwise what ``run_optimization`` raises.
    """
    if opt.walk_forward is None:
        raise OptimizationError("a request without walk_forward is run by run_optimization")
    parsed = require_spec(spec)
    base = config if config is not None else opt.backtest
    grid = parameter_grid(parsed, opt.params)
    param_sets, method = parameter_sets(grid, opt.max_trials, opt.seed)
    sessions = session_window(StrategyRunner(parsed, base.params, symbols=base.symbols), base, bars)
    plan = plan_windows(len(sessions), opt.walk_forward)
    days = [epoch_to_date(int(stamp)) for stamp in sessions]
    action_list = tuple(actions or ())

    batches: list[TrialBatch] = []
    owners: list[int] = []
    for number, slots in enumerate(plan.windows):
        training = base.model_copy(update={"start": days[slots.train_start], "end": days[slots.border - 1]})
        for chunk in chunked(param_sets, executor):
            batches.append(
                TrialBatch(
                    parsed, training, tuple(chunk), bars, action_list, instruments, opt.objective, opt.min_trades
                )
            )
            owners.append(number)

    report = _Progress(progress, len(plan.windows), len(param_sets))
    outcomes = run_tasks(
        run_trial_batch,
        batches,
        executor,
        should_cancel,
        lambda index: report.trials_done(owners[index], len(batches[index].param_sets)),
    )
    searches: list[list[Trial]] = [[] for _ in plan.windows]
    for number, trials in zip(owners, outcomes, strict=True):
        searches[number].extend(trials)
    rankings = [rank_trials(trials) for trials in searches]
    winners = [ranked[0] if ranked[0].eligible else None for ranked in rankings]

    task = _stitch_task(parsed, base, plan, days, winners, bars, action_list, instruments, benchmark)
    (stitched,) = run_tasks(run_stitched, [task], executor, should_cancel, lambda _: report.finished())

    windows = _windows(plan, days, rankings, winners, stitched, base.risk_free_rate, opt.walk_forward.test_bars)
    in_sample_annual = _chained_annual_return(windows)
    unseen = len(stitched.equity.ts) - 1
    out_annual = stitched.metrics.cagr if unseen >= MIN_RATIO_RETURNS else None
    efficiency = (
        out_annual / in_sample_annual
        if out_annual is not None and in_sample_annual is not None and in_sample_annual > 0
        else None
    )
    paths = tuple(_parameter_path(name, values, winners) for name, values in grid.items())
    known = [path.stability for path in paths if path.stability is not None]
    grid_size = math.prod(len(values) for values in grid.values())
    # With parameters to trade on, the stitched account names the refused orders itself.
    refused = short_sales_note(parsed, base) if not any(winners) else None
    warnings = [
        *([refused] if refused is not None else []),
        *search_notes(searches[0], grid, method, opt, grid_size, opt.walk_forward.train_bars),
        *_diagnostics(windows, plan, opt, opt.walk_forward.test_bars, in_sample_annual, efficiency, paths),
        *stitched.warnings,
    ]
    return WalkForwardResult(
        objective=opt.objective,
        method=method,
        grid_size=grid_size,
        ranges=grid,
        options=opt.walk_forward,
        trials_per_window=len(param_sets),
        tries=sum(ran(trials) for trials in searches),
        windows=tuple(windows),
        unused_bars=plan.unused_bars,
        curve=stitched.equity,
        metrics=stitched.metrics,
        benchmark_return=stitched.metrics.benchmark_return,
        in_sample_annual=in_sample_annual,
        out_of_sample_annual=out_annual,
        efficiency=efficiency,
        parameters=paths,
        stability=sum(known) / len(known) if known else None,
        last_search=tuple(rankings[-1]),
        warnings=tuple(warnings),
    )


class _Progress:
    """Counts finished trials per window; the out-of-sample run weighs as much as one trial."""

    def __init__(self, report: Callable[[float, str], None] | None, windows: int, trials: int) -> None:
        self._report = report
        self._left = [trials] * windows
        self._total = windows * trials + 1
        self._done = 0

    def trials_done(self, window: int, count: int) -> None:
        self._left[window] -= count
        self._done += count
        if self._report is None:
            return
        waiting = [number for number, left in enumerate(self._left) if left > 0]
        text = (
            f"Searching in window {waiting[0] + 1} of {len(self._left)}."
            if waiting
            else "Running the out-of-sample account."
        )
        self._report(self._done / self._total, text)

    def finished(self) -> None:
        if self._report is not None:
            self._report(1.0, "Running the out-of-sample account.")


def _stitch_task(
    spec: StrategySpec,
    base: BacktestConfig,
    plan: WindowPlan,
    days: Sequence[date],
    winners: Sequence[Trial | None],
    bars: Mapping[str, BarData],
    actions: tuple[ActionData, ...],
    instruments: Mapping[str, InstrumentInfo] | None,
    benchmark: BarData | None,
) -> StitchTask:
    """The account of the test parts. It starts, in cash, at the close before the first test session."""
    start = days[plan.windows[0].border - 1]
    changes: list[ParameterChange] = []
    for slots, winner in zip(plan.windows, winners, strict=True):
        if winner is not None:
            changes.append(ParameterChange(days[slots.border - 1], dict(winner.params)))
        elif not changes:
            changes.append(ParameterChange(start, None))
    first = next((change.params for change in changes if change.params is not None), None)
    config = base.model_copy(
        update={
            "start": start,
            "end": days[plan.windows[-1].test_end - 1],
            "params": {**base.params, **(first or {})},
        }
    )
    return StitchTask(spec, config, tuple(changes), bars, actions, instruments, benchmark)


def _windows(
    plan: WindowPlan,
    days: Sequence[date],
    rankings: Sequence[Sequence[Trial]],
    winners: Sequence[Trial | None],
    stitched: BacktestResult,
    risk_free: float,
    full_test_bars: int,
) -> list[WalkForwardWindow]:
    curve = stitched.equity
    closed = [trade for trade in stitched.trades if not trade.open]
    origin = plan.windows[0].border - 1  # session of the curve's first point
    out: list[WalkForwardWindow] = []
    params: dict[str, float] | None = None
    for slots, ranked, winner in zip(plan.windows, rankings, winners, strict=True):
        if winner is not None:
            params = dict(winner.params)
        # The part's returns start from the close before it, so the parts multiply to the whole curve.
        lo, hi = slots.border - 1 - origin, slots.test_end - origin
        ts, equity = curve.ts[lo:hi], curve.equity[lo:hi]
        trades = [trade for trade in closed if ts[0] < trade.exit_ts <= ts[-1]]
        metrics = compute_metrics(
            ts,
            equity,
            trade_pnl=[trade.pnl for trade in trades],
            trade_returns=[trade.return_pct for trade in trades],
            trade_bars=[trade.bars_held for trade in trades],
            risk_free=risk_free,
        )
        test_bars = slots.test_end - slots.border
        out.append(
            WalkForwardWindow(
                train=(days[slots.train_start], days[slots.border - 1]),
                test=(days[slots.border], days[slots.test_end - 1]),
                train_bars=slots.border - slots.train_start,
                test_bars=test_bars,
                partial=test_bars < full_test_bars,
                best=winner,
                valid_trials=sum(trial.eligible for trial in ranked),
                params=params,
                out_of_sample=SegmentStats.from_metrics(metrics, equity, risk_free),
                benchmark_return=_segment_return(curve.benchmark, lo, hi),
            )
        )
    return out


def _segment_return(level: FloatArray | None, lo: int, hi: int) -> float | None:
    if level is None:
        return None
    first, last = float(level[lo]), float(level[hi - 1])
    return last / first - 1.0 if math.isfinite(first) and math.isfinite(last) and first > 0 else None


def _chained_annual_return(windows: Sequence[WalkForwardWindow]) -> float | None:
    """Yearly growth of money that had the winner's result in every training part, one after the other."""
    growth, years = 0.0, 0.0
    for window in windows:
        if window.best is None or window.best.in_sample is None or window.best.in_sample.total_return is None:
            continue
        factor = 1.0 + window.best.in_sample.total_return
        if factor <= 0:
            return -1.0
        growth += math.log(factor)
        years += (window.train[1] - window.train[0]).days / DAYS_PER_YEAR
    return math.exp(growth / years) - 1.0 if years > 0 else None


def _parameter_path(name: str, grid: Sequence[float], winners: Sequence[Trial | None]) -> ParameterPath:
    values = tuple(None if winner is None else winner.params[name] for winner in winners)
    positions = [grid.index(value) for value in values if value is not None]
    steps = [abs(after - before) for before, after in itertools.pairwise(positions)]
    span = len(grid) - 1
    has_interior = len(grid) >= 3
    return ParameterPath(
        name=name,
        low=min(grid),
        high=max(grid),
        values=values,
        changes=sum(step > 0 for step in steps),
        stability=(1.0 - sum(steps) / (len(steps) * span) if span else 1.0) if steps else None,
        edge_jumps=sum(step == span for step in steps) if has_interior else 0,
        at_edge=sum(position in (0, span) for position in positions) if has_interior else 0,
    )


def _diagnostics(
    windows: Sequence[WalkForwardWindow],
    plan: WindowPlan,
    opt: OptimizationConfig,
    full_test_bars: int,
    in_sample_annual: float | None,
    efficiency: float | None,
    paths: Sequence[ParameterPath],
) -> list[str]:
    out: list[str] = []
    count = len(windows)
    if count < FEW_WINDOWS:
        out.append(
            f"Only {counted(count, 'window')}: the result rests on very few choices of parameters. Use a longer period or "
            f"shorter parts to get at least {FEW_WINDOWS}."
        )
    unseen = sum(window.test_bars for window in windows)
    if unseen < MIN_RATIO_RETURNS:
        out.append(
            f"Only {unseen} unseen sessions: their yearly return and the walk-forward efficiency are given from "
            f"{MIN_RATIO_RETURNS} on, because over fewer days they are chance."
        )
    empty = sum(window.best is None for window in windows)
    if empty:
        out.append(
            f"In {empty} of {counted(count, 'window')} no parameter set had a defined {opt.objective} with at least "
            f"{trades_needed(opt)} trades in training: the parameters of the window before stayed in force, and until the "
            "first choice the account stayed in cash. Lower min_trades or lengthen the training part."
        )
    if in_sample_annual is not None and in_sample_annual <= 0:
        out.append(
            "Even the best parameters lost money in their training parts, so there is no walk-forward efficiency: "
            "the rules did not work in this period with any searched value."
        )
    elif efficiency is not None and efficiency < LOW_EFFICIENCY:
        out.append(
            f"Walk-forward efficiency {efficiency:.0%} (below {LOW_EFFICIENCY:.0%}): most of the return found in "
            "training did not carry over to the following sessions. The search is probably fitting noise."
        )
    for path in paths:
        if path.edge_jumps:
            out.append(
                f"The best {path.name} jumped from one end of its range to the other {counted(path.edge_jumps, 'time')} "
                f"({path.low:g} and {path.high:g}): the choice follows chance rather than a lasting property of "
                "the market."
            )
        elif path.at_edge * 2 > count:
            out.append(
                f"The best {path.name} lay on the edge of its range ({path.low:g} to {path.high:g}) in "
                f"{path.at_edge} of {count} windows: the optimum may be outside; widen the range."
            )
    if windows[-1].partial:
        out.append(
            f"The last test part has only {windows[-1].test_bars} of {full_test_bars} sessions because the "
            "data ends there."
        )
    if plan.unused_bars:
        rest = (
            "session of the period was" if plan.unused_bars == 1 else f"{plan.unused_bars} sessions of the period were"
        )
        out.append(f"The last {rest} not used: that is less than half of a test part.")
    return out


__all__ = [
    "StitchTask",
    "WalkForwardResult",
    "WalkForwardTooShort",
    "WalkForwardWindow",
    "WindowPlan",
    "WindowSlots",
    "plan_windows",
    "run_stitched",
    "run_walk_forward",
]
