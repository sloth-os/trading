"""Work that must be finished once it has begun, whatever happens to the task that asked for it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

__all__ = ["uninterrupted"]

log = logging.getLogger(__name__)


async def uninterrupted[T](work: Coroutine[Any, Any, T]) -> T:
    """Run ``work`` to its end and return its result.

    A cancellation of the calling task (a closed connection, a stop request, shutdown) does not reach
    ``work``: it is delivered to the caller afterwards. For short bookkeeping only, such as storing how
    something ended: the caller cannot be interrupted while it runs.
    """
    task = asyncio.ensure_future(work)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled is None:
        return task.result()
    if not task.cancelled() and (failure := task.exception()) is not None:
        log.error("bookkeeping failed while its caller was being cancelled", exc_info=failure)
    raise cancelled
