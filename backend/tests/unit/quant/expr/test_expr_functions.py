"""Every catalogue function against its plain-loop reference, plus the documented conventions."""

from __future__ import annotations

import itertools
import math
from fractions import Fraction
from typing import Any

import expr_reference as reference
import numpy as np
import pytest
from expr_support import make_bars

from app.quant.expr import CATALOG, FUNCTIONS, FunctionDef, ParamKind
from app.quant.expr import functions as fast
from app.quant.expr.functions import IMPLEMENTATIONS

SIZES = (0, 1, 2, 3, 8, 40, 150)
VARIANTS = (
    {"flat": False, "gaps": "none"},
    {"flat": True, "gaps": "none"},
    {"flat": False, "gaps": "joint"},
    {"flat": True, "gaps": "independent"},
)
NAN = float("nan")


def window_choices(fn: FunctionDef, size: int) -> list[tuple[int, ...]]:
    """A handful of window combinations for the ``int`` parameters of ``fn``, including n > size."""
    params = [param for param in fn.params if param.kind is ParamKind.INT]
    if not params:
        return [()]
    pool = sorted({1, 2, 3, 5, 14, max(size - 1, 1), max(size, 1), size + 3})
    combos = []
    for offset in range(len(pool)):
        combo = tuple(
            max(pool[(offset + 2 * index) % len(pool)], int(param.min or 0)) for index, param in enumerate(params)
        )
        combos.append(combo)
    return sorted(set(combos))


def argument_sets(fn: FunctionDef, bars: dict[str, Any], windows: tuple[int, ...]) -> list[list[Any]]:
    """Argument lists (implicit fields first) covering the kinds of input ``fn`` accepts."""
    series_pools = [("close", "x", "volume"), ("open", "y", "x"), ("high", "low", "y")]
    variants = []
    for variant in range(3):
        remaining = iter(windows)
        series_index = 0
        arguments: list[Any] = [bars[name] for name in fn.fields]
        for param in fn.params:
            if param.kind is ParamKind.INT:
                arguments.append(next(remaining))
            elif param.kind is ParamKind.NUMBER:
                arguments.append((2.0, 0.0, 0.75)[variant])
            elif param.kind is ParamKind.BOOL:
                arguments.append(bars[("flag", "flag2", "flag")[variant]])
            else:
                arguments.append(bars[series_pools[series_index % 3][variant]])
                series_index += 1
        variants.append(arguments)
    if any(param.kind is ParamKind.ANY for param in fn.params):
        remaining = iter(windows)
        flags = iter((bars["flag"], bars["flag2"]))
        arguments = [bars[name] for name in fn.fields]
        for param in fn.params:
            if param.kind is ParamKind.INT:
                arguments.append(next(remaining))
            elif param.kind is ParamKind.BOOL:
                arguments.append(bars["close"] > bars["open"])
            else:
                arguments.append(next(flags))
        variants.append(arguments)
    return variants


def as_lists(arguments: list[Any]) -> list[Any]:
    return [argument.tolist() if isinstance(argument, np.ndarray) else argument for argument in arguments]


def assert_same(actual: Any, expected: list[Any], label: str) -> None:
    actual = np.asarray(actual)
    assert actual.shape == (len(expected),), label
    if actual.dtype == np.bool_:
        assert actual.tolist() == expected, label
        return
    wanted = np.array(expected, dtype=np.float64)
    undefined = np.isnan(actual)
    assert np.array_equal(undefined, np.isnan(wanted)), (
        f"{label}: NaN pattern differs at {np.flatnonzero(undefined != np.isnan(wanted))[:10].tolist()}"
    )
    assert not np.isinf(actual).any(), label
    np.testing.assert_allclose(actual, wanted, rtol=1e-8, atol=1e-7, equal_nan=True, err_msg=label)


def test_every_catalogue_function_has_an_implementation_and_a_reference() -> None:
    assert set(IMPLEMENTATIONS) == set(CATALOG)
    assert set(reference.REFERENCES) == set(CATALOG)


@pytest.mark.parametrize("fn", FUNCTIONS, ids=lambda fn: fn.name)
def test_matches_plain_loop_reference(fn: FunctionDef) -> None:
    implementation = IMPLEMENTATIONS[fn.name]
    oracle = reference.REFERENCES[fn.name]
    checked = 0
    for (seed, size), variant in itertools.product(enumerate(SIZES), VARIANTS):
        bars = make_bars(1000 + seed, size, **variant)
        for windows in window_choices(fn, size):
            for arguments in argument_sets(fn, bars, windows):
                if fn.name == "nz" and len(arguments) == 1:
                    arguments.append(0.0)
                snapshot = [a.copy() if isinstance(a, np.ndarray) else a for a in arguments]
                label = f"{fn.name} size={size} {variant} windows={windows}"
                assert_same(implementation(*arguments), oracle(*as_lists(arguments)), label)
                for before, after in zip(snapshot, arguments, strict=True):
                    if isinstance(before, np.ndarray):
                        assert np.array_equal(before, after, equal_nan=True), f"{label}: input was modified"
                checked += 1
    assert checked >= len(SIZES) * len(VARIANTS)


@pytest.mark.parametrize("name", ["abs", "sqrt", "log", "exp", "min", "max", "clip", "if", "nz"])
def test_math_functions_return_plain_scalars_for_scalar_arguments(name: str) -> None:
    arguments = {
        "abs": (-2.0,),
        "sqrt": (9.0,),
        "log": (1.0,),
        "exp": (0.0,),
        "min": (1.0, 2.0),
        "max": (1.0, 2.0),
        "clip": (5.0, 0.0, 1.0),
        "if": (True, 1.0, 2.0),
        "nz": (NAN, 7.0),
    }[name]
    expected = {
        "abs": 2.0,
        "sqrt": 3.0,
        "log": 0.0,
        "exp": 1.0,
        "min": 1.0,
        "max": 2.0,
        "clip": 1.0,
        "if": 1.0,
        "nz": 7.0,
    }
    result = IMPLEMENTATIONS[name](*arguments)
    assert type(result) is float
    assert result == expected[name]


def test_math_edge_cases_are_undefined_not_infinite() -> None:
    values = np.array([-1.0, 0.0, 4.0, NAN, 800.0])
    assert_same(fast.sqrt(values), [NAN, 0.0, 2.0, NAN, 800.0**0.5], "sqrt")
    assert_same(fast.log(values), [NAN, NAN, np.log(4.0), NAN, np.log(800.0)], "log")
    assert_same(fast.exp(values), [np.exp(-1.0), 1.0, np.exp(4.0), NAN, NAN], "exp")
    assert np.isnan(fast.exp(1000.0))
    assert np.isnan(fast.log(0.0))
    assert fast.if_else(True, True, False) is True


def test_flat_series_are_exact() -> None:
    """No movement: averages equal the price exactly, dispersion is exactly zero, ratios over it undefined."""
    price = np.full(64, 123.45)
    volume = np.full(64, 1000.0)
    for n in (1, 2, 7, 20):
        tail = slice(n - 1, None)
        assert (fast.sma(price, n)[tail] == 123.45).all()
        assert (fast.wma(price, n)[tail] == 123.45).all()
        assert (fast.vwma(volume, price, n)[tail] == 123.45).all()
        assert (fast.stdev(price, n)[tail] == 0.0).all()
        assert (fast.bb_upper(price, n, 2.0)[tail] == 123.45).all()
        assert (fast.bb_lower(price, n, 2.0)[tail] == 123.45).all()
        assert np.isnan(fast.bb_pctb(price, n, 2.0)).all()
        assert np.isnan(fast.cci(price, price, price, n)).all()
        assert np.isnan(fast.willr(price, price, price, n)).all()
        assert np.isnan(fast.stoch_k(price, price, price, n, 1)).all()
        assert (fast.highest(price, n)[tail] == 123.45).all()
    for n in (2, 7, 20):
        assert (fast.linreg_slope(price, n)[n - 1 :] == 0.0).all()
        assert np.isnan(fast.zscore(price, n)).all()
        assert np.isnan(fast.corr(price, np.arange(64.0), n)).all()
        assert (fast.volatility(price, n)[n:] == 0.0).all()
    assert np.isnan(fast.rsi(price, 14)).all()
    assert np.isnan(fast.mfi(price, price, price, volume, 14)).all()
    assert (fast.plus_di(price, price, price, 5)[5:] == 0.0).all()
    assert (fast.adx(price, price, price, 5)[9:] == 0.0).all()
    assert (fast.obv(price, volume) == 0.0).all()
    assert (fast.atr(price, price, price, 5)[4:] == 0.0).all()
    assert np.isnan(fast.natr(np.zeros(8), np.zeros(8), np.zeros(8), 3)).all()


def test_recursive_averages_are_seeded_with_the_simple_average() -> None:
    values = np.array([2.0, 4.0, 9.0, 1.0, 5.0])
    ema = fast.ema(values, 3)
    assert np.isnan(ema[:2]).all()
    assert ema[2] == pytest.approx(5.0)
    assert ema[3] == pytest.approx(5.0 + 0.5 * (1.0 - 5.0))
    assert ema[4] == pytest.approx(3.0 + 0.5 * (5.0 - 3.0))
    rma = fast.rma(values, 3)
    assert rma[2] == pytest.approx(5.0)
    assert rma[3] == pytest.approx(5.0 + (1.0 - 5.0) / 3)
    assert np.array_equal(fast.ema(values, 1), values)
    assert np.array_equal(fast.rma(values, 1), values)


def test_recursive_averages_restart_after_a_gap() -> None:
    values = np.array([1.0, 2.0, 3.0, NAN, 10.0, 20.0, 60.0, 30.0])
    ema = fast.ema(values, 3)
    assert np.isnan(ema[[0, 1, 3, 4, 5]]).all()
    assert ema[2] == pytest.approx(2.0)
    assert ema[6] == pytest.approx(30.0)
    assert ema[7] == pytest.approx(30.0)


def test_wilder_averages_of_non_negative_inputs_never_turn_negative() -> None:
    """A burst followed by a long quiet period decays towards zero from above (RSI stays in range)."""
    values = np.concatenate((np.linspace(100.0, 160.0, 30), [150.0], np.full(600, 150.0)))
    for n in (2, 3, 14, 50):
        moves = fast.rma(np.abs(np.diff(values, prepend=values[0])), n)[n - 1 :]
        assert (moves > 0.0).all()
        assert (np.diff(moves[40:]) < 0.0).all()
        rsi = fast.rsi(values, n)[n:]
        assert ((rsi >= 0.0) & (rsi <= 100.0)).all()
        # Gains and losses decay at the same rate, so the index holds its level while nothing moves.
        assert rsi[-1] == pytest.approx(rsi[40], rel=1e-9)


def test_long_exponential_averages_stay_accurate() -> None:
    rng = np.random.default_rng(7)
    values = 50.0 + np.cumsum(rng.normal(0.0, 1.0, 6000))
    for n in (2, 3, 10, 200):
        assert_same(fast.ema(values, n), reference.ema(values.tolist(), n), f"ema {n}")
        assert_same(fast.rma(values, n), reference.rma(values.tolist(), n), f"rma {n}")


def exact_window_statistics(x: list[float], y: list[float], n: int) -> dict[str, list[float]]:
    """Window statistics in exact rational arithmetic (the float references lose digits at 1e9)."""
    out: dict[str, list[float]] = {"stdev": [], "zscore": [], "slope": [], "corr": []}
    centre = Fraction(n - 1, 2)
    spread = sum((k - centre) ** 2 for k in range(n))
    for i in range(len(x)):
        if i < n - 1:
            for column in out.values():
                column.append(NAN)
            continue
        xs = [Fraction(v) for v in x[i - n + 1 : i + 1]]
        ys = [Fraction(v) for v in y[i - n + 1 : i + 1]]
        mean_x, mean_y = sum(xs) / n, sum(ys) / n
        var_x = sum((v - mean_x) ** 2 for v in xs) / n
        var_y = sum((v - mean_y) ** 2 for v in ys) / n
        covariance = sum((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys, strict=True)) / n
        out["stdev"].append(math.sqrt(var_x))
        out["zscore"].append(float(xs[-1] - mean_x) / math.sqrt(var_x) if var_x else NAN)
        out["slope"].append(float(sum((k - centre) * v for k, v in enumerate(xs)) / spread))
        out["corr"].append(float(covariance) / math.sqrt(var_x * var_y) if var_x and var_y else NAN)
    return out


def test_rolling_statistics_do_not_lose_accuracy_at_large_offsets() -> None:
    """Tiny movements on top of a huge level: deviations are computed inside each window."""
    rng = np.random.default_rng(11)
    values = 1e9 + np.round(rng.normal(0.0, 1.0, 400), 3)
    other = np.round(rng.normal(0.0, 1.0, 400), 3) - 1e7
    for n in (5, 30, 120):
        exact = exact_window_statistics(values.tolist(), other.tolist(), n)
        assert_same(fast.stdev(values, n), exact["stdev"], f"stdev {n}")
        assert_same(fast.zscore(values, n), exact["zscore"], f"zscore {n}")
        assert_same(fast.linreg_slope(values, n), exact["slope"], f"slope {n}")
        assert_same(fast.corr(values, other, n), exact["corr"], f"corr {n}")
        assert_same(fast.sma(values, n), reference.sma(values.tolist(), n), f"sma {n}")


def test_large_windows_cross_the_chunk_boundary() -> None:
    rng = np.random.default_rng(3)
    size = 3000
    high = 100.0 + np.cumsum(rng.normal(0.0, 1.0, size))
    low = high - 1.0 - rng.random(size)
    close = (high + low) / 2.0
    n = 700
    expected = reference.cci(high.tolist(), low.tolist(), close.tolist(), n)
    assert_same(fast.cci(high, low, close, n), expected, "cci")
    assert_same(fast.pct_rank(close, n), reference.pct_rank(close.tolist(), n), "pct_rank")


def test_window_arguments_are_validated() -> None:
    values = np.arange(10.0)
    for call in (
        lambda: fast.sma(values, 0),
        lambda: fast.ema(values, 0),
        lambda: fast.lag(values, -1),
        lambda: fast.zscore(values, 1),
        lambda: fast.any_in(values > 3, 0),
        lambda: fast.highest(values, -2),
    ):
        with pytest.raises(ValueError, match="window must be at least"):
            call()


def test_calendar_functions() -> None:
    # 2024-02-28 (Wednesday) … 2024-03-02 (Saturday): crosses a leap day and a month end.
    start = 1_709_078_400
    stamps = np.array([start + 86_400 * day for day in range(4)], dtype=np.int64)
    assert fast.day_of_week(stamps).tolist() == [2.0, 3.0, 4.0, 5.0]
    assert fast.day_of_month(stamps).tolist() == [28.0, 29.0, 1.0, 2.0]
    assert fast.month(stamps).tolist() == [2.0, 2.0, 3.0, 3.0]
    before_epoch = np.array([-86_400, -1], dtype=np.int64)  # 1969-12-31, a Wednesday
    assert fast.day_of_week(before_epoch).tolist() == [2.0, 2.0]
    assert fast.day_of_month(before_epoch).tolist() == [31.0, 31.0]
    assert fast.month(before_epoch).tolist() == [12.0, 12.0]
