"""On whose behalf the current task works, for shared resources that treat users fairly."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Final

__all__ = ["caller_id_var"]

#: The user of the request or job being handled; ``None`` for the platform's own work. Tasks inherit the
#: value of the task that starts them. It decides about turns, never about access.
caller_id_var: Final[ContextVar[int | None]] = ContextVar("caller_id", default=None)
