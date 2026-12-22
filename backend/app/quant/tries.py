"""How good the best of many tries looks by luck alone.

Whoever tries often enough finds a rule that did well in the past, even among rules without any merit. The
yardstick is the Sharpe ratio expected from the best of ``tries`` independent strategies whose true Sharpe ratio
is zero (:func:`~app.quant.metrics.expected_max_sharpe`). It needs the variance of the Sharpe ratio across the
tries. A search measures it among its own parameter sets. A single run has nothing to measure: there the variance
that chance alone gives the Sharpe ratio of a worthless strategy over that many days is used, ``1 / (days - 1)``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from app.quant.metrics import (
    MIN_RATIO_RETURNS,
    SharpeMoments,
    expected_max_sharpe,
    psr_from_moments,
)

__all__ = ["Luck", "SearchEvidence", "luck_among", "luck_of_run"]

Spread = Literal["search", "sampling"]


@dataclass(frozen=True, slots=True)
class Luck:
    """An achieved Sharpe ratio beside the one the luckiest of that many worthless tries would show (both annual)."""

    #: Daily returns behind the ratio.
    days: int | None
    sharpe: float
    lucky_sharpe: float
    #: Where the variance across tries comes from: measured in the ``search``, or ``sampling`` error alone.
    spread: Spread

    def to_dict(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "sharpe": round(self.sharpe, 6),
            "lucky_sharpe": round(self.lucky_sharpe, 6),
            "spread": self.spread,
        }


def _sampling_variance(days: int) -> float:
    return 1.0 / (days - 1)


def luck_of_run(metrics: Mapping[str, Any], tries: int) -> Luck | None:
    """The yardstick for one run, from its ``metrics``; ``None`` when it has no Sharpe ratio."""
    sharpe = metrics.get("sharpe")
    days = int(metrics.get("bars") or 0) - 1
    if sharpe is None or days < MIN_RATIO_RETURNS:
        return None
    hurdle = expected_max_sharpe(tries, _sampling_variance(days))
    return Luck(days, float(sharpe), hurdle * math.sqrt(metrics["periods_per_year"]), "sampling")


def luck_among(sharpes: Sequence[float], best: float, tries: int) -> Luck | None:
    """The yardstick for the ``best`` of a search of which only the annual ``sharpes`` are known."""
    if len(sharpes) < 2:
        return None
    return Luck(None, best, expected_max_sharpe(tries, float(np.var(sharpes, ddof=1))), "search")


@dataclass(frozen=True, slots=True)
class SearchEvidence:
    """What a search has to say about its winner, whatever was tried before it."""

    #: Parameter sets that were backtested (invalid ones never ran).
    tries: int
    #: Of the winner's in-sample returns in excess of the risk-free rate; ``None`` without a winner or a ratio.
    moments: SharpeMoments | None = None
    periods_per_year: int = 252
    #: Variance of the per-bar Sharpe ratio across the parameter sets; ``None`` when fewer than two have one.
    variance: float | None = None

    @staticmethod
    def of(
        tries: int, moments: SharpeMoments | None, periods_per_year: int, sharpes: Sequence[float]
    ) -> SearchEvidence:
        variance = float(np.var(sharpes, ddof=1)) if len(sharpes) >= 2 else None
        return SearchEvidence(tries, moments, periods_per_year, variance)

    def _hurdle(self, moments: SharpeMoments, earlier: int) -> float:
        variance = _sampling_variance(moments.count) if self.variance is None else self.variance
        return expected_max_sharpe(self.tries + earlier, variance)

    def luck(self, earlier: int = 0) -> Luck | None:
        """The winner beside the best of all tries, ``earlier`` ones of the same strategy included."""
        if self.moments is None:
            return None
        annual = math.sqrt(self.periods_per_year)
        return Luck(
            self.moments.count,
            self.moments.sharpe * annual,
            self._hurdle(self.moments, earlier) * annual,
            "sampling" if self.variance is None else "search",
        )

    def deflated_sharpe(self, earlier: int = 0) -> float | None:
        """Probability that the winner's true Sharpe ratio is above what luck gives the best of all tries
        (Deflated Sharpe Ratio); ``None`` when there was only one try."""
        if self.moments is None or self.tries + earlier < 2:
            return None
        return psr_from_moments(self.moments, self._hurdle(self.moments, earlier))
