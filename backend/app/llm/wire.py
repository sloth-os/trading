"""Shared machinery of the SDK-backed clients: the attempt loop with the single retry policy,
parameter degradation with learned capability flags, the per-call deadline, folding of events into an
:class:`LLMResult` and the protocol-independent parts of request building.

The protocol modules (:mod:`app.llm.openai_chat`, :mod:`app.llm.anthropic_messages`) supply the request
plan, the SDK call and the stream accumulator.

Behaviour worth knowing as a caller:

* ``StopReason.ERROR`` never reaches a caller: a truncated or failed stream becomes an :class:`LLMError`.
* :meth:`WireClient.stream` and :meth:`WireClient.complete` with ``on_event`` forward events as they
  arrive, so nothing is retried once output was forwarded. :meth:`WireClient.complete` without
  ``on_event`` buffers each attempt and can therefore retry a stream that failed midway.
* Flags learned from provider errors apply to every later call on the same client and are reported by
  :meth:`WireClient.learned_capabilities` for the caller to persist.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Protocol

import httpx2

from app.llm.accumulators import RAW_REASON_MISSING, RAW_REASON_TRUNCATED, ProviderStreamError, estimate_usage
from app.llm.capabilities import Capabilities, capabilities_for, pack_layers
from app.llm.errors import ProviderError, Redactor, error_from_body, map_exception, offending_param, protocol_error
from app.llm.retry import INTERACTIVE, RetryPolicy
from app.llm.types import (
    EndpointConfig,
    EventSink,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    NativeTurn,
    Part,
    ReasoningPart,
    StopReason,
    StreamEvent,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    Usage,
)
from app.llm.urls import host_of

__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "EMPTY_CONTENT",
    "IDLE_TIMEOUT_SECONDS",
    "MAX_DEGRADATIONS",
    "PLACEHOLDER_KEY",
    "RequestPlan",
    "SafeIds",
    "StreamAccumulator",
    "TurnRecord",
    "WireClient",
    "repair_history",
    "tool_choice_instruction",
]

log = logging.getLogger(__name__)

#: Both SDKs refuse to send a request without a credential; keyless local servers get this value.
PLACEHOLDER_KEY = "not-needed"
#: Stands in for content that must not be an empty string (empty tool results).
EMPTY_CONTENT = "(empty)"
DEFAULT_DEADLINE_SECONDS = 180.0
IDLE_TIMEOUT_SECONDS = 120.0
MAX_DEGRADATIONS = 2

_OUTPUT_EVENTS = frozenset({"text", "reasoning", "tool_start", "tool_delta", "tool_end"})
_NOT_EXECUTED = "The tool call was not executed."
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_EFFORT = re.compile(r"^[a-z]{1,16}$")
_UNSUPPORTED_WORDING = re.compile(
    r"(?i)not support|unsupported|unknown (?:field|parameter|argument)|unrecognized|unexpected|not allowed"
    r"|not permitted|extra (?:fields|inputs)"
)
_CONNECT_TIMEOUT_SECONDS = 10.0
_WRITE_TIMEOUT_SECONDS = 30.0
_MODEL_LIST_TIMEOUT_SECONDS = 20.0
_MAX_LISTED_MODELS = 2000

_TOOL_CHOICE_INSTRUCTIONS = {
    "none": "Do not call any tool in this turn; answer directly.",
    "required": "You must call at least one of the available tools in this turn.",
}


class StreamAccumulator(Protocol):
    """What the attempt loop needs from a protocol's accumulator."""

    #: Chunks, events or bodies fed so far; zero after a streamed request means a non-SSE body.
    received: int

    def feed(self, chunk: Mapping[str, Any]) -> list[StreamEvent]: ...

    def feed_body(self, body: Mapping[str, Any]) -> list[StreamEvent]: ...

    def finish(self) -> list[StreamEvent]: ...

    def reported_usage(self) -> Usage | None:
        """What the server has reported so far."""
        ...


@dataclass(slots=True)
class RequestPlan:
    """One upstream request: SDK keyword arguments plus what the loop needs to know about them."""

    kwargs: dict[str, Any]
    #: Optional parameters this request carries (candidates for parameter degradation).
    sent: frozenset[str]
    stream: bool
    #: Size of the rendered prompt, for usage estimates when the endpoint reports none.
    prompt_chars: int = 0
    #: Protocol-specific switches (for example the beta call of the Anthropic client).
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TurnRecord:
    """What a successful attempt produced besides its events."""

    native: Any = None
    model: str = ""
    fallback_model: str = ""
    #: Tool calls that were streamed and then superseded within the turn: never part of its message.
    void_tool_calls: frozenset[str] = frozenset()


@dataclass(slots=True)
class _CallState:
    attempts: int = 0
    degraded: list[str] = field(default_factory=list)
    turn: TurnRecord = field(default_factory=TurnRecord)


class _EmptyStream(ProviderError):
    """A streamed request produced no events at all (a non-SSE body, see research §2.4)."""

    def __init__(self) -> None:
        detail = "the streamed response contained no events"
        super().__init__(LLMErrorKind.PROTOCOL, protocol_error(detail).message, retryable=True)


class SafeIds:
    """Tool-call ids while rendering a history.

    Ids of natively replayed turns are used as they are. Ids of turns rebuilt from normalized parts may
    come from another provider: they are kept when every server accepts their shape and no earlier turn
    has used them (a server that sends no ids repeats itself in every turn), and replaced otherwise. A
    result belongs to the latest call with its id: it directly follows that call's turn.
    """

    def __init__(self) -> None:
        self._ids: dict[str, str] = {}
        self._sent: set[str] = set()
        self._replaced = 0

    def native(self, call_id: str) -> None:
        """Register the id of a natively replayed call."""
        self._ids[call_id] = call_id
        self._sent.add(call_id)

    def rebuilt(self, call_id: str) -> str:
        """The id to send for a rebuilt call; ask once per call."""
        chosen = call_id
        while chosen in self._sent or not _SAFE_ID.match(chosen):
            chosen = f"call_{self._replaced}"
            self._replaced += 1
        self._ids[call_id] = chosen
        self._sent.add(chosen)
        return chosen

    def known(self, call_id: str) -> bool:
        return call_id in self._ids

    def result(self, call_id: str) -> str:
        """The id a tool result must reference."""
        return self._ids.get(call_id, call_id)


def repair_history(messages: Sequence[Message]) -> list[Message]:
    """The history with the tool invariant both protocols enforce with a 400: every tool call of an
    assistant turn is answered exactly once, in call order, directly after that turn.

    Results without a matching call are dropped; missing results are filled with an error result.
    Well-formed histories pass through unchanged.
    """
    out: list[Message] = []
    pending: list[ToolCallPart] = []

    def missing(answered: set[str]) -> list[ToolResultPart]:
        return [
            ToolResultPart(tool_call_id=call.id, name=call.name, content=_NOT_EXECUTED, is_error=True)
            for call in pending
            if call.id not in answered
        ]

    for message in messages:
        if message.role == "tool":
            order = {call.id: position for position, call in enumerate(pending)}
            results: dict[str, ToolResultPart] = {}
            for part in message.parts:
                if isinstance(part, ToolResultPart) and part.tool_call_id in order:
                    results.setdefault(part.tool_call_id, part)
            kept = sorted([*results.values(), *missing(set(results))], key=lambda part: order[part.tool_call_id])
            pending = []
            if kept:
                out.append(Message(role="tool", parts=list(kept)))
            continue
        if pending:
            out.append(Message(role="tool", parts=list(missing(set()))))
            pending = []
        out.append(message)
        if message.role == "assistant":
            pending = message.tool_calls
    if pending:
        out.append(Message(role="tool", parts=list(missing(set()))))
    return out


def tool_choice_instruction(mode: str) -> str:
    """The sentence that expresses a tool choice the endpoint cannot be told through a parameter."""
    return _TOOL_CHOICE_INSTRUCTIONS.get(mode, "")


class _PartsBuilder:
    """Folds stream events into message parts (adjacent deltas of one kind are joined)."""

    def __init__(self) -> None:
        self._chunks: list[tuple[str, list[str]]] = []
        self._calls: list[ToolCallPart] = []
        self.usage = Usage()
        self.reason = StopReason.END
        self.raw_reason = ""

    def add(self, event: StreamEvent) -> None:
        if event.type in ("text", "reasoning"):
            if self._chunks and self._chunks[-1][0] == event.type:
                self._chunks[-1][1].append(event.text)
            else:
                self._chunks.append((event.type, [event.text]))
        elif event.type == "tool_end":
            self._calls.append(
                ToolCallPart(id=event.id, name=event.name, args=event.args or {}, args_error=event.error)
            )
        elif event.type == "usage" and event.usage is not None:
            self.usage = event.usage
        elif event.type == "stop":
            self.reason = event.reason or StopReason.END
            self.raw_reason = event.raw_reason

    def parts(self) -> list[Part]:
        parts: list[Part] = []
        for kind, pieces in self._chunks:
            text = "".join(pieces)
            if text:
                parts.append(TextPart(text) if kind == "text" else ReasoningPart(text))
        parts.extend(self._calls)
        return parts


class WireClient[A: StreamAccumulator](ABC):
    """Base of the SDK-backed :class:`~app.llm.types.LLMClient` implementations."""

    protocol: ClassVar[str]

    def __init__(
        self,
        endpoint: EndpointConfig,
        http_client: httpx2.AsyncClient,
        *,
        deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
        retry_policy: RetryPolicy = INTERACTIVE,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.endpoint = endpoint
        self._http = http_client
        self._retry = retry_policy
        self._sleep = sleep
        self._rng = rng
        self._host = host_of(endpoint.base_url)
        self._redactor = Redactor(endpoint.api_key)
        self._base_capabilities = capabilities_for(endpoint)
        self._learned: dict[str, Any] = {}
        self._unfinished = Usage()
        own = endpoint.params.get("timeout_s")
        if isinstance(own, (int, float)) and not isinstance(own, bool) and own > 0:
            deadline_seconds = min(deadline_seconds, float(own))
        self._deadline_seconds = deadline_seconds
        self._timeout = httpx2.Timeout(
            connect=min(_CONNECT_TIMEOUT_SECONDS, deadline_seconds),
            read=min(IDLE_TIMEOUT_SECONDS, deadline_seconds),
            write=min(_WRITE_TIMEOUT_SECONDS, deadline_seconds),
            pool=min(_CONNECT_TIMEOUT_SECONDS, deadline_seconds),
        )

    # ------------------------------------------------------------------ public surface

    @property
    def capabilities(self) -> Capabilities:
        """Effective flags: the endpoint's layers with what this client learned on top."""
        return self._base_capabilities.replace(**self._learned) if self._learned else self._base_capabilities

    def learned_capabilities(self) -> dict[str, Any]:
        learned: dict[str, Any] = pack_layers(learned=self._learned).get("learned", {})
        return learned

    def unfinished_usage(self) -> Usage:
        """Tokens spent on answers that never became a result: cancelled, broken or repeated requests."""
        return self._unfinished

    def stream(self, request: LLMRequest) -> AsyncIterator[StreamEvent]:
        return self._run(request, _CallState(), buffered=False)

    async def complete(self, request: LLMRequest, *, on_event: EventSink | None = None) -> LLMResult:
        state = _CallState()
        builder = _PartsBuilder()
        started = time.monotonic()
        async for event in self._run(request, state, buffered=on_event is None):
            builder.add(event)
            if on_event is not None:
                outcome = on_event(event)
                if inspect.isawaitable(outcome):
                    await outcome
        turn = state.turn
        parts = builder.parts()
        message = Message(
            role="assistant",
            parts=[p for p in parts if not (isinstance(p, ToolCallPart) and p.id in turn.void_tool_calls)],
            native=NativeTurn(protocol=self.protocol, key=self.endpoint.key, payload=turn.native),
        )
        return LLMResult(
            message=message,
            stop_reason=builder.reason,
            raw_reason=builder.raw_reason,
            usage=builder.usage,
            model=turn.model or self.endpoint.model,
            duration_ms=int((time.monotonic() - started) * 1000),
            degraded=list(state.degraded),
            attempts=state.attempts,
            fallback_model=turn.fallback_model,
        )

    async def list_models(self) -> list[str]:
        """Model ids the endpoint lists; empty when it has no usable listing. Authentication,
        connection and egress failures are raised so that a connection test can report them."""
        try:
            async with asyncio.timeout(min(_MODEL_LIST_TIMEOUT_SECONDS, self._deadline_seconds)):
                body = await self._fetch_models()
        except TimeoutError as exc:
            raise self._deadline_error(_MODEL_LIST_TIMEOUT_SECONDS) from exc
        except Exception as exc:
            error = self._map(exc)
            if error.kind in (LLMErrorKind.NOT_FOUND, LLMErrorKind.INVALID_REQUEST, LLMErrorKind.PROTOCOL):
                return []
            raise error from exc
        return _model_ids(body)

    # ------------------------------------------------------------------ protocol hooks

    @abstractmethod
    def _plan(self, request: LLMRequest, capabilities: Capabilities, *, stream: bool) -> RequestPlan:
        """Render ``request`` for the endpoint under ``capabilities``."""

    @abstractmethod
    def _create(self, plan: RequestPlan) -> Coroutine[Any, Any, Any]:
        """The SDK call for ``plan``: resolves to an SDK stream or, when not streaming, a response model."""

    @abstractmethod
    def _accumulator(self, plan: RequestPlan, capabilities: Capabilities) -> A:
        """A fresh accumulator for one attempt."""

    @abstractmethod
    def _turn(self, accumulator: A) -> TurnRecord:
        """The native turn and serving model of a finished attempt."""

    @abstractmethod
    def _degrade(self, param: str, plan: RequestPlan, error: ProviderError) -> dict[str, Any]:
        """Capability flags to learn so that the next plan no longer triggers ``error``, which names the
        optional parameter ``param``. Empty when nothing can be done."""

    @abstractmethod
    def _fetch_models(self) -> Coroutine[Any, Any, Any]:
        """The parsed body of the endpoint's model listing."""

    # ------------------------------------------------------------------ helpers for subclasses

    def _api_key(self) -> str:
        return self.endpoint.api_key or PLACEHOLDER_KEY

    def _output_limit(self, request: LLMRequest, capabilities: Capabilities) -> int:
        limit = request.max_output_tokens
        for bound in (self.endpoint.params.get("max_output_tokens"), capabilities.max_output_tokens):
            if isinstance(bound, int) and not isinstance(bound, bool) and bound > 0:
                limit = min(limit, bound)
        return max(1, limit)

    def _effort(self, request: LLMRequest) -> str | None:
        effort = request.effort or self.endpoint.params.get("effort")
        return effort if isinstance(effort, str) and _EFFORT.match(effort) else None

    def _temperature(self, request: LLMRequest) -> float | None:
        value = request.temperature if request.temperature is not None else self.endpoint.params.get("temperature")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        return None

    def _is_replayable(self, message: Message) -> bool:
        """Native replay only towards the endpoint and model that produced the turn."""
        native = message.native
        return (
            native is not None
            and native.payload is not None
            and native.protocol == self.protocol
            and bool(self.endpoint.key)
            and native.key == self.endpoint.key
        )

    def _tools_unsupported(self) -> LLMError:
        return LLMError(
            LLMErrorKind.TOOLS_UNSUPPORTED,
            f"This model does not call tools at {self._host or 'the endpoint'}, so features that need them (the "
            "copilot, agents) are not available with it. Choose another model, or check the capabilities of the "
            "provider again.",
        )

    # ------------------------------------------------------------------ the attempt loop

    def _validate(self, request: LLMRequest) -> None:
        if not self.endpoint.base_url:
            raise LLMError(LLMErrorKind.CONFIG, "The provider has no base URL.")
        if not self.endpoint.model:
            raise LLMError(LLMErrorKind.CONFIG, "No model is configured for this provider.")
        if not request.messages:
            raise LLMError(LLMErrorKind.INVALID_REQUEST, "The request contains no messages.")

    async def _run(self, request: LLMRequest, state: _CallState, *, buffered: bool) -> AsyncIterator[StreamEvent]:
        self._validate(request)
        deadline = time.monotonic() + self._deadline_seconds
        removed: set[str] = set()
        transient_failures = 0
        protocol_retries = 0
        emitted = False
        without_stream = False
        while True:
            capabilities = self.capabilities
            streaming = capabilities.streaming and not without_stream
            plan = self._plan(request, capabilities, stream=streaming)
            state.attempts += 1
            pending: list[StreamEvent] = []
            try:
                # ``aclosing``: when the consumer stops early, the upstream response is closed at once,
                # which cancels generation on the provider's side.
                async with aclosing(self._attempt(plan, capabilities, state, deadline)) as attempt:
                    async for event in attempt:
                        if buffered:
                            pending.append(event)
                        else:
                            emitted = emitted or event.type in _OUTPUT_EVENTS
                            yield event
            except LLMError as error:
                if isinstance(error, _EmptyStream) and streaming:
                    without_stream = True
                    continue
                if self._learn_from(error, plan, removed, state):
                    continue
                transient_failures += 1
                delay = self._retry.next_delay(
                    error,
                    attempt=transient_failures,
                    emitted=emitted,
                    protocol_retries_used=protocol_retries,
                    remaining=deadline - time.monotonic(),
                    rng=self._rng,
                )
                if delay is None:
                    raise
                if error.kind is LLMErrorKind.PROTOCOL:
                    protocol_retries += 1
                log.info("retrying an LLM request after a %s error (attempt %d)", error.kind.value, state.attempts)
                await self._sleep(delay)
                continue
            if without_stream:
                self._learned["streaming"] = False
            for event in pending:
                yield event
            return

    def _learn_from(self, error: LLMError, plan: RequestPlan, removed: set[str], state: _CallState) -> bool:
        """Parameter degradation: True when a flag was learned and the request should be sent again."""
        if not isinstance(error, ProviderError) or len(state.degraded) >= MAX_DEGRADATIONS:
            return False
        if error.kind not in (LLMErrorKind.INVALID_REQUEST, LLMErrorKind.NOT_FOUND):
            return False  # a context-length or key problem that happens to mention a parameter name
        candidates = plan.sent - removed
        param = offending_param(error.status, error.provider_message, candidates, error.param)
        if param == "tools":
            # ``tools[0].function.strict`` and similar paths name a more specific parameter; a complaint
            # about one tool's schema must not switch tools off for the endpoint.
            path = re.sub(r"[^a-z_]+", " ", (error.param or "").lower())
            detail = f"{path} {error.provider_message}"
            param = offending_param(error.status, detail, candidates - {"tools"})
            if param is None and _UNSUPPORTED_WORDING.search(error.provider_message):
                self._learned["tools"] = False
                raise self._tools_unsupported() from error
        if param is None:
            return False
        flags = self._degrade(param, plan, error)
        if not flags:
            return False
        removed.add(param)
        self._learned.update(flags)
        state.degraded.append(param)
        log.info("endpoint %s rejected %s; continuing without it", self._host, param)
        return True

    async def _attempt(
        self, plan: RequestPlan, capabilities: Capabilities, state: _CallState, deadline: float
    ) -> AsyncGenerator[StreamEvent]:
        accumulator = self._accumulator(plan, capabilities)
        output_chars = 0
        finished = interrupted = False
        try:
            if plan.stream:
                stream = await self._within(deadline, self._create(plan))
                try:
                    iterator = stream.__aiter__()
                    while True:
                        try:
                            item = await self._within(deadline, iterator.__anext__())
                        except StopAsyncIteration:
                            break
                        for event in accumulator.feed(item.to_dict(warnings=False)):
                            output_chars += len(event.text)
                            yield event
                finally:
                    await stream.close()
                if accumulator.received == 0:
                    raise _EmptyStream
            else:
                response = await self._within(deadline, self._create(plan))
                for event in accumulator.feed_body(response.to_dict(warnings=False)):
                    yield event
            tail = accumulator.finish()
            stop = tail[-1]
            if stop.reason is StopReason.ERROR:
                raise self._stop_error(stop.raw_reason)
            state.turn = self._turn(accumulator)
            for event in tail:
                yield event
            finished = True
        except LLMError as exc:
            interrupted = exc.kind is LLMErrorKind.TIMEOUT
            raise
        except ProviderStreamError as exc:
            raise error_from_body(exc.body, redactor=self._redactor, host=self._host, in_stream=plan.stream) from exc
        except Exception as exc:
            raise self._map(exc) from exc
        except BaseException:  # cancelled, or the consumer stopped reading
            interrupted = True
            raise
        finally:
            # The provider charges for the work it has done. An error before the first event did none; an
            # interrupted request has at least been read.
            if not finished and (interrupted or accumulator.received > 0):
                spent = estimate_usage(plan.prompt_chars, output_chars)
                reported = accumulator.reported_usage()
                if reported is not None:
                    output = max(reported.output_tokens, spent.output_tokens)
                    spent = replace(reported, output_tokens=output, estimated=True)
                self._unfinished += spent

    async def _within[T](self, deadline: float, awaitable: Coroutine[Any, Any, T]) -> T:
        """Await ``awaitable`` but not past the call's deadline."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            awaitable.close()
            raise self._deadline_error(self._deadline_seconds)
        scope = asyncio.timeout(remaining)
        try:
            async with scope:
                return await awaitable
        except TimeoutError as exc:
            if scope.expired():
                raise self._deadline_error(self._deadline_seconds) from exc
            raise

    def _deadline_error(self, seconds: float) -> LLMError:
        return LLMError(
            LLMErrorKind.TIMEOUT,
            f"{self._host or 'The endpoint'} did not finish answering within {seconds:g} seconds.",
        )

    def _map(self, exc: BaseException) -> LLMError:
        return map_exception(exc, redactor=self._redactor, host=self._host)

    def _stop_error(self, raw_reason: str) -> LLMError:
        """The error for a turn that ended with ``StopReason.ERROR``."""
        if raw_reason in (RAW_REASON_TRUNCATED, RAW_REASON_MISSING):
            return protocol_error("the response ended before it was complete")
        if raw_reason.lower() == "model_context_window_exceeded":
            return ProviderError(LLMErrorKind.CONTEXT_LENGTH, "The conversation is too long for this model.")
        return ProviderError(
            LLMErrorKind.SERVER,
            f"{self._host or 'The endpoint'} reported an error while generating the answer.",
            provider_code=self._redactor.clean(raw_reason, limit=80) or None,
            retryable=True,
        )


def _model_ids(body: Any) -> list[str]:
    """Model ids from the listing shapes in use: ``{"data": [{"id"}]}``, ``{"models": [{"name"}]}``, a
    bare list of objects or strings."""
    if isinstance(body, (bytes, bytearray, str)):
        try:
            body = json.loads(body)
        except ValueError:
            return []
    entries: Any = body
    if isinstance(body, Mapping):
        entries = body.get("data") if isinstance(body.get("data"), list) else body.get("models")
    ids: list[str] = []
    for entry in entries if isinstance(entries, list) else []:
        value = entry
        if isinstance(entry, Mapping):
            value = entry.get("id") or entry.get("name") or entry.get("model")
        if isinstance(value, str) and value and value not in ids:
            ids.append(value)
        if len(ids) >= _MAX_LISTED_MODELS:
            break
    return ids
