"""The tool loop on scripted clients."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import pytest

from app.core.errors import AppError
from app.llm.demo import DemoClient, ScriptedClient, ScriptStep
from app.llm.toolloop import (
    LoopLimits,
    LoopResult,
    LoopStop,
    LoopSuspension,
    ToolCallRecord,
    ToolLoop,
    ToolOutcome,
    ToolStatus,
    cap_result,
    resume_tool_loop,
    run_tool_loop,
)
from app.llm.types import (
    EndpointConfig,
    LLMError,
    LLMErrorKind,
    LLMResult,
    Message,
    StopReason,
    StreamEvent,
    ToolCallPart,
    ToolSpec,
    Usage,
)
from app.llm.wire import repair_history


def _tool(name: str, effect: str = "read", timeout_s: float = 5.0) -> ToolSpec:
    schema = {
        "type": "object",
        "properties": {"symbol": {"type": "string"}},
        "required": ["symbol"],
        "additionalProperties": False,
    }
    return ToolSpec(name=name, description=name, input_schema=schema, effect=effect, timeout_s=timeout_s)  # type: ignore[arg-type]


QUOTE = _tool("get_quote")
NEWS = _tool("get_news")
SLOW = _tool("slow_read", timeout_s=0.05)
BUY = _tool("place_order", "write")
NOTE = _tool("write_note", "write")
TOOLS = [QUOTE, NEWS, SLOW, BUY, NOTE]
USER = [Message.user("What about AAPL?")]
USAGE = Usage(input_tokens=100, output_tokens=20)

Executor = Callable[[ToolCallPart], Awaitable[ToolOutcome]]


def call(name: str, symbol: str = "AAPL") -> tuple[str, dict[str, Any]]:
    return name, {"symbol": symbol}


def well_formed(history: Sequence[Message]) -> bool:
    """Every tool call is answered exactly once, in order, by the next message."""
    return [message.to_dict() for message in repair_history(history)] == [message.to_dict() for message in history]


def echo_executor(log: list[str] | None = None) -> Executor:
    async def execute(part: ToolCallPart) -> ToolOutcome:
        if log is not None:
            log.append(f"{part.name}:{part.args['symbol']}")
        return ToolOutcome.of({"tool": part.name, "symbol": part.args["symbol"]})

    return execute


async def run(client: ScriptedClient, execute: Executor | None = None, **options: Any) -> LoopResult:
    options.setdefault("limits", LoopLimits())
    return await run_tool_loop(
        client, system="You are a copilot.", messages=USER, tools=TOOLS, execute=execute or echo_executor(), **options
    )


async def test_plain_answer_ends_the_turn() -> None:
    client = ScriptedClient([ScriptStep(text="AAPL looks fine.", usage=USAGE)])
    result = await run(client)
    assert result.stop_reason is LoopStop.END and result.text == "AAPL looks fine."
    assert [message.role for message in result.messages] == ["assistant"]
    assert result.steps == 1 and result.usage == USAGE and result.tool_calls == [] and result.notice == ""
    sent = client.requests[0]
    assert sent.system == "You are a copilot." and list(sent.tools) == TOOLS and sent.tool_choice == "auto"


async def test_read_tools_run_concurrently_and_results_keep_the_emitted_order() -> None:
    active = 0
    peak = 0
    both_running = asyncio.Event()

    async def execute(part: ToolCallPart) -> ToolOutcome:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            both_running.set()
        await asyncio.wait_for(both_running.wait(), timeout=2)
        active -= 1
        return ToolOutcome.of({"symbol": part.args["symbol"]})

    client = ScriptedClient(
        [
            ScriptStep(text="Checking.", tool_calls=[call("get_quote", "AAPL"), call("get_news", "MSFT")], usage=USAGE),
            ScriptStep(text="Done.", usage=USAGE),
        ]
    )
    records: list[ToolCallRecord] = []
    upstream: list[LLMResult] = []
    events: list[StreamEvent] = []
    result = await run(client, execute, on_tool=records.append, on_result=upstream.append, on_event=events.append)
    assert peak == 2
    assert [message.role for message in result.messages] == ["assistant", "tool", "assistant"]
    results = result.messages[1].parts
    assert [json.loads(part.content)["symbol"] for part in results] == ["AAPL", "MSFT"]  # type: ignore[union-attr]
    assert [part.tool_call_id for part in results] == [c.id for c in result.messages[0].tool_calls]  # type: ignore[union-attr]
    assert result.text == "Done." and result.steps == 2 and result.usage == USAGE + USAGE
    assert [record.status for record in result.tool_calls] == [ToolStatus.OK, ToolStatus.OK]
    assert records == result.tool_calls and upstream == result.model_results and len(upstream) == 2
    assert sum(1 for event in events if event.type == "stop") == 2
    assert well_formed([*USER, *result.messages])
    assert client.requests[1].messages[-1].role == "tool"


async def test_read_concurrency_is_bounded() -> None:
    active = 0
    peak = 0

    async def execute(part: ToolCallPart) -> ToolOutcome:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return ToolOutcome.of("ok")

    client = ScriptedClient([ScriptStep(tool_calls=[call("get_quote", s) for s in "ABCD"]), "Done."])
    await run(client, execute, limits=LoopLimits(read_concurrency=2))
    assert peak == 2


async def test_writes_run_one_by_one_in_emitted_order_after_the_reads() -> None:
    log: list[str] = []
    writing = 0

    async def execute(part: ToolCallPart) -> ToolOutcome:
        nonlocal writing
        if part.name in ("place_order", "write_note"):
            writing += 1
            assert writing == 1
            await asyncio.sleep(0.01)
            writing -= 1
        else:
            await asyncio.sleep(0.02)
        log.append(f"{part.name}:{part.args['symbol']}")
        return ToolOutcome.of("ok")

    emitted = [call("place_order", "A"), call("get_quote", "B"), call("write_note", "C"), call("get_news", "D")]
    client = ScriptedClient([ScriptStep(tool_calls=emitted), "Done."])
    result = await run(client, execute)
    assert sorted(log[:2]) == ["get_news:D", "get_quote:B"]
    assert log[2:] == ["place_order:A", "write_note:C"]
    assert [part.name for part in result.messages[1].parts] == [name for name, _ in emitted]  # type: ignore[union-attr]
    assert [record.effect for record in result.tool_calls if record.name == "place_order"] == ["write"]


async def test_invalid_calls_become_error_results_and_are_not_executed() -> None:
    log: list[str] = []
    calls = [
        ("no_such_tool", {"symbol": "AAPL"}),
        ToolCallPart(id="bad-json", name="get_quote", args_error="Expecting ',' delimiter"),
        ("get_quote", {"symbol": 7}),
        ("get_quote", {"symbol": "AAPL", "extra": True}),
        ("get_news", {}),
        call("get_quote", "MSFT"),
    ]
    client = ScriptedClient([ScriptStep(tool_calls=calls), "Sorry, fixed."])
    result = await run(client, echo_executor(log))
    assert log == ["get_quote:MSFT"]
    parts = result.messages[1].parts
    assert [part.is_error for part in parts] == [True, True, True, True, True, False]  # type: ignore[union-attr]
    texts = [part.content for part in parts]  # type: ignore[union-attr]
    assert "Unknown tool 'no_such_tool'" in texts[0] and "get_quote" in texts[0]
    assert "not a valid JSON object" in texts[1]
    assert "symbol: expected string, got number" in texts[2]
    assert "unknown property 'extra'" in texts[3]
    assert "missing required property 'symbol'" in texts[4]
    statuses = [record.status for record in result.tool_calls]
    assert statuses.count(ToolStatus.INVALID) == 4 and statuses.count(ToolStatus.UNKNOWN) == 1
    assert result.stop_reason is LoopStop.END and well_formed([*USER, *result.messages])


async def test_calls_beyond_the_per_step_cap_are_rejected() -> None:
    log: list[str] = []
    client = ScriptedClient([ScriptStep(tool_calls=[call("get_quote", s) for s in "ABCD"]), "Done."])
    result = await run(client, echo_executor(log), limits=LoopLimits(max_calls_per_step=2))
    assert sorted(log) == ["get_quote:A", "get_quote:B"]
    parts = result.messages[1].parts
    assert [part.is_error for part in parts] == [False, False, True, True]  # type: ignore[union-attr]
    assert "Too many tool calls in one step (limit 2)" in parts[3].content  # type: ignore[union-attr]
    assert [record.status for record in result.tool_calls].count(ToolStatus.REJECTED) == 2


async def test_timeouts_and_failures_do_not_cancel_siblings() -> None:
    async def execute(part: ToolCallPart) -> ToolOutcome:
        if part.name == "slow_read":
            await asyncio.sleep(5)
        if part.args["symbol"] == "BOOM":
            raise RuntimeError("secret internal detail")
        if part.args["symbol"] == "HALT":
            raise AppError("Trading in HALT is halted.")
        if part.args["symbol"] == "ERR":
            return ToolOutcome.error("No data for ERR.")
        await asyncio.sleep(0.1)
        return ToolOutcome.of("fine")

    emitted = [
        call("slow_read"),
        call("get_quote", "BOOM"),
        call("get_quote", "HALT"),
        call("get_quote", "ERR"),
        call("get_news"),
    ]
    client = ScriptedClient([ScriptStep(tool_calls=emitted), "Done."])
    result = await run(client, execute)
    statuses = {record.id: record.status for record in result.tool_calls}
    ids = [c.id for c in result.messages[0].tool_calls]
    assert [statuses[i] for i in ids] == [
        ToolStatus.TIMEOUT,
        ToolStatus.FAILED,
        ToolStatus.FAILED,
        ToolStatus.ERROR,
        ToolStatus.OK,
    ]
    texts = [part.content for part in result.messages[1].parts]  # type: ignore[union-attr]
    assert "did not answer within 0.05 s" in texts[0]
    assert texts[1] == "The tool failed unexpectedly." and "secret" not in texts[1]
    assert texts[2] == "Trading in HALT is halted." and texts[3] == "No data for ERR." and texts[4] == "fine"
    assert well_formed([*USER, *result.messages])


async def test_long_results_are_capped_with_a_marker() -> None:
    async def execute(part: ToolCallPart) -> ToolOutcome:
        return ToolOutcome.of("x" * 500)

    client = ScriptedClient([ScriptStep(tool_calls=[call("get_quote")]), "Done."])
    result = await run(client, execute, limits=LoopLimits(max_result_chars=100))
    content = result.messages[1].parts[0].content  # type: ignore[union-attr]
    assert content.startswith("x" * 100 + "\n[truncated: the result has 500 characters")
    assert result.tool_calls[0].truncated is True
    assert cap_result("short", 100) == ("short", False)


async def test_nothing_is_executed_from_a_turn_cut_off_at_the_output_limit() -> None:
    log: list[str] = []
    cut = ScriptStep(text="Let me check", tool_calls=[call("place_order")], stop=StopReason.MAX_TOKENS)
    result = await run(ScriptedClient([cut]), echo_executor(log))
    assert log == [] and result.stop_reason is LoopStop.MAX_TOKENS
    assert len(result.messages) == 1 and result.messages[0].tool_calls == [] and result.text == "Let me check"
    assert "cut off" in result.notice and well_formed([*USER, *result.messages])
    empty = await run(ScriptedClient([ScriptStep(tool_calls=[call("place_order")], stop=StopReason.MAX_TOKENS)]))
    assert empty.messages == [] and empty.text == ""


async def test_pause_is_resent_without_a_new_user_message() -> None:
    client = ScriptedClient([ScriptStep(text="Searching", stop=StopReason.PAUSE), "Found it."])
    result = await run(client)
    assert result.stop_reason is LoopStop.END and result.text == "Found it." and result.steps == 2
    assert [message.role for message in client.requests[1].messages] == ["user", "assistant"]


async def test_too_many_pauses_end_the_turn_with_an_error() -> None:
    pause = ScriptStep(text="…", stop=StopReason.PAUSE)
    result = await run(ScriptedClient([pause, pause, pause]), limits=LoopLimits(max_pauses=2))
    assert result.stop_reason is LoopStop.ERROR
    assert result.error is not None and result.error.kind is LLMErrorKind.PROTOCOL


async def test_refusal_ends_the_loop_without_running_tools() -> None:
    log: list[str] = []
    refusal = ScriptStep(text="I can't do that.", tool_calls=[call("place_order")], stop=StopReason.REFUSAL)
    client = ScriptedClient([refusal, "never played"])
    result = await run(client, echo_executor(log))
    assert result.stop_reason is LoopStop.REFUSAL and result.text == "I can't do that."
    assert log == [] and client.remaining == 1 and well_formed([*USER, *result.messages])


async def test_cancel_request_while_tools_run_synthesizes_cancelled_results() -> None:
    cancel = False
    log: list[str] = []

    async def execute(part: ToolCallPart) -> ToolOutcome:
        nonlocal cancel
        if part.name == "get_quote":
            return ToolOutcome.of("quick")
        cancel = True
        await asyncio.sleep(5)
        log.append("finished")
        return ToolOutcome.of("late")

    emitted = [call("get_quote"), call("get_news"), call("place_order")]
    client = ScriptedClient([ScriptStep(text="Working.", tool_calls=emitted), "never played"])
    result = await run(client, execute, should_cancel=lambda: cancel)
    assert result.stop_reason is LoopStop.CANCELLED and result.notice == "Cancelled." and log == []
    parts = result.messages[1].parts
    assert parts[0].content == "quick"  # type: ignore[union-attr]
    assert [part.is_error for part in parts] == [False, True, True]  # type: ignore[union-attr]
    assert "Cancelled" in parts[1].content  # type: ignore[union-attr]
    statuses = {record.name: record.status for record in result.tool_calls}
    assert statuses == {
        "get_quote": ToolStatus.OK,
        "get_news": ToolStatus.CANCELLED,
        "place_order": ToolStatus.CANCELLED,
    }
    assert client.remaining == 1 and well_formed([*USER, *result.messages])


async def test_cancel_request_stops_a_running_model_call_and_a_fresh_turn() -> None:
    before = await run(ScriptedClient(["never"]), should_cancel=lambda: True)
    assert before.stop_reason is LoopStop.CANCELLED and before.messages == [] and before.steps == 0
    flag: list[bool] = []
    client = ScriptedClient([ScriptStep(text="slow", delay_s=5)])
    task = asyncio.create_task(run(client, should_cancel=lambda: bool(flag)))
    await asyncio.sleep(0.05)
    flag.append(True)
    during = await asyncio.wait_for(task, timeout=2)
    assert during.stop_reason is LoopStop.CANCELLED and during.messages == []


async def test_task_cancellation_leaves_a_well_formed_snapshot() -> None:
    started = asyncio.Event()

    async def execute(part: ToolCallPart) -> ToolOutcome:
        if part.name == "get_quote":
            return ToolOutcome.of("quick")
        started.set()
        await asyncio.sleep(5)
        return ToolOutcome.of("late")

    client = ScriptedClient([ScriptStep(tool_calls=[call("get_quote"), call("place_order")], usage=USAGE)])
    loop = ToolLoop(client, system="", messages=USER, tools=TOOLS, execute=execute)
    task = asyncio.create_task(loop.run())
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    partial = loop.snapshot()
    assert partial.stop_reason is LoopStop.CANCELLED and partial.usage == USAGE
    assert [message.role for message in partial.messages] == ["assistant", "tool"]
    assert [part.is_error for part in partial.messages[1].parts] == [False, True]  # type: ignore[union-attr]
    assert well_formed([*USER, *partial.messages])
    with pytest.raises(RuntimeError):
        await loop.run()


async def test_step_limit_gives_the_model_one_wrap_up_request_without_tools() -> None:
    log: list[str] = []
    more = ScriptStep(tool_calls=[call("get_quote")])
    client = ScriptedClient([more, more, ScriptStep(text="Summary so far.", tool_calls=[call("place_order")])])
    result = await run(client, echo_executor(log), limits=LoopLimits(max_steps=2))
    assert result.stop_reason is LoopStop.STEP_LIMIT and result.text == "Summary so far."
    assert [request.tool_choice for request in client.requests] == ["auto", "auto", "none"]
    assert log == ["get_quote:AAPL", "get_quote:AAPL"] and result.steps == 3
    assert result.messages[-1].tool_calls == [] and "2 rounds" in result.notice
    assert well_formed([*USER, *result.messages])


async def test_token_budget_ends_the_turn_with_or_without_a_wrap_up() -> None:
    step = ScriptStep(tool_calls=[call("get_quote")], usage=USAGE)
    client = ScriptedClient([step, ScriptStep(text="Out of budget, here is what I have.", usage=USAGE)])
    result = await run(client, limits=LoopLimits(max_total_tokens=100))
    assert result.stop_reason is LoopStop.BUDGET and result.text.startswith("Out of budget")
    assert client.requests[1].tool_choice == "none" and result.usage == USAGE + USAGE
    silent = ScriptedClient([step, "never played"])
    stopped = await run(silent, limits=LoopLimits(max_total_tokens=100, summarize_on_limit=False))
    assert stopped.stop_reason is LoopStop.BUDGET and stopped.text == "" and silent.remaining == 1
    assert stopped.messages[-1].role == "tool" and "budget" in stopped.notice


async def test_deadline_covers_model_calls_and_tools() -> None:
    slow_model = ScriptedClient([ScriptStep(text="late", delay_s=5)])
    result = await asyncio.wait_for(run(slow_model, limits=LoopLimits(deadline_s=0.05)), timeout=2)
    assert result.stop_reason is LoopStop.DEADLINE and result.messages == []

    async def execute(part: ToolCallPart) -> ToolOutcome:
        await asyncio.sleep(5)
        return ToolOutcome.of("late")

    slow_tool = ScriptedClient([ScriptStep(tool_calls=[call("get_quote")]), "never played"])
    result = await asyncio.wait_for(run(slow_tool, execute, limits=LoopLimits(deadline_s=0.1)), timeout=2)
    assert result.stop_reason is LoopStop.DEADLINE and slow_tool.remaining == 1
    assert result.tool_calls[0].status is ToolStatus.TIMEOUT and well_formed([*USER, *result.messages])


async def test_provider_error_keeps_the_completed_rounds() -> None:
    failure = LLMError(LLMErrorKind.OVERLOADED, "The endpoint is overloaded.", status=529)
    client = ScriptedClient([ScriptStep(tool_calls=[call("get_quote")], usage=USAGE), ScriptStep(error=failure)])
    result = await run(client)
    assert result.stop_reason is LoopStop.ERROR and result.error is failure
    assert result.notice == "The endpoint is overloaded." and result.usage == USAGE
    assert [message.role for message in result.messages] == ["assistant", "tool"]
    assert well_formed([*USER, *result.messages])


def confirming_executor(log: list[str], confirmed: set[str]) -> Executor:
    async def execute(part: ToolCallPart) -> ToolOutcome:
        if part.name == "place_order" and part.args["symbol"] not in confirmed:
            return ToolOutcome.suspend(proposal_id=f"prop-{part.args['symbol']}")
        log.append(f"{part.name}:{part.args['symbol']}")
        return ToolOutcome.of({"done": part.name})

    return execute


async def test_a_write_can_suspend_the_loop_and_the_turn_resumes_later() -> None:
    log: list[str] = []
    emitted = [call("get_quote"), call("place_order", "AAPL"), call("write_note", "AAPL")]
    client = ScriptedClient(
        [ScriptStep(text="Placing.", tool_calls=emitted, usage=USAGE), ScriptStep(text="Order placed.", usage=USAGE)]
    )
    first = await run(client, confirming_executor(log, set()))
    assert first.stop_reason is LoopStop.SUSPENDED and first.suspension is not None
    assert log == ["get_quote:AAPL"]  # the write after the suspended one waits as well
    assert [message.role for message in first.messages] == ["assistant"]
    waiting = first.suspension.awaiting_calls
    assert [c.name for c in waiting] == ["place_order"]
    assert first.suspension.awaiting == {1: {"proposal_id": "prop-AAPL"}}
    assert [record.status for record in first.tool_calls] == [ToolStatus.OK, ToolStatus.SUSPENDED]

    stored = json.loads(json.dumps(first.suspension.to_dict()))
    suspension = LoopSuspension.from_dict(stored)
    assert suspension.to_dict() == stored and suspension.usage == USAGE and suspension.steps == 1

    history = [*USER, *first.messages]
    second = await resume_tool_loop(
        client,
        system="You are a copilot.",
        messages=history,
        tools=TOOLS,
        execute=confirming_executor(log, set()),
        suspension=suspension,
        resolved={waiting[0].id: ToolOutcome.of({"order_id": 42})},
    )
    assert second.stop_reason is LoopStop.END and second.text == "Order placed."
    assert log == ["get_quote:AAPL", "write_note:AAPL"]
    assert [message.role for message in second.messages] == ["tool", "assistant"]
    contents = [part.content for part in second.messages[0].parts]  # type: ignore[union-attr]
    assert json.loads(contents[1]) == {"order_id": 42} and len(contents) == 3
    assert second.steps == 2 and second.usage == USAGE + USAGE
    assert well_formed([*history, *second.messages])


async def test_resume_with_a_declined_call_or_through_the_executor() -> None:
    log: list[str] = []
    script = [ScriptStep(tool_calls=[call("place_order", "AAPL")]), "Understood."]
    client = ScriptedClient(script)
    first = await run(client, confirming_executor(log, set()))
    assert first.suspension is not None
    history = [*USER, *first.messages]
    declined = await resume_tool_loop(
        client,
        system="",
        messages=history,
        tools=TOOLS,
        execute=confirming_executor(log, set()),
        suspension=first.suspension,
        resolved={first.suspension.awaiting_calls[0].id: ToolOutcome.declined()},
    )
    part = declined.messages[0].parts[0]
    assert part.is_error and "Declined by the user" in part.content  # type: ignore[union-attr]
    assert declined.text == "Understood." and log == []

    client = ScriptedClient(script)
    first = await run(client, confirming_executor(log, set()))
    assert first.suspension is not None
    history = [*USER, *first.messages]
    still_waiting = await resume_tool_loop(
        client,
        system="",
        messages=history,
        tools=TOOLS,
        execute=confirming_executor(log, set()),
        suspension=first.suspension,
    )
    assert still_waiting.stop_reason is LoopStop.SUSPENDED and still_waiting.messages == []
    confirmed = await resume_tool_loop(
        client,
        system="",
        messages=history,
        tools=TOOLS,
        execute=confirming_executor(log, {"AAPL"}),
        suspension=first.suspension,
    )
    assert confirmed.stop_reason is LoopStop.END and log == ["place_order:AAPL"]
    assert well_formed([*history, *confirmed.messages])


async def test_resume_rejects_a_history_that_does_not_match_the_suspension() -> None:
    client = ScriptedClient([ScriptStep(tool_calls=[call("place_order")])])
    first = await run(client, confirming_executor([], set()))
    assert first.suspension is not None
    with pytest.raises(ValueError):
        await resume_tool_loop(
            client, system="", messages=USER, tools=TOOLS, execute=echo_executor(), suspension=first.suspension
        )
    with pytest.raises(ValueError):
        await run_tool_loop(client, system="", messages=USER, tools=[QUOTE, QUOTE], execute=echo_executor())


async def test_demo_provider_drives_the_real_control_flow() -> None:
    endpoint = EndpointConfig(protocol="demo", base_url="", api_key="", model="demo")
    log: list[str] = []
    result = await run_tool_loop(
        DemoClient(endpoint),
        system="You are a copilot.",
        messages=[Message.user("How are AAPL and MSFT doing?")],
        tools=[QUOTE, BUY],
        execute=echo_executor(log),
    )
    assert result.stop_reason is LoopStop.END and sorted(log) == ["get_quote:AAPL", "get_quote:MSFT"]
    assert "Demo AI" in result.text and "(AAPL)" in result.text and result.steps == 2
