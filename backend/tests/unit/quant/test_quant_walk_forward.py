"""Walk-forward analysis: windows, no look-ahead, the stitched account recomputed by hand, its warnings."""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import pickle
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from quant_support import config, day, flat, stamp

from app.marketdata.types import ActionData, BarData
from app.quant.backtest import BacktestCancelled, BacktestError, run_backtest
from app.quant.optimize import OptimizationError, run_optimization
from app.quant.spec import BacktestConfig, OptimizationConfig, WalkForward
from app.quant.walk_forward import WalkForwardResult, WalkForwardTooShort, plan_windows, run_walk_forward

START = 30
TRAIN, TEST = 100, 40
CONFIG = config(START)


def wave(count: int, *, drift: float = 0.0005, seed: int = 4) -> list[float]:
    """A deterministic price path: two cycles, a slow change of regime and some noise."""
    rng = np.random.default_rng(seed)
    closes, level = [], math.log(100.0)
    for i in range(count):
        level += drift + 0.015 * math.sin(0.35 * i) * math.sin(0.011 * i) + 0.01 * math.sin(0.07 * i)
        level += float(rng.normal(0, 0.02))
        closes.append(round(math.exp(level), 2))  # prices in whole cents, as orders fill
    return closes


def spec(**overrides: Any) -> dict[str, Any]:
    """Long while the close is above its ``n``-bar average; ``n`` is searched from 5 to 25 in steps of 5."""
    return {
        "name": "above average",
        "universe": ["AAA"],
        "params": {"n": {"value": 10, "type": "int", "min": 5, "max": 25, "step": 5}},
        "signals": {"long_entry": "close > sma(close, n)", "long_exit": "close < sma(close, n)"},
        "sizing": {"method": "percent_equity", "value": 0.9, "max_positions": 1},
    } | overrides


def options(train: int = TRAIN, test: int = TEST, anchored: bool = False, **overrides: Any) -> OptimizationConfig:
    window = {"train_bars": train, "test_bars": test, "anchored": anchored}
    return OptimizationConfig(backtest=CONFIG, walk_forward=WalkForward(**window), **{"min_trades": 1, **overrides})


def bars(count: int = START + TRAIN + 6 * TEST, **kwargs: Any) -> dict[str, BarData]:
    return {"AAA": flat("AAA", wave(count, **kwargs))}


def analyse(opt: OptimizationConfig | None = None, data: dict[str, BarData] | None = None) -> WalkForwardResult:
    return run_walk_forward(spec(), CONFIG, opt or options(), data if data is not None else bars())


# ------------------------------------------------------------------------------------------ windows


def test_rolling_windows_move_and_anchored_windows_grow():
    rolling = plan_windows(340, WalkForward(train_bars=100, test_bars=60))
    assert [(w.train_start, w.border, w.test_end) for w in rolling.windows] == [
        (0, 100, 160),
        (60, 160, 220),
        (120, 220, 280),
        (180, 280, 340),
    ]
    anchored = plan_windows(340, WalkForward(train_bars=100, test_bars=60, anchored=True))
    assert [(w.train_start, w.border, w.test_end) for w in anchored.windows] == [
        (0, 100, 160),
        (0, 160, 220),
        (0, 220, 280),
        (0, 280, 340),
    ]


@given(
    sessions=st.integers(0, 2000),
    train=st.integers(60, 700),
    test=st.integers(20, 300),
    anchored=st.booleans(),
)
def test_test_parts_are_adjacent_and_every_session_is_accounted_for(sessions, train, test, anchored):
    config_ = WalkForward(train_bars=train, test_bars=test, anchored=anchored)
    if sessions < train + math.ceil(test / 2):
        with pytest.raises(WalkForwardTooShort, match=f"needs at least {train + math.ceil(test / 2)}"):
            plan_windows(sessions, config_)
        return
    plan = plan_windows(sessions, config_)
    border = train
    for window in plan.windows:
        assert window.border == border
        assert window.train_start == (0 if anchored else border - train)
        border = window.test_end
    sizes = [window.test_end - window.border for window in plan.windows]
    assert all(size == test for size in sizes[:-1]) and test / 2 <= sizes[-1] <= test
    assert border + plan.unused_bars == sessions and plan.unused_bars < test / 2


def test_an_incomplete_last_window_is_kept_from_half_a_test_part_on():
    full = START + TRAIN + 2 * TEST
    kept = analyse(data=bars(full + TEST // 2))
    assert [window.test_bars for window in kept.windows] == [40, 40, 20]
    assert [window.partial for window in kept.windows] == [False, False, True] and kept.unused_bars == 0
    assert any("last test part has only 20 of 40 sessions" in text for text in kept.warnings)
    dropped = analyse(data=bars(full + TEST // 2 - 1))
    assert len(dropped.windows) == 2 and dropped.unused_bars == 19
    assert any("last 19 sessions of the period were not used" in text for text in dropped.warnings)


# -------------------------------------------------------------------------- the account, by hand


def _sharpe(equity: Sequence[float]) -> float | None:
    returns = [after / before - 1 for before, after in itertools.pairwise(equity)]
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return mean / math.sqrt(variance) * math.sqrt(365) if variance > 1e-20 else None  # bars on all weekdays


def _by_hand(
    closes: Sequence[float], first: int, last: int, length_at: dict[int, int | None]
) -> tuple[list[float], list[int]]:
    """A 90 % long-or-flat account written without the engine: equity per bar and the bars of its exits.

    ``length_at`` gives the average's length from a bar on; decisions at a close fill at the next close.
    """
    cash, shares, length = 10_000.0, 0.0, None
    order: tuple[str, float] | None = None
    equity, exits = [], []
    for i in range(first, last + 1):
        if order is not None:
            side, amount = order
            if side == "buy":  # an order over an amount of money
                cash, shares = cash - amount, amount / closes[i]
            else:
                cash, shares = cash + shares * closes[i], 0.0
                exits.append(i)
            order = None
        equity.append(cash + shares * closes[i])
        length = length_at.get(i, length)
        if length is None:
            continue
        average = sum(closes[i - length + 1 : i + 1]) / length
        if shares and closes[i] < average:
            order = ("sell", 0.0)
        elif not shares and closes[i] > average:
            order = ("buy", 0.9 * equity[-1])
    return equity, exits


@pytest.mark.parametrize("anchored", [False, True])
def test_the_stitched_account_equals_one_computed_without_the_engine(anchored: bool):
    count = START + TRAIN + 6 * TEST
    closes = wave(count)
    result = run_walk_forward(spec(), CONFIG, options(anchored=anchored), {"AAA": flat("AAA", closes)})
    assert len(result.windows) == 6

    chosen: dict[int, int | None] = {}
    border = START + TRAIN
    for window in result.windows:
        begin = START if anchored else border - TRAIN
        scores: dict[int, float] = {}
        for length in (5, 10, 15, 20, 25):
            equity, exits = _by_hand(closes, begin, border - 1, {begin: length})
            score = _sharpe(equity)
            if score is not None and exits:
                scores[length] = score
        best = max(scores, key=lambda length: scores[length])
        assert window.best is not None and window.params == {"n": best}
        assert window.best.objective == pytest.approx(scores[best], abs=1e-3)
        assert window.train == (day(begin), day(border - 1))
        assert window.test == (day(border), day(border + TEST - 1))
        chosen[border - 1] = best
        border += TEST
    assert len(set(chosen.values())) > 1  # the parameters really change during the run

    equity, exits = _by_hand(closes, START + TRAIN - 1, count - 1, chosen)
    assert result.curve.ts.tolist() == [stamp(i) for i in range(START + TRAIN - 1, count)]
    np.testing.assert_allclose(result.curve.equity, equity, rtol=1e-5)
    assert result.metrics.trades == len(exits)
    assert result.metrics.total_return == pytest.approx(equity[-1] / 10_000 - 1, abs=1e-4)

    # Each window's part of the curve, and the efficiency from yearly growth on both sides.
    for number, window in enumerate(result.windows):
        lo = number * TEST
        part = equity[lo : lo + TEST + 1]
        assert window.out_of_sample.total_return == pytest.approx(part[-1] / part[0] - 1, abs=1e-4)
        assert window.out_of_sample.sharpe == pytest.approx(_sharpe(part), abs=1e-3)
        first_bar = START + TRAIN + lo
        assert window.out_of_sample.trades == sum(first_bar <= i < first_bar + TEST for i in exits)
    growth = math.prod(1 + window.best.in_sample.total_return for window in result.windows)
    span = sum((window.train[1] - window.train[0]).days for window in result.windows)
    in_sample = growth ** (365.25 / span) - 1
    out_of_sample = (equity[-1] / 10_000) ** (365.25 / (6 * TEST)) - 1
    assert result.in_sample_annual == pytest.approx(in_sample, rel=1e-6)
    if in_sample > 0:
        assert result.efficiency == pytest.approx(out_of_sample / in_sample, rel=1e-3)


def test_a_position_is_carried_across_the_border_between_two_test_parts():
    # A steady climb: every average gives the same signal, so the account buys once and never sells.
    closes = [100 * 1.002**i for i in range(START + TRAIN + 3 * TEST)]
    result = run_walk_forward(spec(), CONFIG, options(min_trades=0), {"AAA": flat("AAA", closes)})
    assert len(result.windows) == 3 and result.metrics.trades == 0 and result.metrics.open_trades == 1
    shares = 9_000 / closes[START + TRAIN]  # decided at the last close of training, filled on the next bar
    gain = shares * (closes[-1] - closes[START + TRAIN])
    assert result.curve.equity[-1] == pytest.approx(10_000 + gain, rel=1e-4)
    assert all((window.out_of_sample.total_return or 0) > 0 for window in result.windows)


def test_unchanged_parameters_make_the_analysis_a_plain_backtest():
    """With a single parameter set nothing changes at the borders, also not for a drawdown stop."""
    data = bars()
    only = {"n": {"min": 15, "max": 15, "step": 1}}
    for risk in ({}, {"max_drawdown_stop_pct": 0.04}):
        document = spec(risk=risk)
        result = run_walk_forward(document, CONFIG, options(params=only, min_trades=0), data)
        plain = run_backtest(document, config(START + TRAIN - 1, params={"n": 15}), data)
        assert result.curve.equity.tolist() == plain.equity.equity.tolist()
        assert result.metrics == plain.metrics


def test_new_parameters_restart_the_drawdown_stop():
    data = bars()
    document = spec(risk={"max_drawdown_stop_pct": 0.02})
    result = run_walk_forward(document, CONFIG, options(), data)
    assert any("stopped trading until its parameters changed" in text for text in result.warnings)
    changed = [
        number
        for number in range(1, len(result.windows))
        if result.windows[number].params != result.windows[number - 1].params
    ]
    assert changed and any(result.windows[number].out_of_sample.volatility for number in changed)


# ------------------------------------------------------------------------------------ no look-ahead


def _altered(series: BarData, first: int, seed: int) -> BarData:
    """``series`` with every bar from position ``first`` on replaced by unrelated prices."""
    rng = np.random.default_rng(seed)
    fresh = np.round(np.exp(rng.normal(4.0, 0.4, len(series) - first)), 2)
    columns = {}
    for name in ("open", "high", "low", "close"):
        columns[name] = np.concatenate([getattr(series, name)[:first], fresh])
    return dataclasses.replace(series, **columns)


@settings(max_examples=25, deadline=None)
@given(
    changed=st.integers(START + TRAIN, START + TRAIN + 4 * TEST - 1),
    seed=st.integers(0, 10_000),
    anchored=st.booleans(),
    rebalance=st.booleans(),
)
def test_bars_after_a_window_change_neither_it_nor_an_earlier_one(changed, seed, anchored, rebalance):
    document = spec()
    if rebalance:
        del document["signals"], document["sizing"]
        document["mode"] = "rebalance"
        document["rebalance"] = {"schedule": "every_n_bars", "every_n_bars": 7, "rank_by": "roc(close, n)", "top_n": 1}
    document["universe"] = ["AAA", "BBB"]
    count = START + TRAIN + 4 * TEST
    data = {"AAA": flat("AAA", wave(count, seed=1)), "BBB": flat("BBB", wave(count, seed=2))}
    after = {symbol: _altered(series, changed, seed + n) for n, (symbol, series) in enumerate(data.items())}
    opt = options(anchored=anchored, min_trades=0)
    reference = run_walk_forward(document, CONFIG, opt, data)
    result = run_walk_forward(document, CONFIG, opt, after)

    for number, (window, expected) in enumerate(zip(result.windows, reference.windows, strict=True)):
        border = START + TRAIN + number * TEST
        if border <= changed:  # the training part ends before the change: the same search, the same choice
            assert window.best == expected.best and window.params == expected.params
        if border + TEST <= changed:
            assert window == expected
    seen = changed - (START + TRAIN - 1)
    assert result.curve.equity[:seen].tolist() == reference.curve.equity[:seen].tolist()


# --------------------------------------------------------------------- windows without a valid trial


def test_the_account_waits_in_cash_until_a_window_has_a_valid_trial():
    count = START + TRAIN + 4 * TEST
    # No price change, hence no trade, until the second test part; the third training part sees trades.
    closes = [100.0] * (START + TRAIN + TEST) + wave(count)[START + TRAIN + TEST :]
    result = run_walk_forward(spec(), CONFIG, options(), {"AAA": flat("AAA", closes)})
    first, second, third, fourth = result.windows
    assert (first.best, first.params, first.valid_trials) == (None, None, 0)
    assert (second.best, second.params) == (None, None)
    assert first.out_of_sample.total_return == second.out_of_sample.total_return == 0
    assert third.best is not None and third.params is not None and fourth.out_of_sample.volatility
    assert any("In 2 of 4 windows no parameter set" in text for text in result.warnings)


def test_a_window_without_a_valid_trial_keeps_the_parameters_of_the_one_before():
    count = START + TRAIN + 5 * TEST
    # The price stands still for longer than a training part.
    pause = range(START + TRAIN + TEST, START + 2 * TRAIN + 2 * TEST + 10)
    closes = wave(count)
    closes = [closes[pause.start] if i in pause else close for i, close in enumerate(closes)]
    result = run_walk_forward(spec(), CONFIG, options(min_trades=2), {"AAA": flat("AAA", closes)})
    missing = [number for number, window in enumerate(result.windows) if window.best is None]
    assert missing and missing[0] > 0
    for number in missing:
        assert result.windows[number].params == result.windows[number - 1].params is not None
        assert result.windows[number].to_dict("sharpe")["chosen"] is False


def test_an_analysis_without_any_valid_trial_reports_an_untouched_account():
    result = analyse(options(min_trades=5000))
    assert result.best_params is None and result.efficiency is None and result.stability is None
    assert result.metrics.total_return == 0 and result.metrics.trades == 0
    assert result.in_sample_annual is None
    json.dumps(result.to_dict(), allow_nan=False)


def test_an_analysis_of_refused_short_sales_names_the_reason_once():
    refused = "short selling was not allowed in this test"
    short = {"short_entry": "close < sma(close, n)", "short_exit": "close > sma(close, n)"}
    never = run_walk_forward(spec(signals=short), CONFIG, options(), bars())
    assert never.best_params is None and never.warnings[0].startswith(
        f"The short entries of the strategy were refused: {refused}"
    )
    # With long entries there are parameters to trade on: the orders that were refused are counted.
    both = run_walk_forward(spec(signals=spec()["signals"] | short), CONFIG, options(), bars())
    assert both.best_params is not None
    (counted,) = [text for text in both.warnings if refused in text]
    assert "orders were refused" in counted


# -------------------------------------------------------------------- figures, warnings, determinism


def test_benchmark_and_window_returns_multiply_to_the_whole():
    count = START + TRAIN + 3 * TEST
    benchmark = flat("IDX", wave(count, seed=9))
    dividend = ActionData(symbol="IDX", ex_date=day(START + TRAIN + 5), kind="dividend", value=2.0)
    result = run_walk_forward(spec(), CONFIG, options(), bars(count), benchmark=benchmark, actions=[dividend])
    first, last = START + TRAIN - 1, count - 1
    paid = 1 + 2.0 / benchmark.close[START + TRAIN + 5]
    expected = benchmark.close[last] / benchmark.close[first] * paid - 1
    assert result.benchmark_return == pytest.approx(expected, rel=1e-9)
    assert math.prod(1 + (w.benchmark_return or 0) for w in result.windows) - 1 == pytest.approx(expected, rel=1e-9)
    total = math.prod(1 + (window.out_of_sample.total_return or 0) for window in result.windows) - 1
    assert result.metrics.total_return == pytest.approx(total, rel=1e-9)


def test_parameter_paths_measure_how_far_the_choice_moves():
    result = analyse()
    (path,) = result.parameters
    values = [window.params["n"] for window in result.windows if window.params]
    assert list(path.values) == values and (path.low, path.high) == (5, 25)
    steps = [abs(after - before) / 5 for before, after in itertools.pairwise(values)]
    assert path.changes == sum(step > 0 for step in steps)
    assert path.stability == pytest.approx(1 - sum(steps) / (4 * len(steps))) == result.stability
    assert path.edge_jumps == sum(step == 4 for step in steps)


def test_a_choice_that_jumps_between_the_ends_of_its_range_is_pointed_out():
    """Blocks of slow cycles, where following the last move pays, and of fast ones, where betting against it does."""
    closes = []
    for i in range(START + 600):
        slow = ((i - START) // 100) % 2 == 0
        closes.append(round(100 + (8 * math.sin(0.15 * i) if slow else 3 * math.sin(2 * math.pi * i / 4 + 0.4)), 2))
    document = spec(
        params={"direction": {"value": 1, "min": -1, "max": 1, "step": 1}},
        signals={"long_entry": "direction * roc(close, 1) > 0", "long_exit": "direction * roc(close, 1) < 0"},
    )
    result = run_walk_forward(document, CONFIG, options(train=100, test=100), {"AAA": flat("AAA", closes)})
    (path,) = result.parameters
    assert set(path.values) == {-1, 1} and path.edge_jumps == path.changes == len(result.windows) - 1
    assert path.stability == 0
    assert any("jumped from one end of its range to the other" in text for text in result.warnings)


def test_warnings_about_few_windows_low_efficiency_and_losses_in_training():
    few = analyse(data=bars(START + TRAIN + 2 * TEST))
    assert any("Only 2 windows: the result rests" in text for text in few.warnings)
    assert not any("windows: the result rests" in text for text in analyse().warnings)

    falling = {"AAA": flat("AAA", [100 * 0.995**i * (1 + 0.02 * math.sin(i)) for i in range(START + TRAIN + 200)])}
    losing = run_walk_forward(spec(), CONFIG, options(), falling)
    assert losing.in_sample_annual is not None and losing.in_sample_annual <= 0
    assert losing.efficiency is None and any("no walk-forward efficiency" in text for text in losing.warnings)

    turning = wave(START + TRAIN, drift=0.004)
    turning += [turning[-1] * 0.995**i * (1 + 0.02 * math.sin(i)) for i in range(1, 2 * TEST + 1)]
    decayed = run_walk_forward(spec(), CONFIG, options(), {"AAA": flat("AAA", turning)})
    assert decayed.efficiency is not None and decayed.efficiency < 0.5
    assert any("Walk-forward efficiency" in text and "below 50%" in text for text in decayed.warnings)


def test_the_same_request_gives_the_same_result_with_and_without_an_executor():
    data = bars()
    opt = options(params={"n": {"min": 2, "max": 60, "step": 1}}, max_trials=12, seed=5)
    inline = run_walk_forward(spec(), CONFIG, opt, data)
    assert inline.method == "random" and inline.trials_per_window == 12
    assert run_walk_forward(spec(), CONFIG, opt, data).to_dict() == inline.to_dict()
    with ThreadPoolExecutor(3) as pool:
        assert run_walk_forward(spec(), CONFIG, opt, data, executor=pool).to_dict() == inline.to_dict()
    other = run_walk_forward(spec(), CONFIG, opt.model_copy(update={"seed": 6}), data)
    assert {t.params["n"] for t in other.last_search} != {t.params["n"] for t in inline.last_search}


def test_the_last_window_repeats_an_ordinary_search_on_its_training_part():
    data = bars()
    result = analyse(data=data)
    train = result.windows[-1].train
    window = CONFIG.model_copy(update={"start": train[0], "end": train[1]})
    search = run_optimization(spec(), window, OptimizationConfig(backtest=window, min_trades=1, oos_fraction=0), data)
    assert [t.to_dict() for t in search.trials] == [t.to_dict() for t in result.last_search]
    assert result.best_params == search.best_params


def test_the_document_is_json_and_reads_like_an_optimization():
    result = analyse()
    document = json.loads(json.dumps(result.to_dict(), allow_nan=False))
    ordinary = run_optimization(spec(), CONFIG, OptimizationConfig(backtest=CONFIG, min_trades=1), bars()).to_dict()
    assert set(document) == set(ordinary) | {"walk_forward", "walk_forward_report"}
    report = document["walk_forward_report"]
    assert document["walk_forward"]["windows"] == len(report["windows"]) == 6
    assert len(report["curve"]["t"]) == len(report["curve"]["equity"]) == 6 * TEST + 1
    assert report["windows"][0]["test_start"] == day(START + TRAIN).isoformat()
    assert document["best_params"] == report["windows"][-1]["params"]
    pickle.dumps(result)


# --------------------------------------------------------------------- progress, cancel, bad requests


def test_progress_names_the_window_and_a_cancel_stops_the_analysis():
    seen: list[tuple[float, str]] = []
    run_walk_forward(spec(), CONFIG, options(), bars(), progress=lambda share, text: seen.append((share, text)))
    shares = [share for share, _ in seen]
    assert shares == sorted(shares) and shares[-1] == 1.0 and len(seen) == 6 * 5 + 1
    assert seen[0][1] == "Searching in window 1 of 6." and seen[5][1] == "Searching in window 2 of 6."
    assert seen[-1][1] == "Running the out-of-sample account."

    calls = 0

    def cancel_after_seven() -> bool:
        nonlocal calls
        calls += 1
        return calls > 7

    with pytest.raises(BacktestCancelled):
        run_walk_forward(spec(), CONFIG, options(), bars(), should_cancel=cancel_after_seven)
    assert calls == 8


def test_unusable_requests_are_refused():
    ordinary = OptimizationConfig(backtest=CONFIG)
    with pytest.raises(OptimizationError, match="is run by run_optimization"):
        run_walk_forward(spec(), CONFIG, ordinary, bars())
    with pytest.raises(WalkForwardTooShort, match="needs at least 1050"):
        analyse(options(train=1000, test=100))
    with pytest.raises(BacktestError, match="no market data"):
        run_walk_forward(spec(), CONFIG, options(), {})


def test_the_request_window_and_account_apply():
    data = bars()
    account = BacktestConfig(
        start=day(START), end=day(START + TRAIN + 2 * TEST - 1), initial_capital="50000", benchmark=None
    )
    result = run_walk_forward(spec(), None, options().model_copy(update={"backtest": account}), data)
    assert len(result.windows) == 2 and result.windows[-1].test[1] == account.end
    assert result.curve.equity[0] == 50_000


@pytest.mark.parametrize(("unseen", "given"), [(10, False), (19, False), (20, True)])
def test_a_handful_of_unseen_sessions_gives_no_yearly_return_and_no_efficiency(unseen: int, given: bool):
    """Ten days projected onto a year, divided by another projection, are a large number without meaning."""
    result = analyse(options(60, 20), bars(START + 60 + unseen, drift=0.004))
    assert result.in_sample_annual is not None and result.in_sample_annual > 0
    assert [window.test_bars for window in result.windows] == [unseen]
    figures = result.to_dict()["walk_forward"]
    assert (figures["efficiency"] is not None) is given
    assert (figures["out_of_sample_annual_return"] is not None) is given
    assert figures["total_return"] is not None
    assert any(f"Only {unseen} unseen sessions" in text for text in result.warnings) is not given
    assert given or not any("Walk-forward efficiency" in text for text in result.warnings)
