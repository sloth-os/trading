"""What a competition allows on its accounts, and when.

:func:`refusal` is the one place that decides whether an order may be placed on a competition account. Every
order passes through :class:`app.sim.orders.OrderService`, whoever submits it (the member, a bot, an agent, an
approved proposal, an API token), and that service asks here. Orders are accepted from the start of the
competition until its end by the clock of its world, whatever the background tasks have got to.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import ensure_utc
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition
from app.engine.types import RejectReason
from app.marketdata.symbols import is_synthetic_symbol
from app.sim.worlds import WorldView

__all__ = [
    "CompetitionRules",
    "automation_allowed",
    "ended_live_accounts",
    "has_ended",
    "has_started",
    "refusal",
]

#: Sources of orders that count as bots: strategy bots and scripts that trade through an API token.
_BOT_SOURCES: Final = frozenset({"bot", "api"})
_AGENT_SOURCE: Final = "agent"


@dataclass(frozen=True, slots=True)
class CompetitionRules:
    """The document in ``competitions.rules``."""

    #: Trading rules of every account (see :class:`app.engine.types.AccountSettings`).
    settings: Mapping[str, Any]
    #: The only symbols that may be traded; ``None`` = every symbol of the market, except generated instruments
    #: outside a generated market of the competition's own.
    symbols: tuple[str, ...] | None = None
    #: Strategy bots and orders sent with an API token.
    allow_bots: bool = True
    allow_agents: bool = True
    #: Whether one can join after the start.
    late_join: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "settings": dict(self.settings),
            "symbols": None if self.symbols is None else list(self.symbols),
            "allow_bots": self.allow_bots,
            "allow_agents": self.allow_agents,
            "late_join": self.late_join,
        }

    @classmethod
    def of(cls, competition: Competition) -> CompetitionRules:
        rules = competition.rules
        symbols: Sequence[str] | None = rules["symbols"]
        return cls(
            settings=rules["settings"],
            symbols=None if symbols is None else tuple(symbols),
            allow_bots=rules["allow_bots"],
            allow_agents=rules["allow_agents"],
            late_join=rules["late_join"],
        )


def has_started(competition: Competition, view: WorldView) -> bool:
    """Live: from ``start_at`` on. Replay: once the clock has moved past the session before the first one."""
    if view.is_live:
        return competition.start_at is not None and view.now >= competition.start_at
    return view.last_session is not None and view.start is not None and view.last_session > view.start


def has_ended(competition: Competition, view: WorldView) -> bool:
    if competition.status == "finished":
        return True
    if view.is_live:
        return competition.end_at is not None and view.now >= competition.end_at
    return view.finished


def automation_allowed(competition: Competition, source: str) -> bool:
    """Whether orders of ``source`` (also the kind of an automation claim) are within the rules."""
    rules = CompetitionRules.of(competition)
    if source in _BOT_SOURCES:
        return rules.allow_bots
    return rules.allow_agents if source == _AGENT_SOURCE else True


def refusal(competition: Competition, view: WorldView, *, symbol: str, source: str) -> RejectReason | None:
    """Why an order of ``source`` for ``symbol`` is not accepted at ``view.now``, or ``None``."""
    if has_ended(competition, view):
        return RejectReason.COMPETITION_ENDED
    if not has_started(competition, view):
        return RejectReason.COMPETITION_NOT_STARTED
    if not automation_allowed(competition, source):
        return RejectReason.COMPETITION_AUTOMATION
    symbols = CompetitionRules.of(competition).symbols
    if symbols is None:
        # Outside a market with a secret seed, generated prices follow from the configuration of the server:
        # somebody may know the coming ones. They are traded only where the organizer lists them.
        listed = view.market_seed is not None or not is_synthetic_symbol(symbol)
    else:
        listed = symbol in symbols
    return None if listed else RejectReason.COMPETITION_SYMBOL


async def ended_live_accounts(session: AsyncSession, now: datetime) -> dict[int, datetime]:
    """Accounts of live competitions that have ended but are not settled yet, with the end. Their books stand
    still: nothing that happens in the market after the end may touch them."""
    rows = await session.execute(
        select(Account.id, Competition.end_at)
        .join(Competition, Competition.id == Account.competition_id)
        .where(Account.world_id == LIVE_WORLD_ID, Account.status == "active", Competition.end_at <= now)
    )
    return {account_id: ensure_utc(end_at) for account_id, end_at in rows if end_at is not None}
