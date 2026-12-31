"""LLMService and the usage meter: ledger rows, the daily allowance, the concurrency cap."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from app.ai.errors import llm_app_error
from app.ai.usage import UsageMeter, UsageRecord
from app.core.config import Settings
from app.core.errors import Forbidden, RateLimited
from app.db.models import LLMProvider, User
from app.db.session import Database
from app.llm.demo import ScriptStep
from app.llm.structured import Refused, StructuredError
from app.llm.toolloop import LoopLimits, LoopStop, ToolOutcome
from app.llm.types import (
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    StopReason,
    ToolCallPart,
    ToolSpec,
    Usage,
)
from tests.unit.ai.ai_support import AIStack, make_stack
from tests.unit.sim.fakes import make_user

SECRET_PROMPT = "my secret plan: buy low"


class Answer(BaseModel):
    value: int


def _request(text: str = SECRET_PROMPT) -> LLMRequest:
    return LLMRequest(messages=[Message.user(text)], system="[feature: chat]")


@pytest.fixture
async def stack(db: Database, settings: Settings) -> AIStack:
    return make_stack(db, settings)


@pytest.fixture
async def alice(db: Database) -> int:
    return await make_user(db, "alice")


async def test_complete_writes_one_usage_row_without_any_text(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice)
    stack.factory.script(ScriptStep(text="a confidential answer", usage=Usage(input_tokens=11, output_tokens=7)))
    call = await stack.llm.begin(alice, "chat", ref_type="thread", ref_id=5)
    result = await stack.llm.complete(call, _request())
    assert result.text == "a confidential answer" and call.usage.total == 18
    (row,) = await stack.usage_rows()
    assert (row.user_id, row.provider_id, row.feature, row.status) == (alice, provider_id, "chat", "ok")
    assert (row.input_tokens, row.output_tokens, row.shared, row.model) == (11, 7, False, "model-x")
    assert (row.ref_type, row.ref_id, row.protocol) == ("thread", "5", "openai")
    stored = " ".join(str(value) for value in vars(row).values())
    assert SECRET_PROMPT not in stored and "confidential" not in stored


async def test_failures_refusals_and_learned_flags_are_recorded(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice)
    stack.factory.script(ScriptStep(error=LLMError(LLMErrorKind.RATE_LIMIT, "slow down", status=429)))
    call = await stack.llm.begin(alice, "chat")
    with pytest.raises(LLMError) as failed:
        await stack.llm.complete(call, _request())
    assert llm_app_error(failed.value).status_code == 502 and llm_app_error(failed.value).code == "llm_upstream_error"

    stack.factory.script(
        ScriptStep(text="I can't help with that.", stop=StopReason.REFUSAL, learned={"streaming": False})
    )
    outcome, _result = await stack.llm.structured(await stack.llm.begin(alice, "analysis"), _request(), Answer)
    assert isinstance(outcome, Refused)

    stack.factory.script("not json", "still not json")
    with pytest.raises(StructuredError):
        await stack.llm.structured(await stack.llm.begin(alice, "strategy"), _request(), Answer, max_repairs=1)

    rows = await stack.usage_rows()
    assert [(row.feature, row.status, row.error_code) for row in rows] == [
        ("chat", "error", "rate_limit"),
        ("analysis", "refusal", ""),
        ("strategy", "ok", ""),
        ("strategy", "error", "structured_output"),
    ]
    async with stack.db.read_session() as session:
        provider = await session.get(LLMProvider, provider_id)
    assert provider is not None
    assert provider.capabilities == {"models": {"model-x": {"learned": {"streaming": False}}}}


@pytest.mark.settings(llm_default_daily_token_limit=1000)
async def test_daily_allowance_applies_to_shared_providers_only(stack: AIStack, alice: int, db: Database) -> None:
    shared = await stack.add_provider(None, name="Shared", shared=True)
    stack.factory.script(ScriptStep(text="ok", usage=Usage(input_tokens=600, output_tokens=300)))
    call = await stack.llm.begin(alice, "chat")
    assert call.provider.metered
    await stack.llm.complete(call, _request())
    assert (await stack.meter.quota(alice)).remaining == 100

    stack.factory.script(ScriptStep(text="ok", usage=Usage(input_tokens=200, output_tokens=50)))
    await stack.llm.complete(await stack.llm.begin(alice, "chat"), _request())
    with pytest.raises(RateLimited) as exceeded:
        await stack.llm.begin(alice, "chat")
    assert exceeded.value.code == "llm_quota_exceeded" and exceeded.value.status_code == 429
    assert "Retry-After" in exceeded.value.headers
    assert not stack.factory.steps and len(stack.factory.clients) == 2, "no request was sent after the refusal"

    # An allowance of the user's own counts instead of the default.
    async with db.write_session() as session:
        user = await session.get(User, alice)
        assert user is not None
        user.llm_daily_token_limit = 5000
    assert (await stack.llm.begin(alice, "chat")).provider.provider_id == shared

    # The user's own provider is recorded but never limited.
    async with db.write_session() as session:
        user = await session.get(User, alice)
        assert user is not None
        user.llm_daily_token_limit = 10
    await stack.add_provider(alice, name="Own")
    stack.factory.script(ScriptStep(text="ok", usage=Usage(input_tokens=5000, output_tokens=5000)))
    own_call = await stack.llm.begin(alice, "chat")
    assert not own_call.provider.metered
    await stack.llm.complete(own_call, _request())
    assert (await stack.meter.quota(alice)).used == 1150


@pytest.mark.parametrize("default", [0, 1000])
async def test_an_own_allowance_of_zero_keeps_a_user_off_the_shared_providers(
    db: Database, settings: Settings, default: int
) -> None:
    """Whatever the server's default is: 0 there means no limit, and for one user no use at all."""
    stack = make_stack(db, settings.model_copy(update={"llm_default_daily_token_limit": default}))
    alice, bob = await make_user(db, "alice"), await make_user(db, "bob")
    shared = await stack.add_provider(None, name="Shared", shared=True)
    async with db.write_session() as session:
        user = await session.get(User, alice)
        assert user is not None
        user.llm_daily_token_limit = 0
    blocked = await stack.meter.quota(alice)
    assert (blocked.limit, blocked.remaining, blocked.exhausted) == (0, 0, True)
    with pytest.raises(Forbidden) as refused:
        await stack.llm.begin(alice, "chat")
    assert refused.value.code == "shared_models_blocked"
    # Tomorrow is no better: the answer must not promise it.
    assert "midnight" not in refused.value.message and "Retry-After" not in refused.value.headers
    assert not stack.factory.clients, "nothing was sent"

    assert (await stack.llm.begin(bob, "chat")).provider.provider_id == shared
    assert (await stack.meter.quota(bob)).remaining == (default or None)
    own = await stack.add_provider(alice, name="Own")
    assert (await stack.llm.begin(alice, "chat", provider_id=own)).provider.provider_id == own


async def test_yesterdays_usage_does_not_count(stack: AIStack, alice: int, db: Database, settings: Settings) -> None:
    now = datetime(2025, 3, 10, 9, 0, tzinfo=UTC)
    old = UsageMeter(db, lambda: settings, clock=lambda: now - timedelta(days=1))
    today = UsageMeter(db, lambda: settings, clock=lambda: now)
    record = UsageRecord(
        user_id=alice, feature="chat", protocol="openai", model="m", shared=True, usage=Usage(input_tokens=400)
    )
    await old.record([record])
    await today.record(
        [record, UsageRecord(user_id=alice, feature="agent", protocol="openai", model="m", status="error")]
    )
    status = await today.quota(alice)
    assert status.used == 400 and status.resets_at == datetime(2025, 3, 11, tzinfo=UTC)
    report = await today.report(alice, days=7)
    assert [(bucket.day, bucket.feature, bucket.requests, bucket.errors) for bucket in report.buckets] == [
        ("2025-03-10", "agent", 1, 1),
        ("2025-03-10", "chat", 1, 0),
        ("2025-03-09", "chat", 1, 0),
    ]
    assert report.totals()["total_tokens"] == 800 and report.buckets[1].shared_tokens == 400


@pytest.mark.settings(llm_max_concurrency_per_user=1)
async def test_concurrent_calls_of_one_user_are_capped(stack: AIStack, alice: int, db: Database) -> None:
    bob = await make_user(db, "bob")
    await stack.add_provider(alice)
    await stack.add_provider(bob)
    stack.factory.script(ScriptStep(text="slow", delay_s=30.0))
    first_call = await stack.llm.begin(alice, "chat")
    first = asyncio.create_task(stack.llm.complete(first_call, _request()))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if stack.factory.clients:  # the first call has its slot and its script
            break
    assert stack.meter.active(alice) == 1

    stack.factory.script("second")
    with pytest.raises(RateLimited) as busy:
        await stack.llm.complete(await stack.llm.begin(alice, "chat"), _request())
    assert busy.value.code == "llm_busy" and busy.value.status_code == 429
    # Another user is not affected.
    assert (await stack.llm.complete(await stack.llm.begin(bob, "chat"), _request())).text == "second"

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert stack.meter.active(alice) == 0, "a cancelled call gives its slot back"
    stack.factory.script("third")
    assert (await stack.llm.complete(await stack.llm.begin(alice, "chat"), _request())).text == "third"
    statuses = [(row.user_id, row.status) for row in await stack.usage_rows()]
    assert (alice, "canceled") in statuses and statuses.count((alice, "ok")) == 1


@pytest.mark.settings(llm_max_concurrency_per_user=1, llm_default_daily_token_limit=500)
async def test_requests_that_waited_for_a_slot_see_what_was_used_meanwhile(db: Database, settings: Settings) -> None:
    """Many requests sent at once must not each spend the allowance that was left before the first one."""
    alice = await make_user(db, "alice")
    stack = make_stack(db, settings, slot_wait_seconds=10.0)
    await stack.add_provider(None, name="Shared", shared=True)
    calls = [await stack.llm.begin(alice, "chat") for _ in range(5)]
    stack.factory.script(ScriptStep(text="ok", usage=Usage(input_tokens=600), delay_s=0.3))
    answers = await asyncio.gather(*(stack.llm.complete(call, _request()) for call in calls), return_exceptions=True)
    refused = [answer.code for answer in answers if isinstance(answer, RateLimited)]
    assert refused == ["llm_quota_exceeded"] * 4
    assert (await stack.meter.quota(alice)).used == 600


@pytest.mark.settings(llm_default_daily_token_limit=500)
async def test_tool_loop_is_metered_per_request_and_bounded_by_the_allowance(stack: AIStack, alice: int) -> None:
    await stack.add_provider(None, name="Shared", shared=True)
    tool = ToolSpec(
        name="ping",
        description="ping",
        input_schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    )
    heavy = Usage(input_tokens=300, output_tokens=300)
    stack.factory.script(
        ScriptStep(tool_calls=[("ping", {})], usage=heavy),
        ScriptStep(tool_calls=[("ping", {})], usage=heavy),
        ScriptStep(text="wrapped up", usage=Usage(input_tokens=10, output_tokens=10)),
    )
    executed: list[str] = []

    async def execute(call: ToolCallPart) -> ToolOutcome:
        executed.append(call.name)
        return ToolOutcome.of({"pong": True})

    result = await stack.llm.tool_loop(
        await stack.llm.begin(alice, "chat"),
        system="[feature: chat]",
        messages=[Message.user("go")],
        tools=[tool],
        execute=execute,
        limits=LoopLimits(max_total_tokens=1_000_000),
    )
    assert result.stop_reason is LoopStop.BUDGET, "the turn's budget is what is left of the daily allowance"
    assert executed == ["ping"]
    rows = await stack.usage_rows()
    assert len(rows) == len(result.model_results) and all(row.shared and row.feature == "chat" for row in rows)


@pytest.mark.settings(llm_max_concurrency_per_user=2, llm_default_daily_token_limit=3000)
async def test_parallel_tool_loops_share_what_is_left_of_the_allowance(stack: AIStack, alice: int) -> None:
    """Two runs at the same time must not each spend all that was left when they began."""
    await stack.add_provider(None, name="Shared", shared=True)
    tool = ToolSpec(
        name="ping",
        description="ping",
        input_schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    )
    step = ScriptStep(tool_calls=[("ping", {})], usage=Usage(input_tokens=300), delay_s=0.02)

    async def execute(_call: ToolCallPart) -> ToolOutcome:
        return ToolOutcome.of({})

    async def turn() -> LoopStop:
        call = await stack.llm.begin(alice, "agent")
        result = await stack.llm.tool_loop(
            call,
            system="[feature: chat]",
            messages=[Message.user("go")],
            tools=[tool],
            execute=execute,
            limits=LoopLimits(max_steps=20, summarize_on_limit=False),
        )
        return result.stop_reason

    stack.factory.script(*[step] * 20)
    first = asyncio.create_task(turn())
    for _ in range(5000):
        if stack.factory.clients:
            break
        await asyncio.sleep(0.001)
    stack.factory.script(*[step] * 20)
    for _ in range(5000):
        if len(stack.factory.clients[0].requests) >= 4:
            break
        await asyncio.sleep(0.001)
    assert (await stack.meter.quota(alice)).used >= 900, "tokens count from the answer on, not from the end of the turn"
    stops = await asyncio.gather(first, turn())
    assert stops == [LoopStop.BUDGET, LoopStop.BUDGET]
    # Each of the two may have had one request under way when the allowance was used up.
    assert 3000 <= (await stack.meter.quota(alice)).used <= 3000 + 300


async def test_a_turn_that_ends_while_the_allowance_is_read_is_not_overlooked(
    db: Database, settings: Settings, alice: int
) -> None:
    """Its rows come too late for the sum over the ledger, and it counts as running no more."""

    def ends_now() -> Settings:  # asked for after the ledger was read
        meter.note_recorded(alice, 900)
        return settings

    meter = UsageMeter(db, ends_now)
    meter.note_received(alice, 900)
    assert (await meter.quota(alice)).used == 900
    assert (await UsageMeter(db, lambda: settings).quota(alice)).used == 0


async def test_the_tokens_of_many_failed_attempts_fit_into_one_row(stack: AIStack, alice: int) -> None:
    """The broken attempts of one call share a row, however much the server says that each of them cost."""
    usage = Usage(input_tokens=2**33, output_tokens=2**33, cache_read_tokens=2**33, cache_write_tokens=2**33)
    record = UsageRecord(user_id=alice, protocol="openai", model="m", feature="chat", shared=True, usage=usage)
    await stack.meter.record([record, record])
    report = await stack.meter.report(alice)
    assert report.totals()["requests"] == 2 and report.quota.used == report.totals()["total_tokens"] > 2**31
    [row] = (await stack.meter.shared_report()).rows
    assert row.total_tokens == report.quota.used
