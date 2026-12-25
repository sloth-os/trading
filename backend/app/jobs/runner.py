"""Database-backed background jobs.

A job is a row in ``jobs``. Handlers are async callables registered per job ``kind``; they run inside the
application's event loop (CPU-bound handlers delegate to :mod:`app.jobs.procpool`). The runner enforces a
global and a per-user concurrency limit, a timeout per job, cooperative cancellation with a hard stop
after a grace period, and re-queues jobs that a crashed process or a lost database left in status ``running``.

Every status or progress change is announced to the job's owner as a ``job`` event on the bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import func, select, update

from app.core.caller import caller_id_var
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AccountDisabled, AppError, NotFound, RateLimited, ValidationFailed
from app.core.events import Event, EventBus
from app.db.models import Job, User
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.procpool import ProcessCanceled, ProcessTimeout

if TYPE_CHECKING:
    from app.api.state import AppContext

__all__ = [
    "ACTIVE_STATUSES",
    "FINAL_STATUSES",
    "JobCanceled",
    "JobContext",
    "JobHandler",
    "JobRunner",
]

log = logging.getLogger(__name__)

ACTIVE_STATUSES: Final = ("queued", "running")
FINAL_STATUSES: Final = ("done", "failed", "canceled")

#: A job interrupted by a crash is started again at most this many times in total.
MAX_ATTEMPTS: Final = 2
#: Queued plus running jobs one user may have before ``enqueue`` refuses more.
MAX_ACTIVE_JOBS_PER_USER: Final = 20
#: Minimum seconds between two persisted progress updates of one job.
PROGRESS_WRITE_INTERVAL: Final = 0.5
_MESSAGE_MAX: Final = 300
_ERROR_MAX: Final = 2000


class JobCanceled(Exception):
    """Raised by a handler (usually through :meth:`JobContext.raise_if_canceled`) to stop as canceled."""


JobHandler = Callable[["JobContext"], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True, slots=True)
class _Registration:
    handler: JobHandler
    timeout_seconds: float | None
    #: Jobs of this kind that run at the same time, apart from all others; ``None``: they share the general limits.
    lane_size: int | None


class JobContext:
    """What a handler receives: the job's data, progress reporting, cancellation and the application."""

    def __init__(self, runner: JobRunner, job: Job, app: AppContext | None) -> None:
        self._runner = runner
        self._app = app
        self.job_id: int = job.id
        self.kind: str = job.kind
        self.user_id: int | None = job.user_id
        self.payload: dict[str, Any] = dict(job.payload)
        self.ref_type: str = job.ref_type
        self.ref_id: int | None = job.ref_id
        self.attempt: int = job.attempts
        #: Set when cancellation was requested; pass it to ``ProcessRunner.run(cancel=...)``.
        self.cancel_event = asyncio.Event()
        self._last_write = 0.0
        self._progress = 0.0

    @property
    def app(self) -> AppContext:
        """The application context (database, event bus, services)."""
        if self._app is None:
            raise RuntimeError("this job runner was started without an application context")
        return self._app

    @property
    def cancel_requested(self) -> bool:
        return self.cancel_event.is_set()

    def raise_if_canceled(self) -> None:
        if self.cancel_event.is_set():
            raise JobCanceled()

    async def progress(self, fraction: float, message: str = "", *, lasting: bool = False) -> None:
        """Report progress in ``[0, 1]``. Cheap to call often: writes and events are throttled. ``lasting`` is a report
        that no other one follows for a while: it is always written."""
        fraction = min(1.0, max(0.0, float(fraction)))
        now = asyncio.get_running_loop().time()
        if now - self._last_write < PROGRESS_WRITE_INTERVAL and fraction < 1.0 and not lasting:
            return
        self._last_write = now
        self._progress = fraction
        with contextlib.suppress(DatabaseUnavailable):  # the next report tells more anyway
            await self._runner._record_progress(self, fraction, message[:_MESSAGE_MAX])

    async def checkpoint(self) -> None:
        """What the handler has stored so far survives an interruption: the attempts are counted from here."""
        await self._runner._restart_attempts(self.job_id)


class JobRunner:
    def __init__(
        self,
        db: Database,
        bus: EventBus,
        settings: Settings,
        *,
        max_concurrent: int | None = None,
        per_user_limit: Callable[[], int] | None = None,
        cancel_grace_seconds: float = 10.0,
        poll_seconds: float = 2.0,
    ) -> None:
        self._db = db
        self._bus = bus
        self._settings = settings
        self.max_concurrent = max_concurrent or max(2, settings.resolved_worker_processes * 2)
        self._per_user_limit = per_user_limit or (lambda: settings.max_concurrent_jobs_per_user)
        self.cancel_grace_seconds = cancel_grace_seconds
        self._poll_seconds = poll_seconds
        self._handlers: dict[str, _Registration] = {}
        self._running: dict[int, tuple[asyncio.Task[None], JobContext]] = {}
        self._wake = asyncio.Event()
        self._dispatcher: asyncio.Task[None] | None = None
        self._app: AppContext | None = None
        self._stopping = False
        #: The database was lost while jobs were claimed: some may be ``running`` in it that nobody runs.
        self._claims_unsure = False

    # --- registration and lifecycle -------------------------------------------------------------

    def register(
        self, kind: str, handler: JobHandler, *, timeout_seconds: float | None = None, lane_size: int | None = None
    ) -> None:
        """Register the handler for a job kind. ``timeout_seconds`` defaults to ``settings.job_timeout_seconds``.

        ``lane_size`` is for jobs that spend hours waiting for somebody else, such as a model: at most that many
        run at the same time, and they neither take nor need a place among the computing jobs.
        """
        if kind in self._handlers:
            raise ValueError(f"a handler for job kind {kind!r} is already registered")
        self._handlers[kind] = _Registration(handler, timeout_seconds, lane_size)

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    @property
    def started(self) -> bool:
        return self._dispatcher is not None

    async def start(self, app: AppContext | None = None) -> None:
        """Recover interrupted jobs and start dispatching."""
        if self._dispatcher is not None:
            return
        self._app = app
        self._stopping = False
        await self.recover()
        self._dispatcher = asyncio.create_task(self._dispatch_loop(), name="job-dispatcher")

    async def stop(self) -> None:
        """Stop dispatching and interrupt running jobs; they are re-queued by the next start."""
        self._stopping = True
        if self._dispatcher is not None:
            self._dispatcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dispatcher
            self._dispatcher = None
        tasks = [task for task, _ctx in self._running.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._running.clear()

    async def recover(self) -> int:
        """Handle jobs left ``running`` by a process that died. Returns how many were found.

        A job is queued again unless it was already retried or its cancellation had been requested.
        """
        if self._running:
            raise RuntimeError("recover() must not run while jobs are executing")
        events: list[Job] = []
        async with self._db.write_session() as session:
            rows = (await session.scalars(select(Job).where(Job.status == "running"))).all()
            for job in rows:
                self._put_back(job)
                events.append(job)
        for job in events:
            self._announce(job)
        if events:
            log.warning("recovered %d job(s) left running by a previous process", len(events))
        return len(events)

    @staticmethod
    def _put_back(job: Job) -> None:
        """What becomes of a job that was interrupted."""
        if job.cancel_requested:
            job.status = "canceled"
            job.finished_at = utcnow()
        elif job.attempts >= MAX_ATTEMPTS:
            job.status = "failed"
            job.error = "The job was interrupted by a restart more than once and was not retried."
            job.finished_at = utcnow()
        else:
            job.status = "queued"
            job.message = "Restarted after an interruption."
            job.progress = 0.0
            job.started_at = None

    # --- client operations ----------------------------------------------------------------------

    async def enqueue(
        self,
        kind: str,
        user_id: int | None,
        payload: dict[str, Any] | None = None,
        *,
        ref_type: str = "",
        ref_id: int | None = None,
    ) -> Job:
        """Queue a job and return its row (status ``queued``). 403 ``account_disabled`` when the user was disabled
        while the request was under way."""
        if kind not in self._handlers:
            raise ValidationFailed(f"Unknown job kind {kind!r}.", code="unknown_job_kind")
        async with self._db.write_session() as session:
            if user_id is not None:
                if await session.scalar(select(User.status).where(User.id == user_id)) != "active":
                    raise AccountDisabled()
                active = await session.scalar(
                    select(func.count()).select_from(Job).where(Job.user_id == user_id, Job.status.in_(ACTIVE_STATUSES))
                )
                if (active or 0) >= MAX_ACTIVE_JOBS_PER_USER:
                    raise RateLimited(
                        "Too many jobs are already queued or running. Wait for some to finish.",
                        code="job_queue_full",
                    )
            job = Job(kind=kind, user_id=user_id, payload=payload or {}, ref_type=ref_type, ref_id=ref_id)
            session.add(job)
            await session.flush()
        self._announce(job)
        self._wake.set()
        return job

    async def get(self, job_id: int, user_id: int | None = None) -> Job:
        """Load a job; with ``user_id`` only that user's job is found."""
        async with self._db.read_session() as session:
            job = await session.get(Job, job_id)
        if job is None or (user_id is not None and job.user_id != user_id):
            raise NotFound("Job not found.")
        return job

    async def list_jobs(
        self,
        *,
        limit: int,
        before_id: int | None = None,
        user_id: int | None = None,
        status: str | None = None,
        kind: str | None = None,
    ) -> tuple[Sequence[Job], int | None]:
        """Jobs, newest first (of one user when ``user_id`` is given; ``kind`` is a part of the kind). Returns the
        page and the id to continue from, ``None`` on the last page."""
        statement = select(Job)
        if user_id is not None:
            statement = statement.where(Job.user_id == user_id)
        if status is not None:
            statement = statement.where(Job.status == status)
        if kind is not None:
            statement = statement.where(Job.kind.icontains(kind, autoescape=True))
        if before_id is not None:
            statement = statement.where(Job.id < before_id)
        async with self._db.read_session() as session:
            rows = (await session.scalars(statement.order_by(Job.id.desc()).limit(limit + 1))).all()
        if len(rows) > limit:
            return rows[:limit], rows[limit - 1].id
        return rows, None

    async def cancel(self, job_id: int, user_id: int | None = None) -> Job:
        """Request cancellation. A queued job is canceled at once; a running one is asked to stop and
        is interrupted when it has not stopped after the grace period. Finished jobs are unchanged."""
        async with self._db.write_session() as session:
            job = await session.get(Job, job_id)
            if job is None or (user_id is not None and job.user_id != user_id):
                raise NotFound("Job not found.")
            if job.status == "queued":
                job.status = "canceled"
                job.cancel_requested = True
                job.finished_at = utcnow()
            elif job.status == "running":
                job.cancel_requested = True
            else:
                return job
        entry = self._running.get(job_id)
        if entry is not None:
            self._interrupt(*entry)
        self._announce(job)
        return job

    def _interrupt(self, task: asyncio.Task[None], ctx: JobContext) -> None:
        """Ask a running handler to stop, and stop it for good after the grace period."""
        if not ctx.cancel_event.is_set():
            ctx.cancel_event.set()
            asyncio.get_running_loop().call_later(self.cancel_grace_seconds, task.cancel)

    def interrupt_user_jobs(self, user_id: int) -> None:
        """Stop the running jobs of a user whose account, and with it every job row, was just deleted."""
        for task, ctx in tuple(self._running.values()):
            if ctx.user_id == user_id:
                self._interrupt(task, ctx)

    async def cancel_user_jobs(self, user_id: int) -> int:
        """Cancel every queued or running job of one user. Returns how many were affected."""
        async with self._db.read_session() as session:
            ids = (
                await session.scalars(select(Job.id).where(Job.user_id == user_id, Job.status.in_(ACTIVE_STATUSES)))
            ).all()
        for job_id in ids:
            with contextlib.suppress(NotFound):
                await self.cancel(job_id, user_id)
        return len(ids)

    async def wait(self, job_id: int, timeout_seconds: float = 30.0) -> Job:
        """Wait until a job reaches a final status (for tests and synchronous callers)."""
        async with asyncio.timeout(timeout_seconds):
            while True:
                job = await self.get(job_id)
                if job.status in FINAL_STATUSES and job_id not in self._running:
                    return job
                await asyncio.sleep(0.02)

    def running_count(self, user_id: int | None = None) -> int:
        if user_id is None:
            return len(self._running)
        return sum(1 for _task, ctx in self._running.values() if ctx.user_id == user_id)

    # --- dispatching ----------------------------------------------------------------------------

    async def _dispatch_loop(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._dispatch_ready()
            except DatabaseUnavailable as exc:
                log.warning("job dispatch waits for the database: %s", exc)
                self._claims_unsure = True
            except Exception:
                log.exception("job dispatch failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._poll_seconds)

    def _lane_size(self, kind: str) -> int | None:
        registration = self._handlers.get(kind)
        return None if registration is None else registration.lane_size

    async def _dispatch_ready(self) -> None:
        in_flight: dict[int | None, int] = {}
        in_lanes: dict[str, int] = {}
        free = self.max_concurrent
        for _task, running in self._running.values():
            if self._lane_size(running.kind) is None:
                free -= 1
                in_flight[running.user_id] = in_flight.get(running.user_id, 0) + 1
            else:
                in_lanes[running.kind] = in_lanes.get(running.kind, 0) + 1
        lanes = [kind for kind in self._handlers if (self._lane_size(kind) or 0) > in_lanes.get(kind, 0)]
        if free <= 0 and not lanes:
            return
        per_user = max(1, self._per_user_limit())
        claimed: list[Job] = []
        async with self._db.write_session() as session:
            if self._claims_unsure:
                claimed_before = select(Job).where(Job.status == "running", Job.id.not_in(self._running))
                for job in (await session.scalars(claimed_before)).all():
                    job.attempts -= 1  # it never began
                    self._put_back(job)
                await session.flush()
            # One that was interrupted is queued again before its first run is over (see _execute).
            waiting = select(Job).where(Job.status == "queued", Job.id.not_in(self._running))
            queued = (await session.scalars(waiting.order_by(Job.id).limit(200))).all()
            for job in queued:
                lane_size = self._lane_size(job.kind)
                if lane_size is not None:
                    if in_lanes.get(job.kind, 0) >= lane_size:
                        continue
                elif free <= 0 or (job.user_id is not None and in_flight.get(job.user_id, 0) >= per_user):
                    continue
                if job.kind not in self._handlers:
                    job.status = "failed"
                    job.error = "No handler is available for this kind of job."
                    job.finished_at = utcnow()
                    continue
                now = utcnow()
                job.status = "running"
                job.attempts += 1
                job.started_at = now
                job.heartbeat_at = now
                job.progress = 0.0
                if lane_size is not None:
                    in_lanes[job.kind] = in_lanes.get(job.kind, 0) + 1
                else:
                    free -= 1
                    in_flight[job.user_id] = in_flight.get(job.user_id, 0) + 1
                claimed.append(job)
        self._claims_unsure = False
        for job in claimed:
            ctx = JobContext(self, job, self._app)
            task = asyncio.create_task(self._execute(ctx), name=f"job:{job.id}:{job.kind}")
            self._running[job.id] = (task, ctx)
            self._announce(job)

    async def _execute(self, ctx: JobContext) -> None:
        caller_id_var.set(ctx.user_id)
        registration = self._handlers[ctx.kind]
        timeout = registration.timeout_seconds or float(self._settings.job_timeout_seconds)
        status, result, error = "done", None, ""
        try:
            async with asyncio.timeout(timeout):
                result = await registration.handler(ctx)
        except (JobCanceled, ProcessCanceled):
            status = "canceled"
        except (TimeoutError, ProcessTimeout):
            status, error = "failed", f"The job exceeded its time limit of {int(timeout)} seconds."
        except asyncio.CancelledError:
            if self._stopping and not ctx.cancel_requested:
                # Shutdown: leave the row as ``running`` so that the next start re-queues it.
                self._running.pop(ctx.job_id, None)
                raise
            status = "canceled"
        except DatabaseUnavailable as exc:
            log.warning("job %s (%s) was interrupted: %s", ctx.job_id, ctx.kind, exc)
            status = "interrupted"
        except AppError as exc:
            status, error = "failed", exc.message
        except Exception:
            log.exception("job %s (%s) failed", ctx.job_id, ctx.kind)
            status, error = "failed", "The job failed because of an internal error."
        try:
            # However long the database is away: a job that has ended must not look as if it were running.
            await asyncio.shield(self._db.persistently(lambda: self._finish(ctx, status, result, error)))
        finally:
            self._running.pop(ctx.job_id, None)
            self._wake.set()

    async def _finish(self, ctx: JobContext, status: str, result: dict[str, Any] | None, error: str) -> None:
        async with self._db.write_session() as session:
            job = await session.get(Job, ctx.job_id)
            if job is None:  # the owner was deleted while the job ran
                return
            if status == "interrupted":
                if job.status == "running":  # not when this is repeated because the first answer was lost
                    self._put_back(job)
            else:
                job.status = status
                job.finished_at = utcnow()
                job.error = error[:_ERROR_MAX]
            if status == "done":
                job.progress = 1.0
                job.result = result or {}
        self._announce(job)

    async def _restart_attempts(self, job_id: int) -> None:
        async with self._db.write_session() as session:
            await session.execute(update(Job).where(Job.id == job_id, Job.status == "running").values(attempts=1))

    async def _record_progress(self, ctx: JobContext, fraction: float, message: str) -> None:
        now: datetime = utcnow()
        async with self._db.write_session() as session:
            await session.execute(
                update(Job)
                .where(Job.id == ctx.job_id, Job.status == "running")
                .values(progress=fraction, message=message, heartbeat_at=now)
            )
        self._emit(ctx.user_id, ctx.job_id, ctx.kind, "running", fraction, ctx.ref_type, ctx.ref_id)

    def _announce(self, job: Job) -> None:
        self._emit(job.user_id, job.id, job.kind, job.status, job.progress, job.ref_type, job.ref_id)

    def _emit(
        self,
        user_id: int | None,
        job_id: int,
        kind: str,
        status: str,
        progress: float,
        ref_type: str,
        ref_id: int | None,
    ) -> None:
        if user_id is None:  # system jobs have no audience; never broadcast job data
            return
        data = {
            "job_id": job_id,
            "kind": kind,
            "status": status,
            "progress": progress,
            "ref_type": ref_type,
            "ref_id": ref_id,
        }
        self._bus.publish(Event(kind="job", data=data, user_id=user_id))
