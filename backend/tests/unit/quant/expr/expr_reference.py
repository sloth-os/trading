"""Plain-loop reference implementations of every catalogue function.

Written for obviousness, not speed: Python lists and floats, one bar at a time, O(size * n). They take the
same arguments as ``app.quant.expr.functions.IMPLEMENTATIONS`` (implicit price fields first) as lists and
return a list. The documented conventions are spelled out here a second time:

* a window containing ``NaN`` is ``NaN``; recursive averages restart after a ``NaN``;
* a division by zero is ``NaN``;
* a window of identical values has zero deviation, exactly (so ratios over it are ``0 / 0 = NaN``).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

NAN = math.nan
Series = list[float]
Flags = list[bool]


def isnan(value: float) -> bool:
    return value != value


def div(a: float, b: float) -> float:
    if isnan(a) or isnan(b) or b == 0:
        return NAN
    return a / b


def window(x: Series, i: int, n: int) -> Series | None:
    """The n values ending at bar i, or None when they do not all exist."""
    if i < n - 1:
        return None
    values = x[i - n + 1 : i + 1]
    return None if any(isnan(v) for v in values) else values


def is_flat(values: Series) -> bool:
    return max(values) == min(values)


def mean_of(values: Series) -> float:
    return values[0] if is_flat(values) else sum(values) / len(values)


def variance_of(values: Series) -> float:
    if is_flat(values):
        return 0.0
    mean = sum(values) / len(values)
    return sum((v - mean) ** 2 for v in values) / len(values)


def recursive_average(x: Series, n: int, alpha: float) -> Series:
    out = [NAN] * len(x)
    run = 0
    level = NAN
    for i, value in enumerate(x):
        if isnan(value):
            run = 0
            continue
        run += 1
        if run < n:
            continue
        level = sum(x[i - n + 1 : i + 1]) / n if run == n else level + alpha * (value - level)
        out[i] = level
    return out


# ------------------------------------------------------------------------------------------ averages


def sma(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        out.append(NAN if values is None else mean_of(values))
    return out


def ema(x: Series, n: int) -> Series:
    return recursive_average(x, n, 2 / (n + 1))


def rma(x: Series, n: int) -> Series:
    return recursive_average(x, n, 1 / n)


def wma(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        if values is None:
            out.append(NAN)
        elif is_flat(values):
            out.append(values[0])
        else:
            out.append(sum((k + 1) * v for k, v in enumerate(values)) / (n * (n + 1) / 2))
    return out


def vwma(volume: Series, x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values, weights = window(x, i, n), window(volume, i, n)
        if values is None or weights is None:
            out.append(NAN)
        elif sum(weights) == 0:
            out.append(NAN)
        elif is_flat(values):
            out.append(values[0])
        else:
            out.append(sum(v * w for v, w in zip(values, weights, strict=True)) / sum(weights))
    return out


# ------------------------------------------------------------------------------- shifts, differences


def lag(x: list[Any], n: int) -> list[Any]:
    fill: Any = False if x and isinstance(x[0], bool) else NAN
    return [x[i - n] if i >= n else fill for i in range(len(x))]


def change(x: Series, n: int) -> Series:
    return [x[i] - x[i - n] if i >= n else NAN for i in range(len(x))]


def returns(x: Series, n: int) -> Series:
    return [div(x[i], x[i - n]) - 1 if i >= n else NAN for i in range(len(x))]


def roc(x: Series, n: int) -> Series:
    return [100 * r for r in returns(x, n)]


# ------------------------------------------------------------------------------------------ momentum


def rsi(x: Series, n: int) -> Series:
    delta = change(x, 1)
    gains = [NAN if isnan(d) else max(d, 0.0) for d in delta]
    losses = [NAN if isnan(d) else max(-d, 0.0) for d in delta]
    up, down = rma(gains, n), rma(losses, n)
    return [100 * div(u, u + d) for u, d in zip(up, down, strict=True)]


def macd(x: Series, fast: int, slow: int) -> Series:
    return [a - b for a, b in zip(ema(x, fast), ema(x, slow), strict=True)]


def macd_signal(x: Series, fast: int, slow: int, signal: int) -> Series:
    return ema(macd(x, fast, slow), signal)


def macd_hist(x: Series, fast: int, slow: int, signal: int) -> Series:
    return [a - b for a, b in zip(macd(x, fast, slow), macd_signal(x, fast, slow, signal), strict=True)]


def stoch_k(high: Series, low: Series, close: Series, n: int, smooth: int) -> Series:
    raw = []
    for i in range(len(close)):
        highs, lows = window(high, i, n), window(low, i, n)
        if highs is None or lows is None:
            raw.append(NAN)
        else:
            raw.append(100 * div(close[i] - min(lows), max(highs) - min(lows)))
    return sma(raw, smooth)


def stoch_d(high: Series, low: Series, close: Series, n: int, smooth: int, d: int) -> Series:
    return sma(stoch_k(high, low, close, n, smooth), d)


def typical_price(high: Series, low: Series, close: Series) -> Series:
    return [(h + lo + c) / 3 for h, lo, c in zip(high, low, close, strict=True)]


def cci(high: Series, low: Series, close: Series, n: int) -> Series:
    typical = typical_price(high, low, close)
    out = []
    for i in range(len(typical)):
        values = window(typical, i, n)
        if values is None or is_flat(values):
            out.append(NAN)
            continue
        mean = sum(values) / n
        spread = sum(abs(v - mean) for v in values) / n
        out.append(div(typical[i] - mean, 0.015 * spread))
    return out


def willr(high: Series, low: Series, close: Series, n: int) -> Series:
    out = []
    for i in range(len(close)):
        highs, lows = window(high, i, n), window(low, i, n)
        if highs is None or lows is None:
            out.append(NAN)
        else:
            out.append(-100 * div(max(highs) - close[i], max(highs) - min(lows)))
    return out


def mfi(high: Series, low: Series, close: Series, volume: Series, n: int) -> Series:
    typical = typical_price(high, low, close)
    inflow: Series = []
    outflow: Series = []
    for i in range(len(typical)):
        delta = typical[i] - typical[i - 1] if i > 0 else NAN
        flow = typical[i] * volume[i]
        if isnan(delta) or isnan(flow):
            inflow.append(NAN)
            outflow.append(NAN)
        else:
            inflow.append(flow if delta > 0 else 0.0)
            outflow.append(flow if delta < 0 else 0.0)
    out = []
    for i in range(len(typical)):
        ins, outs = window(inflow, i, n), window(outflow, i, n)
        if ins is None or outs is None:
            out.append(NAN)
        else:
            out.append(100 * div(sum(ins), sum(ins) + sum(outs)))
    return out


# ------------------------------------------------------------------------------ volatility and bands


def true_range(high: Series, low: Series, close: Series) -> Series:
    out = []
    for i in range(len(close)):
        if i == 0:
            out.append(high[0] - low[0])
        elif any(isnan(v) for v in (high[i], low[i], close[i - 1])):
            out.append(NAN)
        else:
            out.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return out


def atr(high: Series, low: Series, close: Series, n: int) -> Series:
    return rma(true_range(high, low, close), n)


def natr(high: Series, low: Series, close: Series, n: int) -> Series:
    return [100 * div(a, c) for a, c in zip(atr(high, low, close, n), close, strict=True)]


def stdev(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        out.append(NAN if values is None else math.sqrt(variance_of(values)))
    return out


def bb_upper(x: Series, n: int, k: float) -> Series:
    return [m + k * s for m, s in zip(sma(x, n), stdev(x, n), strict=True)]


def bb_lower(x: Series, n: int, k: float) -> Series:
    return [m - k * s for m, s in zip(sma(x, n), stdev(x, n), strict=True)]


def bb_pctb(x: Series, n: int, k: float) -> Series:
    out = []
    for value, mean, deviation in zip(x, sma(x, n), stdev(x, n), strict=True):
        out.append(div(value - (mean - k * deviation), 2 * k * deviation))
    return out


def bb_width(x: Series, n: int, k: float) -> Series:
    return [div(2 * k * s, m) for m, s in zip(sma(x, n), stdev(x, n), strict=True)]


def keltner_upper(high: Series, low: Series, close: Series, n: int, k: float) -> Series:
    return [m + k * a for m, a in zip(ema(close, n), atr(high, low, close, n), strict=True)]


def keltner_lower(high: Series, low: Series, close: Series, n: int, k: float) -> Series:
    return [m - k * a for m, a in zip(ema(close, n), atr(high, low, close, n), strict=True)]


def highest(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        out.append(NAN if values is None else max(values))
    return out


def lowest(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        out.append(NAN if values is None else min(values))
    return out


# --------------------------------------------------------------------------------------------- trend


def directional(high: Series, low: Series, close: Series, n: int) -> tuple[Series, Series]:
    size = len(close)
    span = true_range(high, low, close)
    plus_dm, minus_dm, spans = [NAN] * size, [NAN] * size, [NAN] * size
    for i in range(1, size):
        up = high[i] - high[i - 1]
        down = low[i - 1] - low[i]
        if isnan(up) or isnan(down) or isnan(span[i]):
            continue
        plus_dm[i] = up if up > down and up > 0 else 0.0
        minus_dm[i] = down if down > up and down > 0 else 0.0
        spans[i] = span[i]
    smooth_plus, smooth_minus, smooth_span = rma(plus_dm, n), rma(minus_dm, n), rma(spans, n)
    plus, minus = [], []
    for p, m, s in zip(smooth_plus, smooth_minus, smooth_span, strict=True):
        if isnan(s) or isnan(p) or isnan(m):
            plus.append(NAN)
            minus.append(NAN)
        elif s == 0:
            plus.append(0.0)
            minus.append(0.0)
        else:
            plus.append(100 * p / s)
            minus.append(100 * m / s)
    return plus, minus


def plus_di(high: Series, low: Series, close: Series, n: int) -> Series:
    return directional(high, low, close, n)[0]


def minus_di(high: Series, low: Series, close: Series, n: int) -> Series:
    return directional(high, low, close, n)[1]


def adx(high: Series, low: Series, close: Series, n: int) -> Series:
    plus, minus = directional(high, low, close, n)
    dx = []
    for p, m in zip(plus, minus, strict=True):
        if isnan(p) or isnan(m):
            dx.append(NAN)
        else:
            dx.append(0.0 if p + m == 0 else 100 * abs(p - m) / (p + m))
    return rma(dx, n)


def linreg_slope(x: Series, n: int) -> Series:
    out = []
    centre = (n - 1) / 2
    denominator = sum((k - centre) ** 2 for k in range(n))
    for i in range(len(x)):
        values = window(x, i, n)
        if values is None:
            out.append(NAN)
        elif is_flat(values):
            out.append(0.0)
        else:
            mean = sum(values) / n
            out.append(sum((k - centre) * (v - mean) for k, v in enumerate(values)) / denominator)
    return out


def supertrend_dir(high: Series, low: Series, close: Series, n: int, k: float) -> Series:
    ranges = atr(high, low, close, n)
    out = [NAN] * len(close)
    direction = 0
    upper = lower = NAN
    for i in range(len(close)):
        middle = (high[i] + low[i]) / 2
        raw_upper, raw_lower = middle + k * ranges[i], middle - k * ranges[i]
        if isnan(raw_upper) or isnan(raw_lower) or isnan(close[i]):
            direction = 0
            continue
        if direction == 0:
            direction, upper, lower = 1, raw_upper, raw_lower
        else:
            previous = close[i - 1]
            lower = raw_lower if (raw_lower > lower or previous < lower) else lower
            upper = raw_upper if (raw_upper < upper or previous > upper) else upper
            if direction == 1 and close[i] < lower:
                direction = -1
            elif direction == -1 and close[i] > upper:
                direction = 1
        out[i] = float(direction)
    return out


# -------------------------------------------------------------------------------------------- volume


def obv(close: Series, volume: Series) -> Series:
    out = []
    total = 0.0
    for i in range(len(close)):
        if i > 0 and not any(isnan(v) for v in (close[i], close[i - 1], volume[i])):
            if close[i] > close[i - 1]:
                total += volume[i]
            elif close[i] < close[i - 1]:
                total -= volume[i]
        out.append(NAN if isnan(close[i]) or isnan(volume[i]) else total)
    return out


def volume_ratio(volume: Series, n: int) -> Series:
    return [div(v, m) for v, m in zip(volume, sma(volume, n), strict=True)]


# --------------------------------------------------------------------------------- rolling statistics


def rolling_sum(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        out.append(NAN if values is None else sum(values))
    return out


def zscore(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        if values is None or is_flat(values):
            out.append(NAN)
        else:
            out.append((x[i] - sum(values) / n) / math.sqrt(variance_of(values)))
    return out


def pct_rank(x: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        values = window(x, i, n)
        if values is None:
            out.append(NAN)
            continue
        earlier = values[:-1]
        below = sum(1 for v in earlier if v < x[i])
        equal = sum(1 for v in earlier if v == x[i])
        out.append(100 * (below + 0.5 * equal) / (n - 1))
    return out


def corr(x: Series, y: Series, n: int) -> Series:
    out = []
    for i in range(len(x)):
        xs, ys = window(x, i, n), window(y, i, n)
        if xs is None or ys is None or is_flat(xs) or is_flat(ys):
            out.append(NAN)
            continue
        mean_x, mean_y = sum(xs) / n, sum(ys) / n
        covariance = sum((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys, strict=True)) / n
        ratio = covariance / math.sqrt(variance_of(xs) * variance_of(ys))
        out.append(max(-1.0, min(1.0, ratio)))
    return out


def volatility(x: Series, n: int) -> Series:
    one_bar = returns(x, 1)
    out = []
    for i in range(len(x)):
        values = window(one_bar, i, n)
        out.append(NAN if values is None else math.sqrt(variance_of(values) * n / (n - 1) * 252))
    return out


# -------------------------------------------------------------------------------------------- events


def crossover(a: Series, b: Series) -> Flags:
    return [i > 0 and a[i] > b[i] and a[i - 1] <= b[i - 1] for i in range(len(a))]


def crossunder(a: Series, b: Series) -> Flags:
    return [i > 0 and a[i] < b[i] and a[i - 1] >= b[i - 1] for i in range(len(a))]


def rising(x: Series, n: int) -> Flags:
    return [i >= n and all(x[j] > x[j - 1] for j in range(i - n + 1, i + 1)) for i in range(len(x))]


def falling(x: Series, n: int) -> Flags:
    return [i >= n and all(x[j] < x[j - 1] for j in range(i - n + 1, i + 1)) for i in range(len(x))]


def bars_since(cond: Flags) -> Series:
    out = []
    last: int | None = None
    for i, flag in enumerate(cond):
        if flag:
            last = i
        out.append(NAN if last is None else float(i - last))
    return out


def any_in(cond: Flags, n: int) -> Flags:
    return [any(cond[max(0, i - n + 1) : i + 1]) for i in range(len(cond))]


def all_in(cond: Flags, n: int) -> Flags:
    return [i >= n - 1 and all(cond[i - n + 1 : i + 1]) for i in range(len(cond))]


# ---------------------------------------------------------------------------------------------- math


def _each(function: Callable[..., float]) -> Callable[..., Series]:
    return lambda *columns: [function(*row) for row in zip(*columns, strict=True)]


def _sqrt(value: float) -> float:
    return NAN if isnan(value) or value < 0 else math.sqrt(value)


def _log(value: float) -> float:
    return NAN if isnan(value) or value <= 0 else math.log(value)


def _exp(value: float) -> float:
    try:
        return math.exp(value)
    except OverflowError:
        return NAN


def _min(a: float, b: float) -> float:
    return NAN if isnan(a) or isnan(b) else min(a, b)


def _max(a: float, b: float) -> float:
    return NAN if isnan(a) or isnan(b) else max(a, b)


def _clip(value: float, lo: float, hi: float) -> float:
    return _min(_max(value, lo), hi)


# ------------------------------------------------------------------------------------------ calendar


def day_of_week(ts: list[int]) -> Series:
    return [float(datetime.fromtimestamp(stamp, tz=UTC).weekday()) for stamp in ts]


def day_of_month(ts: list[int]) -> Series:
    return [float(datetime.fromtimestamp(stamp, tz=UTC).day) for stamp in ts]


def month(ts: list[int]) -> Series:
    return [float(datetime.fromtimestamp(stamp, tz=UTC).month) for stamp in ts]


REFERENCES: dict[str, Callable[..., list[Any]]] = {
    "sma": sma,
    "ema": ema,
    "wma": wma,
    "rma": rma,
    "vwma": vwma,
    "roc": roc,
    "mom": change,
    "rsi": rsi,
    "macd": macd,
    "macd_signal": macd_signal,
    "macd_hist": macd_hist,
    "stoch_k": stoch_k,
    "stoch_d": stoch_d,
    "cci": cci,
    "willr": willr,
    "mfi": mfi,
    "atr": atr,
    "natr": natr,
    "true_range": true_range,
    "stdev": stdev,
    "bb_upper": bb_upper,
    "bb_lower": bb_lower,
    "bb_pctb": bb_pctb,
    "bb_width": bb_width,
    "keltner_upper": keltner_upper,
    "keltner_lower": keltner_lower,
    "donchian_high": highest,
    "donchian_low": lowest,
    "adx": adx,
    "plus_di": plus_di,
    "minus_di": minus_di,
    "linreg_slope": linreg_slope,
    "supertrend_dir": supertrend_dir,
    "obv": obv,
    "volume_ratio": volume_ratio,
    "highest": highest,
    "lowest": lowest,
    "rolling_sum": rolling_sum,
    "zscore": zscore,
    "pct_rank": pct_rank,
    "corr": corr,
    "returns": returns,
    "volatility": volatility,
    "lag": lag,
    "change": change,
    "crossover": crossover,
    "crossunder": crossunder,
    "rising": rising,
    "falling": falling,
    "bars_since": bars_since,
    "any_in": any_in,
    "all_in": all_in,
    "abs": _each(abs),
    "sqrt": _each(_sqrt),
    "log": _each(_log),
    "exp": _each(_exp),
    "min": _each(_min),
    "max": _each(_max),
    "clip": _each(_clip),
    "if": _each(lambda cond, a, b: a if cond else b),
    "nz": _each(lambda value, default: default if isnan(value) else value),
    "day_of_week": day_of_week,
    "day_of_month": day_of_month,
    "month": month,
}
