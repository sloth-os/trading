"""Provider-neutral LLM types: the contract between ``app.llm`` (wire adapters) and its callers.

``app.llm`` never touches the database. Callers resolve an :class:`EndpointConfig` (protocol, base URL,
decrypted key, model, capability flags), obtain an :class:`LLMClient` from the factory and exchange
:class:`LLMRequest` / :class:`LLMResult` values. The same types describe both supported wire protocols:

* ``openai``    — OpenAI-compatible Chat Completions (``POST {base}/chat/completions``)
* ``anthropic`` — Claude-compatible Anthropic Messages (``POST {base}/v1/messages``)
* ``demo``      — the built-in deterministic provider (no network, no key)

Design rules (see ``docs/research/04-llm-api-compatibility.md`` §7 and ``docs/design/05-llm-gateway.md``):

* Every assistant turn has two representations: normalized ``parts`` for the application and the
  provider-native payload (:class:`NativeTurn`), replayed verbatim to the endpoint that produced it.
* Histories are append-only; the system prompt and the tool list of a conversation never change.
* Every tool call gets exactly one tool result; all results of one step travel in one ``tool`` message.
* Declining is a normal outcome (:attr:`StopReason.REFUSAL`), not an exception.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

PROTOCOL_OPENAI = "openai"
PROTOCOL_ANTHROPIC = "anthropic"
PROTOCOL_DEMO = "demo"
PROTOCOLS = (PROTOCOL_OPENAI, PROTOCOL_ANTHROPIC, PROTOCOL_DEMO)

Role = Literal["user", "assistant", "tool"]


class StopReason(StrEnum):
    END = "end"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    PAUSE = "pause"
    ERROR = "error"


# --------------------------------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextPart:
    text: str


@dataclass(frozen=True, slots=True)
class ReasoningPart:
    """Model reasoning or a summary of it. Display only: never rebuilt into a request from here."""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallPart:
    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    #: Set when the provider sent arguments that could not be parsed into a JSON object.
    args_error: str | None = None


@dataclass(frozen=True, slots=True)
class ToolResultPart:
    tool_call_id: str
    name: str
    #: Always a string; structured results are JSON-encoded by the caller.
    content: str
    is_error: bool = False


Part = TextPart | ReasoningPart | ToolCallPart | ToolResultPart


def part_to_dict(part: Part) -> dict[str, Any]:
    if isinstance(part, TextPart):
        return {"type": "text", "text": part.text}
    if isinstance(part, ReasoningPart):
        return {"type": "reasoning", "text": part.text}
    if isinstance(part, ToolCallPart):
        out: dict[str, Any] = {"type": "tool_call", "id": part.id, "name": part.name, "args": part.args}
        if part.args_error:
            out["args_error"] = part.args_error
        return out
    return {
        "type": "tool_result",
        "tool_call_id": part.tool_call_id,
        "name": part.name,
        "content": part.content,
        "is_error": part.is_error,
    }


def part_from_dict(raw: dict[str, Any]) -> Part:
    kind = raw.get("type")
    if kind == "text":
        return TextPart(text=str(raw.get("text", "")))
    if kind == "reasoning":
        return ReasoningPart(text=str(raw.get("text", "")))
    if kind == "tool_call":
        args = raw.get("args")
        return ToolCallPart(
            id=str(raw.get("id", "")),
            name=str(raw.get("name", "")),
            args=args if isinstance(args, dict) else {},
            args_error=raw.get("args_error"),
        )
    if kind == "tool_result":
        return ToolResultPart(
            tool_call_id=str(raw.get("tool_call_id", "")),
            name=str(raw.get("name", "")),
            content=str(raw.get("content", "")),
            is_error=bool(raw.get("is_error", False)),
        )
    raise ValueError(f"unknown message part type: {kind!r}")


@dataclass(frozen=True, slots=True)
class NativeTurn:
    """The provider's own representation of one assistant turn.

    ``key`` identifies the endpoint and model that produced it (:attr:`EndpointConfig.key`). The payload
    is replayed verbatim only when the next request goes to the same key; otherwise the turn is rebuilt
    from the normalized parts (text and tool calls, reasoning dropped).

    * ``openai``: the assistant message dict, including ``tool_calls`` and any reasoning fields.
    * ``anthropic``: the list of content blocks exactly as received (thinking blocks included).
    """

    protocol: str
    key: str
    payload: Any


@dataclass(slots=True)
class Message:
    role: Role
    parts: list[Part] = field(default_factory=list)
    #: Assistant turns only.
    native: NativeTurn | None = None

    @staticmethod
    def user(text: str) -> Message:
        return Message(role="user", parts=[TextPart(text)])

    @staticmethod
    def assistant(text: str) -> Message:
        return Message(role="assistant", parts=[TextPart(text)])

    @staticmethod
    def tool_results(results: Sequence[ToolResultPart]) -> Message:
        return Message(role="tool", parts=list(results))

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))

    @property
    def reasoning(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, ReasoningPart))

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return [p for p in self.parts if isinstance(p, ToolCallPart)]

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "parts": [part_to_dict(p) for p in self.parts]}


# --------------------------------------------------------------------------------------------------
# Tools, usage, events
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may call.

    ``input_schema`` is authored in the portable JSON Schema subset: an object root, every property
    listed in ``required`` (optional values are nullable), ``additionalProperties: false`` on every
    object, no ``oneOf`` / ``allOf`` / ``not`` / recursion. Numeric and length bounds are guidance for
    the model only: arguments are always validated again by the application.
    """

    name: str  # ^[a-zA-Z0-9_-]{1,64}$
    description: str
    input_schema: dict[str, Any]
    #: ``write`` tools change simulator state and pass the trade-permission gate.
    effect: Literal["read", "write"] = "read"
    timeout_s: float = 20.0


@dataclass(frozen=True, slots=True)
class Usage:
    """Token usage. ``input_tokens`` excludes cached tokens; ``output_tokens`` includes reasoning."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    #: True when the server reported no usage and the numbers are estimates (characters / 4).
    estimated: bool = False

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def total(self) -> int:
        return self.total_input + self.output_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            estimated=self.estimated or other.estimated,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "estimated": self.estimated,
        }


EventType = Literal["text", "reasoning", "tool_start", "tool_delta", "tool_end", "usage", "stop"]


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """One unified streaming event.

    ======== ========================================== ============================================
    type     fields                                     meaning
    ======== ========================================== ============================================
    text     ``text``                                   visible answer delta
    reasoning ``text``                                  reasoning delta or summary
    tool_start ``index``, ``id``, ``name``              a tool call began
    tool_delta ``index``, ``text``                      raw argument fragment (progress display only)
    tool_end ``index``, ``id``, ``name``, ``args`` or   arguments complete and parsed, or an argument
             ``error``                                  error
    usage    ``usage``                                  at most once, immediately before ``stop``
    stop     ``reason``, ``raw_reason``                 exactly once, always last
    ======== ========================================== ============================================
    """

    type: EventType
    text: str = ""
    index: int = 0
    id: str = ""
    name: str = ""
    args: dict[str, Any] | None = None
    error: str | None = None
    usage: Usage | None = None
    reason: StopReason | None = None
    raw_reason: str = ""


# --------------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------------


class LLMErrorKind(StrEnum):
    CONFIG = "config"  # no usable provider configured, bad base URL, missing model
    AUTH = "auth"  # 401 / 403, or a disguised authentication failure
    NOT_FOUND = "not_found"  # wrong base URL or unknown model
    INVALID_REQUEST = "invalid_request"  # 400 / 422 that degradation could not fix
    CONTEXT_LENGTH = "context_length"
    TOOLS_UNSUPPORTED = "tools_unsupported"
    RATE_LIMIT = "rate_limit"
    QUOTA = "quota"  # provider-side billing / credit problem
    OVERLOADED = "overloaded"
    SERVER = "server"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    EGRESS_BLOCKED = "egress_blocked"  # the destination is not allowed by the egress policy
    PROTOCOL = "protocol"  # malformed or truncated response
    OUTPUT_TRUNCATED = "output_truncated"
    STRUCTURED_OUTPUT = "structured_output"  # the model did not produce valid structured output
    STEP_LIMIT = "step_limit"
    BUDGET = "budget"  # the platform's own token budget or quota
    CANCELED = "canceled"


class LLMError(Exception):
    """The single exception type of the LLM layer. ``message`` is already redacted and safe to show."""

    def __init__(
        self,
        kind: LLMErrorKind | str,
        message: str,
        *,
        status: int | None = None,
        provider_code: str | None = None,
        request_id: str | None = None,
        retry_after: float | None = None,
        retryable: bool = False,
        raw_text: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = LLMErrorKind(kind)
        self.message = message
        self.status = status
        self.provider_code = provider_code
        self.request_id = request_id
        self.retry_after = retry_after
        self.retryable = retryable
        #: Model output that failed validation (structured output errors), for diagnostics.
        self.raw_text = raw_text

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "message": self.message,
            "status": self.status,
            "provider_code": self.provider_code,
            "retry_after": self.retry_after,
        }


# --------------------------------------------------------------------------------------------------
# Requests and results
# --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class LLMRequest:
    messages: list[Message]
    system: str = ""
    tools: Sequence[ToolSpec] = ()
    #: ``auto`` | ``none`` | ``required``. Anything but ``auto`` is sent only where the endpoint is
    #: known to support it and is otherwise expressed as an instruction.
    tool_choice: str = "auto"
    max_output_tokens: int = 4096
    #: ``low`` | ``medium`` | ``high``; ``None`` leaves the provider default.
    effort: str | None = None
    #: Sent only to endpoints flagged as accepting sampling parameters.
    temperature: float | None = None
    stop: Sequence[str] = ()
    #: Structured output: a JSON Schema in the portable subset. Use ``app.llm.structured`` rather than
    #: setting this directly: it adds the fallback ladder, validation and one repair round.
    response_schema: dict[str, Any] | None = None
    response_schema_name: str = "result"
    parallel_tool_calls: bool = True


@dataclass(slots=True)
class LLMResult:
    #: The assistant turn (normalized parts plus native payload), ready to append to the history.
    message: Message
    stop_reason: StopReason
    raw_reason: str = ""
    usage: Usage = Usage()
    model: str = ""
    duration_ms: int = 0
    #: Optional request parameters that were dropped or rewritten to make the endpoint accept the call.
    degraded: list[str] = field(default_factory=list)
    #: Upstream requests made for this call (1 + retries + degradations).
    attempts: int = 1
    #: The model that actually served the turn when the provider substituted the requested one
    #: (Anthropic server-side refusal fallback); empty otherwise. Callers must show it.
    fallback_model: str = ""

    @property
    def text(self) -> str:
        return self.message.text

    @property
    def reasoning(self) -> str:
        return self.message.reasoning

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return self.message.tool_calls


@dataclass(frozen=True, slots=True)
class EndpointConfig:
    """Everything needed to talk to one endpoint with one model. Holds the decrypted API key: never
    log it, never persist it, never return it from an API."""

    protocol: str
    base_url: str
    api_key: str
    model: str
    #: Stable identity for native replay and learned capability flags, e.g. ``"p12:gpt-x"``.
    key: str = ""
    name: str = ""
    #: Capability flags (``app.llm.capabilities``): preset < probed < learned < user override.
    capabilities: dict[str, Any] = field(default_factory=dict)
    #: User defaults: ``max_output_tokens``, ``effort``, ``temperature``, ``timeout_s``.
    params: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # the key must never end up in logs or tracebacks
        return f"EndpointConfig(protocol={self.protocol!r}, base_url={self.base_url!r}, model={self.model!r}, key={self.key!r})"


EventSink = Callable[[StreamEvent], Awaitable[None] | None]


@runtime_checkable
class LLMClient(Protocol):
    """A client bound to one :class:`EndpointConfig`. Cheap to create; holds no per-user state besides
    the endpoint. Implementations: OpenAI Chat Completions, Anthropic Messages, demo."""

    endpoint: EndpointConfig

    def stream(self, request: LLMRequest) -> AsyncIterator[StreamEvent]:
        """Yields unified events and ends with exactly one ``stop`` event. Raises :class:`LLMError`
        when no usable response was produced."""
        ...

    async def complete(self, request: LLMRequest, *, on_event: EventSink | None = None) -> LLMResult:
        """Runs :meth:`stream` to completion (with retries and parameter degradation) and returns the
        folded result. ``on_event`` receives every event as it arrives."""
        ...

    async def list_models(self) -> list[str]:
        """Model ids offered by the endpoint; empty when the endpoint cannot list them."""
        ...

    def unfinished_usage(self) -> Usage:
        """Tokens spent through this client on requests that ended without a result."""
        ...

    def learned_capabilities(self) -> dict[str, Any]:
        """Capability flags learned during calls on this client (for the caller to persist)."""
        ...
