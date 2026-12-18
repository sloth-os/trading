"""Helpers for the quant engine tests: handcrafted bars on consecutive calendar days and small specs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import numpy as np

from app.marketdata.types import BarData, date_to_epoch
from app.quant.spec import BacktestConfig

DAY0 = date(2024, 1, 1)
#: Account settings without trading costs, so hand-computed numbers stay simple.
NO_COSTS: dict[str, Any] = {"slippage_bps": "0"}
WHOLE_SHARES: dict[str, Any] = {"slippage_bps": "0", "allow_fractional": False}

Row = tuple[float, float, float, float]


def day(n: int) -> date:
    return DAY0 + timedelta(days=n)


def stamp(n: int) -> int:
    return date_to_epoch(day(n))


def ohlc(symbol: str, rows: Sequence[Row], *, first_day: int = 0, skip: Sequence[int] = ()) -> BarData:
    """Bars from ``(open, high, low, close)`` rows on consecutive days; ``skip`` leaves days out."""
    days = [first_day + i for i in range(len(rows) + len(skip)) if first_day + i not in skip][: len(rows)]
    table = np.asarray(rows, dtype=np.float64)
    return BarData(
        symbol=symbol,
        ts=np.asarray([stamp(d) for d in days], dtype=np.int64),
        open=table[:, 0].copy(),
        high=table[:, 1].copy(),
        low=table[:, 2].copy(),
        close=table[:, 3].copy(),
        volume=np.full(len(rows), 1_000_000.0),
    )


def flat(symbol: str, closes: Sequence[float], *, first_day: int = 0, skip: Sequence[int] = ()) -> BarData:
    """Bars that open, trade and close at one price per day."""
    return ohlc(symbol, [(c, c, c, c) for c in closes], first_day=first_day, skip=skip)


def config(start: int = 0, **overrides: Any) -> BacktestConfig:
    values: dict[str, Any] = {
        "start": day(start),
        "initial_capital": "10000",
        "benchmark": None,
        "settings": dict(NO_COSTS),
    }
    values.update(overrides)
    return BacktestConfig(**values)


def signal_spec(**overrides: Any) -> dict[str, Any]:
    """A one-symbol signals strategy: enters on ``close`` strictly between 99 and 101, half of equity."""
    document: dict[str, Any] = {
        "name": "test",
        "universe": ["AAA"],
        "signals": {"long_entry": "close > 99 and close < 101"},
        "sizing": {"method": "percent_equity", "value": 0.5, "max_positions": 1},
    }
    document.update(overrides)
    return document
