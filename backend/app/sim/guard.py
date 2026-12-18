"""In-process locks that serialize simulator mutations.

Three kinds of lock exist, always taken in this order:

``step(world_id)``
    held for a whole replay step, including the settling phase in which automations run, so two steps
    of one world never overlap;
``clock(world_id)``
    held while a replay step processes accounts and moves the cursor, and by every account mutation in
    a replay world, so an order is never accepted "between" two sessions;
``account(account_id)``
    the account guard: one mutation of an account at a time. The holder runs ONE short write
    transaction (load, engine call, persist), commits, and publishes events afterwards.

The live world has a wall clock, so its account mutations take only the account guard.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Hashable
from dataclasses import dataclass, field

from app.db.models.sim import LIVE_WORLD_ID

__all__ = ["Guard", "KeyedLocks"]


@dataclass(slots=True)
class _Entry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class KeyedLocks:
    """One ``asyncio.Lock`` per key, created on demand and dropped when nobody uses it."""

    def __init__(self) -> None:
        self._entries: dict[Hashable, _Entry] = {}

    @contextlib.asynccontextmanager
    async def hold(self, key: Hashable) -> AsyncIterator[None]:
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _Entry()
        entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            entry.users -= 1
            if entry.users == 0 and self._entries.get(key) is entry:
                del self._entries[key]

    def locked(self, key: Hashable) -> bool:
        entry = self._entries.get(key)
        return entry is not None and entry.lock.locked()

    def __len__(self) -> int:
        return len(self._entries)


class Guard:
    """The simulator's locks (see the module documentation for the order in which they are taken)."""

    def __init__(self) -> None:
        self._accounts = KeyedLocks()
        self._clocks = KeyedLocks()
        self._steps = KeyedLocks()

    def account(self, account_id: int) -> contextlib.AbstractAsyncContextManager[None]:
        return self._accounts.hold(account_id)

    def clock(self, world_id: int) -> contextlib.AbstractAsyncContextManager[None]:
        return self._clocks.hold(world_id)

    def step(self, world_id: int) -> contextlib.AbstractAsyncContextManager[None]:
        return self._steps.hold(world_id)

    @contextlib.asynccontextmanager
    async def mutation(self, world_id: int, account_id: int) -> AsyncIterator[None]:
        """What a user-facing account mutation holds: the world clock (replay only), then the account."""
        if world_id == LIVE_WORLD_ID:
            async with self._accounts.hold(account_id):
                yield
            return
        async with self._clocks.hold(world_id), self._accounts.hold(account_id):
            yield

    def stepping(self, world_id: int) -> bool:
        """True while a replay step of this world is in progress (including settling)."""
        return self._steps.locked(world_id)
