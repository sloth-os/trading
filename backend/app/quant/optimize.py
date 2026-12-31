"""Parameter optimization with an out-of-sample check (design ``04-quant.md`` §6).

The search evaluates parameter sets on the in-sample part of the window only: the whole grid when it fits
under the trial cap, otherwise a seeded random sample of it. The best candidates are then run on the
held-out out-of-sample part, and the result carries the warnings that keep an optimum honest (few trades,
out-of-sample decay, optimum on the edge of a range, a sharp peak, a low Deflated Sharpe Ratio).

Trials are independent backtests. With an executor they run in batches through the module-level,
picklable :func:`run_trial_batch`; without one they run inline.
"""

from __future__ import annotations

import itertools
import math
import random
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Executor, Future, wait
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import numpy as np

from app.core.text import counted, day_text
from app.engine.types import InstrumentInfo
from app.marketdata.types import ActionData, BarData, date_to_epoch, epoch_to_date
from app.quant.backtest import (
    BacktestCancelled,
    BacktestError,
    benchmark_curve,
    run_backtest,
    short_sales_note,
)
from app.quant.compiler import SpecError, require_spec
from app.quant.metrics import (
    MIN_RATIO_RETURNS,
    MIN_RATIO_TRADES,
    Metrics,
    SharpeMoments,
    sharpe_moments,
    simple_returns,
)
from app.quant.results import BacktestResult, FloatArray, IntArray
from app.quant.runner import StrategyRunner
from app.quant.spec import BacktestConfig, OptimizationConfig, ParamRange, StrategySpec
from app.quant.tries import SearchEvidence

#: Candidates that are also run out of sample and reported side by side.
TOP_CANDIDATES = 10
#: Parameter sets per executor task (the bars are pickled once per task).
TRIAL_BATCH = 8
#: How often a search looks for a request to stop while trials are running.
CANCEL_POLL_SECONDS = 0.5
MAX_VALUES_PER_PARAM = 2000
FEW_TRADES = 30
#: Below this Deflated Sharpe Ratio a result is not clearly better than luck.
CONVINCING = 0.95
SHORT_SAMPLE_BARS = 5 * 252
MIN_IN_SAMPLE_BARS = 20
MIN_OUT_OF_SAMPLE_BARS = 10


class OptimizationError(ValueError):
    """The optimization cannot run as configured."""


@dataclass(frozen=True, slots=True)
class SegmentStats:
    """The figures of one backtest (in-sample or out-of-sample) that the optimizer reports."""

    total_return: float | None = None
    cagr: float | None = None
    volatility: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    calmar: float | None = None
    profit_factor: float | None = None
    max_drawdown: float = 0.0
    trades: int = 0
    win_rate: float | None = None
    periods_per_year: int = 252
    #: Moments of the per-bar returns in excess of the risk-free rate, kept for the Deflated Sharpe Ratio.
    moments: SharpeMoments | None = None

    @staticmethod
    def of(result: BacktestResult, risk_free: float = 0.0) -> SegmentStats:
        """The figures of ``result``; ``risk_free`` is the annual rate its Sharpe ratio was computed with."""
        return SegmentStats.from_metrics(result.metrics, result.equity.equity, risk_free)

    @staticmethod
    def from_metrics(m: Metrics, equity: FloatArray, risk_free: float = 0.0) -> SegmentStats:
        """The figures of an equity curve and the metrics computed from it."""
        return SegmentStats(
            total_return=m.total_return,
            cagr=m.cagr,
            volatility=m.volatility,
            sharpe=m.sharpe,
            sortino=m.sortino,
            calmar=m.calmar,
            profit_factor=m.profit_factor,
            max_drawdown=m.max_drawdown,
            trades=m.trades,
            win_rate=m.win_rate,
            periods_per_year=m.periods_per_year,
            moments=sharpe_moments(simple_returns(equity) - risk_free / m.periods_per_year),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in (
            "total_return",
            "cagr",
            "volatility",
            "sharpe",
            "sortino",
            "calmar",
            "profit_factor",
            "max_drawdown",
            "trades",
            "win_rate",
        ):
            value = getattr(self, name)
            out[name] = round(value, 6) if isinstance(value, float) else value
        return out


@dataclass(frozen=True, slots=True)
class Trial:
    params: dict[str, float]
    #: The in-sample objective (``None`` when it is undefined or the parameters are invalid).
    objective: float | None = None
    #: The objective is defined and the trade count meets ``min_trades``.
    eligible: bool = False
    in_sample: SegmentStats | None = None
    out_of_sample: SegmentStats | None = None
    #: Why the parameter set could not be evaluated, if so.
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "params": dict(self.params),
            "objective": None if self.objective is None else round(self.objective, 6),
            "eligible": self.eligible,
            "in_sample": None if self.in_sample is None else self.in_sample.to_dict(),
            "out_of_sample": None if self.out_of_sample is None else self.out_of_sample.to_dict(),
            "error": self.error or None,
        }


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    objective: str
    #: ``grid`` when every combination was evaluated, ``random`` when the grid was sampled.
    method: str
    #: Number of combinations in the full grid.
    grid_size: int
    #: The values searched per parameter.
    ranges: dict[str, list[float]]
    #: Every evaluated parameter set, best first (ineligible ones last).
    trials: tuple[Trial, ...]
    #: The best candidates with their out-of-sample figures next to the in-sample ones.
    top: tuple[Trial, ...]
    #: The winner by the in-sample objective (``None`` when no trial was eligible).
    best_params: dict[str, float] | None
    in_sample: tuple[date, date]
    out_of_sample: tuple[date, date] | None
    #: Benchmark buy-and-hold return per segment, when a benchmark was given.
    benchmark_returns: dict[str, float | None]
    #: What the trials say about the winner's in-sample Sharpe ratio.
    evidence: SearchEvidence
    #: Objective surface when exactly two parameters were searched: ``{x, y, xs, ys, z}``.
    surface: dict[str, Any] | None
    #: Remarks on the search and its winner; :attr:`warnings` adds the one on luck.
    notes: tuple[str, ...]

    @property
    def tries(self) -> int:
        return self.evidence.tries

    @property
    def deflated_sharpe(self) -> float | None:
        """Deflated Sharpe Ratio of the winner: its in-sample Sharpe corrected for the number of trials."""
        return self.evidence.deflated_sharpe()

    @property
    def warnings(self) -> tuple[str, ...]:
        return self._warnings(0)

    def _warnings(self, earlier: int) -> tuple[str, ...]:
        deflated = self.evidence.deflated_sharpe(earlier)
        if deflated is None or deflated >= CONVINCING:
            return self.notes
        before = f", {earlier} of them before this search" if earlier else ""
        return (
            *self.notes,
            f"Deflated Sharpe Ratio {deflated:.2f} (below {CONVINCING:g}): after correcting for "
            f"{self.evidence.tries + earlier} tries{before}, the best result is not clearly better than luck.",
        )

    def counted(self, earlier: int) -> dict[str, Any]:
        """The parts of :meth:`to_dict` that depend on how often the strategy was tried before this search."""
        deflated, luck = self.evidence.deflated_sharpe(earlier), self.evidence.luck(earlier)
        return {
            "deflated_sharpe": _rounded(deflated),
            "luck": None if luck is None else luck.to_dict(),
            "warnings": list(self._warnings(earlier)),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "method": self.method,
            "grid_size": self.grid_size,
            "ranges": {name: list(values) for name, values in self.ranges.items()},
            "trials": [trial.to_dict() for trial in self.trials],
            "top": [trial.to_dict() for trial in self.top],
            "best_params": None if self.best_params is None else dict(self.best_params),
            "in_sample": [day.isoformat() for day in self.in_sample],
            "out_of_sample": None if self.out_of_sample is None else [day.isoformat() for day in self.out_of_sample],
            "benchmark_returns": {
                name: None if value is None else round(value, 6) for name, value in self.benchmark_returns.items()
            },
            "surface": self.surface,
            **self.counted(0),
        }


# --------------------------------------------------------------------------------------------------
# Trials
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrialBatch:
    """Everything a worker needs to evaluate a few parameter sets (picklable)."""

    spec: StrategySpec
    config: BacktestConfig
    param_sets: tuple[dict[str, float], ...]
    bars: Mapping[str, BarData]
    actions: tuple[ActionData, ...] = ()
    instruments: Mapping[str, InstrumentInfo] | None = None
    objective: str = "sharpe"
    min_trades: int = 0


def run_trial_batch(batch: TrialBatch) -> list[Trial]:
    """Backtest every parameter set of ``batch`` on its window; one :class:`Trial` per set, in order.

    A parameter set that makes the spec invalid (for example a window of zero bars) yields a trial with
    ``error`` set instead of failing the batch. Bars after the end of the window are not looked at.
    """
    trials: list[Trial] = []
    bars = {symbol: series.window(None, batch.config.end) for symbol, series in batch.bars.items()}
    for params in batch.param_sets:
        config = batch.config.model_copy(update={"params": {**batch.config.params, **params}, "benchmark": None})
        try:
            result = run_backtest(batch.spec, config, bars, actions=batch.actions, instruments=batch.instruments)
        except SpecError as exc:
            trials.append(Trial(params=dict(params), error=str(exc)))
            continue
        stats = SegmentStats.of(result, config.risk_free_rate)
        value = getattr(stats, batch.objective)
        objective = float(value) if value is not None and math.isfinite(value) else None
        trials.append(
            Trial(
                params=dict(params),
                objective=objective,
                eligible=objective is not None and stats.trades >= batch.min_trades,
                in_sample=stats,
            )
        )
    return trials


def parameter_grid(spec: StrategySpec, ranges: Mapping[str, ParamRange] | None = None) -> dict[str, list[float]]:
    """The values to search per parameter.

    ``ranges`` overrides the search ranges declared in the spec (``min``, ``max`` and ``step`` of each
    parameter; the step defaults to 1 for integers and to a tenth of the range otherwise). Parameters
    without a range keep their value.
    """
    chosen: dict[str, ParamRange] = {}
    if ranges is not None:
        unknown = sorted(set(ranges) - set(spec.params))
        if unknown:
            raise OptimizationError(
                f"unknown parameters in the search ranges: {unknown}; the spec has {list(spec.params)}"
            )
        chosen = dict(ranges)
    else:
        for name, param in spec.params.items():
            if param.min is None or param.max is None or param.max <= param.min:
                continue
            step = param.step or (1.0 if param.type == "int" else (param.max - param.min) / 10.0)
            chosen[name] = ParamRange(min=param.min, max=param.max, step=step)
    grid: dict[str, list[float]] = {}
    for name, span in chosen.items():
        steps = (span.max - span.min) / span.step + 1e-9
        if not steps < MAX_VALUES_PER_PARAM:
            raise OptimizationError(
                f"the range of {name!r} has {steps + 1:.0f} values; use a larger step (at most {MAX_VALUES_PER_PARAM} "
                "values)"
            )
        integer = spec.params[name].type == "int"
        values = (span.min + k * span.step for k in range(math.floor(steps) + 1))
        grid[name] = list(dict.fromkeys(round(value) if integer else round(value, 10) for value in values))
    if not grid:
        raise OptimizationError(
            "nothing to optimize: give at least one parameter a search range (min, max and step in the spec, "
            "or params in the optimization request)"
        )
    return grid


def parameter_sets(grid: Mapping[str, list[float]], max_trials: int, seed: int) -> tuple[list[dict[str, float]], str]:
    """The parameter sets to evaluate and the method used: the whole grid when it fits under the cap,
    otherwise a seeded random sample of it without repetition."""
    names = list(grid)
    sizes = [len(grid[name]) for name in names]
    total = math.prod(sizes)
    if total <= max_trials:
        return [dict(zip(names, combo, strict=True)) for combo in itertools.product(*(grid[n] for n in names))], "grid"
    rng = random.Random(seed)  # noqa: S311 - a reproducible search, not security
    if total <= sys.maxsize:
        picks = rng.sample(range(total), max_trials)
    else:  # more combinations than a range can index: repetitions are practically impossible, but excluded
        picks = []
        while len(picks) < max_trials:
            pick = rng.randrange(total)
            if pick not in picks:
                picks.append(pick)
    sets: list[dict[str, float]] = []
    for pick in picks:
        combo: dict[str, float] = {}
        for name, size in zip(reversed(names), reversed(sizes), strict=True):
            pick, position = divmod(pick, size)
            combo[name] = grid[name][position]
        sets.append({name: combo[name] for name in names})
    return sets, "random"


# --------------------------------------------------------------------------------------------------
# The search
# --------------------------------------------------------------------------------------------------


def run_optimization(
    spec: StrategySpec | Mapping[str, Any],
    config: BacktestConfig | None,
    opt: OptimizationConfig,
    bars: Mapping[str, BarData],
    *,
    actions: Iterable[ActionData] | None = None,
    instruments: Mapping[str, InstrumentInfo] | None = None,
    benchmark: BarData | None = None,
    progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    executor: Executor | None = None,
) -> OptimizationResult:
    """Search the parameter ranges of ``spec`` for the best in-sample ``opt.objective``.

    ``config`` is the backtest window and account (``opt.backtest`` when ``None``). The last
    ``opt.oos_fraction`` of the window's bars is held out: parameters are ranked on the first part only,
    and the best :data:`TOP_CANDIDATES` are then evaluated on the held-out part. ``bars``, ``actions``
    and ``instruments`` are as for :func:`~app.quant.backtest.run_backtest`.

    Raises :class:`OptimizationError` for an unusable request, :class:`~app.quant.compiler.SpecError` for an
    unusable spec and :class:`~app.quant.backtest.BacktestCancelled` when ``should_cancel`` returns true.
    A request with ``opt.walk_forward`` belongs to :func:`~app.quant.walk_forward.run_walk_forward`.
    """
    if opt.walk_forward is not None:
        raise OptimizationError("a request with walk_forward is run by run_walk_forward")
    parsed = require_spec(spec)
    base = config if config is not None else opt.backtest
    runner = StrategyRunner(parsed, base.params, symbols=base.symbols)
    grid = parameter_grid(parsed, opt.params)
    param_sets, method = parameter_sets(grid, opt.max_trials, opt.seed)
    grid_size = math.prod(len(values) for values in grid.values())
    in_config, out_config, in_bars = _split(runner, base, bars, opt.oos_fraction)
    action_list = tuple(actions or ())

    def batch_of(sets: Sequence[dict[str, float]], window: BacktestConfig, min_trades: int) -> TrialBatch:
        return TrialBatch(parsed, window, tuple(sets), bars, action_list, instruments, opt.objective, min_trades)

    total_work = len(param_sets) + (min(TOP_CANDIDATES, len(param_sets)) if out_config is not None else 0)
    done = 0

    def advance(count: int) -> None:
        nonlocal done
        done += count
        if progress is not None:
            progress(min(1.0, done / total_work))

    trials = _evaluate(
        param_sets, lambda sets: batch_of(sets, in_config, opt.min_trades), executor, should_cancel, advance
    )
    ranked = rank_trials(trials)
    top = [trial for trial in ranked if trial.eligible][:TOP_CANDIDATES]

    if out_config is not None and top:
        held_out = _evaluate(
            [trial.params for trial in top],
            lambda sets: batch_of(sets, out_config, 0),
            executor,
            should_cancel,
            advance,
        )
        top = [replace(trial, out_of_sample=outcome.in_sample) for trial, outcome in zip(top, held_out, strict=True)]
        by_params = {_key(trial.params): trial for trial in top}
        ranked = [by_params.get(_key(trial.params), trial) for trial in ranked]
    if progress is not None:
        progress(1.0)

    best = top[0] if top else None
    refused = short_sales_note(parsed, base)
    notes = [
        *([refused] if refused is not None else []),
        *_diagnostics(best, ranked, grid, method, opt, grid_size, in_bars),
    ]
    in_window = (in_config.start, in_config.end or in_config.start)
    out_window = None if out_config is None else (out_config.start, out_config.end or out_config.start)
    return OptimizationResult(
        objective=opt.objective,
        method=method,
        grid_size=grid_size,
        ranges=grid,
        trials=tuple(ranked),
        top=tuple(top),
        best_params=None if best is None else dict(best.params),
        in_sample=in_window,
        out_of_sample=out_window,
        benchmark_returns=_benchmark_returns(benchmark, action_list, in_window, out_window),
        evidence=_evidence(best, trials),
        surface=objective_surface(grid, ranked),
        notes=tuple(notes),
    )


def rank_trials(trials: Sequence[Trial]) -> list[Trial]:
    """Eligible trials by objective (best first, ties in evaluation order), then the others likewise."""

    def rank(index: int) -> tuple[bool, float, int]:
        objective = trials[index].objective
        return (not trials[index].eligible, -objective if objective is not None else math.inf, index)

    return [trials[index] for index in sorted(range(len(trials)), key=rank)]


def _key(params: Mapping[str, float]) -> tuple[tuple[str, float], ...]:
    return tuple(sorted(params.items()))


def session_window(runner: StrategyRunner, config: BacktestConfig, bars: Mapping[str, BarData]) -> IntArray:
    """The sessions of the run: the dates in its window on which at least one traded symbol has a bar."""
    stamps = [bars[symbol].ts for symbol in runner.traded_symbols if symbol in bars and len(bars[symbol])]
    if not stamps:
        raise BacktestError("there is no market data for the strategy's symbols")
    calendar = np.unique(np.concatenate(stamps)).astype(np.int64)
    lo = int(np.searchsorted(calendar, date_to_epoch(config.start), side="left"))
    hi = (
        len(calendar) if config.end is None else int(np.searchsorted(calendar, date_to_epoch(config.end), side="right"))
    )
    window: IntArray = calendar[lo:hi]
    return window


def _split(
    runner: StrategyRunner, config: BacktestConfig, bars: Mapping[str, BarData], oos_fraction: float
) -> tuple[BacktestConfig, BacktestConfig | None, int]:
    """In-sample and out-of-sample configs (split by bar count) and the number of in-sample bars."""
    window = session_window(runner, config, bars)
    if len(window) < MIN_IN_SAMPLE_BARS:
        raise BacktestError(
            f"the window from {day_text(config.start)} has {len(window)} bars; "
            f"an optimization needs at least {MIN_IN_SAMPLE_BARS}"
        )
    first, last = epoch_to_date(int(window[0])), epoch_to_date(int(window[-1]))
    if oos_fraction <= 0:
        return config.model_copy(update={"start": first, "end": last}), None, len(window)
    cut = int(len(window) * (1.0 - oos_fraction))
    if cut < MIN_IN_SAMPLE_BARS or len(window) - cut < MIN_OUT_OF_SAMPLE_BARS:
        raise OptimizationError(
            f"the window has {len(window)} bars, too few to hold out {oos_fraction:.0%} of it; "
            "use a longer window or set oos_fraction to 0"
        )
    in_config = config.model_copy(update={"start": first, "end": epoch_to_date(int(window[cut - 1]))})
    out_config = config.model_copy(update={"start": epoch_to_date(int(window[cut])), "end": last})
    return in_config, out_config, cut


def _evaluate(
    param_sets: Sequence[dict[str, float]],
    make_batch: Callable[[Sequence[dict[str, float]]], TrialBatch],
    executor: Executor | None,
    should_cancel: Callable[[], bool] | None,
    advance: Callable[[int], None],
) -> list[Trial]:
    """Run the trials inline or through ``executor``; results keep the order of ``param_sets``."""
    batches = [make_batch(chunk) for chunk in chunked(param_sets, executor)]
    results = run_tasks(
        run_trial_batch, batches, executor, should_cancel, lambda index: advance(len(batches[index].param_sets))
    )
    return [trial for trials in results for trial in trials]


def chunked(param_sets: Sequence[dict[str, float]], executor: Executor | None) -> list[Sequence[dict[str, float]]]:
    """The parameter sets of each trial batch: one inline, :data:`TRIAL_BATCH` with an executor."""
    size = 1 if executor is None else TRIAL_BATCH
    return [param_sets[i : i + size] for i in range(0, len(param_sets), size)]


def run_tasks[T, R](
    function: Callable[[T], R],
    tasks: Sequence[T],
    executor: Executor | None,
    should_cancel: Callable[[], bool] | None,
    finished: Callable[[int], None],
) -> list[R]:
    """``function`` of every task, inline or through ``executor``; results keep the order of ``tasks``.

    ``finished`` is called with the index of each completed task. When ``should_cancel`` returns true, the
    tasks that have not started are dropped and :class:`BacktestCancelled` is raised.
    """

    def check() -> None:
        if should_cancel is not None and should_cancel():
            raise BacktestCancelled("the optimization was cancelled")

    results: dict[int, R] = {}
    if executor is None:
        for index, task in enumerate(tasks):
            check()
            results[index] = function(task)
            finished(index)
        return [results[index] for index in range(len(tasks))]

    futures: dict[Future[R], int] = {executor.submit(function, task): index for index, task in enumerate(tasks)}
    try:
        pending = set(futures)
        while pending:
            done, pending = wait(pending, timeout=CANCEL_POLL_SECONDS, return_when=FIRST_COMPLETED)
            check()
            for future in done:
                results[futures[future]] = future.result()
                finished(futures[future])
    except BaseException:
        for future in futures:
            future.cancel()
        raise
    return [results[index] for index in range(len(tasks))]


# --------------------------------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------------------------------


def ran(trials: Iterable[Trial]) -> int:
    """How many of ``trials`` were backtested; an invalid parameter set never ran."""
    return sum(1 for trial in trials if not trial.error)


def _evidence(best: Trial | None, trials: Sequence[Trial]) -> SearchEvidence:
    winner = None if best is None else best.in_sample
    sharpes = [
        t.in_sample.moments.sharpe for t in trials if t.in_sample is not None and t.in_sample.moments is not None
    ]
    if winner is None:
        return SearchEvidence.of(ran(trials), None, 252, sharpes)
    return SearchEvidence.of(ran(trials), winner.moments, winner.periods_per_year, sharpes)


def search_notes(
    trials: Sequence[Trial],
    grid: Mapping[str, list[float]],
    method: str,
    opt: OptimizationConfig,
    grid_size: int,
    in_sample_bars: int,
) -> list[str]:
    """Remarks on the search itself: sampling, unusable parameter sets, too much freedom."""
    out: list[str] = []
    if method == "random" and opt.method == "grid":
        out.append(
            f"The grid has {grid_size} combinations, more than the cap of {opt.max_trials} trials: "
            f"{len(trials)} of them were sampled at random (seed {opt.seed})."
        )
    failed = [trial for trial in trials if trial.error]
    if failed:
        verbs = "is invalid and was" if len(failed) == 1 else "are invalid and were"
        out.append(
            f"{counted(len(failed), 'parameter set')} {verbs} skipped; for example {failed[0].params}: {failed[0].error}"
        )
    if len(grid) > 3 and in_sample_bars < SHORT_SAMPLE_BARS:
        out.append(
            f"{len(grid)} parameters are optimized on only {in_sample_bars} in-sample bars: with that much freedom "
            "a good fit is easy to find by chance."
        )
    return out


def _diagnostics(
    best: Trial | None,
    ranked: Sequence[Trial],
    grid: Mapping[str, list[float]],
    method: str,
    opt: OptimizationConfig,
    grid_size: int,
    in_sample_bars: int,
) -> list[str]:
    out = search_notes(ranked, grid, method, opt, grid_size, in_sample_bars)
    if best is None or best.in_sample is None:
        out.append(
            f"No parameter set produced a defined {opt.objective} with at least {trades_needed(opt)} trades; "
            "nothing can be recommended. Lower min_trades, widen the ranges or lengthen the window."
        )
        return out

    stats = best.in_sample
    if stats.trades < FEW_TRADES:
        out.append(
            f"The best parameter set made only {stats.trades} in-sample trades (fewer than {FEW_TRADES}): "
            "its statistics are weak evidence."
        )
    held_out = best.out_of_sample
    if held_out is not None and stats.sharpe is not None and stats.sharpe > 0:
        if held_out.sharpe is None:
            out.append(
                "The out-of-sample Sharpe ratio is undefined (no trading, no variation or fewer than "
                f"{MIN_RATIO_RETURNS} daily returns out of sample)."
            )
        elif held_out.sharpe < 0.5 * stats.sharpe:
            out.append(
                f"The out-of-sample Sharpe ratio ({held_out.sharpe:.2f}) is below half the in-sample value "
                f"({stats.sharpe:.2f}): the parameters are probably fitted to noise."
            )
    for name, values in grid.items():
        if len(values) >= 3 and best.params.get(name) in (values[0], values[-1]):
            out.append(
                f"The best {name} = {best.params[name]:g} lies on the edge of its range "
                f"({values[0]:g} to {values[-1]:g}): the optimum may be outside; widen the range."
            )
    neighbours = [
        trial.objective
        for trial in ranked
        if trial.objective is not None and trial is not best and _is_neighbour(trial.params, best.params, grid)
    ]
    if best.objective is not None and best.objective > 0 and len(neighbours) >= 2:
        nearby = sum(neighbours) / len(neighbours)
        if nearby < 0.5 * best.objective:
            out.append(
                f"The optimum is a sharp peak: neighboring parameter sets average {nearby:.2f} against "
                f"{best.objective:.2f}. Robust strategies do not depend on exact values."
            )
    return out


def _is_neighbour(params: Mapping[str, float], best: Mapping[str, float], grid: Mapping[str, list[float]]) -> bool:
    """True when ``params`` differs from ``best`` in exactly one parameter, by one grid step."""
    steps = 0
    for name, values in grid.items():
        if params.get(name) == best.get(name):
            continue
        try:
            distance = abs(values.index(params[name]) - values.index(best[name]))
        except (KeyError, ValueError):
            return False
        if distance != 1:
            return False
        steps += 1
    return steps == 1


def trades_needed(opt: OptimizationConfig) -> int:
    """How many closed trades a parameter set needs to be ranked: a profit factor is not given for fewer than 20."""
    return max(opt.min_trades, MIN_RATIO_TRADES) if opt.objective == "profit_factor" else opt.min_trades


def objective_surface(grid: Mapping[str, list[float]], trials: Sequence[Trial]) -> dict[str, Any] | None:
    """The objective over a two-parameter grid (rows follow ``ys``, columns ``xs``)."""
    if len(grid) != 2:
        return None
    x, y = list(grid)
    values = {(trial.params.get(x), trial.params.get(y)): trial.objective for trial in trials}
    z = [[_rounded(values.get((xv, yv))) for xv in grid[x]] for yv in grid[y]]
    return {"x": x, "y": y, "xs": list(grid[x]), "ys": list(grid[y]), "z": z}


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _benchmark_returns(
    benchmark: BarData | None,
    actions: Sequence[ActionData],
    in_window: tuple[date, date],
    out_window: tuple[date, date] | None,
) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    if benchmark is None or len(benchmark) == 0:
        return out
    for name, window in (("in_sample", in_window), ("out_of_sample", out_window)):
        if window is None:
            continue
        segment = benchmark.window(window[0], window[1])
        curve = benchmark_curve(benchmark, actions, segment.ts, 1.0) if len(segment) >= 2 else None
        out[name] = None if curve is None else float(curve[-1] / curve[0] - 1.0)
    return out


__all__ = [
    "OptimizationError",
    "OptimizationResult",
    "SegmentStats",
    "Trial",
    "TrialBatch",
    "chunked",
    "objective_surface",
    "parameter_grid",
    "parameter_sets",
    "rank_trials",
    "run_optimization",
    "run_tasks",
    "run_trial_batch",
    "search_notes",
    "session_window",
    "trades_needed",
]
