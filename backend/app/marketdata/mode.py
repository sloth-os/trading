"""Real or generated prices: the one place that decides it.

``live`` serves real prices, ``synthetic`` generated ones, ``hybrid`` real ones with generated stand-ins for what no
source has. ``auto`` stands for ``live`` or ``synthetic``, and :func:`decide` says for which: at the start, after the
sources were asked, when they answer later, and when an administrator asks for real prices.

The accounts come first. Whoever holds shares bought at a real price must never see them at an invented one, so an
installation with such accounts is ``live`` whether its sources answer or not; without an answer prices keep their last
value and orders wait. Accounts that traded at generated prices keep them until somebody decides otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "GENERATED",
    "MIXED",
    "MODE_AUTO",
    "MODE_HYBRID",
    "MODE_LIVE",
    "MODE_SYNTHETIC",
    "REAL",
    "Decision",
    "KindsInUse",
    "decide",
    "kind_of_mode",
]

MODE_AUTO: Final = "auto"
MODE_LIVE: Final = "live"
MODE_HYBRID: Final = "hybrid"
MODE_SYNTHETIC: Final = "synthetic"

#: Kinds of the prices of real symbols.
REAL: Final = "real"
GENERATED: Final = "generated"
MIXED: Final = "mixed"

_KIND_OF_MODE: Final = {MODE_LIVE: REAL, MODE_SYNTHETIC: GENERATED, MODE_HYBRID: MIXED}


@dataclass(frozen=True, slots=True)
class KindsInUse:
    """How many accounts trade at prices of each kind."""

    real: int = 0
    generated: int = 0


@dataclass(frozen=True, slots=True)
class Decision:
    mode: str
    reason: str


def kind_of_mode(mode: str) -> str:
    """The kind of the prices of real symbols in a decided mode."""
    return _KIND_OF_MODE[mode]


def decide(
    configured: str, in_use: KindsInUse, *, real_chosen: bool = False, answered: bool | None = None
) -> Decision | None:
    """The mode in effect, or ``None`` when it depends on the sources and they have not been asked.

    ``real_chosen``: an administrator has decided for real prices although accounts trade at generated ones.
    ``answered``: whether sources of quotes and of histories have answered; ``None`` before they were asked.
    """
    if configured != MODE_AUTO:
        return Decision(configured, "configured")
    if in_use.real:
        return Decision(MODE_LIVE, "accounts trade at real prices")
    if real_chosen:
        return Decision(MODE_LIVE, "an administrator has chosen real prices")
    if in_use.generated:
        return Decision(MODE_SYNTHETIC, "accounts trade at generated prices")
    if answered is None:
        return None
    return Decision(MODE_LIVE, "self-test passed") if answered else Decision(MODE_SYNTHETIC, "self-test failed")
