"""The interpreter: NaN semantics, the ``if()`` form, caching, context validation, causality and speed."""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np
import pytest
from expr_support import PRICE_COLUMNS, context, example_call, make_bars
from hypothesis import given, settings
from hypothesis import strategies as st

from app.quant.expr import (
    FUNCTIONS,
    MAX_DEPTH,
    MAX_LENGTH,
    MAX_NODES,
    MAX_WINDOW,
    EvalContext,
    ExprError,
    FunctionDef,
    ParamKind,
    evaluate,
    evaluator,
    parse_expression,
)

NAN = math.nan


def small_context(params: dict[str, float] | None = None, **series: Any) -> EvalContext:
    """Five bars with easy numbers; ``a`` and ``b`` have gaps."""
    return EvalContext(
        open=[10.0, 11.0, 12.0, 13.0, 14.0],
        high=[12.0, 13.0, 14.0, 15.0, 16.0],
        low=[9.0, 10.0, 11.0, 12.0, 13.0],
        close=[11.0, 12.0, 11.0, 14.0, 15.0],
        volume=[100.0, 0.0, 300.0, 400.0, 500.0],
        ts=[1_577_836_800 + 86_400 * day for day in range(5)],
        params=params,
        series={"a": [1.0, NAN, 3.0, 0.0, -2.0], "b": [2.0, 2.0, NAN, 0.0, 4.0], **series},
    )


def run(text: str, ctx: EvalContext | None = None) -> Any:
    return evaluate(parse_expression(text), ctx if ctx is not None else small_context())


def assert_series(actual: Any, expected: list[float]) -> None:
    assert isinstance(actual, np.ndarray)
    assert actual.dtype == np.float64
    np.testing.assert_array_equal(actual, np.array(expected))  # NaN compares equal to NaN here


def assert_flags(actual: Any, expected: list[bool]) -> None:
    assert isinstance(actual, np.ndarray)
    assert actual.dtype == np.bool_
    assert actual.tolist() == expected


# ------------------------------------------------------------------------------------ result kinds


def test_result_kinds() -> None:
    number = run("2 * (3 + 4) - 1")
    assert isinstance(number, float)
    assert number == 13.0
    assert_series(run("close - open"), [1.0, 1.0, -1.0, 1.0, 1.0])
    assert_flags(run("close > open"), [True, True, False, True, True])
    # A constant condition is repeated for every bar.
    assert_flags(run("1 < 2"), [True] * 5)
    assert_flags(run("not True"), [False] * 5)


def test_parameters_and_named_series() -> None:
    ctx = small_context({"n": 2, "k": 0.5}, up=[True, False, True, True, False])
    assert_series(run("sma(close, n) * k", ctx), [NAN, 5.75, 5.75, 6.25, 7.25])
    assert_flags(run("up and close > 11", ctx), [False, False, False, True, False])
    assert_series(run("hl2", ctx), [10.5, 11.5, 12.5, 13.5, 14.5])
    assert_series(run("hlc3 * 3", ctx), [32.0, 35.0, 36.0, 41.0, 44.0])
    assert_series(run("ohlc4 * 4", ctx), [42.0, 46.0, 48.0, 54.0, 58.0])
    assert_series(run("day_of_week()", ctx), [2.0, 3.0, 4.0, 5.0, 6.0])


def test_results_are_read_only_and_inputs_are_copied() -> None:
    close = np.array([1.0, 2.0, 3.0])
    ctx = EvalContext(open=close, high=close, low=close, close=close, volume=close)
    result = run("close * 2", ctx)
    close[0] = 99.0
    assert_series(run("close * 2", ctx), [2.0, 4.0, 6.0])
    with pytest.raises(ValueError, match="read-only"):
        result[0] = 0.0
    with pytest.raises(ValueError, match="read-only"):
        run("close", ctx)[0] = 0.0


# ----------------------------------------------------------------------------------- NaN semantics


def test_arithmetic_propagates_nan() -> None:
    assert_series(run("a + b"), [3.0, NAN, NAN, 0.0, 2.0])
    assert_series(run("a - 1"), [0.0, NAN, 2.0, -1.0, -3.0])
    assert_series(run("a * 0"), [0.0, NAN, 0.0, 0.0, -0.0])
    assert_series(run("-a"), [-1.0, NAN, -3.0, -0.0, 2.0])
    assert_series(run("+a"), [1.0, NAN, 3.0, 0.0, -2.0])
    assert_series(run("a ** 2"), [1.0, NAN, 9.0, 0.0, 4.0])


def test_division_and_modulo_by_zero_are_undefined() -> None:
    assert_series(run("a / b"), [0.5, NAN, NAN, NAN, -0.5])
    assert_series(run("1 / a"), [1.0, NAN, 1 / 3, NAN, -0.5])
    assert_series(run("a % b"), [1.0, NAN, NAN, NAN, 2.0])
    assert_series(run("close / volume"), [0.11, NAN, 11 / 300, 0.035, 0.03])
    assert math.isnan(run("1 / 0"))
    assert math.isnan(run("5 % 0"))
    assert math.isnan(run("0 / 0"))


def test_results_are_never_infinite() -> None:
    assert math.isnan(run("10 ** 400"))
    assert math.isnan(run("1e308 * 10"))
    assert math.isnan(run("-(1e308 * 10)"))
    assert_series(run("a * 1e308 * 1e308"), [NAN, NAN, NAN, 0.0, NAN])
    assert_series(run("0 ** a"), [0.0, NAN, 0.0, 1.0, NAN])
    assert_series(run("exp(a * 1000)"), [NAN, NAN, NAN, 1.0, 0.0])
    assert_series(run("log(a)"), [0.0, NAN, math.log(3.0), NAN, NAN])
    assert_series(run("sqrt(a)"), [1.0, NAN, math.sqrt(3.0), 0.0, NAN])
    # A fractional power of a negative number has no real value.
    assert_series(run("a ** 0.5"), [1.0, NAN, math.sqrt(3.0), 0.0, NAN])


def test_infinite_inputs_are_treated_as_missing() -> None:
    ctx = small_context(wild=[1.0, math.inf, -math.inf, 4.0, 5.0])
    assert_series(run("wild", ctx), [1.0, NAN, NAN, 4.0, 5.0])
    assert_flags(run("wild > 0", ctx), [True, False, False, True, True])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a < b", [True, False, False, False, True]),
        ("a <= b", [True, False, False, True, True]),
        ("a > b", [False, False, False, False, False]),
        ("a >= b", [False, False, False, True, False]),
        ("a == b", [False, False, False, True, False]),
        ("a != b", [True, False, False, False, True]),
        ("a == a", [True, False, True, True, True]),
        ("a != a", [False, False, False, False, False]),
        ("0 < a < b", [True, False, False, False, False]),
        ("-5 < a <= 3 != b", [True, False, False, True, True]),
    ],
)
def test_comparisons_with_nan_are_false(text: str, expected: list[bool]) -> None:
    assert_flags(run(text), expected)


def test_constant_comparisons_with_nan_are_false() -> None:
    for text in ("1 / 0 == 1 / 0", "1 / 0 != 1 / 0", "1 / 0 < 1", "1 / 0 >= 1"):
        assert_flags(run(text), [False] * 5)
    # Negating a false comparison is true: "not" is plain logic, not a third truth value.
    assert_flags(run("not (1 / 0 < 1)"), [True] * 5)


def test_logic_over_undefined_comparisons() -> None:
    assert_flags(run("not (a > 0)"), [False, True, False, True, True])
    assert_flags(run("a > 0 or b > 0"), [True, True, True, False, True])
    assert_flags(run("a > 0 and b > 0"), [True, False, False, False, False])
    assert_flags(run("a > 0 and True"), [True, False, True, False, False])
    assert_flags(run("a > 0 or False or b >= 4"), [True, False, True, False, True])


def test_nz_replaces_undefined_values() -> None:
    assert_series(run("nz(a)"), [1.0, 0.0, 3.0, 0.0, -2.0])
    assert_series(run("nz(a, 7)"), [1.0, 7.0, 3.0, 0.0, -2.0])
    assert_series(run("nz(a, b)"), [1.0, 2.0, 3.0, 0.0, -2.0])
    assert_series(run("nz(a / b, close)"), [0.5, 12.0, 11.0, 14.0, -0.5])
    assert run("nz(1 / 0, 3)") == 3.0


def test_min_max_and_clip_propagate_nan() -> None:
    assert_series(run("min(a, b)"), [1.0, NAN, NAN, 0.0, -2.0])
    assert_series(run("max(a, b)"), [2.0, NAN, NAN, 0.0, 4.0])
    assert_series(run("clip(a, 0, 2)"), [1.0, NAN, 2.0, 0.0, 0.0])
    assert_series(run("abs(a)"), [1.0, NAN, 3.0, 0.0, 2.0])


def test_windows_containing_nan_are_undefined() -> None:
    assert_series(run("sma(a, 2)"), [NAN, NAN, NAN, 1.5, -1.0])
    assert_series(run("highest(a, 2)"), [NAN, NAN, NAN, 3.0, 0.0])
    assert_series(run("lag(a, 1)"), [NAN, 1.0, NAN, 3.0, 0.0])
    assert_series(run("change(a, 1)"), [NAN, NAN, NAN, -3.0, -2.0])
    assert_flags(run("crossunder(a, b)"), [False, False, False, False, True])
    assert_flags(run("rising(a, 1)"), [False, False, False, False, False])
    assert_flags(run("falling(a, 1)"), [False, False, False, True, True])


# --------------------------------------------------------------------------------------- the if form


def test_if_selects_bar_by_bar() -> None:
    assert_series(run("if(close > open, 1, -1)"), [1.0, 1.0, -1.0, 1.0, 1.0])
    assert_series(run("if(close > open, high, low)"), [12.0, 13.0, 11.0, 15.0, 16.0])
    assert_series(run("if(close > open, close, 0) + 1"), [12.0, 13.0, 1.0, 15.0, 16.0])


def test_if_takes_the_else_branch_when_the_condition_is_undefined() -> None:
    assert_series(run("if(a > 0, 1, 0)"), [1.0, 0.0, 1.0, 0.0, 0.0])
    assert_series(run("if(not (a > 0), 1, 0)"), [0.0, 1.0, 0.0, 1.0, 1.0])


def test_if_only_propagates_nan_from_the_selected_branch() -> None:
    assert_series(run("if(close > open, a, b)"), [1.0, NAN, NAN, 0.0, -2.0])
    assert_series(run("if(b != 0, a / b, 0)"), [0.5, NAN, 0.0, 0.0, -0.5])
    assert_series(run("if(b > 0, a / b, 99)"), [0.5, NAN, 99.0, 99.0, -0.5])


def test_if_with_condition_branches_is_a_condition() -> None:
    assert_flags(run("if(close > open, a > 0, b > 3)"), [True, False, False, False, False])
    assert_flags(run("if(close > 11, True, a > 0) and volume > 0"), [True, False, True, True, True])
    assert_flags(run("if(1 < 2, close > 12, False)"), [False, False, False, True, True])


def test_if_with_constant_arguments() -> None:
    assert run("if(1 < 2, 10, 20)") == 10.0
    assert run("if(1 > 2, 10, 20)") == 20.0
    assert run("if(1 / 0 > 0, 10, 20)") == 20.0
    assert_series(run("if(1 > 2, close, 5)"), [5.0] * 5)
    assert_series(
        run("if(fast < slow, close, open)", small_context({"fast": 3, "slow": 2})), [10.0, 11.0, 12.0, 13.0, 14.0]
    )


def test_if_nests_and_feeds_other_functions() -> None:
    text = "if(close > 13, 2, if(close > 11, 1, 0))"
    assert_series(run(text), [0.0, 1.0, 0.0, 2.0, 2.0])
    assert_series(run(f"rolling_sum({text}, 2)"), [NAN, 1.0, 1.0, 2.0, 4.0])
    assert_series(run("bars_since(if(close > open, False, True))"), [NAN, NAN, 0.0, 1.0, 2.0])


@pytest.mark.parametrize(
    "text",
    ["if(close, 1, 0)", "if(close > open, 1, close > open)", "if(close > open, 1)", "if(close > open, 1, 2, 3)"],
)
def test_ill_typed_if_is_rejected(text: str) -> None:
    with pytest.raises(ExprError):
        run(text)


# ------------------------------------------------------------------------------ caching and context


def test_shared_sub_expressions_are_computed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    original = evaluator.IMPLEMENTATIONS["sma"]

    def counting(x: Any, n: int) -> Any:
        calls.append(n)
        return original(x, n)

    monkeypatch.setattr(evaluator, "IMPLEMENTATIONS", {**evaluator.IMPLEMENTATIONS, "sma": counting})
    ctx = context(make_bars(3, 60))
    first = run("sma(close, 10) > sma(close, 20)", ctx)
    second = run("close - sma( close ,10 )", ctx)
    third = run("crossover(sma(close, 10), sma(close, 20)) or sma(close, 10) > close", ctx)
    assert sorted(calls) == [10, 20]
    assert run("sma(close, 10) > sma(close, 20)", ctx) is first
    assert isinstance(second, np.ndarray) and isinstance(third, np.ndarray)


def test_cache_is_per_context() -> None:
    node = parse_expression("sma(close, n)")
    bars = make_bars(4, 50)
    short, long = context(bars, {"n": 3}), context(bars, {"n": 10})
    assert int(np.flatnonzero(~np.isnan(evaluate(node, short)))[0]) == 2
    assert int(np.flatnonzero(~np.isnan(evaluate(node, long)))[0]) == 9
    other = context(make_bars(5, 50), {"n": 3})
    assert not np.array_equal(evaluate(node, other), evaluate(node, short), equal_nan=True)


def test_define_adds_indicators_for_later_expressions() -> None:
    ctx = small_context()
    ctx.define("spread", run("high - low", ctx))
    ctx.define("wide", run("spread >= 3", ctx))
    assert_series(run("spread * 2", ctx), [6.0] * 5)
    assert_flags(run("wide and close > 11", ctx), [False, True, False, True, True])
    for name, values in (("spread", [1.0] * 5), ("close", [1.0] * 5), ("if", [1.0] * 5), ("short", [1.0] * 4)):
        with pytest.raises(ValueError):
            ctx.define(name, values)
    with pytest.raises(ValueError):
        small_context({"a": 1.0})


def test_context_rejects_inconsistent_data() -> None:
    column = [1.0, 2.0, 3.0]
    with pytest.raises(ValueError, match="volume"):
        EvalContext(open=column, high=column, low=column, close=column, volume=[1.0, 2.0])
    with pytest.raises(ValueError, match="ts"):
        EvalContext(open=column, high=column, low=column, close=column, volume=column, ts=[1, 2])
    with pytest.raises(ValueError, match="one-dimensional"):
        EvalContext(open=column, high=column, low=column, close=[column], volume=column)


def test_evaluation_type_checks_first() -> None:
    ctx = small_context({"n": 2})
    for text in ("unknown + 1", "close and open", "sma(close, a)", "sma(close, 0)", f"sma(close, {MAX_WINDOW + 1})"):
        with pytest.raises(ExprError):
            run(text, ctx)
    no_clock = EvalContext(open=[1.0], high=[1.0], low=[1.0], close=[1.0], volume=[1.0])
    with pytest.raises(ExprError, match="timestamps"):
        run("month()", no_clock)


def test_empty_and_short_data() -> None:
    empty = EvalContext(open=[], high=[], low=[], close=[], volume=[], ts=[])
    for fn in FUNCTIONS:
        result = run(example_call(fn), empty)
        assert isinstance(result, np.ndarray) and result.shape == (0,), fn.name
    assert run("1 + 1", empty) == 2.0
    assert_series(run("sma(close, 50) + atr(14)"), [NAN] * 5)
    assert_flags(run("crossover(close, sma(close, 50))"), [False] * 5)


# ---------------------------------------------------------------------------------------- limits


def test_largest_accepted_expressions_evaluate() -> None:
    ctx = context(make_bars(8, 300))
    operands = MAX_NODES - 1
    assert not run("<".join(["x"] * operands), ctx).any()
    negations = MAX_DEPTH - 1
    np.testing.assert_array_equal(run("-" * negations + "x", ctx), run("-x" if negations % 2 else "x", ctx))
    longest = ("close" + " " * 300 + "+ 1").ljust(MAX_LENGTH)
    assert isinstance(run(longest, ctx), np.ndarray)
    # A window longer than the data is valid and simply never defined.
    assert np.isnan(run(f"sma(close, {MAX_WINDOW})", ctx)).all()
    with pytest.raises(ExprError):
        run("<".join(["x"] * (operands + 1)), ctx)
    with pytest.raises(ExprError):
        run("-" * MAX_DEPTH + "x", ctx)
    with pytest.raises(ExprError):
        run("close".ljust(MAX_LENGTH + 1), ctx)


# ------------------------------------------------------------------------------------- causality

CAUSALITY_WINDOWS = (
    {},
    {"n": 1, "fast": 1, "slow": 2, "signal": 1, "smooth": 1, "d": 1},
    {"n": 2, "fast": 2, "slow": 3, "signal": 2, "smooth": 2, "d": 3},
    {"n": 20, "fast": 12, "slow": 26, "signal": 9, "smooth": 5, "d": 4},
    {"n": 64, "fast": 30, "slow": 70, "signal": 33, "smooth": 17, "d": 9},
)
DATA_VARIANTS = (
    {"flat": False, "gaps": "none"},
    {"flat": True, "gaps": "none"},
    {"flat": False, "gaps": "joint"},
    {"flat": True, "gaps": "independent"},
)
CONTEXT_COLUMNS = (*PRICE_COLUMNS, "x", "y", "flag", "flag2", "ts")


def calls_of(fn: FunctionDef, windows: dict[str, int]) -> list[str]:
    """Calls of ``fn`` covering price-like, zero-centred and (where accepted) condition arguments."""
    texts = [example_call(fn, windows)]
    replaced = texts[0].replace("close > open", "flag").replace("close", "x").replace("open", "y")
    if replaced != texts[0]:
        texts.append(replaced)
    if any(param.kind is ParamKind.ANY for param in fn.params):
        texts.append(example_call(fn, windows, conditions=True))
    return texts


def with_future_replaced(bars: dict[str, Any], other: dict[str, Any], cut: int) -> dict[str, Any]:
    """``bars`` up to and including index ``cut``, followed by the unrelated bars of ``other``."""
    mixed = {}
    for name in CONTEXT_COLUMNS:
        column = bars[name].copy()
        column[cut + 1 :] = other[name][cut + 1 :]
        if name == "ts":
            column[cut + 1 :] += column[cut] + 86_400 - min(int(column[cut]), int(other[name][cut]))
        mixed[name] = column
    return mixed


def truncated(bars: dict[str, Any], cut: int) -> dict[str, Any]:
    return {name: bars[name][: cut + 1].copy() for name in CONTEXT_COLUMNS}


def assert_past_unchanged(text: str, bars: dict[str, Any], other: dict[str, Any], cut: int) -> None:
    """Outputs at indices <= cut are bit-for-bit the same whatever follows bar ``cut``, or if nothing does."""
    node = parse_expression(text)
    baseline = np.asarray(evaluate(node, context(bars)))[: cut + 1]
    changed = np.asarray(evaluate(node, context(with_future_replaced(bars, other, cut))))[: cut + 1]
    shortened = np.asarray(evaluate(node, context(truncated(bars, cut))))
    for label, candidate in (("future bars replaced", changed), ("future bars removed", shortened)):
        same = (baseline == candidate) | ((baseline != baseline) & (candidate != candidate))
        assert same.all(), (
            f"{text}: look-ahead with {label}, cut={cut}, first difference at bar {int(np.flatnonzero(~same)[0])}"
        )


@pytest.mark.parametrize("fn", FUNCTIONS, ids=lambda fn: fn.name)
def test_changing_future_bars_never_changes_past_outputs(fn: FunctionDef) -> None:
    size = 180
    for seed, variant in enumerate(DATA_VARIANTS):
        bars = make_bars(300 + seed, size, **variant)
        # The replacement future is far away in price and has its own gaps, so any leak is visible.
        other = make_bars(900 + seed, size, flat=not variant["flat"], gaps="independent")
        for name in PRICE_COLUMNS[:4]:
            other[name] = other[name] * 3.0 + 50.0
        for windows in CAUSALITY_WINDOWS:
            for text in calls_of(fn, windows):
                for cut in (0, 1, 19, 20, 63, 64, 127, 128, 150, size - 2):
                    assert_past_unchanged(text, bars, other, cut)


_window = st.integers(1, 40)


@pytest.mark.parametrize("fn", FUNCTIONS, ids=lambda fn: fn.name)
@settings(max_examples=25, deadline=None, derandomize=True, database=None)
@given(
    seed=st.integers(0, 10_000),
    size=st.integers(2, 120),
    cut_fraction=st.floats(0.0, 1.0),
    variant=st.sampled_from(DATA_VARIANTS),
    windows=st.fixed_dictionaries(
        {"n": _window, "fast": _window, "slow": _window, "signal": _window, "smooth": _window, "d": _window}
    ),
)
def test_causality_property(
    fn: FunctionDef, seed: int, size: int, cut_fraction: float, variant: dict[str, Any], windows: dict[str, int]
) -> None:
    bars = make_bars(seed, size, **variant)
    other = make_bars(seed + 20_000, size, gaps="independent")
    cut = min(int(cut_fraction * (size - 1)), size - 2)
    for text in calls_of(fn, windows):
        assert_past_unchanged(text, bars, other, cut)


@pytest.mark.parametrize(
    "text",
    [
        "crossover(ema(close, 12), ema(close, 26)) and rsi(close, 14) < 70",
        "if(adx(14) > 25, supertrend_dir(10, 3), 0) * volume_ratio(20)",
        "zscore(close - sma(close, 20), 30) > 1 or bars_since(crossunder(close, bb_lower(close, 20, 2))) < 5",
        "nz(corr(returns(close, 1), returns(x, 1), 20), 0) + pct_rank(volatility(close, 10), 40)",
        "lag(highest(high, 20), 1) < close and all_in(close > open, 2) and day_of_week() != 4",
    ],
)
def test_composed_expressions_are_causal(text: str) -> None:
    bars = make_bars(71, 400, flat=True, gaps="joint")
    other = make_bars(72, 400)
    for cut in (0, 37, 199, 200, 398):
        assert_past_unchanged(text, bars, other, cut)


def test_no_catalogue_function_takes_a_negative_shift() -> None:
    ctx = context(make_bars(1, 30))
    for text in ("lag(close, -1)", "change(close, -1)", "returns(close, -2)", "roc(close, 0 - 1)", "mom(close, -1)"):
        with pytest.raises(ExprError, match="at least"):
            run(text, ctx)


# ----------------------------------------------------------------------------------- performance

INDICATOR_EXPRESSIONS = (
    "sma(close, 20)", "sma(close, 50)", "sma(close, 200)", "ema(close, 12)", "ema(close, 26)", "wma(close, 30)",
    "rma(close, 14)", "vwma(close, 20)", "roc(close, 10)", "rsi(close, 14)", "macd(close, 12, 26)",
    "macd_signal(close, 12, 26, 9)", "macd_hist(close, 12, 26, 9)", "stoch_k(14, 3)", "stoch_d(14, 3, 3)",
    "cci(20)", "willr(14)", "mfi(14)", "atr(14)", "natr(14)", "stdev(close, 20)", "bb_upper(close, 20, 2)",
    "bb_lower(close, 20, 2)", "bb_pctb(close, 20, 2)", "keltner_upper(20, 2)", "donchian_high(55)", "adx(14)",
    "plus_di(14)", "linreg_slope(close, 50)", "supertrend_dir(10, 3)", "obv()", "volume_ratio(20)",
    "zscore(close, 60)", "pct_rank(close, 100)", "corr(close, volume, 60)", "volatility(close, 20)",
    "highest(high, 250)", "crossover(ema(close, 12), ema(close, 26))", "bars_since(close > sma(close, 200))",
    "if(adx(14) > 25 and close > sma(close, 50), atr(14) / close, 0)",
)  # fmt: skip


def test_forty_indicators_on_thirty_years_of_daily_bars_are_fast() -> None:
    assert len(INDICATOR_EXPRESSIONS) == 40
    bars = make_bars(11, 7500)
    nodes = [parse_expression(text) for text in INDICATOR_EXPRESSIONS]
    timings = []
    for _ in range(5):
        ctx = context(bars)
        started = time.process_time()
        for node in nodes:
            evaluate(node, ctx)
        timings.append(time.process_time() - started)
    # The target is well under 100 ms of processor time; what else runs on the test machine does not count.
    assert min(timings) < 0.1, f"best of five: {min(timings) * 1000:.1f} ms"
