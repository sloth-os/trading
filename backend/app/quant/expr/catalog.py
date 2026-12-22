"""The function catalogue of the expression language, as data.

One table drives everything that needs to know the language: the parser (which calls exist), the type
checker (argument kinds, result types, warm-up), the evaluator (which price fields a function reads), the
documentation page, the editor's autocomplete and the prompts given to language models.

Conventions shared by all functions (see ``docs/design/04-quant.md`` §2):

* Every function is causal: its value at bar ``t`` depends only on bars ``<= t``.
* A series is ``NaN`` until enough bars exist (the warm-up) and wherever an input it needs is ``NaN``.
  Recursive averages (``ema``, ``rma`` and everything built on them) restart after a ``NaN`` input.
* A division by zero yields ``NaN``; comparisons with ``NaN`` are false.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal

#: Largest accepted window / period argument.
MAX_WINDOW = 5000

#: Bars per year used by ``volatility`` to annualize daily returns.
ANNUALIZATION_BARS = 252


class ParamKind(StrEnum):
    """What a function parameter accepts."""

    #: A number or a series (a number is treated as a constant series).
    SERIES = "series"
    #: A boolean series (a comparison, a signal).
    BOOL = "bool"
    #: A whole number known before evaluation: a literal, a parameter or arithmetic over them.
    INT = "int"
    #: A number known before evaluation.
    NUMBER = "number"
    #: A number or a series, applied bar by bar.
    NUMERIC = "numeric"
    #: A number, a series or a boolean series.
    ANY = "any"


class Returns(StrEnum):
    """The result type of a function."""

    SERIES = "series"
    BOOL = "bool"
    #: A number when every argument is a number, otherwise a series.
    NUMERIC = "numeric"
    #: Boolean when the ``any`` arguments are boolean, otherwise numeric.
    MATCH = "match"


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    kind: ParamKind
    description: str
    #: Smallest accepted value of an ``int`` / ``number`` parameter.
    min: float | None = None
    #: Value used when the argument is omitted; only trailing parameters may have one.
    default: float | None = None

    @property
    def optional(self) -> bool:
        return self.default is not None


@dataclass(frozen=True, slots=True)
class FunctionDef:
    name: str
    group: str
    params: tuple[Param, ...]
    returns: Returns
    description: str
    #: Bars the function itself needs before its first value, as an expression over its ``int``
    #: parameters (for example ``"n - 1"``). The warm-up of a call adds the warm-up of its arguments.
    warmup: str = "0"
    #: Bars beyond the warm-up until the value no longer depends on where the price history starts, a rule
    #: like ``warmup``. Zero for windowed functions. An exponential average forgets its first value by the
    #: factor ``(n - 1) / (n + 1)`` per bar and Wilder's by ``(n - 1) / n``: after ``12 * n`` and ``24 * n``
    #: bars less than 1e-10 of it is left. Functions that remember an event get a year of bars. ``obv`` has
    #: no such point: its level is arbitrary and only its changes carry information.
    settling: str = "0"
    #: Price fields the function reads implicitly, passed to the implementation before the arguments.
    fields: tuple[str, ...] = ()
    #: Applied bar by bar without memory; with number arguments the result is a number.
    elementwise: bool = False
    #: How argument warm-ups combine: the latest of them, or the earliest for ``nz``-like fallbacks.
    warmup_of_args: Literal["max", "min"] = "max"

    @property
    def min_args(self) -> int:
        return sum(1 for param in self.params if not param.optional)

    @property
    def max_args(self) -> int:
        return len(self.params)

    @property
    def signature(self) -> str:
        return f"{self.name}({', '.join(param.name for param in self.params)})"


@dataclass(frozen=True, slots=True)
class PriceField:
    name: str
    description: str


PRICE_FIELDS: tuple[PriceField, ...] = (
    PriceField("open", "Opening price of the bar."),
    PriceField("high", "Highest price of the bar."),
    PriceField("low", "Lowest price of the bar."),
    PriceField("close", "Closing price of the bar."),
    PriceField("volume", "Traded volume of the bar."),
    PriceField("hl2", "(high + low) / 2."),
    PriceField("hlc3", "Typical price: (high + low + close) / 3."),
    PriceField("ohlc4", "(open + high + low + close) / 4."),
)
PRICE_FIELD_NAMES: frozenset[str] = frozenset(field.name for field in PRICE_FIELDS)

GROUPS: tuple[str, ...] = (
    "Averages",
    "Momentum",
    "Volatility & bands",
    "Trend",
    "Volume",
    "Rolling statistics",
    "Shifts & events",
    "Math",
    "Calendar",
)


def _x(description: str = "Input series.") -> Param:
    return Param("x", ParamKind.SERIES, description)


def _n(description: str = "Window length in bars.", *, name: str = "n", minimum: int = 1) -> Param:
    return Param(name, ParamKind.INT, description, min=minimum)


def _k(description: str) -> Param:
    return Param("k", ParamKind.NUMBER, description, min=0)


#: Implicit input of the calendar functions: the bar timestamps (epoch seconds, UTC).
TIMESTAMP_FIELD = "ts"

_HLC = ("high", "low", "close")
_BAND_K = "Band distance in standard deviations."
_ATR_K = "Band distance in ATR multiples."
_FAST = "Fast EMA length."
_SLOW = "Slow EMA length."
_SIGNAL = "Signal EMA length."


def _functions() -> tuple[FunctionDef, ...]:
    series, boolean, numeric = Returns.SERIES, Returns.BOOL, Returns.NUMERIC
    cond = Param("cond", ParamKind.BOOL, "Condition.")
    return (
        # ---------------------------------------------------------------------------------- Averages
        FunctionDef("sma", "Averages", (_x(), _n()), series, "Simple moving average of the last n values.", "n - 1"),
        FunctionDef(
            "ema",
            "Averages",
            (_x(), _n()),
            series,
            "Exponential moving average with smoothing 2 / (n + 1), seeded with the simple average of the "
            "first n values.",
            "n - 1",
            settling="12 * n",
        ),
        FunctionDef(
            "wma",
            "Averages",
            (_x(), _n()),
            series,
            "Linearly weighted moving average: the newest value has weight n, the oldest weight 1.",
            "n - 1",
        ),
        FunctionDef(
            "rma",
            "Averages",
            (_x(), _n()),
            series,
            "Wilder's moving average (smoothing 1 / n), seeded with the simple average of the first n values.",
            "n - 1",
            settling="24 * n",
        ),
        FunctionDef(
            "vwma",
            "Averages",
            (_x(), _n()),
            series,
            "Volume-weighted moving average: sum(x * volume) / sum(volume) over the last n bars.",
            "n - 1",
            fields=("volume",),
        ),
        # ---------------------------------------------------------------------------------- Momentum
        FunctionDef(
            "roc",
            "Momentum",
            (_x(), _n("Lookback in bars.")),
            series,
            "Rate of change in percent: 100 * (x / x[n bars ago] - 1).",
            "n",
        ),
        FunctionDef("mom", "Momentum", (_x(), _n("Lookback in bars.")), series, "Momentum: x - x[n bars ago].", "n"),
        FunctionDef(
            "rsi",
            "Momentum",
            (_x(), _n()),
            series,
            "Relative strength index (0 to 100) with Wilder smoothing; undefined while x has never moved.",
            "n",
            settling="24 * n",
        ),
        FunctionDef(
            "macd",
            "Momentum",
            (_x(), _n(_FAST, name="fast"), _n(_SLOW, name="slow")),
            series,
            "MACD line: ema(x, fast) - ema(x, slow).",
            "max(fast, slow) - 1",
            settling="12 * max(fast, slow)",
        ),
        FunctionDef(
            "macd_signal",
            "Momentum",
            (_x(), _n(_FAST, name="fast"), _n(_SLOW, name="slow"), _n(_SIGNAL, name="signal")),
            series,
            "MACD signal line: ema(macd(x, fast, slow), signal).",
            "max(fast, slow) + signal - 2",
            settling="12 * (max(fast, slow) + signal)",
        ),
        FunctionDef(
            "macd_hist",
            "Momentum",
            (_x(), _n(_FAST, name="fast"), _n(_SLOW, name="slow"), _n(_SIGNAL, name="signal")),
            series,
            "MACD histogram: the MACD line minus its signal line.",
            "max(fast, slow) + signal - 2",
            settling="12 * (max(fast, slow) + signal)",
        ),
        FunctionDef(
            "stoch_k",
            "Momentum",
            (_n("Lookback of the high-low range."), _n("Smoothing length of %K (1 = fast).", name="smooth")),
            series,
            "Stochastic %K (0 to 100): the position of the close in the n-bar high-low range, smoothed by an SMA.",
            "n + smooth - 2",
            fields=_HLC,
        ),
        FunctionDef(
            "stoch_d",
            "Momentum",
            (
                _n("Lookback of the high-low range."),
                _n("Smoothing length of %K (1 = fast).", name="smooth"),
                _n("Length of the %D average.", name="d"),
            ),
            series,
            "Stochastic %D: sma(stoch_k(n, smooth), d).",
            "n + smooth + d - 3",
            fields=_HLC,
        ),
        FunctionDef(
            "cci",
            "Momentum",
            (_n(),),
            series,
            "Commodity channel index of the typical price: (hlc3 - sma) / (0.015 * mean absolute deviation).",
            "n - 1",
            fields=_HLC,
        ),
        FunctionDef(
            "willr",
            "Momentum",
            (_n(),),
            series,
            "Williams %R (-100 to 0): the distance of the close from the n-bar high, relative to the range.",
            "n - 1",
            fields=_HLC,
        ),
        FunctionDef(
            "mfi",
            "Momentum",
            (_n(),),
            series,
            "Money flow index (0 to 100): the share of volume-weighted typical-price gains over n bars.",
            "n",
            fields=(*_HLC, "volume"),
        ),
        # ------------------------------------------------------------------------ Volatility & bands
        FunctionDef(
            "atr",
            "Volatility & bands",
            (_n(),),
            series,
            "Average true range: Wilder's moving average of true_range().",
            "n - 1",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "natr",
            "Volatility & bands",
            (_n(),),
            series,
            "Normalized ATR in percent of the close: 100 * atr(n) / close.",
            "n - 1",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "true_range",
            "Volatility & bands",
            (),
            series,
            "True range: max(high - low, |high - previous close|, |low - previous close|); high - low on the "
            "first bar.",
            fields=_HLC,
            settling="1",
        ),
        FunctionDef(
            "stdev",
            "Volatility & bands",
            (_x(), _n()),
            series,
            "Population standard deviation of the last n values.",
            "n - 1",
        ),
        FunctionDef(
            "bb_upper",
            "Volatility & bands",
            (_x(), _n(), _k(_BAND_K)),
            series,
            "Upper Bollinger band: sma(x, n) + k * stdev(x, n).",
            "n - 1",
        ),
        FunctionDef(
            "bb_lower",
            "Volatility & bands",
            (_x(), _n(), _k(_BAND_K)),
            series,
            "Lower Bollinger band: sma(x, n) - k * stdev(x, n).",
            "n - 1",
        ),
        FunctionDef(
            "bb_pctb",
            "Volatility & bands",
            (_x(), _n(), _k(_BAND_K)),
            series,
            "Bollinger %B: (x - lower band) / (upper band - lower band); 0 at the lower band, 1 at the upper.",
            "n - 1",
        ),
        FunctionDef(
            "bb_width",
            "Volatility & bands",
            (_x(), _n(), _k(_BAND_K)),
            series,
            "Bollinger band width relative to the middle band: (upper - lower) / sma(x, n).",
            "n - 1",
        ),
        FunctionDef(
            "keltner_upper",
            "Volatility & bands",
            (_n("Length of the EMA and of the ATR."), _k(_ATR_K)),
            series,
            "Upper Keltner channel: ema(close, n) + k * atr(n).",
            "n - 1",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "keltner_lower",
            "Volatility & bands",
            (_n("Length of the EMA and of the ATR."), _k(_ATR_K)),
            series,
            "Lower Keltner channel: ema(close, n) - k * atr(n).",
            "n - 1",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "donchian_high",
            "Volatility & bands",
            (_n(),),
            series,
            "Highest high of the last n bars including the current one; compare the close with "
            "lag(donchian_high(n), 1) to detect a breakout.",
            "n - 1",
            fields=("high",),
        ),
        FunctionDef(
            "donchian_low",
            "Volatility & bands",
            (_n(),),
            series,
            "Lowest low of the last n bars including the current one.",
            "n - 1",
            fields=("low",),
        ),
        # ------------------------------------------------------------------------------------- Trend
        FunctionDef(
            "adx",
            "Trend",
            (_n(),),
            series,
            "Average directional index (0 to 100, Wilder): trend strength regardless of direction.",
            "2 * n - 1",
            fields=_HLC,
            settling="48 * n",
        ),
        FunctionDef(
            "plus_di",
            "Trend",
            (_n(),),
            series,
            "Positive directional indicator +DI (0 to 100, Wilder).",
            "n",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "minus_di",
            "Trend",
            (_n(),),
            series,
            "Negative directional indicator -DI (0 to 100, Wilder).",
            "n",
            fields=_HLC,
            settling="24 * n",
        ),
        FunctionDef(
            "linreg_slope",
            "Trend",
            (_x(), _n(minimum=2)),
            series,
            "Slope per bar of the least-squares line through the last n values.",
            "n - 1",
        ),
        FunctionDef(
            "supertrend_dir",
            "Trend",
            (_n("ATR length."), _k(_ATR_K)),
            series,
            "Supertrend direction: 1 in an uptrend, -1 in a downtrend (bands at hl2 +/- k * atr(n)); starts at 1.",
            "n - 1",
            fields=_HLC,
            settling="24 * n + 250",
        ),
        # ------------------------------------------------------------------------------------ Volume
        FunctionDef(
            "obv",
            "Volume",
            (),
            series,
            "On-balance volume: the running total of volume, added on up closes and subtracted on down "
            "closes, starting at 0.",
            fields=("close", "volume"),
        ),
        FunctionDef(
            "volume_ratio",
            "Volume",
            (_n(),),
            series,
            "Volume relative to its n-bar average: volume / sma(volume, n).",
            "n - 1",
            fields=("volume",),
        ),
        # ------------------------------------------------------------------------ Rolling statistics
        FunctionDef(
            "highest",
            "Rolling statistics",
            (_x(), _n()),
            series,
            "Highest of the last n values including the current one.",
            "n - 1",
        ),
        FunctionDef(
            "lowest",
            "Rolling statistics",
            (_x(), _n()),
            series,
            "Lowest of the last n values including the current one.",
            "n - 1",
        ),
        FunctionDef("rolling_sum", "Rolling statistics", (_x(), _n()), series, "Sum of the last n values.", "n - 1"),
        FunctionDef(
            "zscore",
            "Rolling statistics",
            (_x(), _n(minimum=2)),
            series,
            "Standard score of x within its last n values: (x - sma(x, n)) / stdev(x, n).",
            "n - 1",
        ),
        FunctionDef(
            "pct_rank",
            "Rolling statistics",
            (_x(), _n(minimum=2)),
            series,
            "Percentile rank (0 to 100) of x among the n - 1 values before it in the window: 100 at a new "
            "high, 0 at a new low; ties count half.",
            "n - 1",
        ),
        FunctionDef(
            "corr",
            "Rolling statistics",
            (_x("First series."), Param("y", ParamKind.SERIES, "Second series."), _n(minimum=2)),
            series,
            "Pearson correlation (-1 to 1) of x and y over the last n bars.",
            "n - 1",
        ),
        FunctionDef(
            "returns",
            "Rolling statistics",
            (_x(), _n("Lookback in bars.")),
            series,
            "Simple return over n bars as a fraction: x / x[n bars ago] - 1.",
            "n",
        ),
        FunctionDef(
            "volatility",
            "Rolling statistics",
            (_x(), _n("Number of one-bar returns.", minimum=2)),
            series,
            "Annualized volatility: the sample standard deviation of the last n one-bar returns of x, times "
            f"sqrt({ANNUALIZATION_BARS}).",
            "n",
        ),
        # --------------------------------------------------------------------------- Shifts & events
        FunctionDef(
            "lag",
            "Shifts & events",
            (
                Param("x", ParamKind.ANY, "Series or condition."),
                _n("How many bars back (0 = the current bar).", minimum=0),
            ),
            Returns.MATCH,
            "The value n bars ago; a lagged condition is false during the first n bars.",
            "n",
        ),
        FunctionDef(
            "change",
            "Shifts & events",
            (_x(), _n("Lookback in bars.")),
            series,
            "Difference to the value n bars ago: x - x[n bars ago].",
            "n",
        ),
        FunctionDef(
            "crossover",
            "Shifts & events",
            (Param("a", ParamKind.SERIES, "Crossing series."), Param("b", ParamKind.SERIES, "Series or level.")),
            boolean,
            "True on the bar where a rises above b: a > b now and a <= b on the previous bar.",
            "1",
        ),
        FunctionDef(
            "crossunder",
            "Shifts & events",
            (Param("a", ParamKind.SERIES, "Crossing series."), Param("b", ParamKind.SERIES, "Series or level.")),
            boolean,
            "True on the bar where a falls below b: a < b now and a >= b on the previous bar.",
            "1",
        ),
        FunctionDef(
            "rising",
            "Shifts & events",
            (_x(), _n("Number of consecutive bars.")),
            boolean,
            "True when x has increased on each of the last n bars.",
            "n",
        ),
        FunctionDef(
            "falling",
            "Shifts & events",
            (_x(), _n("Number of consecutive bars.")),
            boolean,
            "True when x has decreased on each of the last n bars.",
            "n",
        ),
        FunctionDef(
            "bars_since",
            "Shifts & events",
            (cond,),
            series,
            "Bars since cond was last true (0 on the bar itself); undefined before its first occurrence.",
            settling="250",
        ),
        FunctionDef(
            "any_in",
            "Shifts & events",
            (cond, _n()),
            boolean,
            "True when cond was true on at least one of the last n bars including the current one.",
            "n - 1",
        ),
        FunctionDef(
            "all_in",
            "Shifts & events",
            (cond, _n()),
            boolean,
            "True when cond was true on every one of the last n bars including the current one.",
            "n - 1",
        ),
        # -------------------------------------------------------------------------------------- Math
        FunctionDef(
            "abs",
            "Math",
            (Param("x", ParamKind.NUMERIC, "Value."),),
            numeric,
            "Absolute value.",
            elementwise=True,
        ),
        FunctionDef(
            "sqrt",
            "Math",
            (Param("x", ParamKind.NUMERIC, "Value."),),
            numeric,
            "Square root; undefined for negative values.",
            elementwise=True,
        ),
        FunctionDef(
            "log",
            "Math",
            (Param("x", ParamKind.NUMERIC, "Value."),),
            numeric,
            "Natural logarithm; undefined for values <= 0.",
            elementwise=True,
        ),
        FunctionDef(
            "exp",
            "Math",
            (Param("x", ParamKind.NUMERIC, "Value."),),
            numeric,
            "e raised to the power x.",
            elementwise=True,
        ),
        FunctionDef(
            "min",
            "Math",
            (Param("a", ParamKind.NUMERIC, "First value."), Param("b", ParamKind.NUMERIC, "Second value.")),
            numeric,
            "The smaller of a and b, bar by bar.",
            elementwise=True,
        ),
        FunctionDef(
            "max",
            "Math",
            (Param("a", ParamKind.NUMERIC, "First value."), Param("b", ParamKind.NUMERIC, "Second value.")),
            numeric,
            "The larger of a and b, bar by bar.",
            elementwise=True,
        ),
        FunctionDef(
            "clip",
            "Math",
            (
                Param("x", ParamKind.NUMERIC, "Value."),
                Param("lo", ParamKind.NUMERIC, "Lower bound."),
                Param("hi", ParamKind.NUMERIC, "Upper bound."),
            ),
            numeric,
            "x limited to the range lo to hi: min(max(x, lo), hi).",
            elementwise=True,
        ),
        FunctionDef(
            "if",
            "Math",
            (
                Param("cond", ParamKind.BOOL, "Condition."),
                Param("a", ParamKind.ANY, "Result where cond is true."),
                Param("b", ParamKind.ANY, "Result where cond is false."),
            ),
            Returns.MATCH,
            "a where cond is true, otherwise b; a and b are both numeric or both conditions.",
            elementwise=True,
        ),
        FunctionDef(
            "nz",
            "Math",
            (
                Param("x", ParamKind.NUMERIC, "Value that may be undefined."),
                Param("default", ParamKind.NUMERIC, "Replacement; 0 when omitted.", default=0.0),
            ),
            numeric,
            "x with undefined (NaN) values replaced by default.",
            elementwise=True,
            warmup_of_args="min",
        ),
        # ---------------------------------------------------------------------------------- Calendar
        FunctionDef(
            "day_of_week",
            "Calendar",
            (),
            series,
            "Day of the week of the bar: 0 = Monday … 6 = Sunday.",
            fields=(TIMESTAMP_FIELD,),
        ),
        FunctionDef(
            "day_of_month",
            "Calendar",
            (),
            series,
            "Day of the month of the bar: 1 to 31.",
            fields=(TIMESTAMP_FIELD,),
        ),
        FunctionDef(
            "month",
            "Calendar",
            (),
            series,
            "Month of the bar: 1 = January … 12 = December.",
            fields=(TIMESTAMP_FIELD,),
        ),
    )


FUNCTIONS: tuple[FunctionDef, ...] = _functions()
CATALOG: Mapping[str, FunctionDef] = MappingProxyType({fn.name: fn for fn in FUNCTIONS})

#: Names an indicator or parameter must not use.
RESERVED_NAMES: frozenset[str] = PRICE_FIELD_NAMES | frozenset(CATALOG) | {"True", "False", "true", "false"}

_SYNTAX_NOTES: tuple[str, ...] = (
    "An expression uses Python expression syntax and is evaluated once per bar.",
    "Literals: numbers (20, 0.5, 1e-3), True, False.",
    "Names: price fields, strategy parameters and previously defined indicators.",
    "Operators: + - * / % **, comparisons < <= > >= == != (chains such as 30 < x < 70 are allowed), and / or / not.",
    "Arithmetic needs numbers or series; and / or / not need conditions. Convert a condition with if(cond, 1, 0).",
    "Functions take positional arguments only. Window and period arguments must be whole numbers known "
    f"before evaluation (literals, parameters or arithmetic over them), between their minimum and {MAX_WINDOW}.",
    "There are no strings, attributes, subscripts, lambdas, comprehensions or assignments. Use lag(x, n) to "
    "refer to earlier bars; later bars cannot be referenced.",
    "A series is undefined (NaN) during its warm-up; comparisons with an undefined value are false and "
    "a division by zero is undefined.",
)

_KIND_LABEL: dict[ParamKind, str] = {
    ParamKind.SERIES: "series",
    ParamKind.BOOL: "condition",
    ParamKind.INT: "whole number",
    ParamKind.NUMBER: "number",
    ParamKind.NUMERIC: "number or series",
    ParamKind.ANY: "series or condition",
}
_RETURNS_LABEL: dict[Returns, str] = {
    Returns.SERIES: "series",
    Returns.BOOL: "condition",
    Returns.NUMERIC: "number or series",
    Returns.MATCH: "same as its arguments",
}


def kind_label(kind: ParamKind) -> str:
    """Human-readable name of a parameter kind, as used in messages and documentation."""
    return _KIND_LABEL[kind]


def returns_label(returns: Returns) -> str:
    """Human-readable name of a result type, as used in documentation."""
    return _RETURNS_LABEL[returns]


def catalog_json() -> dict[str, Any]:
    """The language reference as a JSON-serializable document (documentation page, editor autocomplete)."""
    return {
        "syntax": list(_SYNTAX_NOTES),
        "limits": {"max_window": MAX_WINDOW},
        "fields": [{"name": field.name, "description": field.description} for field in PRICE_FIELDS],
        "groups": list(GROUPS),
        "functions": [
            {
                "name": fn.name,
                "group": fn.group,
                "signature": fn.signature,
                "description": fn.description,
                "returns": fn.returns.value,
                "warmup": fn.warmup,
                "uses": [name for name in fn.fields if name != TIMESTAMP_FIELD],
                "params": [
                    {
                        "name": param.name,
                        "kind": param.kind.value,
                        "description": param.description,
                        "min": param.min,
                        "optional": param.optional,
                        "default": param.default,
                    }
                    for param in fn.params
                ],
            }
            for fn in FUNCTIONS
        ],
    }


def catalog_markdown() -> str:
    """The language reference as compact Markdown (documentation page, prompts for language models)."""
    lines = ["## Expression language", ""]
    lines.extend(f"- {note}" for note in _SYNTAX_NOTES)
    lines += ["", "### Price fields", "", "| Name | Meaning |", "|---|---|"]
    lines.extend(f"| `{field.name}` | {field.description} |" for field in PRICE_FIELDS)
    for group in GROUPS:
        lines += ["", f"### {group}", "", "| Function | Returns | Warm-up bars | Description |", "|---|---|---|---|"]
        for fn in FUNCTIONS:
            if fn.group != group:
                continue
            description = fn.description.replace("|", "\\|")
            details = "; ".join(
                f"`{param.name}`: {_KIND_LABEL[param.kind]}" + (" (optional)" if param.optional else "")
                for param in fn.params
            )
            if details:
                description = f"{description} Arguments: {details}."
            lines.append(f"| `{fn.signature}` | {returns_label(fn.returns)} | `{fn.warmup}` | {description} |")
    lines.append("")
    return "\n".join(lines)
