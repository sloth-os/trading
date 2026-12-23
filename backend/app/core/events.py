"""In-process publish/subscribe used to feed Server-Sent Events.

Events are small notifications ("order 345 changed"); clients re-fetch the affected resources. Publishing never
blocks: a slow subscriber loses its oldest events, which the stream tells its reader (``missed``).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    data: dict[str, Any]
    #: Recipient. ``None`` means "everyone whose subscription filter accepts it".
    user_id: int | None = None


@dataclass(eq=False)
class Subscription:
    user_id: int
    queue: asyncio.Queue[Event]
    #: The cookie session it was opened with; ``None`` for an API token.
    session_id: int | None = None
    #: Extra predicate for broadcast events (``user_id is None``), e.g. quote interest.
    accepts_broadcast: Callable[[Event], bool] = field(default=lambda event: True)
    dropped: int = 0

    def offer(self, event: Event) -> None:
        if event.user_id is not None:
            if event.user_id != self.user_id:
                return
        elif not self.accepts_broadcast(event):
            return
        while True:
            try:
                self.queue.put_nowait(event)
                return
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    self.queue.get_nowait()
                    self.dropped += 1

    async def __aiter__(self) -> AsyncIterator[Event]:
        while True:
            try:
                event = await self.queue.get()
            except asyncio.QueueShutDown:
                return
            yield event


class EventBus:
    def __init__(self, max_queue: int = 500) -> None:
        self._max_queue = max_queue
        self._subs: set[Subscription] = set()
        self._closed = False

    def subscribe(
        self,
        user_id: int,
        accepts_broadcast: Callable[[Event], bool] | None = None,
        *,
        session_id: int | None = None,
    ) -> Subscription:
        sub = Subscription(user_id=user_id, session_id=session_id, queue=asyncio.Queue(self._max_queue))
        if accepts_broadcast is not None:
            sub.accepts_broadcast = accepts_broadcast
        if self._closed:
            sub.queue.shutdown()
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def close(self) -> None:
        """End every subscription once it has delivered what is queued; later events are dropped."""
        self._closed = True
        for sub in self._subs:
            sub.queue.shutdown()

    def end_user(self, user_id: int) -> int:
        """End a user's subscriptions at once, without what is still queued. Returns how many there were."""
        return self._end([sub for sub in self._subs if sub.user_id == user_id])

    def end_session(self, session_id: int) -> int:
        """Like :meth:`end_user`, for the subscriptions opened with one cookie session."""
        return self._end([sub for sub in self._subs if sub.session_id == session_id])

    def _end(self, ended: list[Subscription]) -> int:
        for sub in ended:
            self._subs.discard(sub)
            sub.queue.shutdown(immediate=True)
        return len(ended)

    def publish(self, event: Event) -> None:
        if self._closed:
            return
        for sub in tuple(self._subs):
            sub.offer(event)

    def emit(self, kind: str, /, user_id: int | None = None, **data: Any) -> None:
        self.publish(Event(kind=kind, data=data, user_id=user_id))

    def subscriber_count(self, user_id: int | None = None) -> int:
        if user_id is None:
            return len(self._subs)
        return sum(1 for sub in self._subs if sub.user_id == user_id)
