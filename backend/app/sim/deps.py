"""The long-lived collaborators every simulator service shares."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from app.core.config import Settings
from app.core.events import EventBus
from app.db.session import Database
from app.marketdata.api import MarketData
from app.sim.guard import Guard

__all__ = ["Notifier", "SimDeps"]

#: ``await notify(user_id, kind, title, body, account_id)``: tells an account owner about a margin call
#: and the like.
Notifier = Callable[[int, str, str, str, int], Awaitable[object]]


@dataclass(slots=True)
class SimDeps:
    #: Effective settings (with the administrator's run-time overrides when the application provides them).
    settings: Callable[[], Settings]
    db: Database
    market_data: MarketData
    bus: EventBus
    guard: Guard
    #: The wall clock; the live world's time. Tests replace it.
    clock: Callable[[], datetime]
    notify: Notifier | None = None
