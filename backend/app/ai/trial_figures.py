"""What the repetitions of an agent trial say together: medians, ranges and counts, nothing inferred from them."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from statistics import median
from typing import Any, Final

import numpy as np

from app.sim.snapshots import compute_metrics

__all__ = [
    "MIN_REPETITIONS",
    "TOKEN_KEYS",
    "RepetitionFigures",
    "Spread",
    "add_usage",
    "curve_figures",
    "median_curve",
    "spread",
    "total_tokens",
    "wins",
]

#: A median and a range say something about the spread from two repetitions on.
MIN_REPETITIONS: Final = 2
TOKEN_KEYS: Final = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")
#: Reasoning tokens are part of the output tokens.
_COUNTED: Final = TOKEN_KEYS[:4]


@dataclass(frozen=True, slots=True)
class RepetitionFigures:
    """One repetition. Fractions, not percentages; amounts in the currency of the account."""

    total_return: float
    #: Largest peak-to-trough decline as a non-positive fraction.
    max_drawdown: float
    #: Orders that were executed, at least in part, and all orders the agent placed.
    trades: int
    orders: int
    closed_trades: int
    #: Commissions, and the slippage by which the simulator moved the prices.
    costs: float
    #: Interest and borrow fees paid, less interest received.
    financing: float
    dividends: float
    end_equity: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Spread:
    median: float
    low: float
    high: float


def spread(values: Sequence[float]) -> Spread | None:
    """Median and range, or ``None`` for fewer than :data:`MIN_REPETITIONS` values."""
    if len(values) < MIN_REPETITIONS:
        return None
    return Spread(median=float(median(values)), low=float(min(values)), high=float(max(values)))


def median_curve(curves: Sequence[Sequence[float]]) -> list[float] | None:
    """The median of the curves on each day. It is no run of its own: it can change from one curve to another."""
    if len(curves) < MIN_REPETITIONS:
        return None
    return [round(float(value), 6) for value in np.median(np.asarray(curves, dtype=np.float64), axis=0)]


def wins(returns: Iterable[float], reference: float) -> int:
    """How many of ``returns`` are higher than ``reference``; an equal one is not."""
    return sum(1 for value in returns if value > reference)


def curve_figures(curve: Sequence[float], periods_per_year: int) -> tuple[float, float]:
    """Total return and largest decline of a value curve, from the simulator's own functions."""
    levels = np.asarray(curve, dtype=np.float64)
    returns = levels[1:] / levels[:-1] - 1.0
    metrics = compute_metrics(returns, years=len(returns) / periods_per_year, periods_per_year=periods_per_year)
    return metrics.total_return, metrics.max_drawdown


def total_tokens(usage: Mapping[str, Any]) -> int:
    """All tokens of a usage record, counted like the daily allowance does."""
    return sum(int(usage.get(key) or 0) for key in _COUNTED)


def add_usage(total: Mapping[str, Any], records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """``total`` with the tokens of ``records`` added. ``runs`` counts them, ``estimated`` says that the provider
    did not report the tokens of at least one."""
    out: dict[str, Any] = {key: int(total.get(key) or 0) for key in TOKEN_KEYS}
    out["runs"] = int(total.get("runs") or 0)
    out["estimated"] = bool(total.get("estimated"))
    for record in records:
        for key in TOKEN_KEYS:
            out[key] += int(record.get(key) or 0)
        out["runs"] += 1
        out["estimated"] = out["estimated"] or bool(record.get("estimated"))
    return out
