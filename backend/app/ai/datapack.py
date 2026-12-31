"""Statistics computed by code for the model to read: price summaries, indicators, relative strength.

Everything here is pure (arrays in, plain JSON-ready values out). The AI analyst's data pack and the
market tools are built from these functions, so a model never has to do arithmetic the platform relies
on. Undefined values are ``None``; numbers are rounded for compactness.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any, Final

import numpy as np

from app.marketdata.types import BarData, FloatArray, epoch_to_date
from app.quant.expr import EvalContext, ExprError, evaluate, parse_expression
from app.quant.metrics import periods_per_year

__all__ = [
    "TECHNICAL_EXPRESSIONS",
    "YEAR_OF_BARS",
    "evaluate_expressions",
    "price_summary",
    "recent_rows",
    "relative_strength",
    "return_windows",
    "rounded",
    "technical_snapshot",
]

#: Look-back windows of the return table, in daily bars, by the number of these a year.
_RETURN_WINDOWS: Final[Mapping[int, Mapping[str, int]]] = {
    252: {"1w": 5, "1m": 21, "3m": 63, "6m": 126, "1y": 252},
    365: {"1w": 7, "1m": 30, "3m": 91, "6m": 182, "1y": 365},
}
_YEAR: Final = timedelta(weeks=52)
#: So many of the newest daily bars are enough for the figures of a year, also where every day has one.
YEAR_OF_BARS: Final = 370

#: The technical snapshot: label -> strategy-language expression.
TECHNICAL_EXPRESSIONS: Final[Mapping[str, str]] = {
    "sma_20": "sma(close, 20)",
    "sma_50": "sma(close, 50)",
    "sma_200": "sma(close, 200)",
    "rsi_14": "rsi(close, 14)",
    "macd": "macd(close, 12, 26)",
    "macd_signal": "macd_signal(close, 12, 26, 9)",
    "macd_hist": "macd_hist(close, 12, 26, 9)",
    "atr_pct": "natr(14)",
    "bollinger_pctb": "bb_pctb(close, 20, 2)",
    "adx_14": "adx(14)",
    "roc_63": "roc(close, 63)",
    "volume_ratio_20": "volume_ratio(20)",
}


def rounded(value: Any, digits: int = 4) -> float | None:
    """A finite float rounded to ``digits`` significant decimals, else ``None``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)


def _returns(close: FloatArray) -> FloatArray:
    if len(close) < 2:
        return np.empty(0, dtype=np.float64)
    previous = close[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(previous > 0, close[1:] / previous - 1.0, np.nan)
    return np.asarray(out[np.isfinite(out)], dtype=np.float64)


def _max_drawdown(close: FloatArray) -> float | None:
    if len(close) < 2:
        return None
    peaks = np.maximum.accumulate(close)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdown = np.where(peaks > 0, close / peaks - 1.0, 0.0)
    return float(np.min(drawdown))


def return_windows(bars: BarData) -> Mapping[str, int]:
    """How many bars go back a week, a month, ... : a coin has seven a week, a share five."""
    return _RETURN_WINDOWS[periods_per_year(bars.ts)]


def price_summary(bars: BarData, history: BarData | None = None) -> dict[str, Any]:
    """Summary statistics of a daily series: range, change, return table, volatility, drawdown, volume.

    ``bars`` may be a window of a few weeks. The returns and the 52-week range come from ``history`` then, a longer
    series with the same last bar. The range is ``None`` when that does not go back a year.
    """
    if bars.is_empty:
        return {"bars": 0}
    longer = bars if history is None else history
    last, past = float(bars.close[-1]), longer.close
    returns = _returns(bars.close)
    table = {
        label: rounded(last / float(past[-1 - window]) - 1.0) if len(past) > window and past[-1 - window] > 0 else None
        for label, window in return_windows(longer).items()
    }
    first, final = bars.first_date, bars.last_date
    high_52w = low_52w = 0.0
    if final is not None and longer.first_date is not None and longer.first_date <= final - _YEAR + timedelta(days=7):
        year = longer.window(start=final - _YEAR)
        high_52w, low_52w = float(np.max(year.high)), float(np.min(year.low))
    annual = math.sqrt(periods_per_year(longer.ts))
    volatility = float(np.std(returns[-63:], ddof=1)) * annual if len(returns) >= 20 else None
    return {
        "bars": len(bars),
        "first_date": first.isoformat() if first else None,
        "last_date": final.isoformat() if final else None,
        "last_close": rounded(last),
        "window_change_pct": rounded(last / float(bars.close[0]) - 1.0) if bars.close[0] > 0 else None,
        "window_high": rounded(np.max(bars.high)),
        "window_low": rounded(np.min(bars.low)),
        "returns": table,
        "high_52w": rounded(high_52w) if high_52w > 0 else None,
        "low_52w": rounded(low_52w) if low_52w > 0 else None,
        "pct_from_52w_high": rounded(last / high_52w - 1.0) if high_52w > 0 else None,
        "pct_above_52w_low": rounded(last / low_52w - 1.0) if low_52w > 0 else None,
        "realized_volatility_annual": rounded(volatility),
        "max_drawdown": rounded(_max_drawdown(bars.close)),
        "avg_volume_20": rounded(np.mean(bars.volume[-20:]), 0),
        "up_days_pct_63": rounded(float(np.mean(returns[-63:] > 0))) if len(returns) else None,
    }


def recent_rows(bars: BarData, count: int) -> list[list[Any]]:
    """The last ``count`` bars as ``[date, open, high, low, close, volume]`` rows."""
    tail = bars.tail(max(0, count))
    return [
        [
            epoch_to_date(int(tail.ts[i])).isoformat(),
            rounded(tail.open[i]),
            rounded(tail.high[i]),
            rounded(tail.low[i]),
            rounded(tail.close[i]),
            rounded(tail.volume[i], 0),
        ]
        for i in range(len(tail))
    ]


def evaluate_expressions(bars: BarData, expressions: Mapping[str, str], *, last: int = 1) -> dict[str, dict[str, Any]]:
    """Evaluate strategy-language expressions over ``bars``.

    Returns per label ``{"expression", "value", "recent"}`` (``recent`` = the last ``last`` values, oldest
    first, when ``last > 1``) or ``{"expression", "error"}`` for an expression that does not parse or
    type-check. Conditions are reported as booleans.
    """
    out: dict[str, dict[str, Any]] = {}
    if bars.is_empty:
        return {label: {"expression": text, "error": "no price history"} for label, text in expressions.items()}
    context = EvalContext.from_bars(bars)
    for label, text in expressions.items():
        entry: dict[str, Any] = {"expression": text}
        try:
            result = evaluate(parse_expression(text), context)
        except ExprError as exc:
            entry["error"] = exc.message
            out[label] = entry
            continue
        if isinstance(result, np.ndarray):
            tail = result[-max(1, last) :]
            values: Sequence[Any]
            values = [bool(item) for item in tail] if result.dtype == np.bool_ else [rounded(item) for item in tail]
            entry["value"] = values[-1] if len(values) else None
            if last > 1:
                entry["recent"] = list(values)
        else:
            entry["value"] = rounded(result)
        out[label] = entry
    return out


def technical_snapshot(bars: BarData) -> dict[str, Any]:
    """Indicator values at the last bar plus trend and regime flags decided by fixed rules."""
    values = {label: entry.get("value") for label, entry in evaluate_expressions(bars, TECHNICAL_EXPRESSIONS).items()}
    last = rounded(bars.close[-1]) if not bars.is_empty else None
    sma_20, sma_50, sma_200 = values["sma_20"], values["sma_50"], values["sma_200"]
    rsi, adx, hist = values["rsi_14"], values["adx_14"], values["macd_hist"]

    def above(level: float | None) -> bool | None:
        return None if last is None or level is None else last > level

    if last is None or sma_50 is None or sma_200 is None:
        trend = "unknown"
    elif last > sma_50 > sma_200:
        trend = "uptrend"
    elif last < sma_50 < sma_200:
        trend = "downtrend"
    else:
        trend = "mixed"
    flags = {
        "trend": trend,
        "above_sma_20": above(sma_20),
        "above_sma_50": above(sma_50),
        "above_sma_200": above(sma_200),
        "golden_cross": None if sma_50 is None or sma_200 is None else sma_50 > sma_200,
        "momentum": None if hist is None else ("positive" if hist > 0 else "negative"),
        "rsi_state": None if rsi is None else ("overbought" if rsi >= 70 else "oversold" if rsi <= 30 else "neutral"),
        "trend_strength": None if adx is None else ("strong" if adx >= 25 else "weak"),
    }
    return {"values": values, "flags": flags}


def relative_strength(bars: BarData, benchmark: BarData) -> dict[str, Any]:
    """Beta, correlation and excess returns against the benchmark over the common dates."""
    if bars.is_empty or benchmark.is_empty:
        return {"available": False}
    common, own_index, bench_index = np.intersect1d(bars.ts, benchmark.ts, return_indices=True)
    if len(common) < 30:
        return {"available": False}
    windows = _RETURN_WINDOWS[per_year := periods_per_year(common)]
    own, bench = bars.close[own_index], benchmark.close[bench_index]
    with np.errstate(divide="ignore", invalid="ignore"):
        own_returns = own[1:] / own[:-1] - 1.0
        bench_returns = bench[1:] / bench[:-1] - 1.0
    valid = np.isfinite(own_returns) & np.isfinite(bench_returns)
    own_returns, bench_returns = own_returns[valid][-per_year:], bench_returns[valid][-per_year:]
    variance = float(np.var(bench_returns, ddof=1)) if len(bench_returns) > 1 else 0.0
    beta = float(np.cov(own_returns, bench_returns, ddof=1)[0, 1]) / variance if variance > 0 else None
    spread = float(np.std(own_returns)) * float(np.std(bench_returns))
    correlation = float(np.corrcoef(own_returns, bench_returns)[0, 1]) if spread > 0 else None
    excess: dict[str, float | None] = {}
    for label, window in windows.items():
        if len(own) > window and own[-1 - window] > 0 and bench[-1 - window] > 0:
            excess[label] = rounded((own[-1] / own[-1 - window]) - (bench[-1] / bench[-1 - window]))
        else:
            excess[label] = None
    return {
        "available": True,
        "benchmark": benchmark.symbol,
        "observations": len(own_returns),
        "beta": rounded(beta),
        "correlation": rounded(correlation),
        "excess_return": excess,
    }
