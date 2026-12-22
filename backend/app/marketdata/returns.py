"""Total-return price series: what a holder earns when every dividend buys more shares."""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np

from app.marketdata.types import ActionData, BarData, FloatArray, date_to_epoch


def total_return_closes(bars: BarData, actions: Iterable[ActionData]) -> FloatArray:
    """The closes of ``bars`` with cash dividends reinvested at the close of their ex-date.

    The series starts at the first close and grows by ``(close[t] + dividend[t]) / close[t - 1]``. ``bars`` and
    ``actions`` are on the same split-adjusted basis; a dividend whose ex-date has no bar counts on the next
    bar, one on or before the first bar was earned earlier.
    """
    close = np.asarray(bars.close, dtype=np.float64)
    if len(close) == 0:
        return close
    paid = np.zeros(len(close), dtype=np.float64)
    for action in actions:
        if action.kind == "dividend" and action.symbol == bars.symbol and action.value > 0:
            position = int(np.searchsorted(bars.ts, date_to_epoch(action.ex_date), side="left"))
            if 0 < position < len(close):
                paid[position] += action.value
    growth = np.ones(len(close), dtype=np.float64)
    growth[1:] = (close[1:] + paid[1:]) / close[:-1]
    levels: FloatArray = close[0] * np.cumprod(growth)
    return levels
