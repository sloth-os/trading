"""One log line for every refused request: a credential that is not valid, 403 and 429.

A line names the route as the application declares it, never the address that was asked for, and nothing the caller
sent: no token, cookie, query string or typed name. Who tries passwords, and from where, is in the audit log.
"""

from __future__ import annotations

import logging
import time
from typing import Final

from fastapi import Request

__all__ = ["LINES_PER_MINUTE", "RefusalLog"]

log = logging.getLogger("app.api.refused")

#: Beyond this a minute only counts, so that nobody can fill the disk.
LINES_PER_MINUTE: Final = 60


class RefusalLog:
    def __init__(self) -> None:
        self._minute = -1
        self._refusals = 0

    def note(self, request: Request, status_code: int, code: str) -> None:
        # Without any credential 401 only says "sign in first": every page asks that once.
        if status_code not in (401, 403, 429) or code == "not_authenticated":
            return
        minute = int(time.monotonic() // 60)
        if minute != self._minute:
            if (unlisted := self._refusals - LINES_PER_MINUTE) > 0:
                log.warning("%d more refused requests in one minute were not listed", unlisted)
            self._minute, self._refusals = minute, 0
        self._refusals += 1
        if self._refusals > LINES_PER_MINUTE:
            return
        route = getattr(request.scope.get("route"), "path", "-")
        principal = getattr(request.state, "principal", None)
        user = "-" if principal is None else principal.user.id
        log.info("refused %s %s: %d %s, user %s", request.method, route, status_code, code, user)
