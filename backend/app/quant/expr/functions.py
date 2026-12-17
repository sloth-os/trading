"""Causal NumPy implementations of the catalogue functions.

Calling convention: the price fields a function reads implicitly (``FunctionDef.fields``) come first, then
the arguments in catalogue order. Series are ``float64`` arrays of one length, conditions are boolean arrays,
window arguments are validated ``int`` values. Inputs are never modified.

Shared conventions
------------------
* The value at bar ``t`` depends only on bars ``<= t``, bit for bit: every primitive below is built from
  per-window or strictly forward computations, never from a statistic of the whole array.
* ``NaN`` during warm-up; a window that contains a ``NaN`` is ``NaN``. Recursive averages restart after a
  ``NaN``: they are undefined until ``n`` consecutive values exist again and are then re-seeded with their
  simple average.
* A division by zero yields ``NaN``.

Rolling windows in O(size)
--------------------------
The array is cut into blocks of ``n`` bars. A window of ``n`` bars covers the end of one block and the start
of the next, so a windowed sum (or maximum) is the combination of one running total towards the end of a
block and one running total from the start of the following block. Unlike differences of a global cumulative
sum, this adds up exactly the terms of each window, so accuracy does not degrade along the series.

For means, variances and regressions the terms are deviations from a reference value taken inside the
window (the last bar of the block the window starts in). Such statistics are shift-invariant, deviations are
small, and a window of identical values has exactly zero deviations: a flat series has a standard deviation
of exactly zero and a moving average exactly equal to the price.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Any, overload

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

from app.quant.expr.catalog import ANNUALIZATION_BARS
from app.quant.expr.ops import BoolArray, FloatArray, Numeric, Truth, Value, divide, finite_or_nan, truth

IntArray = NDArray[np.int64]

_SECONDS_PER_DAY = 86_400
# Per-window work of the O(size * n) functions is done in slices of about this many elements.
_CHUNK_ELEMENTS = 1 << 17
# Largest growth factor of the scaled sums inside one block of the exponential average.
_EWM_LOG_RANGE = math.log(1e100)


# --------------------------------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------------------------------


def _nans(size: int) -> FloatArray:
    return np.full(size, np.nan, dtype=np.float64)


def _window(n: int, minimum: int = 1) -> int:
    if n < minimum:
        raise ValueError(f"window must be at least {minimum}, got {n}")
    return n


def _blocks(x: FloatArray, n: int) -> FloatArray:
    """``x`` as rows of ``n`` bars; the last row is padded with zeros that no window ever reads."""
    padding = -x.shape[0] % n
    if padding:
        x = np.concatenate((x, np.zeros(padding, dtype=np.float64)))
    return x.reshape(-1, n)


def _fold_windows(own: FloatArray, prev: FloatArray, size: int, n: int, ufunc: np.ufunc = np.add) -> FloatArray:
    """Reduce the terms of every trailing ``n``-bar window with ``ufunc`` (``size - n + 1`` results).

    ``own`` and ``prev`` are block-shaped term arrays: a window that starts in block ``b`` takes its terms
    in block ``b`` from ``own`` and its terms in block ``b + 1`` from ``prev``. They are the same array
    unless the terms depend on a per-block reference (see :func:`_deviations`).
    """
    count = size - n + 1
    head = ufunc.accumulate(own[:, ::-1], axis=1)[:, ::-1].reshape(-1)[:count]
    tail = ufunc.accumulate(prev, axis=1).reshape(-1)[n - 1 : size]
    starts_block = np.arange(count) % n == 0
    result: FloatArray = np.where(starts_block, head, ufunc(head, tail))
    return result


def _fold_ramp(own: FloatArray, prev: FloatArray, size: int, n: int) -> FloatArray:
    """Like :func:`_fold_windows` for the weighted sum with weights ``1`` (oldest bar) to ``n`` (newest)."""
    count = size - n + 1
    place = np.arange(n, dtype=np.float64)
    offset = (np.arange(count) % n).astype(np.float64)
    head_plain = np.cumsum(own[:, ::-1], axis=1)[:, ::-1].reshape(-1)[:count]
    head_placed = np.cumsum((own * place)[:, ::-1], axis=1)[:, ::-1].reshape(-1)[:count]
    tail_plain = np.cumsum(prev, axis=1).reshape(-1)[n - 1 : size]
    tail_placed = np.cumsum(prev * place, axis=1).reshape(-1)[n - 1 : size]
    head = head_placed - (offset - 1.0) * head_plain
    tail = tail_placed + (n - offset + 1.0) * tail_plain
    result: FloatArray = np.where(offset == 0.0, head, head + tail)
    return result


def _deviations(x: FloatArray, n: int) -> tuple[FloatArray, FloatArray, FloatArray]:
    """Block-shaped deviations of ``x`` from per-window reference values.

    Returns ``(own, prev, reference)``: ``own`` and ``prev`` feed :func:`_fold_windows`, ``reference`` holds
    the value subtracted for each of the ``size - n + 1`` windows. The reference of a window is the last bar
    of the block it starts in, which every such window contains; a ``NaN`` there therefore makes exactly the
    windows ``NaN`` that contain it.
    """
    blocks = _blocks(x, n)
    last = blocks[:, -1]
    own = blocks - last[:, None]
    prev = blocks.copy()
    prev[1:] -= last[:-1, None]
    reference = np.repeat(last, n)[: x.shape[0] - n + 1]
    return own, prev, reference


def _moments(x: FloatArray, n: int) -> tuple[FloatArray, FloatArray, FloatArray]:
    """``(reference, mean - reference, population variance)`` of every trailing window (``n <= size``)."""
    size = x.shape[0]
    own, prev, reference = _deviations(x, n)
    mean_deviation = _fold_windows(own, prev, size, n) / n
    mean_square = _fold_windows(own * own, prev * prev, size, n) / n
    variance = np.maximum(mean_square - mean_deviation * mean_deviation, 0.0)
    return reference, mean_deviation, variance


def _window_chunks(x: FloatArray, n: int) -> Iterator[tuple[int, FloatArray]]:
    """Slices of the ``(size - n + 1, n)`` window matrix with the index of their first window."""
    windows = sliding_window_view(x, n)
    step = max(1, _CHUNK_ELEMENTS // n)
    for start in range(0, windows.shape[0], step):
        yield start, windows[start : start + step]


def _valid_runs(x: FloatArray) -> list[tuple[int, int]]:
    """Maximal ``[start, stop)`` stretches of ``x`` without ``NaN``."""
    valid = ~np.isnan(x)
    if valid.all():
        return [(0, x.shape[0])] if x.shape[0] else []
    padded = np.concatenate(([False], valid, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1]).tolist()
    return list(zip(edges[::2], edges[1::2], strict=True))


def _ewm(x: FloatArray, n: int, alpha: float) -> FloatArray:
    """The recursive average ``y[t] = y[t-1] + alpha * (x[t] - y[t-1])``, seeded per ``NaN``-free run.

    The recursion is evaluated in closed form, ``y[k] = d**k * (seed + alpha * sum(x[j] * d**-j))`` with
    ``d = 1 - alpha``, as a running sum over stretches short enough for ``d**-j`` to stay in range. The
    running sum only moves forward, so the result is causal bit for bit, and for non-negative inputs (true
    range, gains, losses) no term cancels: the average decays towards zero without ever turning negative.
    """
    size = x.shape[0]
    out = _nans(size)
    if n > size:
        return out
    decay = 1.0 - alpha
    stretch = size if decay <= 0.0 else max(1, int(_EWM_LOG_RANGE / -math.log(decay)))
    growth = np.power(decay, -np.arange(1.0, min(stretch, size) + 1.0)) if decay > 0.0 else None
    for start, stop in _valid_runs(x):
        if stop - start < n:
            continue
        seeded = start + n - 1
        level = float(np.add.reduce(x[start : seeded + 1]) / n)
        out[seeded] = level
        position = seeded + 1
        if growth is None:
            out[position:stop] = x[position:stop]
            continue
        while position < stop:
            segment = x[position : min(position + stretch, stop)]
            scale = growth[: segment.shape[0]]
            values = (level + alpha * np.cumsum(segment * scale)) / scale
            out[position : position + segment.shape[0]] = values
            level = float(values[-1])
            position += segment.shape[0]
    return out


def _difference(x: FloatArray) -> FloatArray:
    """``x[t] - x[t-1]``, ``NaN`` on the first bar."""
    out = _nans(x.shape[0])
    out[1:] = x[1:] - x[:-1]
    return out


def _ratio_or_zero(a: FloatArray, b: FloatArray) -> FloatArray:
    """``a / b``, and 0 where ``b`` is zero (no movement means no direction rather than an undefined one)."""
    with np.errstate(all="ignore"):
        quotient = np.true_divide(a, b)
    result: FloatArray = np.where(b == 0.0, 0.0, quotient)
    return result


def _trailing_count(flags: BoolArray, n: int) -> IntArray:
    """How many of the last ``n`` bars (fewer at the start of the array) are true."""
    totals = np.concatenate(([0], np.cumsum(flags, dtype=np.int64)))
    index = np.arange(flags.shape[0])
    count: IntArray = totals[index + 1] - totals[np.maximum(index + 1 - n, 0)]
    return count


def _array(value: Numeric) -> FloatArray:
    return np.asarray(value, dtype=np.float64)


# --------------------------------------------------------------------------------------------------
# Averages
# --------------------------------------------------------------------------------------------------


def sma(x: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n) <= size:
        own, prev, reference = _deviations(x, n)
        out[n - 1 :] = reference + _fold_windows(own, prev, size, n) / n
    return out


def ema(x: FloatArray, n: int) -> FloatArray:
    return _ewm(x, _window(n), 2.0 / (n + 1.0))


def rma(x: FloatArray, n: int) -> FloatArray:
    return _ewm(x, _window(n), 1.0 / n)


def wma(x: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n) <= size:
        own, prev, reference = _deviations(x, n)
        out[n - 1 :] = reference + _fold_ramp(own, prev, size, n) / (n * (n + 1) / 2.0)
    return out


def vwma(volume: FloatArray, x: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n) <= size:
        own, prev, reference = _deviations(x, n)
        weights = _blocks(volume, n)
        weighted = _fold_windows(own * weights, prev * weights, size, n)
        out[n - 1 :] = reference + _array(divide(weighted, _fold_windows(weights, weights, size, n)))
    return out


# --------------------------------------------------------------------------------------------------
# Shifts and differences
# --------------------------------------------------------------------------------------------------


@overload
def lag(x: FloatArray, n: int) -> FloatArray: ...
@overload
def lag(x: BoolArray, n: int) -> BoolArray: ...
def lag(x: FloatArray | BoolArray, n: int) -> FloatArray | BoolArray:
    """The value ``n`` bars ago; ``NaN`` (``False`` for a condition) during the first ``n`` bars."""
    _window(n, 0)
    size = x.shape[0]
    out: FloatArray | BoolArray = np.zeros(size, dtype=np.bool_) if x.dtype == np.bool_ else _nans(size)
    if n < size:
        out[n:] = x[: size - n]
    return out


def change(x: FloatArray, n: int) -> FloatArray:
    return x - lag(x, _window(n))


def returns(x: FloatArray, n: int) -> FloatArray:
    return _array(divide(x, lag(x, _window(n)))) - 1.0


def roc(x: FloatArray, n: int) -> FloatArray:
    return 100.0 * returns(x, n)


# --------------------------------------------------------------------------------------------------
# Momentum
# --------------------------------------------------------------------------------------------------


def rsi(x: FloatArray, n: int) -> FloatArray:
    delta = _difference(x)
    gain = rma(np.maximum(delta, 0.0), n)
    loss = rma(np.maximum(-delta, 0.0), n)
    return 100.0 * _array(divide(gain, gain + loss))


def macd(x: FloatArray, fast: int, slow: int) -> FloatArray:
    return ema(x, fast) - ema(x, slow)


def macd_signal(x: FloatArray, fast: int, slow: int, signal: int) -> FloatArray:
    return ema(macd(x, fast, slow), signal)


def macd_hist(x: FloatArray, fast: int, slow: int, signal: int) -> FloatArray:
    line = macd(x, fast, slow)
    return line - ema(line, signal)


def stoch_k(high: FloatArray, low: FloatArray, close: FloatArray, n: int, smooth: int) -> FloatArray:
    bottom = lowest(low, n)
    raw = 100.0 * _array(divide(close - bottom, highest(high, n) - bottom))
    return sma(raw, smooth)


def stoch_d(high: FloatArray, low: FloatArray, close: FloatArray, n: int, smooth: int, d: int) -> FloatArray:
    return sma(stoch_k(high, low, close, n, smooth), d)


def cci(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    typical = (high + low + close) / 3.0
    out = _nans(typical.shape[0])
    if _window(n) > typical.shape[0]:
        return out
    for start, windows in _window_chunks(typical, n):
        # Deviations from the current bar: the numerator is then minus their mean, exactly 0 when flat.
        deviation = windows - windows[:, -1:]
        mean = deviation.mean(axis=1)
        spread = np.abs(deviation - mean[:, None]).mean(axis=1)
        out[n - 1 + start : n - 1 + start + windows.shape[0]] = divide(-mean, 0.015 * spread)
    return out


def willr(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    top = highest(high, n)
    return -100.0 * _array(divide(top - close, top - lowest(low, n)))


def mfi(high: FloatArray, low: FloatArray, close: FloatArray, volume: FloatArray, n: int) -> FloatArray:
    typical = (high + low + close) / 3.0
    flow = typical * volume
    delta = _difference(typical)
    undefined = np.isnan(delta) | np.isnan(flow)
    inflow = np.where(undefined, np.nan, np.where(delta > 0.0, flow, 0.0))
    outflow = np.where(undefined, np.nan, np.where(delta < 0.0, flow, 0.0))
    positive = rolling_sum(inflow, n)
    return 100.0 * _array(divide(positive, positive + rolling_sum(outflow, n)))


# --------------------------------------------------------------------------------------------------
# Volatility and bands
# --------------------------------------------------------------------------------------------------


def true_range(high: FloatArray, low: FloatArray, close: FloatArray) -> FloatArray:
    out: FloatArray = high - low
    if out.shape[0] > 1:
        previous = close[:-1]
        gap = np.maximum(np.abs(high[1:] - previous), np.abs(low[1:] - previous))
        out[1:] = np.maximum(out[1:], gap)
    return out


def atr(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    return rma(true_range(high, low, close), n)


def natr(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    return 100.0 * _array(divide(atr(high, low, close, n), close))


def stdev(x: FloatArray, n: int) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n) <= x.shape[0]:
        out[n - 1 :] = np.sqrt(_moments(x, n)[2])
    return out


def _bands(x: FloatArray, n: int, k: float) -> tuple[FloatArray, FloatArray, FloatArray, FloatArray]:
    """``(reference, mean - reference, k * stdev, x - reference)`` for the windows ending at ``n - 1`` …"""
    reference, mean_deviation, variance = _moments(x, n)
    return reference, mean_deviation, k * np.sqrt(variance), x[n - 1 :] - reference


def bb_upper(x: FloatArray, n: int, k: float) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n) <= x.shape[0]:
        reference, mean_deviation, reach, _ = _bands(x, n, k)
        out[n - 1 :] = reference + mean_deviation + reach
    return out


def bb_lower(x: FloatArray, n: int, k: float) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n) <= x.shape[0]:
        reference, mean_deviation, reach, _ = _bands(x, n, k)
        out[n - 1 :] = reference + mean_deviation - reach
    return out


def bb_pctb(x: FloatArray, n: int, k: float) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n) <= x.shape[0]:
        _, mean_deviation, reach, deviation = _bands(x, n, k)
        out[n - 1 :] = divide(deviation - mean_deviation + reach, 2.0 * reach)
    return out


def bb_width(x: FloatArray, n: int, k: float) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n) <= x.shape[0]:
        reference, mean_deviation, reach, _ = _bands(x, n, k)
        out[n - 1 :] = divide(2.0 * reach, reference + mean_deviation)
    return out


def keltner_upper(high: FloatArray, low: FloatArray, close: FloatArray, n: int, k: float) -> FloatArray:
    return ema(close, n) + k * atr(high, low, close, n)


def keltner_lower(high: FloatArray, low: FloatArray, close: FloatArray, n: int, k: float) -> FloatArray:
    return ema(close, n) - k * atr(high, low, close, n)


def donchian_high(high: FloatArray, n: int) -> FloatArray:
    return highest(high, n)


def donchian_low(low: FloatArray, n: int) -> FloatArray:
    return lowest(low, n)


# --------------------------------------------------------------------------------------------------
# Trend
# --------------------------------------------------------------------------------------------------


def _directional(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> tuple[FloatArray, FloatArray]:
    """Wilder's +DI and -DI. A bar counts only when it and the bar before it are complete."""
    _window(n)
    up = _difference(high)
    down = -_difference(low)
    span = true_range(high, low, close)
    undefined = np.isnan(up) | np.isnan(down) | np.isnan(span)
    plus = np.where(undefined, np.nan, np.where((up > down) & (up > 0.0), up, 0.0))
    minus = np.where(undefined, np.nan, np.where((down > up) & (down > 0.0), down, 0.0))
    smoothed_span = rma(np.where(undefined, np.nan, span), n)
    return (
        100.0 * _ratio_or_zero(rma(plus, n), smoothed_span),
        100.0 * _ratio_or_zero(rma(minus, n), smoothed_span),
    )


def plus_di(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    return _directional(high, low, close, n)[0]


def minus_di(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    return _directional(high, low, close, n)[1]


def adx(high: FloatArray, low: FloatArray, close: FloatArray, n: int) -> FloatArray:
    plus, minus = _directional(high, low, close, n)
    return rma(100.0 * _ratio_or_zero(np.abs(plus - minus), plus + minus), n)


def linreg_slope(x: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n, 2) <= size:
        own, prev, _ = _deviations(x, n)
        centred = _fold_ramp(own, prev, size, n) - (n + 1) / 2.0 * _fold_windows(own, prev, size, n)
        out[n - 1 :] = centred / (n * (n * n - 1) / 12.0)
    return out


def supertrend_dir(high: FloatArray, low: FloatArray, close: FloatArray, n: int, k: float) -> FloatArray:
    """1 while the close holds above the trailing lower band, -1 while it holds below the upper band.

    The bands are ``hl2 ± k * atr(n)``; the lower band only ratchets up and the upper band only down while
    the previous close stays on their side. The first defined bar starts in an uptrend; an undefined bar
    resets the state.
    """
    size = close.shape[0]
    out = _nans(size)
    reach = k * atr(high, low, close, n)
    middle = (high + low) / 2.0
    uppers: list[float] = (middle + reach).tolist()
    lowers: list[float] = (middle - reach).tolist()
    closes: list[float] = close.tolist()
    directions: list[float] = [math.nan] * size
    direction = 0.0
    upper = lower = previous = math.nan
    for index in range(size):
        raw_upper, raw_lower, price = uppers[index], lowers[index], closes[index]
        if raw_upper != raw_upper or raw_lower != raw_lower or price != price:
            direction = 0.0
            continue
        if direction == 0.0:
            direction, upper, lower = 1.0, raw_upper, raw_lower
        else:
            if raw_lower > lower or previous < lower:
                lower = raw_lower
            if raw_upper < upper or previous > upper:
                upper = raw_upper
            if direction > 0.0 and price < lower:
                direction = -1.0
            elif direction < 0.0 and price > upper:
                direction = 1.0
        previous = price
        directions[index] = direction
    out[:] = directions
    return out


# --------------------------------------------------------------------------------------------------
# Volume
# --------------------------------------------------------------------------------------------------


def obv(close: FloatArray, volume: FloatArray) -> FloatArray:
    """Running total of signed volume from 0; a bar without a comparable previous close adds nothing."""
    size = close.shape[0]
    out = np.zeros(size, dtype=np.float64)
    if size > 1:
        signed = np.sign(close[1:] - close[:-1]) * volume[1:]
        out[1:] = np.cumsum(np.where(np.isnan(signed), 0.0, signed))
    out[np.isnan(close) | np.isnan(volume)] = np.nan
    return out


def volume_ratio(volume: FloatArray, n: int) -> FloatArray:
    return _array(divide(volume, sma(volume, n)))


# --------------------------------------------------------------------------------------------------
# Rolling statistics
# --------------------------------------------------------------------------------------------------


def _rolling(x: FloatArray, n: int, ufunc: np.ufunc) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n) <= size:
        blocks = _blocks(x, n)
        out[n - 1 :] = _fold_windows(blocks, blocks, size, n, ufunc)
    return out


def highest(x: FloatArray, n: int) -> FloatArray:
    return _rolling(x, n, np.maximum)


def lowest(x: FloatArray, n: int) -> FloatArray:
    return _rolling(x, n, np.minimum)


def rolling_sum(x: FloatArray, n: int) -> FloatArray:
    return _rolling(x, n, np.add)


def zscore(x: FloatArray, n: int) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n, 2) <= x.shape[0]:
        reference, mean_deviation, variance = _moments(x, n)
        out[n - 1 :] = divide(x[n - 1 :] - reference - mean_deviation, np.sqrt(variance))
    return out


def pct_rank(x: FloatArray, n: int) -> FloatArray:
    out = _nans(x.shape[0])
    if _window(n, 2) > x.shape[0]:
        return out
    for start, windows in _window_chunks(x, n):
        current = windows[:, -1:]
        earlier = windows[:, :-1]
        below = (earlier < current).sum(axis=1)
        equal = (earlier == current).sum(axis=1)
        rank = 100.0 * (below + 0.5 * equal) / (n - 1)
        rank[np.isnan(windows).any(axis=1)] = np.nan
        out[n - 1 + start : n - 1 + start + windows.shape[0]] = rank
    return out


def corr(x: FloatArray, y: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n, 2) > size:
        return out
    own_x, prev_x, _ = _deviations(x, n)
    own_y, prev_y, _ = _deviations(y, n)
    mean_x = _fold_windows(own_x, prev_x, size, n) / n
    mean_y = _fold_windows(own_y, prev_y, size, n) / n
    var_x = np.maximum(_fold_windows(own_x * own_x, prev_x * prev_x, size, n) / n - mean_x * mean_x, 0.0)
    var_y = np.maximum(_fold_windows(own_y * own_y, prev_y * prev_y, size, n) / n - mean_y * mean_y, 0.0)
    covariance = _fold_windows(own_x * own_y, prev_x * prev_y, size, n) / n - mean_x * mean_y
    ratio = _array(divide(covariance, np.sqrt(var_x) * np.sqrt(var_y)))
    out[n - 1 :] = np.clip(ratio, -1.0, 1.0)
    return out


def volatility(x: FloatArray, n: int) -> FloatArray:
    size = x.shape[0]
    out = _nans(size)
    if _window(n, 2) <= size:
        variance = _moments(returns(x, 1), n)[2]
        out[n - 1 :] = np.sqrt(variance * (n / (n - 1.0)) * ANNUALIZATION_BARS)
    return out


# --------------------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------------------


def crossover(a: FloatArray, b: FloatArray) -> BoolArray:
    out = np.zeros(a.shape[0], dtype=np.bool_)
    with np.errstate(invalid="ignore"):
        out[1:] = (a[1:] > b[1:]) & (a[:-1] <= b[:-1])
    return out


def crossunder(a: FloatArray, b: FloatArray) -> BoolArray:
    out = np.zeros(a.shape[0], dtype=np.bool_)
    with np.errstate(invalid="ignore"):
        out[1:] = (a[1:] < b[1:]) & (a[:-1] >= b[:-1])
    return out


def rising(x: FloatArray, n: int) -> BoolArray:
    steps = np.zeros(x.shape[0], dtype=np.bool_)
    with np.errstate(invalid="ignore"):
        steps[1:] = x[1:] > x[:-1]
    return all_in(steps, n)


def falling(x: FloatArray, n: int) -> BoolArray:
    steps = np.zeros(x.shape[0], dtype=np.bool_)
    with np.errstate(invalid="ignore"):
        steps[1:] = x[1:] < x[:-1]
    return all_in(steps, n)


def bars_since(cond: BoolArray) -> FloatArray:
    index = np.arange(cond.shape[0])
    latest = np.maximum.accumulate(np.where(cond, index, -1))
    result: FloatArray = np.where(latest >= 0, (index - latest).astype(np.float64), np.nan)
    return result


def any_in(cond: BoolArray, n: int) -> BoolArray:
    """True when ``cond`` held within the last ``n`` bars; early bars look at the bars that exist."""
    result: BoolArray = _trailing_count(cond, _window(n)) > 0
    return result


def all_in(cond: BoolArray, n: int) -> BoolArray:
    """True when ``cond`` held on each of the last ``n`` bars; false until ``n`` bars exist."""
    result: BoolArray = _trailing_count(cond, _window(n)) == n
    return result


# --------------------------------------------------------------------------------------------------
# Math (bar by bar; numbers in, number out)
# --------------------------------------------------------------------------------------------------


def absolute(x: Numeric) -> Numeric:
    return finite_or_nan(np.abs(x))


def sqrt(x: Numeric) -> Numeric:
    with np.errstate(invalid="ignore"):
        return finite_or_nan(np.sqrt(x))


def log(x: Numeric) -> Numeric:
    with np.errstate(all="ignore"):
        return finite_or_nan(np.where(np.greater(x, 0.0), np.log(x), np.nan))


def exp(x: Numeric) -> Numeric:
    with np.errstate(over="ignore"):
        return finite_or_nan(np.exp(x))


def minimum(a: Numeric, b: Numeric) -> Numeric:
    return finite_or_nan(np.minimum(a, b))


def maximum(a: Numeric, b: Numeric) -> Numeric:
    return finite_or_nan(np.maximum(a, b))


def clip(x: Numeric, lo: Numeric, hi: Numeric) -> Numeric:
    return finite_or_nan(np.minimum(np.maximum(x, lo), hi))


def if_else(cond: Truth, a: Value, b: Value) -> Value:
    chosen = np.where(cond, a, b)
    return truth(chosen) if chosen.dtype == np.bool_ else finite_or_nan(chosen)


def nz(x: Numeric, default: Numeric = 0.0) -> Numeric:
    return finite_or_nan(np.where(np.isnan(x), default, x))


# --------------------------------------------------------------------------------------------------
# Calendar (bar timestamps are epoch seconds, UTC)
# --------------------------------------------------------------------------------------------------


def day_of_week(ts: IntArray) -> FloatArray:
    days = np.floor_divide(ts, _SECONDS_PER_DAY)
    weekday: FloatArray = ((days + 3) % 7).astype(np.float64)  # 1970-01-01 was a Thursday
    return weekday


def day_of_month(ts: IntArray) -> FloatArray:
    days = ts.astype("datetime64[s]").astype("datetime64[D]")
    first = days.astype("datetime64[M]").astype("datetime64[D]")
    day: FloatArray = ((days - first).astype(np.int64) + 1).astype(np.float64)
    return day


def month(ts: IntArray) -> FloatArray:
    months = ts.astype("datetime64[s]").astype("datetime64[M]").astype(np.int64)
    result: FloatArray = (months % 12 + 1).astype(np.float64)
    return result


#: Catalogue name → implementation.
IMPLEMENTATIONS: Mapping[str, Callable[..., Any]] = MappingProxyType(
    {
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
        "donchian_high": donchian_high,
        "donchian_low": donchian_low,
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
        "abs": absolute,
        "sqrt": sqrt,
        "log": log,
        "exp": exp,
        "min": minimum,
        "max": maximum,
        "clip": clip,
        "if": if_else,
        "nz": nz,
        "day_of_week": day_of_week,
        "day_of_month": day_of_month,
        "month": month,
    }
)
