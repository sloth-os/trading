"""Whether a model can know a market period from its training.

A model that was trained on what was written about a period may remember it, and then its decisions there say
little about the next one. The protocols do not report how far the training data reaches, so the owner of a
provider enters the month. This module holds the only function that compares it with a period.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

__all__ = ["TrainingMark", "TrainingState", "parse_month", "training_mark"]

#: ``after``: the period begins after the training data ends. ``known``: it lies within the training data.
#: ``partly``: the training data ends within it. ``unknown``: nobody entered the month. ``generated``: the prices
#: were generated and are unknown to every model. ``untrained``: the built-in demo model follows fixed rules.
TrainingState = Literal["after", "known", "partly", "unknown", "generated", "untrained"]

_MONTH: Final = re.compile(r"^(20\d{2})-(0[1-9]|1[0-2])$")


@dataclass(frozen=True, slots=True)
class TrainingMark:
    state: TrainingState
    #: The month the decision rests on (``YYYY-MM``).
    until: str | None = None


def parse_month(text: str) -> tuple[int, int] | None:
    """Year and month of ``YYYY-MM``; ``None`` for anything else."""
    match = _MONTH.fullmatch(text)
    return None if match is None else (int(match.group(1)), int(match.group(2)))


def training_mark(
    first: date, last: date, *, until: str | None, generated: bool = False, demo: bool = False
) -> TrainingMark:
    """What the training of a model has to do with the days from ``first`` to ``last``, both included.

    ``until`` is the last month of the training data; the whole month counts as known.
    """
    if demo:
        return TrainingMark("untrained")
    if generated:
        return TrainingMark("generated")
    month = None if until is None else parse_month(until)
    if month is None:
        return TrainingMark("unknown")
    end = date(*month, calendar.monthrange(*month)[1])
    if first > end:
        return TrainingMark("after", until)
    return TrainingMark("known" if last <= end else "partly", until)
