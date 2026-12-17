"""Shared builders for the expression-language tests: sample bars and example calls."""

from __future__ import annotations

from typing import Any

import numpy as np

from app.quant.expr import EvalContext, FunctionDef, ParamKind

PRICE_COLUMNS = ("open", "high", "low", "close", "volume")
DAY = 86_400
#: 2020-01-01 00:00 UTC, a Wednesday.
EPOCH_2020 = 1_577_836_800


def make_bars(seed: int, size: int, *, flat: bool = False, gaps: str = "none") -> dict[str, Any]:
    """Random OHLCV columns plus extra series for arguments.

    ``flat`` inserts stretches without any price movement (and without volume); ``gaps`` is ``"none"``,
    ``"joint"`` (whole bars missing) or ``"independent"`` (single values missing).
    Keys: the price columns, ``ts``, ``x`` and ``y`` (series around zero), ``flag`` and ``flag2`` (conditions).
    """
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0, 0.8, size)
    quiet = np.zeros(size, dtype=bool)
    if flat:
        for start in rng.integers(0, max(size, 1), size=max(1, size // 12)).tolist():
            quiet[start : start + int(rng.integers(2, 9))] = True
        steps[quiet] = 0.0
    close = np.maximum(np.round(100.0 + np.cumsum(steps), 2), 1.0)
    open_ = np.round(close + rng.normal(0.0, 0.3, size), 2)
    high = np.maximum(open_, close) + np.round(np.abs(rng.normal(0.0, 0.4, size)), 2)
    low = np.minimum(open_, close) - np.round(np.abs(rng.normal(0.0, 0.4, size)), 2)
    volume = rng.integers(0, 5000, size).astype(np.float64) * 100.0
    # Off-grid offsets keep window sums of these signed series away from an exact zero, where the rounding
    # of a mean would decide between "zero denominator" and "tiny denominator".
    x = np.round(rng.normal(0.0, 2.0, size), 1) + 0.0137
    y = np.round(0.5 * x + rng.normal(0.0, 1.0, size), 1) + 0.0071
    if flat:
        open_[quiet] = high[quiet] = low[quiet] = close[quiet]
        volume[quiet] = 0.0
        x[quiet] = 0.0
        y[quiet] = 1.5
    columns: dict[str, Any] = {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "x": x,
        "y": y,
    }
    if gaps == "joint":
        missing = rng.random(size) < 0.08
        for column in columns.values():
            column[missing] = np.nan
    elif gaps == "independent":
        for column in columns.values():
            column[rng.random(size) < 0.05] = np.nan
    elif gaps != "none":
        raise ValueError(gaps)
    columns["flag"] = rng.random(size) < 0.4
    columns["flag2"] = rng.random(size) < 0.7
    columns["ts"] = (EPOCH_2020 + DAY * np.cumsum(rng.integers(1, 4, size))).astype(np.int64)
    return columns


def context(bars: dict[str, Any], params: dict[str, float] | None = None) -> EvalContext:
    """An evaluation context over ``bars`` with its extra series defined as named series."""
    return EvalContext(
        **{name: bars[name] for name in PRICE_COLUMNS},
        ts=bars["ts"],
        params=params,
        series={name: bars[name] for name in ("x", "y", "flag", "flag2")},
    )


#: Distinct example values for window parameters, by parameter name.
EXAMPLE_WINDOWS = {"n": 7, "fast": 5, "slow": 9, "signal": 4, "smooth": 3, "d": 2}


def example_call(fn: FunctionDef, windows: dict[str, int] | None = None, *, conditions: bool = False) -> str:
    """The text of a representative call of ``fn``.

    Series arguments are price-like and never undefined on clean data, so that the first defined bar of the
    result is the warm-up of the function itself. ``conditions`` passes conditions for ``any`` parameters.
    """
    chosen = {**EXAMPLE_WINDOWS, **(windows or {})}
    series = iter(("close", "open", "high"))
    arguments = []
    for param in fn.params:
        if param.kind is ParamKind.INT:
            arguments.append(str(max(chosen[param.name], int(param.min or 0))))
        elif param.kind is ParamKind.NUMBER:
            arguments.append("2")
        elif param.kind is ParamKind.BOOL:
            arguments.append("close > open")
        elif param.kind is ParamKind.ANY and conditions:
            arguments.append("close > low + 0.5")
        else:
            arguments.append(next(series))
    return f"{fn.name}({', '.join(arguments)})"
