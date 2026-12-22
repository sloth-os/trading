"""Static analysis: types, constant folding, window arguments, warm-up, error messages with positions."""

from __future__ import annotations

import math

import numpy as np
import pytest
from expr_support import context, example_call, make_bars

from app.quant.expr import (
    CATALOG,
    FUNCTIONS,
    MAX_WINDOW,
    Call,
    ExprError,
    ExprInfo,
    ExprType,
    FunctionDef,
    Name,
    Num,
    ParamKind,
    Returns,
    TypeEnv,
    analyze,
    evaluate,
    parse_expression,
)

ENV = TypeEnv(
    params={"fast": 10, "slow": 50, "k": 2.5, "half": 0.5},
    names={
        "fast_ma": ExprInfo(ExprType.SERIES, warmup=9),
        "market_up": ExprInfo(ExprType.BOOL, warmup=199),
        "unit": ExprInfo(ExprType.NUMBER, value=1.0),
    },
)


def info_of(text: str, env: TypeEnv = ENV) -> ExprInfo:
    return analyze(parse_expression(text), env)


def error_of(text: str, env: TypeEnv = ENV) -> ExprError:
    with pytest.raises(ExprError) as caught:
        analyze(parse_expression(text), env)
    return caught.value


# --------------------------------------------------------------------------------------------- types


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1", ExprType.NUMBER),
        ("fast", ExprType.NUMBER),
        ("fast * 2 + 1", ExprType.NUMBER),
        ("-fast", ExprType.NUMBER),
        ("max(fast, slow)", ExprType.NUMBER),
        ("sqrt(slow) + abs(-3)", ExprType.NUMBER),
        ("if(fast < slow, fast, slow)", ExprType.NUMBER),
        ("nz(0 / 0, 7)", ExprType.NUMBER),
        ("unit + 1", ExprType.NUMBER),
        ("close", ExprType.SERIES),
        ("hlc3", ExprType.SERIES),
        ("close * 2", ExprType.SERIES),
        ("fast - close", ExprType.SERIES),
        ("-close", ExprType.SERIES),
        ("sma(close, fast)", ExprType.SERIES),
        ("sma(5, 3)", ExprType.SERIES),
        ("max(close, 100)", ExprType.SERIES),
        ("abs(close - open)", ExprType.SERIES),
        ("if(close > open, 1, -1)", ExprType.SERIES),
        ("if(True, close, open)", ExprType.SERIES),
        ("if(market_up, 1, 0)", ExprType.SERIES),
        ("nz(close)", ExprType.SERIES),
        ("lag(close, 1)", ExprType.SERIES),
        ("lag(3, 1)", ExprType.SERIES),
        ("bars_since(close > open)", ExprType.SERIES),
        ("day_of_week()", ExprType.SERIES),
        ("fast_ma", ExprType.SERIES),
        ("True", ExprType.BOOL),
        ("fast < slow", ExprType.BOOL),
        ("close > open", ExprType.BOOL),
        ("30 < rsi(close, 14) < 70", ExprType.BOOL),
        ("not market_up", ExprType.BOOL),
        ("market_up and close > fast_ma or False", ExprType.BOOL),
        ("crossover(fast_ma, sma(close, slow))", ExprType.BOOL),
        ("lag(close > open, 1)", ExprType.BOOL),
        ("lag(True, 2)", ExprType.BOOL),
        ("if(market_up, close > open, False)", ExprType.BOOL),
        ("if(fast < slow, True, False)", ExprType.BOOL),
        ("any_in(rising(close, 3), 5)", ExprType.BOOL),
    ],
)
def test_types(text: str, expected: ExprType) -> None:
    assert info_of(text).type is expected


def test_constants_are_folded_with_the_rules_of_the_language() -> None:
    assert info_of("fast * 2 + 1").value == 21.0
    assert info_of("slow / fast").value == 5.0
    assert info_of("7 % 4").value == 3.0
    assert info_of("-7 % 4").value == 1.0
    assert info_of("2 ** 10").value == 1024.0
    assert info_of("-2 ** 2").value == -4.0
    assert info_of("max(fast, slow) - min(fast, slow)").value == 40.0
    assert info_of("clip(slow, 0, 20)").value == 20.0
    assert info_of("if(fast < slow, fast, slow)").value == 10.0
    assert info_of("fast < slow").value is True
    assert info_of("fast < slow < 20").value is False
    assert info_of("not fast < slow or True").value is True
    assert info_of("if(fast > slow, True, False)").value is False
    for undefined in ("1 / 0", "0 / 0", "1 % 0", "sqrt(-1)", "log(0)", "(-8) ** 0.5", "10 ** 400", "exp(1000)"):
        value = info_of(undefined).value
        assert isinstance(value, float)
        assert math.isnan(value), undefined
    assert info_of("0 / 0 == 0 / 0").value is False
    assert info_of("0 / 0 != 1").value is False
    assert info_of("9 ** 9 ** 9 ** 9 > 1").value is False
    assert info_of("close").value is None
    assert info_of("close > 1").value is None
    assert info_of("1").is_constant
    assert not info_of("close").is_constant


def test_names_and_functions_used() -> None:
    info = info_of("crossover(fast_ma, sma(close, slow)) and market_up and volume > 0")
    assert info.names == {"fast_ma", "close", "slow", "market_up", "volume"}
    assert info.functions == {"crossover", "sma"}
    assert info_of("1 + 2").names == frozenset()


# ------------------------------------------------------------------------------------------- warm-up


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("close", 0),
        ("fast + 1", 0),
        ("sma(close, 20)", 19),
        ("sma(close, fast)", 9),
        ("sma(close, slow / 2)", 24),
        ("sma(close, max(fast, 30) + 1)", 30),
        ("sma(close, if(fast < slow, fast, slow))", 9),
        ("sma(ema(close, 10), 5)", 13),
        ("ema(close, 12) - ema(close, 26)", 25),
        ("macd(close, 12, 26)", 25),
        ("macd(close, 26, 12)", 25),
        ("macd_signal(close, 12, 26, 9)", 33),
        ("stoch_d(14, 3, 3)", 17),
        ("adx(14)", 27),
        ("rsi(close, 14) < 30 and close > sma(close, 200)", 199),
        ("fast_ma", 9),
        ("sma(fast_ma, 5)", 13),
        ("market_up", 199),
        ("not market_up", 199),
        ("lag(market_up, 2)", 201),
        ("crossover(fast_ma, sma(close, slow))", 50),
        ("crossover(close, 100)", 1),
        ("rising(close, 3)", 3),
        ("any_in(crossover(close, sma(close, 5)), 3)", 7),
        ("all_in(close > open, 4)", 3),
        ("lag(close, 0)", 0),
        ("lag(sma(close, 5), 3)", 7),
        ("volatility(close, 20)", 20),
        ("returns(close, 5) * 100", 5),
        ("if(close > sma(close, 10), ema(close, 30), close)", 29),
        ("max(sma(close, 10), sma(close, 30))", 29),
        ("nz(sma(close, 10))", 0),
        ("nz(sma(close, 10), 0)", 0),
        ("nz(sma(close, 10), close)", 0),
        ("nz(sma(close, 10), sma(close, 4))", 3),
        ("sma(nz(sma(close, 10)), 3)", 2),
        ("bars_since(crossover(close, sma(close, 5)))", 5),
        ("day_of_week() == 0", 0),
        ("sma(5, 3)", 2),
        ("true_range()", 0),
        ("obv()", 0),
    ],
)
def test_warmup(text: str, expected: int) -> None:
    assert info_of(text).warmup == expected


@pytest.mark.parametrize("fn", FUNCTIONS, ids=lambda fn: fn.name)
def test_warmup_is_the_first_defined_bar(fn: FunctionDef) -> None:
    """On clean data the statically computed warm-up is exactly where each function starts to have values."""
    bars = make_bars(42, 120)
    ctx = context(bars)
    for windows in ({}, {"n": 2, "fast": 3, "slow": 2, "signal": 1, "smooth": 1, "d": 1}, {"n": 30, "slow": 21}):
        text = example_call(fn, windows)
        node = parse_expression(text)
        info = analyze(node, ctx.type_env())
        result = evaluate(node, ctx)
        assert isinstance(result, np.ndarray), text
        if result.dtype == np.bool_:
            continue
        defined = np.flatnonzero(~np.isnan(result))
        assert defined.size, text
        assert int(defined[0]) == info.warmup, text
        # Later bars are undefined only where the data makes them so (a flat two-bar window, say).
        assert np.isnan(result[info.warmup :]).mean() < 0.2, text


@pytest.mark.parametrize("name", ["crossover", "crossunder", "rising", "falling", "all_in"])
def test_conditions_are_false_during_their_warmup(name: str) -> None:
    ctx = context(make_bars(5, 80))
    node = parse_expression(example_call(CATALOG[name], {"n": 3}))
    info = analyze(node, ctx.type_env())
    result = evaluate(node, ctx)
    assert isinstance(result, np.ndarray)
    assert info.warmup > 0
    assert not result[: info.warmup].any()
    assert result[info.warmup :].any()


@pytest.mark.parametrize("fn", [fn for fn in FUNCTIONS if fn.name != "obv"], ids=lambda fn: fn.name)
def test_values_settle_after_the_reported_history(fn: FunctionDef) -> None:
    """After ``history`` bars a value is the same wherever the price history starts (``obv`` has no level)."""
    size = 1500
    bars = make_bars(11, size)
    node = parse_expression(example_call(fn))
    info = analyze(node, context(bars).type_env())
    assert info.warmup <= info.history < size - 100
    start = size - 100 - info.history
    late = {name: column[start:] for name, column in bars.items()}
    full = np.asarray(evaluate(node, context(bars)), dtype=np.float64)[-100:]
    part = np.asarray(evaluate(node, context(late)), dtype=np.float64)[-100:]
    np.testing.assert_allclose(part, full, rtol=1e-8, atol=1e-8)


def test_history_adds_up_along_nested_expressions() -> None:
    env = TypeEnv(names={"smooth": info_of("ema(close, 10)")})
    assert info_of("ema(close, 10)").history == 9 + 120
    assert info_of("sma(smooth, 5) > 3 and close > sma(close, 50)", env).history == 9 + 120 + 4
    assert info_of("not (-sma(close, 5) > 0)").history == 4


def test_every_warmup_rule_is_a_constant_expression_over_the_window_parameters() -> None:
    for fn in FUNCTIONS:
        windows = {param.name: 3.0 for param in fn.params if param.kind is ParamKind.INT}
        info = analyze(parse_expression(fn.warmup), TypeEnv(windows))
        assert info.type is ExprType.NUMBER, fn.name
        assert info.value is not None, fn.name
        assert info.value >= 0, fn.name
        assert float(info.value).is_integer(), fn.name


# -------------------------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("text", "fragment", "at"),
    [
        # window arguments
        ("sma(close, close)", "argument 2 ('n') of sma() must be a whole number known before evaluation", "close)"),
        ("sma(close, lag(close, 1))", "but 'lag(close, 1)' is a series", "lag"),
        ("sma(close, close > 1)", "is a condition", "close > 1"),
        ("sma(close, 2.5)", "must be a whole number, but it is 2.5", "2.5"),
        ("sma(close, slow / 4)", "must be a whole number, but it is 12.5 (from 'slow / 4')", "slow / 4"),
        ("sma(close, half)", "must be a whole number, but it is 0.5 (from 'half')", "half"),
        ("sma(close, 0)", "must be at least 1, but it is 0", "0)"),
        ("sma(close, -5)", "must be at least 1, but it is -5", "-5"),
        ("sma(close, fast - slow)", "must be at least 1, but it is -40 (from 'fast - slow')", "fast - slow"),
        ("lag(close, -1)", "must be at least 0, but it is -1", "-1"),
        ("zscore(close, 1)", "must be at least 2", "1)"),
        ("sma(close, 5001)", f"must be at most {MAX_WINDOW}", "5001"),
        ("sma(close, 1 / 0)", "but it is undefined (from '1 / 0')", "1 / 0"),
        ("macd(close, 12, close)", "argument 3 ('slow') of macd()", "close)"),
        ("bb_upper(close, 20, close)", "argument 3 ('k') of bb_upper() must be a number known before", "close)"),
        ("bb_upper(close, 20, -1)", "must be at least 0", "-1"),
        # argument kinds
        (
            "sma(close > open, 5)",
            "argument 1 ('x') of sma() must be a series, but 'close > open' is a condition",
            "close >",
        ),
        ("abs(close > open)", "must be a number or series", "close >"),
        ("any_in(close, 5)", "argument 1 ('cond') of any_in() must be a condition, but 'close' is a series", "close"),
        ("bars_since(1)", "must be a condition, but '1' is a number", "1)"),
        ("if(close, 1, 2)", "argument 1 ('cond') of if() must be a condition", "close"),
        ("if(close > open, 1, close > 2)", "must be all numeric or all conditions", "close > 2"),
        ("if(close > open, market_up, 0)", "must be all numeric or all conditions", "0)"),
        ("crossover(close > open, 1)", "must be a series", "close >"),
        # arity
        ("sma(close)", "sma() takes 2 arguments as in sma(x, n), but 1 was given", "sma"),
        ("sma(close, 5, 2)", "but 3 were given", "sma"),
        ("atr()", "atr() takes 1 argument as in atr(n), but 0 were given", "atr"),
        ("true_range(close)", "takes 0 arguments", "true_range"),
        ("nz()", "nz() takes 1 to 2 arguments", "nz"),
        ("nz(close, 0, 1)", "nz() takes 1 to 2 arguments", "nz"),
        # operators
        (
            "close + (close > open)",
            "operator '+' needs numbers or series, but its right operand is a condition",
            "close > open",
        ),
        ("(close > open) * 2", "its left operand is a condition", "close > open"),
        ("-(close > open)", "unary '-' needs a number or a series", "close > open"),
        ("not close", "'not' needs a condition, but its operand is a series", "close"),
        ("not fast", "its operand is a number", "fast"),
        ("close and open", "'and' needs conditions, but this operand is a series", "close"),
        ("close > open or volume", "'or' needs conditions", "volume"),
        ("(close > open) > 0", "comparisons need numbers or series", "close > open"),
        ("True == True", "comparisons need numbers or series", "True"),
        ("market_up + 1", "its left operand is a condition", "market_up"),
        # names
        ("clse > 1", "unknown name 'clse' (did you mean 'close'?)", "clse"),
        ("fast_m + 1", "unknown name 'fast_m' (did you mean 'fast_ma'", "fast_m"),
        ("zzz", "unknown name 'zzz'; known names: close, high", "zzz"),
        ("sma + 1", "'sma' is a function: call it as sma(x, n)", "sma"),
        ("close > true", "booleans are written True and False", "true"),
        ("price", "unknown name 'price'", "price"),
    ],
)
def test_errors_name_the_problem_and_point_at_it(text: str, fragment: str, at: str) -> None:
    error = error_of(text)
    assert fragment in error.message, error.message
    assert error.position == text.index(at), error


def test_error_reports_the_first_offending_argument_by_index() -> None:
    error = error_of("macd_signal(close, 12, 26, volume)")
    assert "argument 4 ('signal') of macd_signal()" in error.message
    assert error.position == len("macd_signal(close, 12, 26, ")


def test_unknown_names_list_what_is_available() -> None:
    message = error_of("foo").message
    for name in ("close", "volume", "hl2", "fast", "slow", "fast_ma", "market_up"):
        assert name in message


def test_hand_built_trees_are_checked_too() -> None:
    with pytest.raises(ExprError, match="unknown function 'system'"):
        analyze(Call("system", (Num(1.0),)))
    with pytest.raises(ExprError, match="unknown name '__import__'"):
        analyze(Name("__import__"))


def test_analysis_without_environment_knows_only_price_fields() -> None:
    assert analyze(parse_expression("close > sma(close, 20)")).warmup == 19
    with pytest.raises(ExprError, match="unknown name 'fast'"):
        analyze(parse_expression("sma(close, fast)"))


# --------------------------------------------------------------------------------------- environment


def test_environment_changes_follow_parameter_values() -> None:
    node = parse_expression("crossover(sma(close, fast), sma(close, slow))")
    assert analyze(node, TypeEnv({"fast": 5, "slow": 20})).warmup == 20
    assert analyze(node, TypeEnv({"fast": 50, "slow": 200})).warmup == 200
    with pytest.raises(ExprError, match=r"must be a whole number, but it is 7\.5"):
        analyze(node, TypeEnv({"fast": 7.5, "slow": 20}))


def test_environment_can_be_extended_with_indicators() -> None:
    env = TypeEnv({"n": 10})
    first = analyze(parse_expression("sma(close, n)"), env)
    env = env.with_name("ma", first)
    second = analyze(parse_expression("close > ma"), env)
    env = env.with_name("above", second)
    third = analyze(parse_expression("all_in(above, 3)"), env)
    assert (first.warmup, second.warmup, third.warmup) == (9, 9, 11)
    assert third.type is ExprType.BOOL
    assert third.names == {"above"}
    assert env.known_names()[-3:] == ["n", "ma", "above"]


@pytest.mark.parametrize(
    ("params", "names"),
    [
        ({"close": 1.0}, {}),
        ({"sma": 1.0}, {}),
        ({"if": 1.0}, {}),
        ({}, {"volume": ExprInfo(ExprType.SERIES)}),
        ({}, {"rsi": ExprInfo(ExprType.SERIES)}),
        ({"a": 1.0}, {"a": ExprInfo(ExprType.SERIES)}),
        ({"a": float("nan")}, {}),
        ({"a": float("inf")}, {}),
        ({"a": True}, {}),
        ({"a": "1"}, {}),
    ],
)
def test_environment_rejects_bad_definitions(params: dict[str, float], names: dict[str, ExprInfo]) -> None:
    with pytest.raises(ValueError):
        TypeEnv(params, names)


def test_catalogue_result_kinds_are_consistent() -> None:
    """Bar-by-bar functions fold to numbers; functions with memory never do."""
    for fn in FUNCTIONS:
        if fn.returns is Returns.NUMERIC:
            assert fn.elementwise, fn.name
        if fn.elementwise:
            assert fn.warmup == "0", fn.name
            assert all(param.kind in (ParamKind.NUMERIC, ParamKind.ANY, ParamKind.BOOL) for param in fn.params)
