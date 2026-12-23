"""Workbench helpers that need no HTTP."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import multiprocessing
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, date, datetime
from multiprocessing.connection import wait as wait_for_end
from typing import Any

import numpy as np
import pytest

from app.core.errors import ValidationFailed
from app.db.models import Job
from app.db.models.quant import Backtest
from app.db.session import Database
from app.jobs.procpool import RemoteError, WorkerCanceled
from app.quant import (
    BacktestCancelled,
    BacktestConfig,
    Issue,
    OptimizationConfig,
    SpecError,
    StitchTask,
    StrategyRunner,
    TrialBatch,
    run_optimization,
    run_stitched,
    run_trial_batch,
    run_walk_forward,
)
from app.quant.compiler import require_spec
from app.quant.spec import ParamRange, WalkForward
from app.workbench import workers
from app.workbench.backtests import describe_remote_error, resolve_run_spec
from app.workbench.common import InvalidStrategy, check_spec, check_spec_in_thread, json_safe, reconcile_with_job
from app.workbench.data import RunData, check_window, history_start, load_run_data
from app.workbench.optimizations import _with_params
from app.workbench.strategies import normalize_tags
from app.workbench.workers import SearchControl, SharedDataExecutor, backtest_worker, run_search
from tests.unit.sim.fakes import FakeClock, FakeMarketData, make_user
from tests.unit.workbench.workbench_support import TREND, wave_bars

START = date(2020, 1, 1)
CONFIG = BacktestConfig(start=date(2020, 6, 1), end=date(2021, 12, 31), benchmark=None)


def run_data() -> RunData:
    return RunData(bars={"AAA": wave_bars("AAA", START, 520)})


def test_json_safe_replaces_non_finite_numbers() -> None:
    document = {"a": [1.5, math.nan, (math.inf, 2)], "b": {"c": -math.inf, "d": "text", "e": None, "f": 3}}
    assert json_safe(document) == {"a": [1.5, None, [None, 2]], "b": {"c": None, "d": "text", "e": None, "f": 3}}


def test_check_spec_raises_with_issue_paths_and_returns_warnings() -> None:
    with pytest.raises(InvalidStrategy) as caught:
        check_spec({**TREND, "signals": {"long_entry": "fast_ma >"}})
    error = caught.value
    assert error.status_code == 422 and error.code == "invalid_strategy"
    assert error.details["issues"][0]["path"] == "$.signals.long_entry"
    assert error.details["fields"][0] == {
        "field": "$.signals.long_entry",
        "message": error.details["issues"][0]["message"],
        "type": "strategy",
    }
    assert "$.signals.long_entry" in error.message

    parsed, warnings = check_spec({**TREND, "signals": {"long_entry": "fast_ma > slow_ma"}, "risk": {}})
    assert parsed.name == "Trend" and warnings and all(issue.level == "warning" for issue in warnings)
    with pytest.raises(InvalidStrategy):
        check_spec(TREND, known=["BBB"])


def test_tags_are_normalized_and_limited() -> None:
    assert normalize_tags(["  Trend ", "trend", "Mean   Reversion", ""]) == ["trend", "mean reversion"]
    with pytest.raises(ValidationFailed):
        normalize_tags(["x" * 25])
    with pytest.raises(ValidationFailed):
        normalize_tags([f"tag{number}" for number in range(11)])


def test_applied_parameters_keep_their_type_and_widen_the_declared_range() -> None:
    spec = _with_params(TREND, {"fast": 3.0, "slow": 45})
    assert spec["params"]["fast"] == {"value": 3, "type": "int", "min": 3, "max": 10, "step": 5}
    assert spec["params"]["slow"]["max"] == 45 and TREND["params"]["slow"]["max"] == 30
    require_spec(spec)
    for bad in ({"other": 1}, {"fast": math.nan}, {"fast": True}):
        with pytest.raises(ValidationFailed):
            _with_params(TREND, bad)


def test_backtest_window_limits_and_warm_up_history() -> None:
    today = date(2024, 6, 3)
    check_window(BacktestConfig(start=date(1995, 1, 3)), today)
    with pytest.raises(ValidationFailed) as too_long:
        check_window(BacktestConfig(start=date(1990, 1, 2)), today)
    assert too_long.value.code == "window_too_long"
    with pytest.raises(ValidationFailed) as future:
        check_window(BacktestConfig(start=today), today)
    assert future.value.code == "invalid_window"
    # 200 trading days are about 290 calendar days; the loader asks for a little more.
    assert 290 <= (date(2021, 1, 4) - history_start(date(2021, 1, 4), 200)).days <= 330


def test_remote_errors_only_expose_messages_written_for_users() -> None:
    assert describe_remote_error(RemoteError("BacktestError", "no bars in the window")) == "no bars in the window"
    hidden = describe_remote_error(RemoteError("KeyError", "'/srv/secret/path'", "Traceback ..."))
    assert "secret" not in hidden and "internal error" in hidden


class FakeHandle:
    def __init__(self, canceled: bool = False) -> None:
        self.canceled = canceled
        self.reports: list[float] = []

    def progress(self, fraction: float, message: str = "") -> None:
        self.reports.append(fraction)


def test_backtest_worker_returns_a_json_document_and_honours_cancellation() -> None:
    handle = FakeHandle()
    document = backtest_worker(handle, TREND, CONFIG.model_dump(mode="json"), run_data())  # type: ignore[arg-type]
    assert document["metrics"]["bars"] > 300 and document["equity"]["t"] and handle.reports[-1] == 1.0
    assert handle.reports == sorted(handle.reports)
    assert json_safe(document) == document
    with pytest.raises(WorkerCanceled):
        backtest_worker(FakeHandle(canceled=True), TREND, CONFIG.model_dump(mode="json"), run_data())  # type: ignore[arg-type]
    with pytest.raises(SpecError):
        backtest_worker(handle, {**TREND, "universe": []}, CONFIG.model_dump(mode="json"), run_data())  # type: ignore[arg-type]


class RecordingPool:
    """Stands in for the process pool: runs submissions inline and records what was sent."""

    def __init__(self) -> None:
        self.sent: list[tuple[Any, tuple[Any, ...]]] = []
        self.shutdowns: list[tuple[bool, bool]] = []

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Future[Any]:
        self.sent.append((fn, args))
        future: Future[Any] = Future()
        future.set_result(fn(*args, **kwargs))
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdowns.append((wait, cancel_futures))


def test_trial_batches_travel_without_market_data(monkeypatch: pytest.MonkeyPatch) -> None:
    data = run_data()
    executor = SharedDataExecutor(2, data)
    executor.shutdown()
    pool = RecordingPool()
    monkeypatch.setattr(executor, "_pool", pool)
    # What the pool initializer does in every worker process, once.
    monkeypatch.setattr(workers, "_shared", None)
    workers._install_shared(data.bars, data.actions, data.instruments)

    opt = OptimizationConfig(backtest=CONFIG, min_trades=0, oos_fraction=0.25)
    fanned_out = run_optimization(TREND, None, opt, data.bars, executor=executor)
    inline = run_optimization(TREND, None, opt, data.bars)
    assert fanned_out.to_dict() == inline.to_dict() and len(fanned_out.trials) == 4

    assert pool.sent and all(fn is workers._run_shared for fn, _args in pool.sent)
    for _fn, (function, batch) in pool.sent:
        assert function is run_trial_batch
        assert isinstance(batch, TrialBatch) and batch.bars == {} and batch.actions == ()

    # The account of a walk-forward analysis travels the same way.
    pool.sent.clear()
    windows = opt.model_copy(update={"walk_forward": WalkForward(train_bars=120, test_bars=40)})
    analysis = run_walk_forward(TREND, None, windows, data.bars, executor=executor)
    assert analysis.to_dict() == run_walk_forward(TREND, None, windows, data.bars).to_dict()
    function, task = pool.sent[-1][1]
    assert function is run_stitched and isinstance(task, StitchTask) and task.bars == {}

    # A batch on other bars is not ours to complete: it is passed on untouched.
    other = TrialBatch(require_spec(TREND), CONFIG, ({"fast": 5},), {"AAA": wave_bars("AAA", START, 520)})
    assert len(executor.submit(run_trial_batch, other).result()) == 1
    assert pool.sent[-1] == (run_trial_batch, (other,))
    assert executor.submit(len, "abc").result() == 3
    executor.shutdown(wait=False, cancel_futures=True)
    assert pool.shutdowns == [(False, True)]


def test_a_worker_without_shared_data_refuses_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workers, "_shared", None)
    batch = TrialBatch(require_spec(TREND), CONFIG, ({"fast": 5},), {})
    with pytest.raises(RuntimeError, match="not initialized"):
        workers._run_shared(run_trial_batch, batch)


def test_search_control_stops_a_search_on_cancel_and_on_its_time_budget() -> None:
    control = SearchControl(budget_seconds=3600)
    assert not control.should_stop()
    control.report(0.4)
    control.cancel()
    assert control.should_stop() and control.canceled and not control.timed_out and control.progress == 0.4
    expired = SearchControl(budget_seconds=0)
    assert expired.should_stop() and expired.timed_out and not expired.canceled

    config = OptimizationConfig(backtest=CONFIG, min_trades=0).model_dump(mode="json")
    with pytest.raises(BacktestCancelled):
        run_search(TREND, config, run_data(), 1, expired)


def test_cancelling_a_walk_forward_analysis_ends_its_worker_processes() -> None:
    config = OptimizationConfig(
        backtest=CONFIG,
        min_trades=0,
        params={"fast": ParamRange(min=2, max=60, step=0.1)},
        max_trials=500,
        walk_forward=WalkForward(train_bars=120, test_bars=20),
    )
    before = set(multiprocessing.active_children())
    control = SearchControl(budget_seconds=3600)
    with ThreadPoolExecutor(1) as thread:
        search = thread.submit(run_search, TREND, config.model_dump(mode="json"), run_data(), 2, control)
        deadline = time.monotonic() + 60
        while control.progress == 0 and not search.done() and time.monotonic() < deadline:
            time.sleep(0.02)
        pool = set(multiprocessing.active_children()) - before
        assert pool and 0 < control.progress < 0.9 and control.message.startswith("Searching in window ")
        control.cancel()
        with pytest.raises(BacktestCancelled):
            search.result(timeout=30)
    # Not join() and is_alive(): the pool's own thread collects the exit status at the same moment, and whoever
    # comes second is told that the process still runs. The sentinel is ready when the process has ended.
    for process in pool:
        assert wait_for_end([process.sentinel], timeout=10)


async def test_resolve_run_spec_needs_exactly_one_source() -> None:
    class NoStrategies:
        async def version(self, *args: Any) -> Any:
            raise AssertionError("not reached")

    strategies: Any = NoStrategies()
    assert await resolve_run_spec(strategies, 1, spec=TREND, strategy_id=None, version=None) == (TREND, None, None)
    for spec, strategy_id in ((None, None), (TREND, 3)):
        with pytest.raises(ValidationFailed):
            await resolve_run_spec(strategies, 1, spec=spec, strategy_id=strategy_id, version=None)


async def test_runs_are_closed_when_their_job_ended_without_the_handler(db: Database) -> None:
    user_id = await make_user(db, "carol")
    async with db.write_session() as session:
        jobs = [
            Job(kind="backtest", user_id=user_id, status=status, error=error)
            for status, error in (("canceled", ""), ("failed", "The job exceeded its time limit."), ("running", ""))
        ]
        session.add_all(jobs)
        await session.flush()
        rows = [Backtest(user_id=user_id, spec=TREND, config={}, status="running", job_id=job.id) for job in jobs]
        rows.append(Backtest(user_id=user_id, spec=TREND, config={}, status="queued", job_id=987654))
        rows.append(Backtest(user_id=user_id, spec=TREND, config={}, status="done", job_id=jobs[0].id))
        session.add_all(rows)
        await session.flush()
        changed = [await reconcile_with_job(session, row) for row in rows]
        outcome = [(row.status, row.error) for row in rows]
    assert changed == [True, True, False, True, False]
    assert outcome == [
        ("canceled", ""),
        ("failed", "The job exceeded its time limit."),
        ("running", ""),
        ("failed", "The job of this run no longer exists."),
        ("done", ""),
    ]


async def test_run_data_is_keyed_by_the_spec_symbols(db: Database) -> None:
    market = FakeMarketData(db, FakeClock(datetime(2024, 12, 2, 15, 0, tzinfo=UTC)))
    market.mode = "synthetic"
    for symbol in ("AAA", "BBB", "IDX"):
        await market.add_instrument(symbol)
    market.set_bars("AAA", date(2023, 1, 3), [100.0 + number for number in range(300)])
    market.set_bars("IDX", date(2023, 1, 3), [50.0] * 300)
    market.add_action("AAA", date(2023, 9, 1), "dividend", 0.5)
    market.add_action("AAA", date(2023, 3, 1), "dividend", 0.5)
    market.add_action("IDX", date(2023, 9, 5), "dividend", 0.1)
    market.add_action("AAA", date(2023, 10, 2), "split", 2.0)
    spec = require_spec({**TREND, "universe": ["AAA", "BBB"]})
    config = BacktestConfig(start=date(2023, 6, 1), end=date(2023, 12, 29), benchmark="IDX")

    data = await load_run_data(market, spec, config)  # type: ignore[arg-type]
    assert set(data.bars) == {"AAA"} and set(data.instruments) == {"AAA"}
    first = data.bars["AAA"].first_date
    assert first is not None and first < date(2023, 5, 15)  # warm-up history before the start
    assert data.benchmark is not None and data.benchmark.symbol == "IDX"
    assert sorted((item.symbol, item.kind, item.ex_date) for item in data.actions) == [
        ("AAA", "dividend", date(2023, 9, 1)),
        ("IDX", "dividend", date(2023, 9, 5)),
    ]
    assert any(note.startswith("BBB: no price history") for note in data.notes)
    assert any("generated" in note for note in data.notes)
    assert dataclasses.is_dataclass(data)

    with pytest.raises(ValidationFailed) as unknown:
        await load_run_data(market, require_spec({**TREND, "universe": ["AAA", "ZZZ"]}), config)  # type: ignore[arg-type]
    assert unknown.value.code == "unknown_symbol" and unknown.value.details["symbols"] == ["ZZZ"]
    missing_benchmark = await load_run_data(market, spec, config.model_copy(update={"benchmark": "NOPE"}))  # type: ignore[arg-type]
    assert missing_benchmark.benchmark is None and any("NOPE" in note for note in missing_benchmark.notes)

    live: Any = FakeMarketData(db, FakeClock(datetime(2024, 12, 2, 15, 0, tzinfo=UTC)))
    assert live.mode == "live"
    with pytest.raises(ValidationFailed) as real:
        await load_run_data(live, spec, config.model_copy(update={"data_mode": "synthetic"}))
    assert real.value.code == "synthetic_symbols_only"


async def test_a_run_loads_enough_history_for_recursive_averages_to_settle(db: Database) -> None:
    """The ATR of a bar must not depend on how much history was loaded: a bot loads from another date."""
    market = FakeMarketData(db, FakeClock(datetime(2024, 12, 2, 15, 0, tzinfo=UTC)))
    await market.add_instrument("AAA")
    closes = [100.0 + 10.0 * math.sin(day / 9.0) + (day % 7) for day in range(1200)]
    days = market.set_bars("AAA", date(2019, 1, 2), closes)
    spec = require_spec(
        {
            "name": "Stops",
            "universe": ["AAA"],
            "signals": {"long_entry": "close > ema(close, 10)"},
            "risk": {"atr_stop_multiple": 2, "atr_period": 14},
        }
    )
    runner = StrategyRunner(spec)
    start = days[1000]
    data = await load_run_data(market, spec, BacktestConfig(start=start, end=days[-1], benchmark=None))  # type: ignore[arg-type]
    loaded = runner.prepare(data.bars).data["AAA"].atr
    everything = runner.prepare({"AAA": await market.bars("AAA", end=days[-1])}).data["AAA"].atr
    assert loaded is not None and everything is not None and len(loaded) < len(everything)
    np.testing.assert_allclose(loaded[-200:], everything[-200:], rtol=1e-9)
    assert len(loaded) - 200 >= runner.history_bars


def test_issue_round_trip_for_the_api() -> None:
    error = InvalidStrategy([Issue("warning", "$.risk", "no stop"), Issue("error", "$.universe", "empty")])
    assert [item["level"] for item in error.details["issues"]] == ["warning", "error"]
    assert [item["field"] for item in error.details["fields"]] == ["$.universe"]


async def test_a_cancelled_search_ends_at_once_and_leaves_no_worker_behind() -> None:
    # Eight trials of many seconds each: the first batch would keep a worker busy for minutes.
    slow = {
        **TREND,
        "indicators": {
            "fast_ma": " + ".join(f"pct_rank(close * (fast + {k}), 2400)" for k in range(5)),
            "slow_ma": "sma(close, slow)",
        },
    }
    symbols = [f"S{n}" for n in range(12)]
    bars = {symbol: wave_bars(symbol, date(2000, 1, 3), 6000) for symbol in symbols}
    config = {
        "backtest": {"start": "2012-01-02", "end": "2022-01-03", "symbols": symbols, "benchmark": None},
        "params": {"fast": {"min": 1, "max": 8, "step": 1}},
    }
    control = SearchControl(budget_seconds=3600)
    data = RunData(bars=bars)
    before = set(multiprocessing.active_children())
    search = asyncio.create_task(asyncio.to_thread(run_search, slow, config, data, 1, control))
    for _ in range(400):
        await asyncio.sleep(0.05)
        if set(multiprocessing.active_children()) - before:
            break
    await asyncio.sleep(3)
    assert not search.done()
    asked = time.monotonic()
    control.cancel()
    with pytest.raises(BacktestCancelled):
        await search
    assert time.monotonic() - asked < 3
    # The pool waits for its worker as well. Of two that wait, one is told for a moment that the process still runs.
    while left := set(multiprocessing.active_children()) - before:
        assert time.monotonic() - asked < 10, f"still there: {left}"
        await asyncio.sleep(0.02)


async def test_strategies_are_checked_outside_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    def recorded(*args: Any, **kwargs: Any) -> list[Issue]:
        seen.append(threading.get_ident())
        return []

    monkeypatch.setattr("app.workbench.common.validate_spec", recorded)
    await check_spec_in_thread(TREND)
    assert seen and threading.get_ident() not in seen
