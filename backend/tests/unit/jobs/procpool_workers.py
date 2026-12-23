"""Worker functions for the process runner tests (module-level, so the spawned child can import them)."""

from __future__ import annotations

import os
import signal
import time

from app.jobs.procpool import WorkerHandle


def add_with_progress(handle: WorkerHandle, a: int, b: int) -> dict[str, int]:
    for step in range(1, 4):
        handle.progress(step / 3, f"step {step}")
    return {"sum": a + b, "pid": os.getpid()}


def cooperative_loop(handle: WorkerHandle) -> str:
    handle.progress(0.1, "started")
    while True:
        handle.raise_if_canceled()
        time.sleep(0.01)


def cooperative_return(handle: WorkerHandle) -> str:
    handle.progress(0.1, "started")
    while not handle.canceled:
        time.sleep(0.01)
    return "stopped early"


def stubborn_loop(handle: WorkerHandle) -> None:
    handle.progress(0.1, "started")
    while True:
        time.sleep(0.01)


def failing(handle: WorkerHandle, message: str) -> None:
    raise ValueError(message)


def crashing(handle: WorkerHandle) -> None:
    os._exit(7)


def interrupted_from_the_terminal(handle: WorkerHandle) -> str:
    os.kill(os.getpid(), signal.SIGINT)
    return "went on"
