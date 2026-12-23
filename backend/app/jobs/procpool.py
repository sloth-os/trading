"""Run CPU-bound work in a dedicated spawned process.

Every call gets its own process (start method ``spawn``: forking a process that runs an event loop,
threads and open SQLite handles is unsafe). The child receives plain picklable data and returns plain
picklable data; it never touches the application database. Progress travels over a pipe, cancellation
is cooperative first (a shared flag the worker polls) and forceful after a grace period.

A worker function has the signature ``fn(handle: WorkerHandle, *args) -> result`` and must be
importable by name (a module-level function), because the child process imports it afresh.

This module imports only the standard library so that the child starts quickly.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import multiprocessing
import signal
import threading
from collections.abc import Awaitable, Callable
from multiprocessing.connection import Connection
from multiprocessing.context import SpawnContext, SpawnProcess
from multiprocessing.synchronize import Event as ProcessEvent
from typing import Any

__all__ = [
    "ProcessCanceled",
    "ProcessCrashed",
    "ProcessRunner",
    "ProcessTimeout",
    "ProgressCallback",
    "RemoteError",
    "WorkerCanceled",
    "WorkerHandle",
    "leave_interrupts_to_the_server",
    "run_in_process",
]

ProgressCallback = Callable[[float, str], Awaitable[None] | None]

_SPAWN: SpawnContext = multiprocessing.get_context("spawn")
#: How long ``terminate()`` may take before the child is killed.
_KILL_AFTER_SECONDS = 2.0


class WorkerCanceled(Exception):
    """Raised inside the worker by :meth:`WorkerHandle.raise_if_canceled`."""


class ProcessCanceled(Exception):
    """The work was cancelled (cooperatively or by terminating the process)."""


class ProcessTimeout(Exception):
    """The work exceeded its time budget and the process was terminated."""


class ProcessCrashed(Exception):
    """The process exited without delivering a result (killed, out of memory, hard crash)."""

    def __init__(self, exit_code: int | None) -> None:
        super().__init__(f"worker process exited unexpectedly (exit code {exit_code})")
        self.exit_code = exit_code


class RemoteError(Exception):
    """The worker function raised. Carries the remote exception's type name and message."""

    def __init__(self, type_name: str, message: str, traceback_text: str = "") -> None:
        super().__init__(f"{type_name}: {message}" if message else type_name)
        self.type_name = type_name
        self.message = message
        self.traceback_text = traceback_text


class WorkerHandle:
    """What a worker function uses to talk to the parent: progress reports and the cancel flag."""

    def __init__(self, conn: Connection, cancel_flag: ProcessEvent) -> None:
        self._conn = conn
        self._cancel_flag = cancel_flag

    def progress(self, fraction: float, message: str = "") -> None:
        """Report progress in ``[0, 1]``. Never raises: a vanished parent simply stops listening."""
        with contextlib.suppress(OSError, ValueError):
            self._conn.send(("progress", float(fraction), str(message)))

    @property
    def canceled(self) -> bool:
        return self._cancel_flag.is_set()

    def raise_if_canceled(self) -> None:
        if self._cancel_flag.is_set():
            raise WorkerCanceled()


def leave_interrupts_to_the_server() -> None:
    """In a worker process: Ctrl-C in the terminal of the server reaches every process there. The server ends its
    workers itself and repeats their runs after the next start, but a run whose worker fell out would count as failed."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _child_main(
    conn: Connection,
    cancel_flag: ProcessEvent,
    fn: Callable[..., Any],
    args: tuple[Any, ...],
) -> None:
    """Entry point of the spawned process."""
    import traceback

    leave_interrupts_to_the_server()
    message: tuple[Any, ...]
    try:
        message = ("result", fn(WorkerHandle(conn, cancel_flag), *args))
    except WorkerCanceled:
        message = ("canceled",)
    except BaseException as exc:
        message = ("error", type(exc).__name__, str(exc), traceback.format_exc())
    try:
        conn.send(message)
    except Exception as exc:  # the result itself could not be pickled
        with contextlib.suppress(Exception):
            conn.send(("error", type(exc).__name__, f"result could not be sent: {exc}", ""))
    finally:
        conn.close()


def _pump(conn: Connection, loop: asyncio.AbstractEventLoop, inbox: asyncio.Queue[tuple[Any, ...] | None]) -> None:
    """Thread body: forward pipe messages to the event loop until the child closes its end."""

    def deliver(item: tuple[Any, ...] | None) -> None:
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(inbox.put_nowait, item)

    try:
        while True:
            deliver(conn.recv())
    except (EOFError, OSError):
        pass
    except Exception as exc:  # undecodable message
        deliver(("error", type(exc).__name__, f"result could not be read: {exc}", ""))
    finally:
        deliver(None)


async def _stop_process(process: SpawnProcess) -> None:
    """Terminate, escalate to kill, and reap the child without blocking the event loop."""
    if process.is_alive():
        process.terminate()
    await asyncio.to_thread(process.join, _KILL_AFTER_SECONDS)
    if process.is_alive():
        process.kill()
        await asyncio.to_thread(process.join, _KILL_AFTER_SECONDS)


async def run_in_process[T](
    fn: Callable[..., T],
    *args: Any,
    on_progress: ProgressCallback | None = None,
    cancel: asyncio.Event | None = None,
    grace_seconds: float = 5.0,
    timeout_seconds: float | None = None,
) -> T:
    """Run ``fn(handle, *args)`` in a fresh spawned process and return its result.

    ``on_progress`` is called in the event loop for every progress report (sync or async callable).
    Setting ``cancel`` raises the worker's cancel flag; a worker that has not finished ``grace_seconds``
    later is terminated. Cancelling the awaiting task terminates the process immediately.

    Raises :class:`ProcessCanceled`, :class:`ProcessTimeout`, :class:`ProcessCrashed` or
    :class:`RemoteError`.
    """
    loop = asyncio.get_running_loop()
    parent_conn, child_conn = _SPAWN.Pipe(duplex=False)
    cancel_flag = _SPAWN.Event()
    process = _SPAWN.Process(
        target=_child_main, args=(child_conn, cancel_flag, fn, args), daemon=True, name="sq-worker"
    )
    inbox: asyncio.Queue[tuple[Any, ...] | None] = asyncio.Queue()
    try:
        await asyncio.to_thread(process.start)
    except BaseException:
        parent_conn.close()
        child_conn.close()
        raise
    child_conn.close()  # the parent's copy; EOF now arrives when the child exits
    pump = threading.Thread(target=_pump, args=(parent_conn, loop, inbox), daemon=True, name="sq-worker-pump")
    pump.start()

    deadline = None if timeout_seconds is None else loop.time() + timeout_seconds
    cancel_deadline: float | None = None
    cancel_waiter: asyncio.Task[bool] | None = None
    if cancel is not None:
        cancel_waiter = asyncio.create_task(cancel.wait())
    try:
        while True:
            getter = asyncio.create_task(inbox.get())
            waiters: set[asyncio.Task[Any]] = {getter}
            if cancel_waiter is not None and cancel_deadline is None:
                waiters.add(cancel_waiter)
            limits = [limit for limit in (deadline, cancel_deadline) if limit is not None]
            wait_for = None if not limits else max(0.0, min(limits) - loop.time())
            try:
                done, _pending = await asyncio.wait(waiters, timeout=wait_for, return_when=asyncio.FIRST_COMPLETED)
            except BaseException:
                getter.cancel()
                raise
            if getter not in done:
                getter.cancel()
                now = loop.time()
                if cancel_waiter is not None and cancel_waiter in done and cancel_deadline is None:
                    cancel_flag.set()
                    cancel_deadline = now + grace_seconds
                    continue
                if cancel_deadline is not None and now >= cancel_deadline:
                    raise ProcessCanceled()
                if deadline is not None and now >= deadline:
                    raise ProcessTimeout()
                continue
            item = getter.result()
            if item is None:
                await asyncio.to_thread(process.join, _KILL_AFTER_SECONDS)
                if cancel_flag.is_set():
                    raise ProcessCanceled()
                raise ProcessCrashed(process.exitcode)
            tag = item[0]
            if tag == "progress":
                if on_progress is not None:
                    outcome = on_progress(item[1], item[2])
                    if inspect.isawaitable(outcome):
                        await outcome
            elif tag == "result":
                result: T = item[1]
                return result
            elif tag == "canceled":
                raise ProcessCanceled()
            else:
                raise RemoteError(item[1], item[2], item[3])
    finally:
        if cancel_waiter is not None:
            cancel_waiter.cancel()
        await asyncio.shield(_stop_process(process))
        parent_conn.close()


class ProcessRunner:
    """Bounds the number of worker processes alive at the same time."""

    def __init__(self, max_workers: int) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self.max_workers = max_workers
        self._slots = asyncio.Semaphore(max_workers)
        self._active = 0

    @property
    def active(self) -> int:
        """Processes running right now."""
        return self._active

    async def run[T](
        self,
        fn: Callable[..., T],
        *args: Any,
        on_progress: ProgressCallback | None = None,
        cancel: asyncio.Event | None = None,
        grace_seconds: float = 5.0,
        timeout_seconds: float | None = None,
    ) -> T:
        """Like :func:`run_in_process`, waiting for a free worker slot first.

        A cancel request that arrives while waiting for a slot raises :class:`ProcessCanceled`
        without starting a process.
        """
        async with self._slots:
            if cancel is not None and cancel.is_set():
                raise ProcessCanceled()
            self._active += 1
            try:
                return await run_in_process(
                    fn,
                    *args,
                    on_progress=on_progress,
                    cancel=cancel,
                    grace_seconds=grace_seconds,
                    timeout_seconds=timeout_seconds,
                )
            finally:
                self._active -= 1
