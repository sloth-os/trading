"""The provider-neutral tool loop (``docs/research/04-llm-api-compatibility.md`` §7.6).

One *turn* of a conversation: call the model, execute the tool calls it emits, feed the results back,
repeat until the model answers in text or a limit ends the turn. The rules:

* **Validation first.** An unknown tool, unparseable arguments or arguments that do not match the
  tool's schema become an error result the model can correct in its next step; nothing is executed.
* **Per-step cap.** Calls beyond ``max_calls_per_step`` get an error result.
* **Reads concurrently, then writes one by one** in the order the model emitted them.
* **Each call has its own timeout**; a timeout or an exception is an error result and never cancels
  the sibling calls.
* **Results are capped** with an explicit truncation marker.
* **Nothing is executed** from a turn that stopped with ``max_tokens`` or a refusal.
* **One deadline and one token budget** for the whole turn. When the step limit or the budget is
  reached the model gets one last request with tools switched off to wrap up.
* **Cancellation** (``should_cancel`` or cancelling the task) leaves a well-formed history: every
  pending call gets a synthesized "cancelled" result.
* **Suspension.** An executor may answer :meth:`ToolOutcome.suspend` (a write waiting for the user's
  confirmation). The loop stops with :attr:`LoopStop.SUSPENDED` and a serializable
  :class:`LoopSuspension`; :func:`resume_tool_loop` continues the same turn later.

The loop appends to the history and never rewrites it: the result lists the new messages only. Every
tool call of an appended assistant turn is answered in the next message, except while suspended (the
suspension holds the unanswered step).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.core.errors import AppError
from app.llm.structured import schema_violations
from app.llm.types import (
    EventSink,
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    Part,
    StopReason,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
    Usage,
    part_from_dict,
    part_to_dict,
)

__all__ = [
    "LoopLimits",
    "LoopResult",
    "LoopStop",
    "LoopSuspension",
    "ToolCallRecord",
    "ToolExecutor",
    "ToolLoop",
    "ToolOutcome",
    "ToolStatus",
    "cap_result",
    "resume_tool_loop",
    "run_tool_loop",
]

logger = logging.getLogger(__name__)

_POLL_SECONDS = 0.05
_MAX_SHOWN_NAME_CHARS = 64
_MAX_PROBLEM_CHARS = 600
_CANCELLED_RESULT = "Cancelled: the tool call was not completed."
_DECLINED_RESULT = "Declined by the user: the action was not carried out."
_UNEXPECTED_FAILURE = "The tool failed unexpectedly."


class LoopStop(StrEnum):
    """Why a turn ended."""

    END = "end"  # the model answered
    REFUSAL = "refusal"  # the model declined
    MAX_TOKENS = "max_tokens"  # the answer was cut off; its tool calls were not executed
    STEP_LIMIT = "step_limit"
    BUDGET = "budget"  # the token budget of the turn is used up
    DEADLINE = "deadline"
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"  # a tool waits for the user; see LoopResult.suspension
    ERROR = "error"  # the provider failed; see LoopResult.error


class ToolStatus(StrEnum):
    OK = "ok"
    ERROR = "error"  # the executor reported an error
    INVALID = "invalid"  # arguments rejected before execution
    UNKNOWN = "unknown"  # no such tool
    REJECTED = "rejected"  # over the per-step cap
    TIMEOUT = "timeout"
    FAILED = "failed"  # the executor raised
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"


@dataclass(frozen=True, slots=True)
class LoopLimits:
    #: Model requests that may be followed by tool execution; then one wrap-up request without tools.
    max_steps: int = 8
    max_calls_per_step: int = 8
    read_concurrency: int = 4
    #: Characters of one tool result passed back to the model.
    max_result_chars: int = 16_000
    #: Wall-clock seconds for the whole turn (model requests and tools); ``None`` = no deadline.
    deadline_s: float | None = 300.0
    #: Total tokens (input + output over all requests of the turn); ``None`` = no budget.
    max_total_tokens: int | None = None
    #: Consecutive ``pause`` stops that are re-sent before the turn fails.
    max_pauses: int = 3
    #: Give the model one request with tools switched off when the step limit or budget is reached.
    summarize_on_limit: bool = True


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What an executor returns for one call."""

    content: str = ""
    is_error: bool = False
    #: True: the call was not executed and waits for a decision (see :meth:`suspend`).
    suspended: bool = False
    #: Free-form, JSON-serializable context of a suspension (for example a proposal id).
    detail: Mapping[str, Any] = field(default_factory=dict)

    @staticmethod
    def of(value: Any) -> ToolOutcome:
        """A successful result: strings as they are, anything else as JSON with a stable key order."""
        if isinstance(value, str):
            return ToolOutcome(content=value)
        return ToolOutcome(content=json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))

    @staticmethod
    def error(message: str) -> ToolOutcome:
        return ToolOutcome(content=message, is_error=True)

    @staticmethod
    def declined() -> ToolOutcome:
        """The result of a suspended call the user said no to."""
        return ToolOutcome(content=_DECLINED_RESULT, is_error=True)

    @staticmethod
    def suspend(**detail: Any) -> ToolOutcome:
        """Stop the loop before this call: it needs the user's confirmation."""
        return ToolOutcome(suspended=True, detail=detail)


ToolExecutor = Callable[[ToolCallPart], Awaitable[ToolOutcome]]


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One entry of the tool-call log."""

    step: int
    id: str
    name: str
    args: dict[str, Any]
    effect: str  # "read" | "write" | "" for an unknown tool
    status: ToolStatus
    is_error: bool
    #: The result as the model sees it (capped); empty for a suspended call.
    content: str
    duration_ms: int = 0
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "id": self.id,
            "name": self.name,
            "args": self.args,
            "effect": self.effect,
            "status": self.status.value,
            "is_error": self.is_error,
            "content": self.content,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
        }


@dataclass(slots=True)
class LoopSuspension:
    """The unanswered step of a suspended turn. JSON-serializable through :meth:`to_dict`.

    ``calls`` are all tool calls of the step in emitted order, ``completed`` the results already known
    (by position in ``calls``), ``awaiting`` the suspension detail of each call that waits for a
    decision (by position). Calls in neither map were not reached yet. ``steps``, ``rounds`` and
    ``usage`` carry the turn's counters so that limits span the suspension.
    """

    calls: list[ToolCallPart]
    completed: dict[int, ToolResultPart]
    awaiting: dict[int, dict[str, Any]]
    steps: int = 0
    rounds: int = 0
    usage: Usage = field(default_factory=Usage)

    @property
    def awaiting_calls(self) -> list[ToolCallPart]:
        return [self.calls[position] for position in sorted(self.awaiting)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": [part_to_dict(call) for call in self.calls],
            "completed": {str(position): part_to_dict(result) for position, result in self.completed.items()},
            "awaiting": {str(position): dict(detail) for position, detail in self.awaiting.items()},
            "steps": self.steps,
            "rounds": self.rounds,
            "usage": self.usage.to_dict(),
        }

    @staticmethod
    def from_dict(raw: Mapping[str, Any]) -> LoopSuspension:
        calls = [part for part in map(part_from_dict, raw.get("calls", [])) if isinstance(part, ToolCallPart)]
        completed: dict[int, ToolResultPart] = {}
        for position, item in dict(raw.get("completed", {})).items():
            part = part_from_dict(item)
            if isinstance(part, ToolResultPart) and 0 <= int(position) < len(calls):
                completed[int(position)] = part
        awaiting = {
            int(position): dict(detail)
            for position, detail in dict(raw.get("awaiting", {})).items()
            if 0 <= int(position) < len(calls)
        }
        usage = raw.get("usage") or {}
        return LoopSuspension(
            calls=calls,
            completed=completed,
            awaiting=awaiting,
            steps=int(raw.get("steps", 0)),
            rounds=int(raw.get("rounds", 0)),
            usage=Usage(**{key: usage[key] for key in Usage.__dataclass_fields__ if key in usage}),
        )


@dataclass(slots=True)
class LoopResult:
    #: Messages produced by this run, to append to the history (assistant turns and tool results).
    messages: list[Message]
    #: The model's closing text; empty when the turn did not end with an answer.
    text: str
    stop_reason: LoopStop
    usage: Usage
    #: Model requests answered in this turn (including earlier runs of a resumed turn).
    steps: int
    tool_calls: list[ToolCallRecord]
    #: Set when ``stop_reason`` is ``suspended``.
    suspension: LoopSuspension | None = None
    #: Set when ``stop_reason`` is ``error``.
    error: LLMError | None = None
    #: A sentence for the user when the turn ended for any reason but a plain answer.
    notice: str = ""
    #: Every upstream result of this run, in order (one usage-ledger row each).
    model_results: list[LLMResult] = field(default_factory=list)


def cap_result(content: str, limit: int) -> tuple[str, bool]:
    """``content`` cut to ``limit`` characters with an explicit marker; the flag tells whether it was cut."""
    if len(content) <= limit:
        return content, False
    marker = (
        f"\n[truncated: the result has {len(content)} characters and only the first {limit} are shown; "
        "narrow the query to see the rest]"
    )
    return content[:limit] + marker, True


def _without_tool_calls(message: Message) -> Message | None:
    """The assistant turn without its tool calls (the native payload contains them and is dropped);
    ``None`` when nothing is left."""
    if not message.tool_calls:
        return message if message.parts else None
    parts: list[Part] = [part for part in message.parts if not isinstance(part, ToolCallPart)]
    return Message(role="assistant", parts=parts) if parts else None


class _Interrupted(Exception):
    def __init__(self, stop: LoopStop) -> None:
        super().__init__(stop.value)
        self.stop = stop


@dataclass(slots=True)
class _OpenStep:
    """A tool round in progress: results arrive by position in ``calls``."""

    calls: list[ToolCallPart]
    results: dict[int, ToolResultPart] = field(default_factory=dict)
    awaiting: dict[int, dict[str, Any]] = field(default_factory=dict)


class ToolLoop:
    """One turn of the tool loop. Use :func:`run_tool_loop` unless the caller must recover the partial
    result after its own task was cancelled: then keep the object and read :meth:`snapshot`."""

    def __init__(
        self,
        client: LLMClient,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        execute: ToolExecutor,
        limits: LoopLimits = LoopLimits(),
        exhausted: Callable[[], bool] | None = None,
        on_event: EventSink | None = None,
        should_cancel: Callable[[], bool] | None = None,
        on_tool: Callable[[ToolCallRecord], None] | None = None,
        on_result: Callable[[LLMResult], None] | None = None,
        max_output_tokens: int = 4096,
        effort: str | None = None,
        temperature: float | None = None,
        suspension: LoopSuspension | None = None,
        resolved: Mapping[str, ToolOutcome] | None = None,
    ) -> None:
        """``exhausted``: whether a budget shared with other turns is used up; asked before every request."""
        names = [tool.name for tool in tools]
        if len(set(names)) != len(names):
            raise ValueError("tool names must be unique")
        if suspension is not None:
            pending = [call.id for call in suspension.calls]
            last = messages[-1] if messages else None
            if last is None or last.role != "assistant" or [call.id for call in last.tool_calls] != pending:
                raise ValueError("the history must end with the assistant turn the suspension belongs to")
        self._client = client
        self._system = system
        self._history = list(messages)
        self._tools = tuple(tools)
        self._specs = {tool.name: tool for tool in tools}
        self._execute = execute
        self._limits = limits
        self._exhausted = exhausted
        self._on_event = on_event
        self._should_cancel = should_cancel
        self._on_tool = on_tool
        self._on_result = on_result
        self._max_output_tokens = max_output_tokens
        self._effort = effort
        self._temperature = temperature
        self._suspension = suspension
        self._resolved = dict(resolved or {})

        self._new: list[Message] = []
        self._records: list[ToolCallRecord] = []
        self._model_results: list[LLMResult] = []
        self._usage = suspension.usage if suspension is not None else Usage()
        self._steps = suspension.steps if suspension is not None else 0
        self._rounds = suspension.rounds if suspension is not None else 0
        self._open: _OpenStep | None = None
        self._pending_suspension: LoopSuspension | None = None
        self._stop: LoopStop | None = None
        self._error: LLMError | None = None
        self._deadline: float | None = None
        self._started = False

    # ------------------------------------------------------------------ public surface

    async def run(self) -> LoopResult:
        if self._started:
            raise RuntimeError("a ToolLoop runs once")
        self._started = True
        if self._limits.deadline_s is not None:
            self._deadline = time.monotonic() + self._limits.deadline_s
        try:
            self._stop = await self._drive()
        except asyncio.CancelledError:
            self._close_open_step()
            self._stop = LoopStop.CANCELLED
            raise
        return self.snapshot()

    def snapshot(self) -> LoopResult:
        """The result so far. After the running task was cancelled this is the well-formed partial turn
        (stop reason ``cancelled``)."""
        stop = self._stop or LoopStop.CANCELLED
        answered = stop in (LoopStop.END, LoopStop.REFUSAL, LoopStop.MAX_TOKENS, LoopStop.STEP_LIMIT, LoopStop.BUDGET)
        last = self._new[-1] if self._new else None
        return LoopResult(
            messages=list(self._new),
            text=last.text if answered and last is not None and last.role == "assistant" else "",
            stop_reason=stop,
            usage=self._usage,
            steps=self._steps,
            tool_calls=list(self._records),
            suspension=self._pending_suspension if stop is LoopStop.SUSPENDED else None,
            error=self._error if stop is LoopStop.ERROR else None,
            notice=self._notice(stop),
            model_results=list(self._model_results),
        )

    # ------------------------------------------------------------------ the loop

    async def _drive(self) -> LoopStop:
        if self._suspension is not None:
            pending = self._suspension
            stop = await self._tool_round(pending.calls, dict(pending.completed))
            if stop is not None:
                return stop
        pauses = 0
        while True:
            if self._cancel_requested():
                return LoopStop.CANCELLED
            if self._expired():
                return LoopStop.DEADLINE
            limit = self._limit_reached()
            if limit is not None and not self._limits.summarize_on_limit:
                return limit
            try:
                result = await self._model_turn(wrap_up=limit is not None)
            except _Interrupted as interrupted:
                return interrupted.stop
            except LLMError as error:
                self._error = error
                return LoopStop.ERROR
            self._steps += 1
            self._usage += result.usage
            self._model_results.append(result)
            if self._on_result is not None:
                self._on_result(result)

            reason = result.stop_reason
            if reason is StopReason.ERROR:
                self._error = LLMError(LLMErrorKind.PROTOCOL, "The model's answer ended with an error.")
                return LoopStop.ERROR
            if limit is not None:
                self._append(_without_tool_calls(result.message))
                return limit
            if reason is StopReason.REFUSAL:
                self._append(_without_tool_calls(result.message))
                return LoopStop.REFUSAL
            if reason is StopReason.MAX_TOKENS:
                self._append(_without_tool_calls(result.message))
                return LoopStop.MAX_TOKENS
            if reason is StopReason.PAUSE:
                pauses += 1
                if pauses > self._limits.max_pauses:
                    self._error = LLMError(LLMErrorKind.PROTOCOL, "The model paused too often without finishing.")
                    return LoopStop.ERROR
                # Re-sent as it is: the provider continues its own turn, no new user message.
                self._append(_without_tool_calls(result.message) if result.tool_calls else result.message)
                continue
            pauses = 0
            calls = result.tool_calls
            if not calls:
                self._append(result.message)
                return LoopStop.END
            self._new.append(result.message)
            self._rounds += 1
            stop = await self._tool_round(calls, {})
            if stop is not None:
                return stop

    def _append(self, message: Message | None) -> None:
        if message is not None and message.parts:
            self._new.append(message)

    def _limit_reached(self) -> LoopStop | None:
        if self._rounds >= self._limits.max_steps:
            return LoopStop.STEP_LIMIT
        budget = self._limits.max_total_tokens
        if budget is not None and self._usage.total >= budget:
            return LoopStop.BUDGET
        if self._exhausted is not None and self._exhausted():
            return LoopStop.BUDGET
        return None

    def _cancel_requested(self) -> bool:
        return self._should_cancel is not None and bool(self._should_cancel())

    def _remaining(self) -> float | None:
        return None if self._deadline is None else self._deadline - time.monotonic()

    def _expired(self) -> bool:
        remaining = self._remaining()
        return remaining is not None and remaining <= 0

    def _notice(self, stop: LoopStop) -> str:
        if stop is LoopStop.STEP_LIMIT:
            return f"Stopped after {self._limits.max_steps} rounds of tool calls, the limit for one turn."
        if stop is LoopStop.BUDGET:
            return "Stopped: the token budget for this turn is used up."
        if stop is LoopStop.DEADLINE:
            return "Stopped: the time limit for this turn was reached."
        if stop is LoopStop.CANCELLED:
            return "Cancelled."
        if stop is LoopStop.MAX_TOKENS:
            return "The answer was cut off at the output limit; tool calls of the unfinished answer were not run."
        if stop is LoopStop.REFUSAL:
            return "The model declined to continue."
        if stop is LoopStop.SUSPENDED:
            return "Waiting for your confirmation."
        if stop is LoopStop.ERROR and self._error is not None:
            return self._error.message
        return ""

    # ------------------------------------------------------------------ model requests

    async def _model_turn(self, *, wrap_up: bool) -> LLMResult:
        request = LLMRequest(
            messages=[*self._history, *self._new],
            system=self._system,
            tools=self._tools,
            tool_choice="none" if wrap_up and self._tools else "auto",
            max_output_tokens=self._max_output_tokens,
            effort=self._effort,
            temperature=self._temperature,
        )
        task = asyncio.ensure_future(self._client.complete(request, on_event=self._on_event))
        try:
            while True:
                remaining = self._remaining()
                waits = [remaining] if remaining is not None else []
                if self._should_cancel is not None:
                    waits.append(_POLL_SECONDS)
                done, _ = await asyncio.wait({task}, timeout=max(min(waits), 0) if waits else None)
                if done:
                    return task.result()
                if self._cancel_requested():
                    raise _Interrupted(LoopStop.CANCELLED)
                if self._expired():
                    raise _Interrupted(LoopStop.DEADLINE)
        finally:
            await _abandon([task])

    # ------------------------------------------------------------------ tool execution

    async def _tool_round(self, calls: list[ToolCallPart], known: dict[int, ToolResultPart]) -> LoopStop | None:
        """Execute one step's calls. Returns a stop reason, or ``None`` when the results were appended
        and the turn goes on."""
        step = _OpenStep(calls=calls, results=known)
        self._open = step
        reads: list[tuple[int, ToolCallPart, ToolSpec]] = []
        writes: list[tuple[int, ToolCallPart, ToolSpec]] = []
        for position, call in enumerate(calls):
            if position in step.results:
                continue
            spec = self._specs.get(call.name)
            rejection = self._rejection(position, call, spec)
            if rejection is not None:
                status, message = rejection
                self._settle(step, position, call, spec, status, message, is_error=True)
            elif spec is not None:
                (reads if spec.effect == "read" else writes).append((position, call, spec))

        interrupted = False
        if reads:
            gate = asyncio.Semaphore(max(1, self._limits.read_concurrency))
            interrupted = await self._wait_for(
                [
                    asyncio.ensure_future(self._run_call(step, position, call, spec, gate))
                    for position, call, spec in reads
                ]
            )
        for position, call, spec in writes:
            if interrupted or step.awaiting or self._cancel_requested():
                break
            interrupted = await self._wait_for(
                [asyncio.ensure_future(self._run_call(step, position, call, spec, None))]
            )

        if interrupted or self._cancel_requested():
            self._close_open_step()
            return LoopStop.CANCELLED
        if step.awaiting:
            self._pending_suspension = LoopSuspension(
                calls=list(calls),
                completed=dict(step.results),
                awaiting=dict(step.awaiting),
                steps=self._steps,
                rounds=self._rounds,
                usage=self._usage,
            )
            self._open = None
            return LoopStop.SUSPENDED
        self._close_open_step()
        return None

    def _rejection(self, position: int, call: ToolCallPart, spec: ToolSpec | None) -> tuple[ToolStatus, str] | None:
        """Why a call is answered without executing it, if so."""
        if position >= self._limits.max_calls_per_step:
            limit = self._limits.max_calls_per_step
            return ToolStatus.REJECTED, f"Too many tool calls in one step (limit {limit}): call this tool again later."
        if spec is None:
            available = ", ".join(sorted(self._specs)) or "none"
            shown = call.name[:_MAX_SHOWN_NAME_CHARS]
            return ToolStatus.UNKNOWN, f"Unknown tool {shown!r}. Available tools: {available}."
        if call.args_error:
            detail = call.args_error[:_MAX_PROBLEM_CHARS]
            return ToolStatus.INVALID, f"The arguments are not a valid JSON object: {detail}"
        problems = schema_violations(spec.input_schema, call.args)
        if problems:
            return ToolStatus.INVALID, ("Invalid arguments: " + "; ".join(problems))[:_MAX_PROBLEM_CHARS]
        return None

    async def _wait_for(self, tasks: list[asyncio.Task[None]]) -> bool:
        """Wait for the calls of one batch. True when a cancellation request interrupted them (the
        unfinished calls are cancelled)."""
        pending: set[asyncio.Task[None]] = set(tasks)
        try:
            while pending:
                _, pending = await asyncio.wait(pending, timeout=_POLL_SECONDS if self._should_cancel else None)
                if pending and self._cancel_requested():
                    return True
            return False
        finally:
            await _abandon(tasks)

    async def _run_call(
        self, step: _OpenStep, position: int, call: ToolCallPart, spec: ToolSpec, gate: asyncio.Semaphore | None
    ) -> None:
        """Execute one validated call and record its result. Never raises except on cancellation."""
        async with gate or contextlib.nullcontext():
            started = time.monotonic()
            remaining = self._remaining()
            timeout = spec.timeout_s if remaining is None else max(0.0, min(spec.timeout_s, remaining))
            status, is_error = ToolStatus.OK, False
            try:
                async with asyncio.timeout(timeout):
                    preset = self._resolved.pop(call.id, None)
                    outcome = preset if preset is not None else await self._execute(call)
            except TimeoutError:
                status, content, is_error = ToolStatus.TIMEOUT, f"The tool did not answer within {timeout:g} s.", True
                if spec.effect == "write":
                    content += " Its change may have been made all the same: look before you call it again."
            except AppError as error:
                status, content, is_error = ToolStatus.FAILED, error.message, True
            except Exception:
                logger.exception("tool %s raised", spec.name)
                status, content, is_error = ToolStatus.FAILED, _UNEXPECTED_FAILURE, True
            else:
                if not isinstance(outcome, ToolOutcome):
                    logger.error("tool executor returned %s for %s", type(outcome).__name__, spec.name)
                    status, content, is_error = ToolStatus.FAILED, _UNEXPECTED_FAILURE, True
                elif outcome.suspended:
                    step.awaiting[position] = dict(outcome.detail)
                    self._record(call, spec, ToolStatus.SUSPENDED, "", is_error=False, started=started)
                    return
                else:
                    content, is_error = outcome.content, outcome.is_error
                    status = ToolStatus.ERROR if is_error else ToolStatus.OK
            self._settle(step, position, call, spec, status, content, is_error=is_error, started=started)

    def _settle(
        self,
        step: _OpenStep,
        position: int,
        call: ToolCallPart,
        spec: ToolSpec | None,
        status: ToolStatus,
        content: str,
        *,
        is_error: bool,
        started: float | None = None,
    ) -> None:
        capped, truncated = cap_result(content, self._limits.max_result_chars)
        step.results[position] = ToolResultPart(tool_call_id=call.id, name=call.name, content=capped, is_error=is_error)
        self._record(call, spec, status, capped, is_error=is_error, started=started, truncated=truncated)

    def _record(
        self,
        call: ToolCallPart,
        spec: ToolSpec | None,
        status: ToolStatus,
        content: str,
        *,
        is_error: bool,
        started: float | None,
        truncated: bool = False,
    ) -> None:
        record = ToolCallRecord(
            step=self._steps,
            id=call.id,
            name=call.name,
            args=call.args,
            effect=spec.effect if spec is not None else "",
            status=status,
            is_error=is_error,
            content=content,
            duration_ms=int((time.monotonic() - started) * 1000) if started is not None else 0,
            truncated=truncated,
        )
        self._records.append(record)
        if self._on_tool is not None:
            try:
                self._on_tool(record)
            except Exception:
                logger.exception("the on_tool callback failed")

    def _close_open_step(self) -> None:
        """Append the tool message of the step in progress; calls without a result get a synthesized
        "cancelled" result so that the history stays well-formed."""
        step = self._open
        if step is None:
            return
        self._open = None
        for position, call in enumerate(step.calls):
            if position not in step.results:
                self._settle(
                    step,
                    position,
                    call,
                    self._specs.get(call.name),
                    ToolStatus.CANCELLED,
                    _CANCELLED_RESULT,
                    is_error=True,
                )
        self._new.append(Message.tool_results([step.results[position] for position in range(len(step.calls))]))


async def _abandon(tasks: Iterable[asyncio.Future[Any]]) -> None:
    """Cancel the unfinished tasks and wait until they are gone."""
    unfinished = [task for task in tasks if not task.done()]
    if not unfinished:
        return
    for task in unfinished:
        task.cancel()
    await asyncio.wait(unfinished)
    for task in unfinished:
        if not task.cancelled():
            task.exception()  # retrieved so that asyncio does not report it as never retrieved


async def run_tool_loop(
    client: LLMClient,
    *,
    system: str,
    messages: Sequence[Message],
    tools: Sequence[ToolSpec],
    execute: ToolExecutor,
    limits: LoopLimits = LoopLimits(),
    on_event: EventSink | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_tool: Callable[[ToolCallRecord], None] | None = None,
    on_result: Callable[[LLMResult], None] | None = None,
    max_output_tokens: int = 4096,
    effort: str | None = None,
    temperature: float | None = None,
) -> LoopResult:
    """Run one turn: ``messages`` is the history ending with the user's message; the result lists the
    messages to append. ``execute`` runs one validated call and returns a :class:`ToolOutcome`
    (exceptions become error results). ``on_event`` receives the model's stream events, ``on_tool`` one
    :class:`ToolCallRecord` per answered call, ``on_result`` every upstream result. ``should_cancel``
    is polled; a true answer ends the turn with ``cancelled``. Provider errors do not raise: they end
    the turn with ``error`` so that completed rounds are kept."""
    loop = ToolLoop(
        client,
        system=system,
        messages=messages,
        tools=tools,
        execute=execute,
        limits=limits,
        on_event=on_event,
        should_cancel=should_cancel,
        on_tool=on_tool,
        on_result=on_result,
        max_output_tokens=max_output_tokens,
        effort=effort,
        temperature=temperature,
    )
    return await loop.run()


async def resume_tool_loop(
    client: LLMClient,
    *,
    system: str,
    messages: Sequence[Message],
    tools: Sequence[ToolSpec],
    execute: ToolExecutor,
    suspension: LoopSuspension,
    resolved: Mapping[str, ToolOutcome] | None = None,
    limits: LoopLimits = LoopLimits(),
    on_event: EventSink | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_tool: Callable[[ToolCallRecord], None] | None = None,
    on_result: Callable[[LLMResult], None] | None = None,
    max_output_tokens: int = 4096,
    effort: str | None = None,
    temperature: float | None = None,
) -> LoopResult:
    """Continue a suspended turn. ``messages`` is the history including the messages of the suspended
    run (it ends with the assistant turn whose calls are unanswered). ``resolved`` maps tool-call ids to
    the outcome decided meanwhile (the executed order, or :meth:`ToolOutcome.declined`); unanswered
    calls not listed there go through ``execute`` again, which may suspend once more. Step and token
    limits continue from the suspended run; the deadline starts afresh."""
    loop = ToolLoop(
        client,
        system=system,
        messages=messages,
        tools=tools,
        execute=execute,
        limits=limits,
        on_event=on_event,
        should_cancel=should_cancel,
        on_tool=on_tool,
        on_result=on_result,
        max_output_tokens=max_output_tokens,
        effort=effort,
        temperature=temperature,
        suspension=suspension,
        resolved=resolved,
    )
    return await loop.run()
