"""Periodic tasks: timing, isolation of failures, the scheduler lease."""

from __future__ import annotations

import asyncio

import pytest

from app.db.session import Database
from app.jobs.scheduler import Scheduler


async def test_tasks_run_periodically_and_failures_do_not_spread() -> None:
    scheduler = Scheduler()
    ticks: list[str] = []
    enough = asyncio.Event()

    def record(name: str) -> None:
        ticks.append(name)
        if ticks.count("good") >= 3 and ticks.count("bad") >= 3:
            enough.set()

    async def good() -> None:
        record("good")

    async def bad() -> None:
        record("bad")
        raise RuntimeError("boom")

    scheduler.add("good", good, interval_seconds=0.02, jitter_seconds=0.01)
    scheduler.add("bad", bad, interval_seconds=0.02, run_immediately=True)
    await scheduler.start()
    await asyncio.wait_for(enough.wait(), 10)
    await scheduler.stop()

    status = {task.name: task for task in scheduler.status()}
    assert status["bad"].failures == status["bad"].runs >= 3
    assert status["bad"].last_error == "RuntimeError"
    assert status["good"].failures == 0
    count = len(ticks)
    await asyncio.sleep(0.06)
    assert len(ticks) == count  # nothing runs after stop()


async def test_disabled_scheduler_only_runs_on_demand() -> None:
    scheduler = Scheduler(enabled=False)
    ticks: list[int] = []

    async def tick() -> None:
        ticks.append(1)

    scheduler.add("tick", tick, interval_seconds=0.01)
    await scheduler.start()
    await asyncio.sleep(0.05)
    assert not scheduler.running
    assert ticks == []

    assert await scheduler.run_now("tick") is True
    assert ticks == [1]


async def test_duplicate_names_and_bad_intervals_are_rejected() -> None:
    scheduler = Scheduler()

    async def tick() -> None:
        return None

    scheduler.add("tick", tick, interval_seconds=1)
    with pytest.raises(ValueError):
        scheduler.add("tick", tick, interval_seconds=1)
    with pytest.raises(ValueError):
        scheduler.add("other", tick, interval_seconds=0)


async def test_only_one_scheduler_per_database_runs_tasks(db: Database) -> None:
    first, second = Scheduler(db=db), Scheduler(db=db)
    ran: list[str] = []
    enough = asyncio.Event()

    async def from_first() -> None:
        ran.append("first")
        if len(ran) >= 3:
            enough.set()

    async def from_second() -> None:
        ran.append("second")

    first.add("tick", from_first, interval_seconds=0.02)
    second.add("tick", from_second, interval_seconds=0.02)
    await first.start()
    await second.start()
    await asyncio.wait_for(enough.wait(), 10)
    assert first.is_leader and not second.is_leader
    await second.stop()
    await first.stop()

    assert ran and set(ran) == {"first"}

    # The lease was released on stop: another scheduler can take over at once.
    third = Scheduler(db=db)
    await third.start()
    assert third.is_leader
    await third.stop()
