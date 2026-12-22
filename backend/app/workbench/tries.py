"""How often a strategy has been tried, whatever became of the reports.

A try is a backtest that ran to a result: a stored backtest of any version of the strategy, and every parameter
set of its searches, in a walk-forward analysis once per window. ``strategies.tries`` counts them and never
falls; every report notes the count before it. A fork is a strategy of its own and begins at zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.quant import Strategy, StrategyVersion
from app.quant import Luck, luck_among, luck_of_run

__all__ = ["Tries", "count_tries", "fork_note", "luck_of_search"]


@dataclass(frozen=True, slots=True)
class Tries:
    """The tries of a strategy up to one report."""

    #: Backtests of this report.
    own: int
    #: Tries before it; ``None`` when the report ran on a strategy that was not saved.
    earlier: int | None
    #: What the best of them would show by luck; ``None`` when the report has no Sharpe ratio to compare.
    luck: Luck | None
    #: Where a forked strategy was taken from, otherwise empty.
    origin: str = ""

    @property
    def total(self) -> int:
        return self.own + (self.earlier or 0)


async def count_tries(session: AsyncSession, strategy_id: int | None, own: int) -> int | None:
    """Add ``own`` tries to the strategy and return how many there were before.

    Belongs into the transaction that stores the report. ``None`` when the report has no strategy, or none any more.
    """
    if strategy_id is None:
        return None
    total = await session.scalar(
        update(Strategy)
        .where(Strategy.id == strategy_id)
        # A try does not edit the strategy, so its date of change stays.
        .values(tries=Strategy.tries + own, updated_at=Strategy.updated_at)
        .returning(Strategy.tries)
        .execution_options(synchronize_session=False)
    )
    return None if total is None else total - own


async def fork_note(session: AsyncSession, strategy_id: int | None) -> str:
    """The note that says where a forked strategy comes from; empty for one that is not a fork."""
    if strategy_id is None:
        return ""
    note = await session.scalar(
        select(StrategyVersion.note).where(
            StrategyVersion.strategy_id == strategy_id, StrategyVersion.version == 1, StrategyVersion.source == "fork"
        )
    )
    return note or ""


def luck_of_search(summary: Mapping[str, Any], trials: Sequence[Mapping[str, Any]], tries: int) -> Luck | None:
    """The yardstick stored with a search. One from before tries were counted has none: it is computed from the
    figures of its report, which do not tell the number of days."""
    if "luck" in summary:
        stored = summary["luck"]
        return None if stored is None else Luck(**stored)
    report = summary.get("walk_forward_report")
    if report is not None:
        return luck_of_run(report["metrics"], tries)
    if not trials or not trials[0].get("eligible"):
        return None
    ratios = [(trial.get("in_sample") or {}).get("sharpe") for trial in trials]
    best = ratios[0]
    return None if best is None else luck_among([ratio for ratio in ratios if ratio is not None], best, tries)
