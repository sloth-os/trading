"""Parameter optimization: the search, the in-sample / out-of-sample separation and its warnings."""

from __future__ import annotations

import json
import math
import pickle
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from quant_support import config, day, flat

from app.marketdata.types import BarData
from app.quant.backtest import BacktestCancelled, BacktestError, run_backtest
from app.quant.compiler import SpecError
from app.quant.optimize import (
    OptimizationError,
    OptimizationResult,
    SegmentStats,
    TrialBatch,
    parameter_grid,
    parameter_sets,
    run_optimization,
    run_trial_batch,
)
from app.quant.spec import OptimizationConfig, ParamRange, StrategySpec

BARS = 600
#: The trend turns from up to down at this bar, inside the held-out part of the window.
TURN = 400


def wave(count: int = BARS, turn: int = TURN, *, after: float = -0.002) -> list[float]:
    """A deterministic price path: a trend that changes at ``turn`` under two superposed cycles."""
    closes, level = [], math.log(100.0)
    for i in range(count):
        level += (0.002 if i < turn else after) + 0.012 * math.sin(1.7 * i) + 0.008 * math.sin(0.23 * i)
        closes.append(round(math.exp(level), 4))
    return closes


def spec(**params: Any) -> dict[str, Any]:
    """Long while the close is above its ``n``-bar average; ``n`` is searched from 5 to 25 in steps of 5."""
    return {
        "name": "above average",
        "universe": ["AAA"],
        "params": params or {"n": {"value": 10, "type": "int", "min": 5, "max": 25, "step": 5}},
        "signals": {"long_entry": "close > sma(close, n)", "long_exit": "close < sma(close, n)"},
        "sizing": {"method": "percent_equity", "value": 0.9, "max_positions": 1},
    }


TWO_PARAMS = {
    "name": "average with a threshold",
    "universe": ["AAA"],
    "params": {
        "n": {"value": 10, "type": "int", "min": 5, "max": 25, "step": 5},
        "edge": {"value": 0.0, "min": 0.0, "max": 0.02, "step": 0.005},
    },
    "signals": {"long_entry": "close > sma(close, n) * (1 + edge)", "long_exit": "close < sma(close, n)"},
    "sizing": {"method": "percent_equity", "value": 0.9, "max_positions": 1},
}
CONFIG = config(30)


def bars(closes: list[float] | None = None) -> dict[str, BarData]:
    return {"AAA": flat("AAA", closes if closes is not None else wave())}


def options(**overrides: Any) -> OptimizationConfig:
    return OptimizationConfig(backtest=CONFIG, **{"min_trades": 2, **overrides})


# ------------------------------------------------------------------------------------------ the grid


def test_parameter_grid_from_the_spec_and_from_overrides():
    parsed = StrategySpec.model_validate(
        spec(
            n={"value": 10, "type": "int", "min": 5, "max": 12, "step": 3},
            edge={"value": 0.5, "min": 0.0, "max": 1.0},
            fixed={"value": 3},
        )
        | {"signals": {"long_entry": "close > sma(close, n) * (1 + edge * fixed)"}}
    )
    grid = parameter_grid(parsed)
    # The integer range stops at the last step inside it; a float range without a step gets ten steps;
    # a parameter without a range is not searched.
    assert grid["n"] == [5, 8, 11]
    assert grid["edge"] == pytest.approx([i / 10 for i in range(11)])
    assert "fixed" not in grid

    assert parameter_grid(parsed, {"n": ParamRange(min=2, max=3, step=0.5)}) == {"n": [2, 3]}  # rounded, unique
    with pytest.raises(OptimizationError, match="unknown parameters in the search ranges: \\['slow'\\]"):
        parameter_grid(parsed, {"slow": ParamRange(min=1, max=2, step=1)})
    with pytest.raises(OptimizationError, match="has 10001 values"):
        parameter_grid(parsed, {"edge": ParamRange(min=0, max=1, step=0.0001)})
    with pytest.raises(OptimizationError, match="nothing to optimize"):
        parameter_grid(StrategySpec.model_validate(spec(n={"value": 10, "type": "int"})))


def test_grid_search_evaluates_every_combination_and_ranks_by_the_in_sample_objective():
    result = run_optimization(spec(), CONFIG, options(), bars())

    assert (result.method, result.grid_size, result.ranges) == ("grid", 5, {"n": [5, 10, 15, 20, 25]})
    assert sorted(trial.params["n"] for trial in result.trials) == [5, 10, 15, 20, 25]
    objectives = [trial.objective for trial in result.trials]
    assert all(trial.eligible for trial in result.trials)
    assert objectives == sorted(objectives, reverse=True)
    assert result.best_params == result.trials[0].params == result.top[0].params == {"n": 5}
    assert all(trial.objective == trial.in_sample.sharpe for trial in result.trials)
    assert result.surface is None  # only drawn for exactly two parameters


def test_the_window_is_split_by_bar_count_into_adjacent_parts():
    result = run_optimization(spec(), CONFIG, options(oos_fraction=0.3), bars())
    # 570 bars from day 30: the first 399 are in sample, the last 171 are held out.
    assert result.in_sample == (day(30), day(428))
    assert result.out_of_sample == (day(429), day(599))

    whole = run_optimization(spec(), CONFIG, options(oos_fraction=0), bars())
    assert whole.in_sample == (day(30), day(599)) and whole.out_of_sample is None
    assert all(trial.out_of_sample is None for trial in whole.top)


def test_top_candidates_report_both_parts_as_independent_backtests():
    data = bars()
    result = run_optimization(spec(), CONFIG, options(), data)
    assert len(result.top) == 5
    for trial in result.top:
        for segment, window in ((trial.in_sample, result.in_sample), (trial.out_of_sample, result.out_of_sample)):
            run = run_backtest(spec(), config(params=trial.params).model_copy(update=_window(window)), data)
            assert segment is not None
            assert segment.to_dict() == SegmentStats.of(run).to_dict()
    # The held-out figures are attached to the same trials in the full ranking.
    assert [trial.out_of_sample for trial in result.trials[:5]] == [trial.out_of_sample for trial in result.top]


def _window(window: tuple[Any, Any]) -> dict[str, Any]:
    return {"start": window[0], "end": window[1]}


def test_held_out_bars_never_influence_the_search():
    base = run_optimization(spec(), CONFIG, options(), bars())
    # Other prices after the in-sample part (bars 429 and later) leave the search untouched.
    changed_closes = wave()[:429] + [round(c * (1.5 + 0.4 * math.sin(i)), 4) for i, c in enumerate(wave()[429:])]
    changed = run_optimization(spec(), CONFIG, options(), bars(changed_closes))

    assert [(t.params, t.objective, t.in_sample.to_dict()) for t in changed.trials] == [
        (t.params, t.objective, t.in_sample.to_dict()) for t in base.trials
    ]
    assert changed.best_params == base.best_params
    assert changed.top[0].out_of_sample != base.top[0].out_of_sample


def test_random_search_is_reproducible_for_a_seed():
    data = bars()
    first = run_optimization(TWO_PARAMS, CONFIG, options(max_trials=8, seed=7), data)
    again = run_optimization(TWO_PARAMS, CONFIG, options(max_trials=8, seed=7), data)
    other = run_optimization(TWO_PARAMS, CONFIG, options(max_trials=8, seed=8), data)

    assert (first.method, first.grid_size, len(first.trials)) == ("random", 25, 8)
    assert first.to_dict() == again.to_dict()
    sampled = {tuple(sorted(trial.params.items())) for trial in first.trials}
    assert len(sampled) == 8  # without repetition
    assert sampled != {tuple(sorted(trial.params.items())) for trial in other.trials}
    assert all(
        trial.params["n"] in first.ranges["n"] and trial.params["edge"] in first.ranges["edge"]
        for trial in first.trials
    )
    assert first.warnings[0].startswith("The grid has 25 combinations, more than the cap of 8 trials")


def test_two_parameters_give_an_objective_surface():
    result = run_optimization(TWO_PARAMS, CONFIG, options(), bars())
    surface = result.surface
    assert surface is not None and (surface["x"], surface["y"]) == ("n", "edge")
    assert (surface["xs"], len(surface["ys"])) == ([5, 10, 15, 20, 25], 5)
    by_params = {(t.params["n"], t.params["edge"]): t.objective for t in result.trials}
    for row, edge in zip(surface["z"], surface["ys"], strict=True):
        assert row == [pytest.approx(by_params[(n, edge)], abs=1e-6) for n in surface["xs"]]
    json.dumps(result.to_dict())  # JSON-ready as a whole


def test_min_trades_excludes_candidates_and_can_leave_no_winner():
    data = bars()
    counts = {t.params["n"]: t.in_sample.trades for t in run_optimization(spec(), CONFIG, options(), data).trials}
    assert counts[5] == max(counts.values())

    # Only n = 5 trades often enough: it wins although others are evaluated too.
    strict = run_optimization(spec(), CONFIG, options(min_trades=counts[5]), data)
    assert [t.params["n"] for t in strict.trials if t.eligible] == [5]
    assert len(strict.top) == 1 and strict.trials[0].params == {"n": 5}
    assert len(strict.trials) == 5 and all(t.objective is not None for t in strict.trials)

    nobody = run_optimization(spec(), CONFIG, options(min_trades=1000), data)
    assert nobody.best_params is None and nobody.top == () and nobody.deflated_sharpe is None
    assert nobody.warnings == (
        "No parameter set produced a defined sharpe with at least 1000 trades; nothing can be recommended. "
        "Lower min_trades, widen the ranges or lengthen the window.",
    )


def test_a_search_over_refused_short_sales_names_the_reason_first():
    short = spec() | {"signals": {"short_entry": "close < sma(close, n)", "short_exit": "close > sma(close, n)"}}
    refused = run_optimization(short, CONFIG, options(), bars())
    assert refused.best_params is None
    assert refused.warnings[0].startswith(
        "The short entries of the strategy were refused: short selling was not allowed in this test."
    )
    assert refused.warnings[1].startswith("No parameter set produced a defined sharpe")

    allowed = CONFIG.model_copy(update={"account_kind": "margin", "settings": {**CONFIG.settings, "allow_short": True}})
    result = run_optimization(short, allowed, options(), bars())
    assert result.best_params is not None and not any("short" in warning for warning in result.warnings)


def test_other_objectives_rank_by_their_own_metric():
    result = run_optimization(spec(), CONFIG, options(objective="total_return", oos_fraction=0), bars())
    returns = [trial.in_sample.total_return for trial in result.trials]
    assert result.objective == "total_return" and returns == sorted(returns, reverse=True)
    assert [trial.objective for trial in result.trials] == returns


# ------------------------------------------------------------------------------------------ warnings


def test_overfitting_warnings_few_trades_decay_and_edge_of_range():
    result = run_optimization(spec(), CONFIG, options(), bars())
    best = result.top[0]
    assert best.in_sample.trades == 27
    assert best.out_of_sample.sharpe < 0.5 * best.in_sample.sharpe  # the trend turns in the held-out part
    assert result.warnings == (
        "The best parameter set made only 27 in-sample trades (fewer than 30): its statistics are weak evidence.",
        f"The out-of-sample Sharpe ratio ({best.out_of_sample.sharpe:.2f}) is below half the in-sample value "
        f"({best.in_sample.sharpe:.2f}): the parameters are probably fitted to noise.",
        "The best n = 5 lies on the edge of its range (5 to 25): the optimum may be outside; widen the range.",
    )


def test_no_decay_warning_when_the_held_out_part_behaves_like_the_sample():
    steady = wave(turn=BARS)  # the up-trend continues to the end
    result = run_optimization(spec(), CONFIG, options(params={"n": ParamRange(min=5, max=10, step=5)}), bars(steady))
    assert result.top[0].out_of_sample.sharpe >= 0.5 * result.top[0].in_sample.sharpe
    assert not any("out-of-sample" in warning for warning in result.warnings)
    assert not any("edge of its range" in warning for warning in result.warnings)  # two values have no interior


def test_invalid_parameter_sets_are_reported_not_fatal():
    ranges = {"n": ParamRange(min=0, max=10, step=5)}  # a window of 0 bars is not a valid spec
    result = run_optimization(spec(), CONFIG, options(params=ranges, oos_fraction=0), bars())
    failed = [trial for trial in result.trials if trial.error]
    assert [trial.params for trial in failed] == [{"n": 0}]
    assert failed[0].objective is None and not failed[0].eligible and failed[0].in_sample is None
    assert result.trials[-1] is failed[0] and result.best_params in ({"n": 5}, {"n": 10})
    assert any(
        w.startswith("1 parameter set is invalid and was skipped; for example {'n': 0}") for w in result.warnings
    )


def test_benchmark_returns_are_reported_per_part():
    data = bars()
    result = run_optimization(spec(), CONFIG, options(), data, benchmark=data["AAA"])
    closes = wave()
    assert result.benchmark_returns == {
        "in_sample": pytest.approx(closes[428] / closes[30] - 1),
        "out_of_sample": pytest.approx(closes[599] / closes[429] - 1),
    }
    assert run_optimization(spec(), CONFIG, options(), data).benchmark_returns == {}


# ------------------------------------------------------------------------------- execution and errors


def test_an_executor_gives_the_same_result_as_running_inline():
    data = bars()
    inline = run_optimization(TWO_PARAMS, CONFIG, options(), data)
    with ThreadPoolExecutor(max_workers=3) as pool:
        pooled = run_optimization(TWO_PARAMS, CONFIG, options(), data, executor=pool)
    assert pooled.to_dict() == inline.to_dict()


def test_trial_batches_are_picklable_and_keep_the_order_of_their_parameter_sets():
    batch = TrialBatch(
        spec=StrategySpec.model_validate(spec()),
        config=CONFIG,
        param_sets=({"n": 20}, {"n": 0}, {"n": 5}),
        bars=bars(),
        objective="sharpe",
        min_trades=30,
    )
    trials = run_trial_batch(pickle.loads(pickle.dumps(batch)))
    assert [trial.params for trial in trials] == [{"n": 20}, {"n": 0}, {"n": 5}]
    assert [trial.eligible for trial in trials] == [False, False, True]  # too few trades, invalid, fine
    assert trials[1].error and trials[0].in_sample.trades < 30 <= trials[2].in_sample.trades
    assert pickle.loads(pickle.dumps(trials)) == trials


def test_progress_is_monotonic_and_cancellation_stops_the_search():
    seen: list[float] = []
    run_optimization(spec(), CONFIG, options(), bars(), progress=seen.append)
    assert seen == sorted(seen) and seen[-1] == 1.0 and len(seen) >= 10  # 5 trials + 5 held-out runs
    assert seen[0] == pytest.approx(0.1)

    calls = 0

    def cancel_after_two() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    with pytest.raises(BacktestCancelled, match="the optimization was cancelled"):
        run_optimization(spec(), CONFIG, options(), bars(), should_cancel=cancel_after_two)
    assert calls == 3


def test_unusable_requests_are_rejected_with_clear_messages():
    data = bars()
    walk_forward = options(walk_forward={"train_bars": 250, "test_bars": 60})
    with pytest.raises(OptimizationError, match="is run by run_walk_forward"):
        run_optimization(spec(), CONFIG, walk_forward, data)
    with pytest.raises(OptimizationError, match="too few to hold out 50% of it"):
        run_optimization(spec(), config(575), options(oos_fraction=0.5), data)
    with pytest.raises(BacktestError, match="an optimization needs at least 20"):
        run_optimization(spec(), config(590), options(), data)
    with pytest.raises(BacktestError, match="no market data"):
        run_optimization(spec(), CONFIG, options(), {})
    with pytest.raises(SpecError):
        run_optimization({**spec(), "signals": {"long_entry": "close > smaa(close, n)"}}, CONFIG, options(), data)


def test_config_defaults_to_the_backtest_of_the_optimization_request():
    data = bars()
    assert (
        run_optimization(spec(), None, options(), data).to_dict()
        == run_optimization(spec(), CONFIG, options(), data).to_dict()
    )


def test_a_grid_larger_than_any_index_is_sampled():
    # Twelve parameters of 101 values: 101^12 combinations do not fit a machine integer.
    parsed = StrategySpec.model_validate(
        spec(**{f"p{i}": {"value": 1, "min": 0, "max": 100, "step": 1} for i in range(12)})
        | {"signals": {"long_entry": "close > p0"}}
    )
    grid = parameter_grid(parsed)
    sets, method = parameter_sets(grid, 50, seed=3)
    assert method == "random" and len({tuple(item.values()) for item in sets}) == 50
    assert sets == parameter_sets(grid, 50, seed=3)[0]
    assert all(item[name] in grid[name] for item in sets for name in grid)


def test_a_step_that_is_lost_in_the_range_is_refused():
    parsed = StrategySpec.model_validate(spec(p={"value": 1}) | {"signals": {"long_entry": "close > p"}})
    with pytest.raises(OptimizationError, match="use a larger step"):
        parameter_grid(parsed, {"p": ParamRange(min=0, max=1e300, step=1e-300)})


def test_the_deflated_sharpe_ratio_judges_the_reported_sharpe_ratio():
    # The Sharpe ratio is a return in excess of the risk-free rate; so is what its significance is computed from.
    def search(rate: float) -> OptimizationResult:
        backtest = CONFIG.model_copy(update={"risk_free_rate": rate})
        return run_optimization(spec(), None, OptimizationConfig(backtest=backtest, min_trades=2), bars())

    with_rate, without = search(0.2), search(0.0)
    for trial in with_rate.top:
        stats = trial.in_sample
        assert stats is not None and stats.moments is not None and stats.sharpe is not None
        assert stats.moments.sharpe * math.sqrt(365) == pytest.approx(stats.sharpe)
    assert with_rate.deflated_sharpe is not None and without.deflated_sharpe is not None
    assert with_rate.deflated_sharpe < without.deflated_sharpe
