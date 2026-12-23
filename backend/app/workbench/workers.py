"""Code that runs outside the event loop: the backtest worker process and the optimizer's process pool.

Everything here is importable by name in a freshly spawned interpreter and touches neither the database
nor the network.
"""

from __future__ import annotations

import dataclasses
import multiprocessing
import os
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Executor, Future, ProcessPoolExecutor
from typing import Any

from app.engine.types import InstrumentInfo
from app.jobs.procpool import WorkerCanceled, WorkerHandle, leave_interrupts_to_the_server
from app.marketdata.types import ActionData, BarData
from app.quant import (
    BacktestCancelled,
    BacktestConfig,
    OptimizationConfig,
    OptimizationResult,
    StitchTask,
    TrialBatch,
    WalkForwardResult,
    run_backtest,
    run_optimization,
    run_stitched,
    run_trial_batch,
    run_walk_forward,
)
from app.workbench.common import json_safe
from app.workbench.data import RunData

__all__ = ["SearchControl", "SharedDataExecutor", "backtest_worker", "run_search"]


def backtest_worker(
    handle: WorkerHandle, spec: dict[str, Any], config: dict[str, Any], data: RunData
) -> dict[str, Any]:
    """Run one backtest in a worker process and return its JSON-ready result."""
    try:
        result = run_backtest(
            spec,
            BacktestConfig.model_validate(config),
            data.bars,
            actions=data.actions,
            instruments=data.instruments,
            benchmark=data.benchmark,
            progress=handle.progress,
            should_cancel=lambda: handle.canceled,
        )
    except BacktestCancelled:
        raise WorkerCanceled() from None
    document: dict[str, Any] = json_safe(result.to_dict())
    return document


# --------------------------------------------------------------------------------------------------
# Optimizer: a process pool whose workers hold the market data
# --------------------------------------------------------------------------------------------------

_shared: tuple[Mapping[str, BarData], tuple[ActionData, ...], Mapping[str, InstrumentInfo] | None] | None = None


def _install_shared(
    bars: Mapping[str, BarData],
    actions: tuple[ActionData, ...],
    instruments: Mapping[str, InstrumentInfo] | None,
) -> None:
    """Pool initializer: keep the run's market data in the worker for all its trial batches."""
    global _shared
    _shared = (bars, actions, instruments)
    leave_interrupts_to_the_server()
    threading.Thread(target=_end_with_server, daemon=True, name="sq-parent-watch").start()


def _end_with_server() -> None:
    """A worker waiting for its next task does not notice that the server was killed: it would stay for ever."""
    server = multiprocessing.parent_process()
    if server is not None:
        server.join()
        os._exit(1)


def _run_shared(function: Callable[[Any], Any], task: TrialBatch | StitchTask) -> Any:
    if _shared is None:
        raise RuntimeError("the worker process was not initialized with market data")
    bars, actions, instruments = _shared
    return function(dataclasses.replace(task, bars=bars, actions=actions, instruments=instruments))


class SharedDataExecutor(Executor):
    """A spawned process pool for optimizer trials and the account of a walk-forward analysis.

    The bars, corporate actions and instruments are sent to each worker once, when it starts. A task
    submitted afterwards travels without them and is completed inside the worker, so the cost of
    a trial does not grow with the amount of market data.
    """

    def __init__(self, workers: int, data: RunData) -> None:
        self._bars = data.bars
        self._pool = ProcessPoolExecutor(
            max_workers=max(1, workers),
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_install_shared,
            initargs=(data.bars, data.actions, data.instruments),
        )

    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        if fn in (run_trial_batch, run_stitched) and len(args) == 1 and not kwargs:
            task = args[0]
            if isinstance(task, TrialBatch | StitchTask) and task.bars is self._bars:
                light = dataclasses.replace(task, bars={}, actions=(), instruments=None)
                future: Future[Any] = self._pool.submit(_run_shared, fn, light)
                return future
        return self._pool.submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self._pool.shutdown(wait=wait, cancel_futures=cancel_futures)

    def terminate(self) -> None:
        """Stop the worker processes at once; the results of running trials are lost."""
        workers = list((self._pool._processes or {}).values())
        self._pool.shutdown(wait=False, cancel_futures=True)
        for worker in workers:
            worker.kill()


class SearchControl:
    """Shared between the event loop and the thread coordinating an optimization."""

    def __init__(self, budget_seconds: float) -> None:
        self._cancel = threading.Event()
        self._deadline = time.monotonic() + budget_seconds
        #: Completed fraction in ``[0, 1]`` and what is being done, written by the coordinating thread.
        self.progress = 0.0
        self.message = "Running trials."

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def canceled(self) -> bool:
        return self._cancel.is_set()

    @property
    def timed_out(self) -> bool:
        return time.monotonic() >= self._deadline

    def should_stop(self) -> bool:
        return self.canceled or self.timed_out

    def report(self, fraction: float, message: str = "Running trials.") -> None:
        self.progress, self.message = fraction, message


def run_search(
    spec: dict[str, Any], config: dict[str, Any], data: RunData, workers: int, control: SearchControl
) -> tuple[OptimizationResult | WalkForwardResult, dict[str, Any]]:
    """Run an optimization or a walk-forward analysis, fanning the trials out to ``workers`` processes. Blocking: call in a thread.

    Returns the result and its JSON-ready form.

    Raises :class:`~app.quant.BacktestCancelled` when ``control`` asks to stop (cancel or time budget);
    the worker processes are stopped with it.
    """
    request = OptimizationConfig.model_validate(config)
    run: Callable[..., OptimizationResult | WalkForwardResult]
    run = run_optimization if request.walk_forward is None else run_walk_forward
    executor = SharedDataExecutor(workers, data)
    finished = False
    try:
        result = run(
            spec,
            None,
            request,
            data.bars,
            actions=data.actions,
            instruments=data.instruments,
            benchmark=data.benchmark,
            progress=control.report,
            should_cancel=control.should_stop,
            executor=executor,
        )
        finished = True
    finally:
        if finished:
            executor.shutdown()
        else:
            executor.terminate()
    document: dict[str, Any] = json_safe(result.to_dict())
    return result, document
