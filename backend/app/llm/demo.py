"""The built-in deterministic provider (``protocol = "demo"``) and the scripted client for tests.

Neither client touches the network, a clock or a random source: the same request always produces the
same events. :class:`DemoClient` powers the zero-configuration first run, CI and the end-to-end tests;
it answers through a pluggable *brain*:

1. a handler registered with :func:`register_demo_handler` under the request's feature tag (a line
   ``[feature: <name>]`` in the system prompt) or under its ``response_schema_name``;
2. for structured requests, :func:`fill_schema`, which fills any JSON schema with plausible values;
3. otherwise :func:`chat_reply`, which calls the offered read tools for the symbols the user mentioned
   and then summarizes the tool results.

Everything the demo says in prose is labelled with :data:`DEMO_LABEL`. :class:`ScriptedClient` plays a
fixed list of :class:`ScriptStep` values and is the test double for code that drives an ``LLMClient``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import inspect
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.llm.accumulators import estimate_usage
from app.llm.capabilities import Capabilities, clean_flags
from app.llm.types import (
    PROTOCOL_DEMO,
    EndpointConfig,
    EventSink,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    Part,
    ReasoningPart,
    StopReason,
    StreamEvent,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
    Usage,
)

__all__ = [
    "DEMO_LABEL",
    "DEMO_MODEL",
    "DemoClient",
    "DemoHandler",
    "DemoReply",
    "ScriptStep",
    "ScriptedClient",
    "chat_reply",
    "create_client",
    "demo_handler_names",
    "feature_tag",
    "fill_schema",
    "fold_events",
    "mentioned_symbols",
    "register_demo_handler",
    "unregister_demo_handler",
]

logger = logging.getLogger(__name__)

DEMO_LABEL = "Demo AI (scripted, not a real model)"
DEMO_MODEL = "demo"

_TEXT_CHUNK_CHARS = 12
_ARGS_CHUNK_CHARS = 24
_MAX_CHUNK_DELAY_MS = 200.0
_MAX_FILL_DEPTH = 8
_MAX_SYMBOLS = 3
_MAX_TOOLS_PER_SYMBOL = 2
_MAX_SUMMARY_FIELDS = 6
_MAX_SUMMARY_VALUE_CHARS = 80

_FEATURE_TAG = re.compile(r"^[ \t]*\[feature:[ \t]*([A-Za-z0-9_.-]{1,64})[ \t]*\][ \t]*$", re.M)
_TICKER = re.compile(r"(?<![A-Za-z0-9$])(\$?)([A-Z]{1,5}(?:\.[A-Z]{1,2})?)(?![A-Za-z0-9])")
_WORD_BREAK = re.compile(r"[_\-.\s]+")
_SYMBOL_KEYS = ("symbol", "ticker")
_SYMBOL_LIST_KEYS = ("symbols", "tickers")
_NOT_TICKERS = frozenset(
    {
        "A",
        "I",
        "AI",
        "AM",
        "AN",
        "AND",
        "API",
        "ARE",
        "AS",
        "AT",
        "ATR",
        "ADX",
        "BE",
        "BUY",
        "BY",
        "CEO",
        "CFO",
        "DO",
        "EMA",
        "EPS",
        "ETF",
        "EU",
        "FAQ",
        "FOR",
        "FX",
        "GDP",
        "GO",
        "HOLD",
        "HOW",
        "IF",
        "IN",
        "IPO",
        "IS",
        "IT",
        "JSON",
        "LLM",
        "MACD",
        "ME",
        "MY",
        "NASDAQ",
        "NO",
        "NOT",
        "NYSE",
        "OF",
        "OK",
        "ON",
        "OR",
        "PE",
        "PM",
        "RSI",
        "SELL",
        "SMA",
        "SO",
        "THE",
        "TO",
        "UK",
        "US",
        "USA",
        "USD",
        "VS",
        "WE",
        "WHAT",
        "WHY",
        "YES",
        "YOU",
        "YTD",
    }
)

ToolCallScript = tuple[str, Mapping[str, Any]] | ToolCallPart


@dataclass(frozen=True, slots=True)
class DemoReply:
    """What a demo brain answers for one request.

    ``data`` (any JSON value) is the structured form of the answer: it is serialized as the text. With
    ``tool_calls`` the turn stops with ``tool_use``; ``stop`` overrides the derived stop reason.
    """

    text: str = ""
    tool_calls: Sequence[ToolCallScript] = ()
    data: Any = None
    reasoning: str = ""
    stop: StopReason | None = None

    @property
    def output_text(self) -> str:
        if self.data is None:
            return self.text
        return json.dumps(self.data, ensure_ascii=False, indent=2)


#: A handler inspects the request and returns its reply, or ``None`` to let the next brain answer.
#: Handlers must be pure functions of the request: no clock, no randomness, no I/O.
DemoHandler = Callable[[LLMRequest], DemoReply | None]

_HANDLERS: dict[str, DemoHandler] = {}


def register_demo_handler(name: str, handler: DemoHandler) -> None:
    """Register ``handler`` for requests tagged ``[feature: <name>]`` in the system prompt or asking for
    the response schema called ``name``. Registering a name again replaces the earlier handler."""
    if not name or not name.strip():
        raise ValueError("a demo handler needs a name")
    _HANDLERS[name.strip()] = handler


def unregister_demo_handler(name: str) -> None:
    _HANDLERS.pop(name.strip(), None)


def demo_handler_names() -> list[str]:
    return sorted(_HANDLERS)


def feature_tag(system: str) -> str | None:
    """The name in the first ``[feature: <name>]`` line of a system prompt."""
    match = _FEATURE_TAG.search(system)
    return match.group(1) if match else None


# --------------------------------------------------------------------------------------------------
# Schema-driven generation
# --------------------------------------------------------------------------------------------------


def fill_schema(schema: Mapping[str, Any], *, seed: str = "") -> Any:
    """A value that satisfies ``schema``, chosen deterministically from ``seed``.

    Supports the portable subset and what Pydantic generates around it: local ``$ref``, ``anyOf`` /
    ``oneOf`` (the first non-null branch), ``allOf`` (merged), ``enum`` / ``const``, numeric bounds,
    string lengths and the ``date`` / ``date-time`` formats, array length bounds. ``pattern`` is not
    interpreted. Recursive schemas are cut off at a fixed depth with empty containers.
    """
    return _SchemaFiller(schema, seed).value(schema, "$", 0)


class _SchemaFiller:
    def __init__(self, root: Mapping[str, Any], seed: str) -> None:
        self._root = root
        self._seed = seed

    def _fraction(self, path: str) -> float:
        digest = hashlib.sha256(f"{self._seed}|{path}".encode()).hexdigest()
        return int(digest[:8], 16) / 0xFFFFFFFF

    def _resolve(self, reference: str) -> Mapping[str, Any]:
        node: Any = self._root
        if not reference.startswith("#/"):
            return {}
        for token in reference[2:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            node = node.get(key) if isinstance(node, Mapping) else None
        return node if isinstance(node, Mapping) else {}

    def value(self, node: Any, path: str, depth: int) -> Any:
        if not isinstance(node, Mapping):
            return None
        reference = node.get("$ref")
        if isinstance(reference, str):
            siblings = {key: item for key, item in node.items() if key != "$ref"}
            return self.value({**self._resolve(reference), **siblings}, path, depth + 1)
        if "const" in node:
            return node["const"]
        options = node.get("enum")
        if isinstance(options, list) and options:
            return options[min(int(self._fraction(path) * len(options)), len(options) - 1)]
        for keyword in ("anyOf", "oneOf"):
            branches = node.get(keyword)
            if isinstance(branches, list) and branches:
                return self.value(_first_non_null(branches), path, depth)
        parts = node.get("allOf")
        if isinstance(parts, list) and parts:
            return self.value(_merged(node, [self._expand(part) for part in parts]), path, depth)
        kind = _schema_type(node)
        if kind == "object":
            return self._object(node, path, depth)
        if kind == "array":
            return self._array(node, path, depth)
        if kind == "string":
            return self._string(node, path)
        if kind == "integer":
            return self._integer(node, path)
        if kind == "number":
            return self._number(node, path)
        if kind == "boolean":
            return self._fraction(path) >= 0.5
        return None

    def _expand(self, node: Any) -> Mapping[str, Any]:
        if isinstance(node, Mapping) and isinstance(node.get("$ref"), str):
            return {**self._resolve(node["$ref"]), **{key: item for key, item in node.items() if key != "$ref"}}
        return node if isinstance(node, Mapping) else {}

    def _object(self, node: Mapping[str, Any], path: str, depth: int) -> dict[str, Any]:
        properties = node.get("properties")
        if not isinstance(properties, Mapping):
            return {}
        required = node.get("required")
        needed = set(required) if isinstance(required, list) else set()
        out: dict[str, Any] = {}
        for name, child in properties.items():
            if depth >= _MAX_FILL_DEPTH and name not in needed:
                continue
            out[str(name)] = self.value(child, f"{path}.{name}", depth + 1)
        return out

    def _array(self, node: Mapping[str, Any], path: str, depth: int) -> list[Any]:
        low = _int_bound(node.get("minItems"), 0)
        high = _int_bound(node.get("maxItems"), max(low, 2))
        count = low if depth >= _MAX_FILL_DEPTH else min(max(low, 2), high)
        items = node.get("items")
        return [self.value(items, f"{path}[{index}]", depth + 1) for index in range(count)]

    def _string(self, node: Mapping[str, Any], path: str) -> str:
        fmt = node.get("format")
        if fmt == "date":
            return "2026-01-02"
        if fmt == "date-time":
            return "2026-01-02T15:30:00Z"
        leaf = re.sub(r"\[(\d+)\]$", lambda match: f" {int(match.group(1)) + 1}", path.rsplit(".", 1)[-1])
        if leaf.strip("$ 0123456789").lower() in (*_SYMBOL_KEYS, *_SYMBOL_LIST_KEYS):
            text = "DEMO"
        else:
            words = _WORD_BREAK.sub(" ", leaf.strip("$")).strip()
            text = f"Demo {words}" if words else "Demo value"
        low = _int_bound(node.get("minLength"), 0)
        while len(text) < low:
            text += " demo"
        high = node.get("maxLength")
        if isinstance(high, int) and not isinstance(high, bool) and high >= 0:
            text = text[:high]
        return text

    def _number(self, node: Mapping[str, Any], path: str) -> float:
        fraction = self._fraction(path)
        low = _number_bound(node, "minimum", "exclusiveMinimum")
        high = _number_bound(node, "maximum", "exclusiveMaximum")
        if low is not None and high is not None:
            value = low + (0.25 + 0.5 * fraction) * (high - low)
            return round(value, 2) if high - low >= 1 else round(value, 6)
        if low is not None:
            return round(low + 1 + 9 * fraction, 2)
        if high is not None:
            return round(high - 1 - 9 * fraction, 2)
        return round(1 + 99 * fraction, 2)

    def _integer(self, node: Mapping[str, Any], path: str) -> int:
        fraction = self._fraction(path)
        low = _integer_bound(node, "minimum", "exclusiveMinimum", 1)
        high = _integer_bound(node, "maximum", "exclusiveMaximum", -1)
        if low is not None and high is not None:
            value = low + min(int(fraction * (high - low + 1)), max(high - low, 0))
        elif low is not None:
            value = low + int(fraction * 10)
        elif high is not None:
            value = high - int(fraction * 10)
        else:
            value = 1 + int(fraction * 99)
        step = node.get("multipleOf")
        if isinstance(step, int) and not isinstance(step, bool) and step > 1:
            value -= value % step
            if low is not None and value < low:
                value += step
        return value


def _schema_type(node: Mapping[str, Any]) -> str:
    kind = node.get("type")
    if isinstance(kind, list):
        kind = next((item for item in kind if item != "null"), "null")
    if isinstance(kind, str):
        return kind
    if "properties" in node:
        return "object"
    if "items" in node:
        return "array"
    return "string"


def _first_non_null(branches: list[Any]) -> Any:
    for branch in branches:
        if isinstance(branch, Mapping) and branch.get("type") != "null":
            return branch
    return branches[0]


def _merged(node: Mapping[str, Any], parts: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {key: item for key, item in node.items() if key != "allOf"}
    for part in parts:
        for key, item in part.items():
            if key == "properties" and isinstance(item, Mapping):
                merged["properties"] = {**merged.get("properties", {}), **item}
            elif key == "required" and isinstance(item, list):
                merged["required"] = [*merged.get("required", []), *item]
            else:
                merged[key] = item
    return merged


def _int_bound(raw: Any, default: int) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else default


def _as_number(raw: Any) -> float | None:
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def _number_bound(node: Mapping[str, Any], inclusive: str, exclusive: str) -> float | None:
    for keyword in (inclusive, exclusive):
        bound = _as_number(node.get(keyword))
        if bound is not None:
            return bound
    return None


def _integer_bound(node: Mapping[str, Any], inclusive: str, exclusive: str, inward: int) -> int | None:
    """An inclusive integer bound; ``inward`` (+1 for a lower, -1 for an upper bound) is the direction
    in which an exclusive bound is tightened."""
    bound = _as_number(node.get(inclusive))
    if bound is not None:
        return math.ceil(bound) if inward > 0 else math.floor(bound)
    bound = _as_number(node.get(exclusive))
    if bound is not None:
        return math.floor(bound) + 1 if inward > 0 else math.ceil(bound) - 1
    return None


# --------------------------------------------------------------------------------------------------
# The default chat brain
# --------------------------------------------------------------------------------------------------


def mentioned_symbols(text: str, *, limit: int = _MAX_SYMBOLS) -> list[str]:
    """Ticker-like words in ``text`` (``AAPL``, ``$MSFT``, ``BRK.B``), in order, without duplicates.
    Common upper-case words are ignored unless written with a leading ``$``."""
    found: list[str] = []
    for match in _TICKER.finditer(text):
        symbol = match.group(2)
        if (match.group(1) or symbol not in _NOT_TICKERS) and symbol not in found:
            found.append(symbol)
        if len(found) >= limit:
            break
    return found


def _last_user_text(messages: Sequence[Message]) -> str:
    for message in reversed(messages):
        if message.role == "user":
            return message.text
    return ""


def _symbol_parameter(tool: ToolSpec) -> tuple[str, bool] | None:
    """The tool's symbol argument as ``(name, is_list)``, if it has one."""
    properties = tool.input_schema.get("properties")
    if not isinstance(properties, Mapping):
        return None
    for name in _SYMBOL_KEYS:
        if name in properties:
            return name, False
    for name in _SYMBOL_LIST_KEYS:
        if name in properties:
            return name, True
    return None


def _symbol_calls(request: LLMRequest, symbols: Sequence[str], seed: str) -> list[ToolCallScript]:
    calls: list[ToolCallScript] = []
    used = 0
    for tool in request.tools:
        if tool.effect != "read" or used >= _MAX_TOOLS_PER_SYMBOL:
            continue
        parameter = _symbol_parameter(tool)
        if parameter is None:
            continue
        used += 1
        name, is_list = parameter
        defaults = fill_schema(tool.input_schema, seed=f"{seed}|{tool.name}")
        base = defaults if isinstance(defaults, dict) else {}
        if is_list:
            calls.append((tool.name, {**base, name: list(symbols)}))
        else:
            calls.extend((tool.name, {**base, name: symbol}) for symbol in symbols)
    return calls


def _clip(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= _MAX_SUMMARY_VALUE_CHARS else text[: _MAX_SUMMARY_VALUE_CHARS - 1] + "…"


def _describe_result(content: str) -> str:
    try:
        value = json.loads(content)
    except ValueError:
        return _clip(content) or "no content"
    if isinstance(value, dict):
        scalars = [(key, item) for key, item in value.items() if item is None or isinstance(item, (str, int, float))]
        shown = ", ".join(f"{key} {_clip(item)}" for key, item in scalars[:_MAX_SUMMARY_FIELDS])
        nested = len(value) - len(scalars)
        if shown and nested:
            return f"{shown} (+{nested} nested fields)"
        return shown or f"{len(value)} fields"
    if isinstance(value, list):
        return f"{len(value)} items"
    return _clip(value)


def _summary_of_results(messages: Sequence[Message]) -> str:
    """A labelled bullet list of the tool results in the last message."""
    calls: dict[str, ToolCallPart] = {}
    if len(messages) >= 2 and messages[-2].role == "assistant":
        calls = {call.id: call for call in messages[-2].tool_calls}
    lines = [f"**{DEMO_LABEL}.** Here is what the tools returned:", ""]
    for part in messages[-1].parts:
        if not isinstance(part, ToolResultPart):
            continue
        call = calls.get(part.tool_call_id)
        subject = ""
        if call is not None:
            target = next((call.args[key] for key in (*_SYMBOL_KEYS, *_SYMBOL_LIST_KEYS) if key in call.args), None)
            subject = f" ({_clip(target)})" if target else ""
        status = "failed: " if part.is_error else ""
        lines.append(f"- **{part.name}**{subject}: {status}{_describe_result(part.content)}")
    lines += ["", "This is a canned summary of simulated data, not investment advice."]
    return "\n".join(lines)


def chat_reply(request: LLMRequest) -> DemoReply:
    """The default brain for unstructured requests.

    After a tool round it summarizes the results. Otherwise it calls the offered read tools that take a
    symbol for every ticker the user mentioned (unless tools are switched off), or explains itself.
    """
    messages = request.messages
    if messages and messages[-1].role == "tool":
        return DemoReply(text=_summary_of_results(messages))
    question = _last_user_text(messages)
    symbols = mentioned_symbols(question)
    if symbols and request.tools and request.tool_choice != "none":
        calls = _symbol_calls(request, symbols, _seed(request))
        if calls:
            return DemoReply(text=f"**{DEMO_LABEL}.** Looking up {', '.join(symbols)}.", tool_calls=calls)
    hint = "Mention a ticker such as AAPL and I will look it up with the platform's tools. " if request.tools else ""
    return DemoReply(
        text=f"**{DEMO_LABEL}.** {hint}Connect your own model in Settings → Model providers for real answers."
    )


def _seed(request: LLMRequest) -> str:
    return f"{request.response_schema_name}|{_last_user_text(request.messages)}"


def _answer(request: LLMRequest) -> DemoReply:
    names = [feature_tag(request.system)]
    if request.response_schema is not None:
        names.append(request.response_schema_name)
    for name in names:
        handler = _HANDLERS.get(name) if name else None
        if handler is None:
            continue
        try:
            reply = handler(request)
        except Exception as exc:
            logger.exception("demo handler %r failed", name)
            raise LLMError(LLMErrorKind.SERVER, "The demo provider could not answer this request.") from exc
        if reply is not None:
            return reply
    if request.response_schema is not None:
        return DemoReply(data=fill_schema(request.response_schema, seed=_seed(request)))
    return chat_reply(request)


# --------------------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------------------


def _chunks(text: str, size: int) -> list[str]:
    return [text[start : start + size] for start in range(0, len(text), size)]


def _prompt_chars(request: LLMRequest) -> int:
    total = len(request.system)
    for message in request.messages:
        for part in message.parts:
            if isinstance(part, (TextPart, ReasoningPart)):
                total += len(part.text)
            elif isinstance(part, ToolCallPart):
                total += len(part.name) + len(json.dumps(part.args, default=str))
            else:
                total += len(part.content)
    for tool in request.tools:
        total += len(tool.name) + len(tool.description) + len(json.dumps(tool.input_schema, default=str))
    return total


def _call_id(position: int, index: int, name: str) -> str:
    return "call_" + hashlib.sha256(f"{position}:{index}:{name}".encode()).hexdigest()[:12]


def _turn_events(
    *,
    text: str,
    reasoning: str,
    tool_calls: Sequence[ToolCallScript],
    stop: StopReason | None,
    usage: Usage | None,
    prompt_chars: int,
    position: int,
) -> list[StreamEvent]:
    """The unified events of one scripted assistant turn: reasoning, text, tool calls, usage, stop."""
    events = [StreamEvent(type="reasoning", text=piece) for piece in _chunks(reasoning, _TEXT_CHUNK_CHARS)]
    events += [StreamEvent(type="text", text=piece) for piece in _chunks(text, _TEXT_CHUNK_CHARS)]
    output_chars = len(text) + len(reasoning)
    for index, call in enumerate(tool_calls):
        if isinstance(call, ToolCallPart):
            call_id, name, args, error = call.id, call.name, dict(call.args), call.args_error
        else:
            name, args, error = call[0], dict(call[1]), None
            call_id = _call_id(position, index, name)
        encoded = json.dumps(args, ensure_ascii=False, default=str)
        output_chars += len(name) + len(encoded)
        events.append(StreamEvent(type="tool_start", index=index, id=call_id, name=name))
        events += [
            StreamEvent(type="tool_delta", index=index, text=piece) for piece in _chunks(encoded, _ARGS_CHUNK_CHARS)
        ]
        events.append(
            StreamEvent(type="tool_end", index=index, id=call_id, name=name, args=None if error else args, error=error)
        )
    reason = stop or (StopReason.TOOL_USE if tool_calls else StopReason.END)
    events.append(StreamEvent(type="usage", usage=usage or estimate_usage(prompt_chars, output_chars)))
    events.append(StreamEvent(type="stop", reason=reason, raw_reason=reason.value))
    return events


@dataclass(slots=True)
class FoldedTurn:
    """An assistant turn folded from its stream events."""

    parts: list[Part] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: StopReason = StopReason.END
    raw_reason: str = ""


def fold_events(events: Iterable[StreamEvent]) -> FoldedTurn:
    """Fold unified stream events into message parts (reasoning, then text, then tool calls in order)."""
    turn = FoldedTurn()
    text: list[str] = []
    reasoning: list[str] = []
    calls: list[Part] = []
    for event in events:
        if event.type == "text":
            text.append(event.text)
        elif event.type == "reasoning":
            reasoning.append(event.text)
        elif event.type == "tool_end":
            calls.append(ToolCallPart(id=event.id, name=event.name, args=event.args or {}, args_error=event.error))
        elif event.type == "usage" and event.usage is not None:
            turn.usage = event.usage
        elif event.type == "stop":
            turn.stop_reason = event.reason or StopReason.END
            turn.raw_reason = event.raw_reason
    if reasoning:
        turn.parts.append(ReasoningPart("".join(reasoning)))
    if text:
        turn.parts.append(TextPart("".join(text)))
    turn.parts.extend(calls)
    return turn


# --------------------------------------------------------------------------------------------------
# Clients
# --------------------------------------------------------------------------------------------------


class _LocalClient:
    """Shared ``LLMClient`` surface of the in-process clients."""

    endpoint: EndpointConfig

    def _prepare(self, request: LLMRequest) -> tuple[list[StreamEvent], float, float]:
        """The events of the answer, a delay before the first one and a delay between events."""
        raise NotImplementedError

    async def _emit(self, request: LLMRequest) -> AsyncIterator[StreamEvent]:
        events, initial_delay, chunk_delay = self._prepare(request)
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        for event in events:
            # Yield to the event loop between chunks so consumers see a real stream.
            await asyncio.sleep(chunk_delay if event.type in ("text", "reasoning", "tool_delta") else 0)
            yield event

    def stream(self, request: LLMRequest) -> AsyncIterator[StreamEvent]:
        return self._emit(request)

    async def complete(self, request: LLMRequest, *, on_event: EventSink | None = None) -> LLMResult:
        started = time.monotonic()
        seen: list[StreamEvent] = []
        async for event in self._emit(request):
            seen.append(event)
            if on_event is not None:
                outcome = on_event(event)
                if inspect.isawaitable(outcome):
                    await outcome
        turn = fold_events(seen)
        return LLMResult(
            message=Message(role="assistant", parts=turn.parts),
            stop_reason=turn.stop_reason,
            raw_reason=turn.raw_reason,
            usage=turn.usage,
            model=self.endpoint.model or DEMO_MODEL,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def list_models(self) -> list[str]:
        return [self.endpoint.model or DEMO_MODEL]

    def unfinished_usage(self) -> Usage:
        return Usage()  # answers are computed in this process, nobody charges for them


_DEMO_CAPABILITIES = Capabilities(
    stream_usage="implicit",
    tools=True,
    tool_choice_modes=frozenset({"auto", "none", "required"}),
    json_schema=True,
    json_schema_strict=False,
    json_object=False,
    sampling_params=False,
    reasoning_output="none",
    reasoning_replay="none",
)


class DemoClient(_LocalClient):
    """The built-in provider. ``endpoint.params["demo_chunk_delay_ms"]`` (0 to 200, default 0) paces the
    stream for a live audience; tests leave it unset."""

    def __init__(self, endpoint: EndpointConfig) -> None:
        self.endpoint = endpoint
        delay = endpoint.params.get("demo_chunk_delay_ms", 0)
        valid = isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay > 0
        self._chunk_delay = min(float(delay), _MAX_CHUNK_DELAY_MS) / 1000 if valid else 0.0

    @property
    def capabilities(self) -> Capabilities:
        return _DEMO_CAPABILITIES

    def learned_capabilities(self) -> dict[str, Any]:
        return {}

    def _prepare(self, request: LLMRequest) -> tuple[list[StreamEvent], float, float]:
        reply = _answer(request)
        events = _turn_events(
            text=reply.output_text,
            reasoning=reply.reasoning,
            tool_calls=reply.tool_calls,
            stop=reply.stop,
            usage=None,
            prompt_chars=_prompt_chars(request),
            position=len(request.messages),
        )
        return events, 0.0, self._chunk_delay


def create_client(endpoint: EndpointConfig) -> DemoClient:
    """Factory hook used by :class:`app.llm.factory.LLMFactory` for ``protocol = "demo"``."""
    return DemoClient(endpoint)


@dataclass(frozen=True, slots=True)
class ScriptStep:
    """One scripted assistant turn.

    ``error`` is raised instead of answering. ``when`` (a regular expression searched in the latest
    user text or tool results) makes the step conditional. ``learned`` are capability flags the client
    "learns" while playing the step and ``degraded`` the parameter names it reports as dropped, which
    simulates the wire clients' parameter degradation. ``delay_s`` postpones the first event.
    """

    text: str = ""
    tool_calls: Sequence[ToolCallScript] = ()
    stop: StopReason | None = None
    reasoning: str = ""
    usage: Usage | None = None
    error: LLMError | None = None
    when: str | None = None
    delay_s: float = 0.0
    degraded: Sequence[str] = ()
    learned: Mapping[str, Any] = field(default_factory=dict)


ScriptItem = ScriptStep | str | Callable[[LLMRequest], ScriptStep | str]

_SCRIPTED_ENDPOINT = EndpointConfig(protocol=PROTOCOL_DEMO, base_url="", api_key="", model="scripted", key="scripted")


def _latest_input(request: LLMRequest) -> str:
    if not request.messages:
        return ""
    last = request.messages[-1]
    if last.role == "tool":
        return "\n".join(part.content for part in last.parts if isinstance(part, ToolResultPart))
    return last.text


class ScriptedClient(_LocalClient):
    """An ``LLMClient`` that plays ``steps``: for each call the first unused step whose ``when`` matches
    (steps without ``when`` always match). A plain string is a text step; a callable builds its step
    from the request. Every request is recorded in :attr:`requests`; running out of steps raises
    ``LLMError(protocol)``."""

    def __init__(
        self,
        steps: Iterable[ScriptItem],
        *,
        endpoint: EndpointConfig | None = None,
        capabilities: Capabilities | None = None,
    ) -> None:
        self.endpoint = endpoint or _SCRIPTED_ENDPOINT
        self._steps: list[ScriptItem | None] = list(steps)
        self._base_capabilities = capabilities or _DEMO_CAPABILITIES
        self._learned: dict[str, Any] = {}
        self._last_degraded: list[str] = []
        self.requests: list[LLMRequest] = []

    @property
    def capabilities(self) -> Capabilities:
        return self._base_capabilities.replace(**self._learned) if self._learned else self._base_capabilities

    def learned_capabilities(self) -> dict[str, Any]:
        return dict(self._learned)

    @property
    def remaining(self) -> int:
        """Steps not played yet."""
        return sum(1 for step in self._steps if step is not None)

    def _next_step(self, request: LLMRequest) -> ScriptStep:
        latest = _latest_input(request)
        for position, item in enumerate(self._steps):
            if item is None:
                continue
            if isinstance(item, ScriptStep) and item.when is not None and not re.search(item.when, latest):
                continue
            self._steps[position] = None
            resolved = item(request) if callable(item) else item
            return ScriptStep(text=resolved) if isinstance(resolved, str) else resolved
        raise LLMError(LLMErrorKind.PROTOCOL, "The scripted client has no step left for this request.")

    def _prepare(self, request: LLMRequest) -> tuple[list[StreamEvent], float, float]:
        self.requests.append(dataclasses.replace(request, messages=list(request.messages)))
        position = len(self.requests) - 1
        step = self._next_step(request)
        self._last_degraded = list(step.degraded)
        if step.error is not None:
            raise step.error
        self._learned.update(clean_flags(step.learned))
        events = _turn_events(
            text=step.text,
            reasoning=step.reasoning,
            tool_calls=step.tool_calls,
            stop=step.stop,
            usage=step.usage,
            prompt_chars=_prompt_chars(request),
            position=position,
        )
        return events, step.delay_s, 0.0

    async def complete(self, request: LLMRequest, *, on_event: EventSink | None = None) -> LLMResult:
        result = await super().complete(request, on_event=on_event)
        result.degraded = list(self._last_degraded)
        return result
