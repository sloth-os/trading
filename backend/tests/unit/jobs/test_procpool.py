"""The spawned-process runner: results, progress, cancellation, failures."""

from __future__ import annotations

import asyncio
import os

import procpool_workers as workers
import pytest

from app.jobs.procpool import (
    ProcessCanceled,
    ProcessCrashed,
    ProcessRunner,
    ProcessTimeout,
    RemoteError,
    run_in_process,
)


async def test_result_and_progress_come_from_another_process() -> None:
    reports: list[tuple[float, str]] = []

    result = await run_in_process(workers.add_with_progress, 2, 3, on_progress=lambda f, m: reports.append((f, m)))

    assert result["sum"] == 5
    assert result["pid"] != os.getpid()
    assert [message for _fraction, message in reports] == ["step 1", "step 2", "step 3"]
    assert reports[-1][0] == pytest.approx(1.0)


async def test_async_progress_callback_is_awaited() -> None:
    seen: list[float] = []

    async def on_progress(fraction: float, _message: str) -> None:
        await asyncio.sleep(0)
        seen.append(fraction)

    await run_in_process(workers.add_with_progress, 1, 1, on_progress=on_progress)

    assert len(seen) == 3


@pytest.mark.parametrize("worker", [workers.cooperative_loop, workers.stubborn_loop])
async def test_cancellation_stops_cooperative_and_stubborn_workers(worker: object) -> None:
    cancel = asyncio.Event()
    started = asyncio.Event()

    task = asyncio.create_task(
        run_in_process(worker, cancel=cancel, grace_seconds=0.3, on_progress=lambda f, m: started.set())  # type: ignore[arg-type]
    )
    await asyncio.wait_for(started.wait(), 20)
    cancel.set()

    with pytest.raises(ProcessCanceled):
        await asyncio.wait_for(task, 20)


async def test_worker_may_return_a_partial_result_after_cancel() -> None:
    cancel = asyncio.Event()
    started = asyncio.Event()
    task = asyncio.create_task(
        run_in_process(workers.cooperative_return, cancel=cancel, on_progress=lambda f, m: started.set())
    )
    await asyncio.wait_for(started.wait(), 20)
    cancel.set()

    assert await asyncio.wait_for(task, 20) == "stopped early"


async def test_cancelling_the_awaiting_task_terminates_the_process() -> None:
    started = asyncio.Event()
    task = asyncio.create_task(run_in_process(workers.stubborn_loop, on_progress=lambda f, m: started.set()))
    await asyncio.wait_for(started.wait(), 20)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 20)


async def test_remote_exception_is_reported_with_type_and_message() -> None:
    with pytest.raises(RemoteError) as caught:
        await run_in_process(workers.failing, "bad input")

    assert caught.value.type_name == "ValueError"
    assert caught.value.message == "bad input"
    assert "failing" in caught.value.traceback_text


async def test_crash_and_timeout_are_distinguished() -> None:
    with pytest.raises(ProcessCrashed) as crashed:
        await run_in_process(workers.crashing)
    assert crashed.value.exit_code == 7

    with pytest.raises(ProcessTimeout):
        await run_in_process(workers.stubborn_loop, timeout_seconds=0.5)


async def test_runner_bounds_concurrency_and_skips_cancelled_work() -> None:
    runner = ProcessRunner(max_workers=1)
    first_started = asyncio.Event()
    cancel_first = asyncio.Event()
    cancel_second = asyncio.Event()

    first = asyncio.create_task(
        runner.run(workers.cooperative_loop, cancel=cancel_first, on_progress=lambda f, m: first_started.set())
    )
    await asyncio.wait_for(first_started.wait(), 20)
    second = asyncio.create_task(runner.run(workers.add_with_progress, 1, 2, cancel=cancel_second))
    await asyncio.sleep(0.05)
    assert runner.active == 1  # the second call waits for the only slot

    cancel_second.set()
    cancel_first.set()
    with pytest.raises(ProcessCanceled):
        await asyncio.wait_for(first, 20)
    with pytest.raises(ProcessCanceled):
        await asyncio.wait_for(second, 20)
    assert runner.active == 0


async def test_ctrl_c_in_the_terminal_of_the_server_is_left_to_the_server() -> None:
    """The terminal sends the signal to all processes. The server stops the worker itself, and repeats the run after
    the next start; a worker that ended by itself would leave a failed run."""
    assert await run_in_process(workers.interrupted_from_the_terminal) == "went on"
