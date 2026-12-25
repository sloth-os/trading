"""An analysis always ends: its row follows its job through cancellation, time limits and restarts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime

import pytest

from app.ai.analyst import JOB_KIND, AnalystService
from app.ai.providers import ProviderUpdate
from app.core.config import Settings
from app.db.session import Database
from app.jobs.runner import JobRunner
from app.llm.demo import ScriptStep
from app.llm.types import LLMRequest
from tests.unit.ai.ai_support import AIStack, make_stack
from tests.unit.sim.fakes import Harness, make_harness

WALL_NOW = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)
SIGNAL = json.dumps(
    {
        "rating": "hold",
        "confidence": 0.3,
        "horizon": "swing",
        "thesis": "Nothing happens.",
        "bull_points": [],
        "bear_points": [],
        "key_levels": {"support": [], "resistance": []},
        "catalysts": [],
        "risks": [],
        "plan": None,
        "data_gaps": [],
        "report_markdown": "Nothing to do.",
    }
)


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, WALL_NOW)
    for symbol in ("AAA", "SPY"):
        await harness.market.add_instrument(symbol)
        harness.market.set_bars(symbol, date(2023, 6, 1), [100.0 + 0.1 * i for i in range(370)])
        harness.market.set_quote(symbol, 137.0)
    yield harness
    await harness.sim.stop()


@pytest.fixture
async def stack(h: Harness) -> AIStack:
    stack = make_stack(h.db, h.settings)
    await stack.add_provider(h.alice)
    return stack


def _service(h: Harness, stack: AIStack, *, timeout: float | None = None) -> tuple[AnalystService, JobRunner]:
    """A service on its own job runner, as one process has it."""
    runner = JobRunner(h.db, h.bus, h.settings, cancel_grace_seconds=0.05, poll_seconds=0.02)
    service = AnalystService(h.db, runner, stack.llm, h.sim.market_for)
    runner.register(JOB_KIND, service.run_job, timeout_seconds=timeout)
    return service, runner


def _slow(asked: asyncio.Event) -> Callable[[LLMRequest], ScriptStep]:
    def answer(_request: LLMRequest) -> ScriptStep:
        asked.set()
        return ScriptStep(text="{}", delay_s=30.0)

    return answer


async def test_cancelling_the_queued_job_ends_the_analysis(h: Harness, stack: AIStack) -> None:
    service, runner = _service(h, stack)  # never started: the job waits in the queue
    row = await service.create(h.alice, "AAA")
    assert row.job_id is not None and (await service.get(h.alice, row.id)).status == "queued"
    await runner.cancel(row.job_id, h.alice)
    after = await service.get(h.alice, row.id)
    assert (after.status, after.error) == ("canceled", "The analysis was canceled.") and after.finished_at is not None
    assert [item.status for item in (await service.list_analyses(h.alice))[0]] == ["canceled"]


async def test_cancelling_the_job_at_work_ends_the_analysis(h: Harness, stack: AIStack) -> None:
    service, runner = _service(h, stack)
    asked = asyncio.Event()
    stack.factory.script(_slow(asked))
    await runner.start()
    try:
        row = await service.create(h.alice, "AAA")
        await asyncio.wait_for(asked.wait(), 10)
        assert row.job_id is not None
        await runner.cancel(row.job_id, h.alice)
        await runner.wait(row.job_id, 10)
        after = await service.get(h.alice, row.id)
        assert (after.status, after.error) == ("canceled", "The analysis was canceled.")
    finally:
        await runner.stop()


@pytest.mark.parametrize("removed", [True, False])
async def test_an_analysis_goes_to_the_provider_it_was_started_with_or_to_none(
    h: Harness, stack: AIStack, removed: bool
) -> None:
    """Its page names the provider. When that one is switched off or deleted before the job begins, no other steps in."""
    chosen = await stack.add_provider(h.alice, name="Chosen")
    service, runner = _service(h, stack)
    stack.factory.script(SIGNAL)
    row = await service.create(h.alice, "AAA", provider_id=chosen)
    if removed:
        await stack.providers.delete(h.alice, chosen)
    else:
        await stack.providers.update(h.alice, chosen, ProviderUpdate(enabled=False))
    await runner.start()
    try:
        assert row.job_id is not None
        await runner.wait(row.job_id, 10)
        after = await service.get(h.alice, row.id)
        assert after.status == "failed" and "provider" in after.error
        assert stack.factory.requests == []
    finally:
        await runner.stop()


async def test_an_analysis_interrupted_by_a_restart_is_done_by_the_next_process(h: Harness, stack: AIStack) -> None:
    service, runner = _service(h, stack)
    asked = asyncio.Event()
    stack.factory.script(_slow(asked))
    await runner.start()
    row = await service.create(h.alice, "AAA")
    await asyncio.wait_for(asked.wait(), 10)
    await runner.stop()

    stack.factory.script(SIGNAL)
    service, runner = _service(h, stack)
    await runner.start()
    try:
        assert row.job_id is not None
        assert (await runner.wait(row.job_id, 10)).status == "done"
        after = await service.get(h.alice, row.id)
        assert (after.status, after.report_md, after.error) == ("done", "Nothing to do.", "")
    finally:
        await runner.stop()


async def test_an_analysis_that_exceeds_the_time_limit_of_its_job_fails(h: Harness, stack: AIStack) -> None:
    service, runner = _service(h, stack, timeout=0.5)
    stack.factory.script(_slow(asyncio.Event()))
    await runner.start()
    try:
        row = await service.create(h.alice, "AAA")
        assert row.job_id is not None
        await runner.wait(row.job_id, 10)
        after = await service.get(h.alice, row.id)
        assert after.status == "failed" and "time limit" in after.error
    finally:
        await runner.stop()
