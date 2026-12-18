"""Named periodic async tasks.

Each task runs in its own loop: wait ``interval`` (plus a random jitter so that tasks registered together
do not fire in lockstep), run, repeat. A failing run is logged and counted; it never stops the task or
affects other tasks. Runs of one task never overlap.

When a database is supplied the scheduler holds a lease row, so two processes that accidentally share one
database do not both run the periodic work: tasks only fire while the lease is held.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from app.core.clock import utcnow
from app.db.models import SchedulerLease
from app.db.session import Database

__all__ = ["PeriodicTask", "Scheduler", "TaskStatus"]

log = logging.getLogger(__name__)

PeriodicFunc = Callable[[], Awaitable[None]]

_LEASE_NAME = "scheduler"
_LEASE_TTL_SECONDS = 30.0
_LEASE_RENEW_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class TaskStatus:
    name: str
    interval_seconds: float
    runs: int
    failures: int
    last_run_at: datetime | None
    last_error: str


@dataclass(eq=False)
class PeriodicTask:
    name: str
    func: PeriodicFunc
    interval_seconds: float
    jitter_seconds: float = 0.0
    run_immediately: bool = False
    runs: int = 0
    failures: int = 0
    last_run_at: datetime | None = None
    last_error: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def status(self) -> TaskStatus:
        return TaskStatus(self.name, self.interval_seconds, self.runs, self.failures, self.last_run_at, self.last_error)


class Scheduler:
    def __init__(self, *, enabled: bool = True, db: Database | None = None) -> None:
        self.enabled = enabled
        self._db = db
        self._owner = secrets.token_hex(8)
        self._tasks: dict[str, PeriodicTask] = {}
        self._loops: dict[str, asyncio.Task[None]] = {}
        self._lease_loop: asyncio.Task[None] | None = None
        self._leader = db is None
        self._started = False

    # --- registration ---------------------------------------------------------------------------

    def add(
        self,
        name: str,
        func: PeriodicFunc,
        *,
        interval_seconds: float,
        jitter_seconds: float = 0.0,
        run_immediately: bool = False,
    ) -> None:
        """Register a task. Tasks added after :meth:`start` begin running at once."""
        if name in self._tasks:
            raise ValueError(f"periodic task {name!r} is already registered")
        if interval_seconds <= 0 or jitter_seconds < 0:
            raise ValueError("interval must be positive and jitter non-negative")
        task = PeriodicTask(name, func, interval_seconds, jitter_seconds, run_immediately)
        self._tasks[name] = task
        if self._started:
            self._loops[name] = asyncio.create_task(self._loop(task), name=f"periodic:{name}")

    async def remove(self, name: str) -> None:
        self._tasks.pop(name, None)
        loop_task = self._loops.pop(name, None)
        if loop_task is not None:
            await _cancel(loop_task)

    # --- lifecycle ------------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._started

    @property
    def is_leader(self) -> bool:
        """Whether this process currently owns the scheduler lease (always true without a database)."""
        return self._leader

    async def start(self) -> None:
        """Start all task loops. Does nothing when the scheduler is disabled."""
        if not self.enabled or self._started:
            return
        self._started = True
        if self._db is not None:
            self._leader = await self._acquire_lease()
            self._lease_loop = asyncio.create_task(self._renew_lease(), name="scheduler-lease")
        for name, task in self._tasks.items():
            self._loops[name] = asyncio.create_task(self._loop(task), name=f"periodic:{name}")

    async def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        loops = list(self._loops.values())
        self._loops.clear()
        if self._lease_loop is not None:
            loops.append(self._lease_loop)
            self._lease_loop = None
        await asyncio.gather(*(_cancel(loop_task) for loop_task in loops))
        if self._db is not None and self._leader:
            await self._release_lease()
            self._leader = False

    # --- execution ------------------------------------------------------------------------------

    async def run_now(self, name: str) -> bool:
        """Run one task immediately (also when the scheduler is disabled). Returns whether it succeeded."""
        return await self._run_once(self._tasks[name])

    def status(self) -> list[TaskStatus]:
        return [task.status() for task in self._tasks.values()]

    async def _loop(self, task: PeriodicTask) -> None:
        first = True
        while True:
            if not (first and task.run_immediately):
                jitter = random.uniform(0.0, task.jitter_seconds) if task.jitter_seconds else 0.0  # noqa: S311
                await asyncio.sleep(task.interval_seconds + jitter)
            first = False
            if self._leader:
                await self._run_once(task)

    async def _run_once(self, task: PeriodicTask) -> bool:
        async with task.lock:
            task.runs += 1
            task.last_run_at = utcnow()
            try:
                await task.func()
            except Exception as exc:
                task.failures += 1
                task.last_error = type(exc).__name__
                log.exception("periodic task %s failed", task.name)
                return False
            task.last_error = ""
            return True

    # --- lease ----------------------------------------------------------------------------------

    async def _acquire_lease(self) -> bool:
        assert self._db is not None
        now = utcnow()
        expires = now + timedelta(seconds=_LEASE_TTL_SECONDS)
        try:
            async with self._db.write_session() as session:
                lease = await session.get(SchedulerLease, _LEASE_NAME, with_for_update=True)
                if lease is None:
                    session.add(SchedulerLease(name=_LEASE_NAME, owner=self._owner, expires_at=expires))
                    return True
                if lease.owner == self._owner or lease.expires_at < now:
                    lease.owner = self._owner
                    lease.expires_at = expires
                    return True
                return False
        except IntegrityError:  # another process inserted the row first
            return False

    async def _release_lease(self) -> None:
        assert self._db is not None
        with contextlib.suppress(Exception):
            async with self._db.write_session() as session:
                lease = await session.get(SchedulerLease, _LEASE_NAME)
                if lease is not None and lease.owner == self._owner:
                    await session.delete(lease)

    async def _renew_lease(self) -> None:
        while True:
            await asyncio.sleep(_LEASE_RENEW_SECONDS)
            try:
                leader = await self._acquire_lease()
            except Exception:
                log.exception("scheduler lease renewal failed")
                leader = False
            if leader != self._leader:
                log.warning("scheduler lease %s", "acquired" if leader else "lost: periodic tasks are paused")
            self._leader = leader


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
