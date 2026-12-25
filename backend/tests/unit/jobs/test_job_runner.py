"""The database-backed job runner."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.core.caller import caller_id_var
from app.core.config import Settings
from app.core.errors import AppError, NotFound, ValidationFailed
from app.core.events import EventBus
from app.core.security import hash_password
from app.db.models import Job, User
from app.db.session import Database
from app.jobs.runner import JobContext, JobRunner


async def _user(db: Database, name: str) -> int:
    async with db.write_session() as session:
        user = User(username=name, password_hash=hash_password("irrelevant-password"))
        session.add(user)
        await session.flush()
        return user.id


@pytest.fixture
async def owner(db: Database) -> int:
    return await _user(db, "owner")


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
async def runner(db: Database, bus: EventBus, settings: Settings) -> AsyncIterator[JobRunner]:
    job_runner = JobRunner(db, bus, settings, max_concurrent=4, cancel_grace_seconds=0.05, poll_seconds=0.05)
    yield job_runner
    await job_runner.stop()


async def test_the_report_of_a_lasting_step_is_written_however_soon_it_comes(
    db: Database, runner: JobRunner, owner: int
) -> None:
    working, go_on = asyncio.Event(), asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        await ctx.progress(0.1, "Collecting")
        await ctx.progress(0.2, "Still collecting")
        await ctx.progress(0.3, "Asking", lasting=True)
        await ctx.progress(0.4, "Reading")
        working.set()
        await go_on.wait()

    runner.register("slow", handler)
    await runner.start()
    job = await runner.enqueue("slow", owner, {})
    await working.wait()
    async with db.read_session() as session:
        row = await session.get_one(Job, job.id)
        assert (row.message, row.progress) == ("Asking", 0.3)
    go_on.set()
    assert (await runner.wait(job.id)).status == "done"


async def test_successful_job_stores_result_and_notifies_only_the_owner(
    db: Database, bus: EventBus, runner: JobRunner, owner: int
) -> None:
    stranger = await _user(db, "stranger")
    mine, theirs = bus.subscribe(owner), bus.subscribe(stranger)

    async def handler(ctx: JobContext) -> dict[str, Any]:
        await ctx.progress(0.5, "halfway")
        return {"answer": ctx.payload["x"] * 2}

    runner.register("double", handler)
    await runner.start()
    job = await runner.enqueue("double", owner, {"x": 21}, ref_type="backtest", ref_id=7)
    assert job.status == "queued"

    done = await runner.wait(job.id)

    assert done.status == "done"
    assert done.result == {"answer": 42}
    assert done.progress == 1.0
    assert done.attempts == 1
    assert done.started_at is not None and done.finished_at is not None
    events = [mine.queue.get_nowait() for _ in range(mine.queue.qsize())]
    assert [event.data["status"] for event in events] == ["queued", "running", "running", "done"]
    assert events[-1].kind == "job"
    assert events[-1].data == {
        "job_id": job.id,
        "kind": "double",
        "status": "done",
        "progress": 1.0,
        "ref_type": "backtest",
        "ref_id": 7,
    }
    assert theirs.queue.empty()


async def test_a_job_works_on_behalf_of_its_owner(runner: JobRunner, owner: int) -> None:
    async def handler(ctx: JobContext) -> dict[str, Any]:
        return {"caller": caller_id_var.get()}

    runner.register("whoami", handler)
    await runner.start()
    job = await runner.enqueue("whoami", owner)
    assert (await runner.wait(job.id)).result == {"caller": owner}
    assert caller_id_var.get() is None


async def test_failures_keep_application_messages_and_hide_internal_ones(runner: JobRunner, owner: int) -> None:
    async def rejects(ctx: JobContext) -> None:
        raise AppError("Not enough history for this symbol.", code="insufficient_data")

    async def explodes(ctx: JobContext) -> None:
        raise RuntimeError("secret internal detail")

    runner.register("rejects", rejects)
    runner.register("explodes", explodes)
    await runner.start()

    rejected = await runner.wait((await runner.enqueue("rejects", owner)).id)
    exploded = await runner.wait((await runner.enqueue("explodes", owner)).id)

    assert (rejected.status, rejected.error) == ("failed", "Not enough history for this symbol.")
    assert exploded.status == "failed"
    assert "secret" not in exploded.error


async def test_timeout_fails_the_job(runner: JobRunner, owner: int) -> None:
    async def slow(ctx: JobContext) -> None:
        await asyncio.sleep(30)

    runner.register("slow", slow, timeout_seconds=0.05)
    await runner.start()

    job = await runner.wait((await runner.enqueue("slow", owner)).id)

    assert job.status == "failed"
    assert "time limit" in job.error


async def test_cancel_queued_running_and_uncooperative_jobs(runner: JobRunner, owner: int) -> None:
    started = asyncio.Event()

    async def cooperative(ctx: JobContext) -> None:
        started.set()
        while True:
            ctx.raise_if_canceled()
            await asyncio.sleep(0.005)

    async def stubborn(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(30)

    runner.register("cooperative", cooperative)
    runner.register("stubborn", stubborn)

    # Not started yet: the job is still queued and is canceled without ever running.
    queued = await runner.enqueue("cooperative", owner)
    canceled = await runner.cancel(queued.id, owner)
    assert canceled.status == "canceled"

    await runner.start()
    for kind in ("cooperative", "stubborn"):
        started.clear()
        job = await runner.enqueue(kind, owner)
        await asyncio.wait_for(started.wait(), 30)
        requested = await runner.cancel(job.id, owner)
        assert requested.cancel_requested and requested.status == "running"
        finished = await runner.wait(job.id, 5)
        assert finished.status == "canceled", kind

    # Canceling a finished job changes nothing.
    assert (await runner.cancel(job.id, owner)).status == "canceled"
    assert (await runner.get(queued.id)).started_at is None


async def test_jobs_are_private_to_their_owner(db: Database, runner: JobRunner, owner: int) -> None:
    stranger = await _user(db, "stranger")

    async def noop(ctx: JobContext) -> None:
        return None

    runner.register("noop", noop)
    job = await runner.enqueue("noop", owner)

    with pytest.raises(NotFound):
        await runner.get(job.id, stranger)
    with pytest.raises(NotFound):
        await runner.cancel(job.id, stranger)
    with pytest.raises(ValidationFailed):
        await runner.enqueue("unknown-kind", owner)
    rows, next_id = await runner.list_jobs(limit=10, user_id=stranger)
    assert rows == [] and next_id is None


async def test_per_user_limit_queues_extra_jobs_without_blocking_other_users(
    db: Database, bus: EventBus, settings: Settings, owner: int
) -> None:
    other = await _user(db, "other")
    runner = JobRunner(db, bus, settings, max_concurrent=8, per_user_limit=lambda: 1, poll_seconds=0.05)
    release, both_running = asyncio.Event(), asyncio.Event()
    running: dict[int | None, int] = {}
    peak: dict[int | None, int] = {}

    async def gated(ctx: JobContext) -> None:
        running[ctx.user_id] = running.get(ctx.user_id, 0) + 1
        peak[ctx.user_id] = max(peak.get(ctx.user_id, 0), running[ctx.user_id])
        if sum(running.values()) == 2:
            both_running.set()
        await release.wait()
        running[ctx.user_id] -= 1

    runner.register("gated", gated)
    await runner.start()
    try:
        jobs = [await runner.enqueue("gated", owner) for _ in range(3)]
        foreign = await runner.enqueue("gated", other)
        await asyncio.wait_for(both_running.wait(), 10)
        await asyncio.sleep(0.15)  # several dispatch rounds: nothing else may start

        assert runner.running_count(owner) == 1
        assert runner.running_count(other) == 1
        assert [(await runner.get(job.id)).status for job in jobs] == ["running", "queued", "queued"]

        release.set()
        for job in [*jobs, foreign]:
            assert (await runner.wait(job.id, 10)).status == "done"
        assert peak == {owner: 1, other: 1}
    finally:
        await runner.stop()


async def test_jobs_left_running_by_a_crash_are_recovered(db: Database, runner: JobRunner, owner: int) -> None:
    async with db.write_session() as session:
        retry = Job(kind="work", user_id=owner, status="running", attempts=1, progress=0.4)
        exhausted = Job(kind="work", user_id=owner, status="running", attempts=2)
        unwanted = Job(kind="work", user_id=owner, status="running", attempts=1, cancel_requested=True)
        session.add_all([retry, exhausted, unwanted])
        await session.flush()

    async def work(ctx: JobContext) -> dict[str, Any]:
        return {"attempt": ctx.attempt}

    runner.register("work", work)
    await runner.start()

    assert (await runner.wait(retry.id)).result == {"attempt": 2}
    failed = await runner.get(exhausted.id)
    assert failed.status == "failed" and "interrupted" in failed.error
    assert (await runner.get(unwanted.id)).status == "canceled"


async def test_shutdown_leaves_running_jobs_for_the_next_start(
    db: Database, bus: EventBus, settings: Settings, owner: int
) -> None:
    started = asyncio.Event()
    first = JobRunner(db, bus, settings, poll_seconds=0.05)

    async def long_running(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(30)

    first.register("work", long_running)
    await first.start()
    job = await first.enqueue("work", owner)
    await asyncio.wait_for(started.wait(), 30)
    await first.stop()
    assert (await first.get(job.id)).status == "running"

    second = JobRunner(db, bus, settings, poll_seconds=0.05)

    async def quick(ctx: JobContext) -> dict[str, Any]:
        return {"resumed": True}

    second.register("work", quick)
    await second.start()
    try:
        resumed = await second.wait(job.id)
        assert resumed.status == "done" and resumed.result == {"resumed": True} and resumed.attempts == 2
    finally:
        await second.stop()


async def test_a_lane_neither_takes_nor_needs_a_place_among_the_other_jobs(
    db: Database, bus: EventBus, settings: Settings, owner: int
) -> None:
    runner = JobRunner(db, bus, settings, max_concurrent=1, per_user_limit=lambda: 1, poll_seconds=0.02)
    release = asyncio.Event()
    begun: list[str] = []

    async def handler(ctx: JobContext) -> None:
        begun.append(ctx.kind)
        await release.wait()

    runner.register("waiting", handler, lane_size=2)
    runner.register("computing", handler)
    await runner.start()
    try:
        jobs = [await runner.enqueue(kind, owner) for kind in ["waiting"] * 3 + ["computing"] * 2]
        async with asyncio.timeout(30):
            while len(begun) < 3:  # noqa: ASYNC110 (the dispatcher starts them on its own)
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        assert sorted(begun) == ["computing", "waiting", "waiting"]
        release.set()
        assert {(await runner.wait(job.id)).status for job in jobs} == {"done"}
    finally:
        await runner.stop()


async def test_a_checkpoint_counts_the_attempts_anew(
    db: Database, bus: EventBus, settings: Settings, owner: int
) -> None:
    """A job that stores its progress is only given up when it is interrupted twice at the same place."""
    begun: list[int] = []

    async def handler(ctx: JobContext) -> None:
        begun.append(ctx.attempt)
        if len(begun) == 2:
            await ctx.checkpoint()
        await asyncio.sleep(30)

    job_id = 0
    for expected in (1, 2, 3):
        runner = JobRunner(db, bus, settings, poll_seconds=0.02)
        runner.register("long", handler)
        await runner.start()
        job_id = job_id or (await runner.enqueue("long", owner)).id
        async with asyncio.timeout(30):
            while len(begun) < expected:  # noqa: ASYNC110 (the dispatcher starts it on its own)
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await runner.stop()
    assert begun == [1, 2, 2]
    last = JobRunner(db, bus, settings, poll_seconds=0.02)
    last.register("long", handler)
    await last.start()
    assert (await last.wait(job_id)).status == "failed"
    await last.stop()
