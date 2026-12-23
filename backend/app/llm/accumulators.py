"""Stream accumulators: provider chunks (plain dicts) in, unified :class:`StreamEvent` sequences out.

Both accumulators are pure and tolerant of the deviations third-party servers show
(``docs/research/04-llm-api-compatibility.md`` §2.4, §5.6, §6.3). They guarantee the event invariants of
:mod:`app.llm.types`: every ``tool_start`` has a ``tool_end``; :meth:`finish` ends with at most one ``usage``
followed by exactly one ``stop``. Besides the events they collect the provider-native assistant turn
for verbatim replay.

A stream that ended without a usable terminal signal is reported as ``StopReason.ERROR``; the wire
clients turn that into an :class:`~app.llm.types.LLMError`.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.llm.parsing import ThinkTagFilter, ToolArgsError, normalize_tool_args
from app.llm.types import StopReason, StreamEvent, Usage

__all__ = [
    "MAX_TOKEN_COUNT",
    "RAW_REASON_MISSING",
    "RAW_REASON_TRUNCATED",
    "AnthropicStreamAccumulator",
    "OpenAIStreamAccumulator",
    "ProviderStreamError",
    "estimate_usage",
    "map_anthropic_stop",
    "map_openai_finish",
    "usage_from_anthropic",
    "usage_from_openai",
]

RAW_REASON_MISSING = "missing"
RAW_REASON_TRUNCATED = "truncated_stream"

#: The most tokens counted of one kind in one request; a server that reports more is mistaken. The four kinds together
#: stay within 32 bits, so that the ledger can store and add them.
MAX_TOKEN_COUNT = 500_000_000

_TRUNCATED_ARGUMENTS = "truncated tool arguments"
_NAMELESS_CALL = "tool call without a name"
_CHARS_PER_TOKEN = 4

_OPENAI_FINISH: dict[str, StopReason] = {
    "stop": StopReason.END,
    "eos": StopReason.END,
    "eos_token": StopReason.END,
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "length": StopReason.MAX_TOKENS,
    "max_tokens": StopReason.MAX_TOKENS,
    "model_length": StopReason.MAX_TOKENS,
    "tool_calls": StopReason.TOOL_USE,
    "function_call": StopReason.TOOL_USE,
    "tool_use": StopReason.TOOL_USE,
    "content_filter": StopReason.REFUSAL,
    "sensitive": StopReason.REFUSAL,
    "safety": StopReason.REFUSAL,
    "refusal": StopReason.REFUSAL,
    "error": StopReason.ERROR,
    "network_error": StopReason.ERROR,
    "model_context_window_exceeded": StopReason.ERROR,
}

_ANTHROPIC_STOP: dict[str, StopReason] = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "model_context_window_exceeded": StopReason.MAX_TOKENS,
    "pause_turn": StopReason.PAUSE,
    "refusal": StopReason.REFUSAL,
}


class ProviderStreamError(Exception):
    """An error object delivered inside a stream or inside an HTTP 200 body. ``body`` is the parsed
    object that carries it (classified by :func:`app.llm.errors.error_from_body`)."""

    def __init__(self, body: Any) -> None:
        super().__init__("the provider reported an error inside the response")
        self.body = body


def map_openai_finish(raw: str | None) -> StopReason:
    """Unified stop reason for a ``finish_reason`` (case-insensitive; unknown values mean ``end``)."""
    return _OPENAI_FINISH.get((raw or "").strip().lower(), StopReason.END)


def map_anthropic_stop(raw: str | None) -> StopReason:
    """Unified stop reason for a ``stop_reason`` (unknown values mean ``end``)."""
    return _ANTHROPIC_STOP.get((raw or "").strip().lower(), StopReason.END)


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if not math.isfinite(value) or value < 0:
        return 0
    return min(int(value), MAX_TOKEN_COUNT)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def usage_from_openai(raw: Any) -> Usage | None:
    """Normalize an OpenAI-protocol usage object; ``None`` when it carries no token counts.

    ``prompt_tokens`` includes cached tokens there, so cache reads and writes are subtracted.
    """
    usage = _mapping(raw)
    prompt = _count(usage.get("prompt_tokens")) or _count(usage.get("input_tokens"))
    completion = _count(usage.get("completion_tokens")) or _count(usage.get("output_tokens"))
    if not prompt and not completion:
        return None
    prompt_details = _mapping(usage.get("prompt_tokens_details"))
    completion_details = _mapping(usage.get("completion_tokens_details"))
    cached = _count(prompt_details.get("cached_tokens")) or _count(usage.get("prompt_cache_hit_tokens"))
    written = _count(prompt_details.get("cache_write_tokens"))
    return Usage(
        input_tokens=max(0, prompt - cached - written),
        output_tokens=completion,
        cache_read_tokens=cached,
        cache_write_tokens=written,
        reasoning_tokens=_count(completion_details.get("reasoning_tokens")),
    )


def _anthropic_counts(usage: Mapping[str, Any]) -> tuple[int, int, int, int, int]:
    details = _mapping(usage.get("output_tokens_details"))
    return (
        _count(usage.get("input_tokens")),
        _count(usage.get("output_tokens")),
        _count(usage.get("cache_read_input_tokens")),
        _count(usage.get("cache_creation_input_tokens")),
        _count(details.get("thinking_tokens")),
    )


def usage_from_anthropic(raw: Any) -> Usage | None:
    """Normalize an Anthropic-protocol usage object; ``None`` when it carries no token counts.

    ``input_tokens`` already excludes cache reads and writes. When a server-side fallback ran, the
    top-level numbers cover only the serving attempt, so the per-attempt ``iterations`` are summed.
    """
    usage = _mapping(raw)
    counts = _anthropic_counts(usage)
    iterations = [entry for entry in usage.get("iterations") or [] if isinstance(entry, Mapping)]
    if any(entry.get("type") == "fallback_message" for entry in iterations):
        per_attempt = [_anthropic_counts(entry) for entry in iterations]
        counts = (
            _count(sum(c[0] for c in per_attempt)),
            _count(sum(c[1] for c in per_attempt)),
            _count(sum(c[2] for c in per_attempt)),
            _count(sum(c[3] for c in per_attempt)),
            _count(sum(c[4] for c in per_attempt)),
        )
    if not any(counts[:4]):
        return None
    return Usage(
        input_tokens=counts[0],
        output_tokens=counts[1],
        cache_read_tokens=counts[2],
        cache_write_tokens=counts[3],
        reasoning_tokens=counts[4],
    )


def estimate_usage(prompt_chars: int, output_chars: int) -> Usage:
    """Usage estimated as characters / 4 for an endpoint that reported none."""
    return Usage(
        input_tokens=math.ceil(max(0, prompt_chars) / _CHARS_PER_TOKEN),
        output_tokens=math.ceil(max(0, output_chars) / _CHARS_PER_TOKEN),
        estimated=True,
    )


def _joined_text(value: Any) -> str:
    """Text of a content value that is a string or a list of ``{"type": "text"}`` parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            str(part.get("text", "")) for part in value if isinstance(part, Mapping) and part.get("type") == "text"
        )
    return ""


def _text_events(think: ThinkTagFilter | None, text: str) -> list[StreamEvent]:
    """Visible text as events; with a filter, leading think tags become reasoning events."""
    if not text:
        return []
    if think is None:
        return [StreamEvent("text", text=text)]
    return [StreamEvent(kind, text=segment) for kind, segment in think.feed(text)]


@dataclass(slots=True)
class _OpenAICall:
    index: int
    id: str = ""
    #: The id as the server sent it, to recognise later deltas of the call.
    given_id: str = ""
    name: str = ""
    arguments: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    started: bool = False
    args: dict[str, Any] | None = None
    error: str | None = None


class OpenAIStreamAccumulator:
    """Folds Chat Completions chunks into unified events.

    Tolerated: missing tool-call index or id, every call sent with index 0, whole or object-valued
    arguments, reasoning in ``reasoning_content`` / ``reasoning`` / typed content parts / leading think
    tags, content as string, list or null, usage on a content chunk, on a final chunk without choices
    or under ``x_groq``, missing or unusual finish reasons, error objects at the top level or on the
    choice.
    """

    def __init__(self, *, think_tags: bool = True, prompt_chars: int = 0) -> None:
        self._think = ThinkTagFilter() if think_tags else None
        self._prompt_chars = prompt_chars
        self._calls: dict[int, _OpenAICall] = {}
        self._content = ""
        self._reasoning: dict[str, str] = {}
        self._finish: str | None = None
        self._usage: Usage | None = None
        self._finished = False
        #: Chunks (or completion bodies) fed so far; zero after a "stream" means a non-SSE body.
        self.received = 0
        self.model = ""
        self.refusal = ""
        self.saw_output = False

    # ------------------------------------------------------------------ feeding

    def feed(self, chunk: Mapping[str, Any]) -> list[StreamEvent]:
        """Events for one stream chunk. Raises :class:`ProviderStreamError` for an error object."""
        self.received += 1
        if chunk.get("error") and isinstance(chunk["error"], (Mapping, str)):
            raise ProviderStreamError(dict(chunk))
        usage = usage_from_openai(chunk.get("usage"))
        if usage is None and self._usage is None:
            usage = usage_from_openai(_mapping(chunk.get("x_groq")).get("usage"))
        if usage is not None:
            self._usage = usage
        if isinstance(chunk.get("model"), str) and not self.model:
            self.model = chunk["model"]
        events: list[StreamEvent] = []
        choices = chunk.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            if not isinstance(choice, Mapping) or choice.get("index", 0) not in (0, None):
                continue
            if choice.get("error") and isinstance(choice["error"], (Mapping, str)):
                raise ProviderStreamError({"error": choice["error"]})
            delta = _mapping(choice.get("delta")) or _mapping(choice.get("message"))
            events.extend(self._delta_events(delta))
            finish = choice.get("finish_reason")
            if isinstance(finish, str) and finish:
                self._finish = finish
        if events:
            self.saw_output = True
        return events

    def feed_body(self, body: Mapping[str, Any]) -> list[StreamEvent]:
        """Events for a complete (non-streamed) response body."""
        choices = body.get("choices")
        if not (isinstance(choices, list) and choices) and (body.get("error") or body.get("type") == "error"):
            raise ProviderStreamError(dict(body))
        chunk = {key: body[key] for key in ("model", "usage", "x_groq", "error") if key in body}
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], Mapping) else None
        if first is not None:
            message = dict(_mapping(first.get("message")) or _mapping(first.get("delta")))
            calls = message.get("tool_calls")
            if isinstance(calls, list):
                message["tool_calls"] = [
                    {"index": position, **call} if isinstance(call, Mapping) and "index" not in call else call
                    for position, call in enumerate(calls)
                ]
            chunk["choices"] = [{**first, "index": 0, "delta": message}]
        return self.feed(chunk)

    def _delta_events(self, delta: Mapping[str, Any]) -> list[StreamEvent]:
        events: list[StreamEvent] = []
        for key in ("reasoning_content", "reasoning"):
            value = delta.get(key)
            if isinstance(value, str) and value:
                self._reasoning[key] = self._reasoning.get(key, "") + value
                events.append(StreamEvent("reasoning", text=value))
                break
        content = delta.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") in ("thinking", "reasoning"):
                    thought = _joined_text(part.get("thinking")) or _joined_text(part.get("text"))
                    if thought:
                        events.append(StreamEvent("reasoning", text=thought))
            content = _joined_text(content)
        if isinstance(content, str) and content:
            self._content += content
            events.extend(_text_events(self._think, content))
        refusal = delta.get("refusal")
        if isinstance(refusal, str):
            self.refusal += refusal
        calls = delta.get("tool_calls")
        for call in calls if isinstance(calls, list) else []:
            if isinstance(call, Mapping):
                events.extend(self._tool_delta(call))
        return events

    def _slot(self, call: Mapping[str, Any], function: Mapping[str, Any]) -> _OpenAICall:
        """The call a delta belongs to. Without an index, a new id or a name starts a new call; an index
        whose call already carries a different id is a server that numbers every call 0."""
        index = call.get("index")
        new_id = call.get("id") if isinstance(call.get("id"), str) else ""
        last = max(self._calls) if self._calls else None
        if isinstance(index, int) and not isinstance(index, bool):
            existing = self._calls.get(index)
            if existing is not None and new_id and existing.given_id and new_id != existing.given_id:
                index = (last if last is not None else -1) + 1
        elif last is None:
            index = 0
        else:
            current = self._calls[last]
            starts_new = bool(new_id and new_id != current.given_id) or bool(function.get("name") and not new_id)
            index = last + 1 if starts_new else last
        slot = self._calls.get(index)
        if slot is None:
            slot = self._calls[index] = _OpenAICall(index=index)
        return slot

    def _tool_delta(self, call: Mapping[str, Any]) -> list[StreamEvent]:
        function = _mapping(call.get("function"))
        slot = self._slot(call, function)
        events: list[StreamEvent] = []
        if isinstance(call.get("id"), str) and call["id"] and not slot.started:
            slot.id = slot.given_id = call["id"]
        for key, value in call.items():
            if key not in ("index", "id", "type", "function") and value is not None:
                slot.extra.setdefault(key, value)
        name = function.get("name")
        if isinstance(name, str) and name and not slot.name:
            slot.name = name
            events.append(self._start(slot))
        fragment = function.get("arguments")
        if isinstance(fragment, Mapping):
            fragment = json.dumps(fragment, separators=(",", ":"))
        elif isinstance(fragment, (bytes, bytearray)):
            fragment = bytes(fragment).decode("utf-8", "replace")
        if isinstance(fragment, str) and fragment:
            slot.arguments += fragment
            events.append(StreamEvent("tool_delta", index=slot.index, id=slot.id, text=fragment))
        return events

    def _start(self, slot: _OpenAICall) -> StreamEvent:
        slot.started = True
        if not slot.id:
            slot.id = f"call_{slot.index}"
        while any(other.id == slot.id for other in self._calls.values() if other is not slot):
            slot.id = f"{slot.id}_{slot.index}"  # results are matched to calls by id
        return StreamEvent("tool_start", index=slot.index, id=slot.id, name=slot.name)

    # ------------------------------------------------------------------ finishing

    def finish(self) -> list[StreamEvent]:
        """Close the turn: pending think-tag text, ``tool_end`` per call, ``usage``, ``stop``."""
        if self._finished:
            raise RuntimeError("finish() was already called")
        self._finished = True
        events: list[StreamEvent] = []
        if self._think is not None:
            flushed = [StreamEvent(kind, text=text) for kind, text in self._think.flush()]
            self.saw_output = self.saw_output or bool(flushed)
            events.extend(flushed)
        raw = self._finish
        reason = map_openai_finish(raw)
        calls = [self._calls[index] for index in sorted(self._calls)]
        for slot in calls:
            if not slot.started:
                events.append(self._start(slot))
            try:
                slot.args = normalize_tool_args(slot.arguments)
            except ToolArgsError as exc:
                slot.error = _TRUNCATED_ARGUMENTS if reason is StopReason.MAX_TOKENS else str(exc)
            if not slot.name:
                slot.args, slot.error = None, _NAMELESS_CALL
            events.append(
                StreamEvent("tool_end", index=slot.index, id=slot.id, name=slot.name, args=slot.args, error=slot.error)
            )
        if raw is None:
            reason = StopReason.END if self.saw_output or calls else StopReason.ERROR
        if reason in (StopReason.END, StopReason.TOOL_USE):
            if calls:
                reason = StopReason.TOOL_USE
            elif self.refusal:
                reason = StopReason.REFUSAL
            else:
                reason = StopReason.END
        output_chars = len(self._content) + sum(len(text) for text in self._reasoning.values())
        output_chars += sum(len(slot.arguments) + len(slot.name) for slot in calls)
        usage = self.reported_usage() or estimate_usage(self._prompt_chars, output_chars)
        events.append(StreamEvent("usage", usage=usage))
        events.append(StreamEvent("stop", reason=reason, raw_reason=raw or RAW_REASON_MISSING))
        return events

    def reported_usage(self) -> Usage | None:
        return self._usage

    def native_message(self) -> dict[str, Any]:
        """The assistant message as the endpoint should see it again (content with any think tags,
        reasoning fields under the names they arrived in, tool calls with provider extras)."""
        message: dict[str, Any] = {"role": "assistant", "content": self._content or None}
        message.update(self._reasoning)
        if self.refusal:
            message["refusal"] = self.refusal
        calls = [self._calls[index] for index in sorted(self._calls) if self._calls[index].name]
        if calls:
            message["tool_calls"] = [
                {
                    **copy.deepcopy(slot.extra),
                    "id": slot.id,
                    "type": "function",
                    "function": {
                        "name": slot.name,
                        "arguments": json.dumps(slot.args or {}, separators=(",", ":"), ensure_ascii=False)
                        if slot.error or not slot.arguments.strip()
                        else slot.arguments,
                    },
                }
                for slot in calls
            ]
        elif message["content"] is None:
            message["content"] = ""
        return message


class AnthropicStreamAccumulator:
    """Folds raw Messages stream events into unified events and a replayable content block list.

    Unknown event, block and delta types are kept or ignored without failing; usage may be missing from
    ``message_delta``; ``message_stop`` may be missing when a stop reason was seen. A stream without
    either is reported as ``StopReason.ERROR`` with raw reason ``truncated_stream``.
    """

    def __init__(self, *, think_tags: bool = False, prompt_chars: int = 0) -> None:
        self._think = ThinkTagFilter() if think_tags else None
        self._prompt_chars = prompt_chars
        self._content: list[dict[str, Any]] = []
        self._json: dict[int, str] = {}
        self._open_tools: set[int] = set()
        self._usage: dict[str, Any] = {}
        self._stop: str | None = None
        self._started = False
        self._done = False
        self._finished = False
        #: Stream events (or message bodies) fed so far; zero after a "stream" means a non-SSE body.
        self.received = 0
        self.model = ""
        self.stop_details: dict[str, Any] | None = None
        self.saw_output = False

    # ------------------------------------------------------------------ feeding

    def feed(self, event: Mapping[str, Any]) -> list[StreamEvent]:
        """Events for one raw stream event. Raises :class:`ProviderStreamError` for ``error`` events."""
        self.received += 1
        kind = event.get("type")
        out: list[StreamEvent] = []
        if kind == "message_start":
            self._started = True
            message = _mapping(event.get("message"))
            if isinstance(message.get("model"), str):
                self.model = message["model"]
            self._merge_usage(message.get("usage"))
        elif kind == "content_block_start":
            out = self._block_start(event)
        elif kind == "content_block_delta":
            out = self._block_delta(event)
        elif kind == "content_block_stop":
            index = self._index(event)
            if index in self._open_tools:
                out = [self._tool_end(index, truncated=False)]
        elif kind == "message_delta":
            delta = _mapping(event.get("delta"))
            if isinstance(delta.get("stop_reason"), str) and delta["stop_reason"]:
                self._stop = delta["stop_reason"]
            if isinstance(delta.get("stop_details"), Mapping):
                self.stop_details = dict(delta["stop_details"])
            self._merge_usage(event.get("usage"))
        elif kind == "message_stop":
            self._done = True
        elif kind == "error":
            raise ProviderStreamError(dict(event))
        if out:
            self.saw_output = True
        return out

    def feed_body(self, body: Mapping[str, Any]) -> list[StreamEvent]:
        """Events for a complete (non-streamed) message body."""
        if body.get("type") == "error" or (body.get("error") and "content" not in body):
            raise ProviderStreamError(dict(body))
        content = body.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list) and not body.get("stop_reason"):
            self.received += 1
            return []
        out = self.feed({"type": "message_start", "message": {"model": body.get("model"), "usage": body.get("usage")}})
        for index, block in enumerate(content if isinstance(content, list) else []):
            if isinstance(block, Mapping):
                out += self.feed({"type": "content_block_start", "index": index, "content_block": block})
                out += self.feed({"type": "content_block_stop", "index": index})
        delta = {"stop_reason": body.get("stop_reason"), "stop_details": body.get("stop_details")}
        out += self.feed({"type": "message_delta", "delta": delta})
        out += self.feed({"type": "message_stop"})
        return out

    def _merge_usage(self, usage: Any) -> None:
        self._usage.update({key: value for key, value in _mapping(usage).items() if value is not None})

    def _index(self, event: Mapping[str, Any]) -> int:
        index = event.get("index")
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
            return index
        return max(0, len(self._content) - 1)

    def _block(self, index: int) -> dict[str, Any]:
        while len(self._content) <= index:
            self._content.append({})
        return self._content[index]

    def _block_start(self, event: Mapping[str, Any]) -> list[StreamEvent]:
        index = event.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            index = len(self._content)
        block = copy.deepcopy(dict(_mapping(event.get("content_block"))))
        self._block(index)
        self._content[index] = block
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            return _text_events(self._think, block["text"])
        if kind == "thinking" and isinstance(block.get("thinking"), str) and block["thinking"]:
            return [StreamEvent("reasoning", text=block["thinking"])]
        if kind == "tool_use":
            self._json[index] = ""
            self._open_tools.add(index)
            return [
                StreamEvent("tool_start", index=index, id=str(block.get("id") or ""), name=str(block.get("name") or ""))
            ]
        return []

    def _block_delta(self, event: Mapping[str, Any]) -> list[StreamEvent]:
        index = self._index(event)
        block = self._block(index)
        delta = _mapping(event.get("delta"))
        kind = delta.get("type")
        if kind == "text_delta" and isinstance(delta.get("text"), str):
            block.setdefault("type", "text")
            block["text"] = str(block.get("text") or "") + delta["text"]
            return _text_events(self._think, delta["text"])
        if kind == "thinking_delta" and isinstance(delta.get("thinking"), str):
            block["thinking"] = str(block.get("thinking") or "") + delta["thinking"]
            return [StreamEvent("reasoning", text=delta["thinking"])] if delta["thinking"] else []
        if kind == "signature_delta" and isinstance(delta.get("signature"), str):
            block["signature"] = str(block.get("signature") or "") + delta["signature"]
        elif kind == "citations_delta" and delta.get("citation") is not None:
            citations = block.get("citations")
            block["citations"] = [*(citations if isinstance(citations, list) else []), delta["citation"]]
        elif kind == "input_json_delta" and isinstance(delta.get("partial_json"), str):
            self._json[index] = self._json.get(index, "") + delta["partial_json"]
            if index in self._open_tools and delta["partial_json"]:
                return [
                    StreamEvent("tool_delta", index=index, id=str(block.get("id") or ""), text=delta["partial_json"])
                ]
        return []

    def _tool_end(self, index: int, *, truncated: bool) -> StreamEvent:
        self._open_tools.discard(index)
        block = self._block(index)
        raw = self._json.get(index, "")
        args: dict[str, Any] | None = None
        error: str | None = None
        try:
            args = normalize_tool_args(raw if raw.strip() else block.get("input"))
        except ToolArgsError as exc:
            error = _TRUNCATED_ARGUMENTS if truncated else str(exc)
        block["input"] = args if args is not None else {}
        return StreamEvent(
            "tool_end",
            index=index,
            id=str(block.get("id") or ""),
            name=str(block.get("name") or ""),
            args=args,
            error=error,
        )

    # ------------------------------------------------------------------ finishing

    def finish(self) -> list[StreamEvent]:
        """Close the turn: pending think-tag text, ``tool_end`` for unclosed calls, ``usage``, ``stop``."""
        if self._finished:
            raise RuntimeError("finish() was already called")
        self._finished = True
        events: list[StreamEvent] = []
        if self._think is not None:
            events.extend(StreamEvent(kind, text=text) for kind, text in self._think.flush())
        events.extend(self._tool_end(index, truncated=True) for index in sorted(self._open_tools))
        self.saw_output = self.saw_output or bool(events)
        blocks = self.native_content()
        void = self.void_tool_calls
        has_tools = any(block.get("type") == "tool_use" and block.get("id") not in void for block in blocks)
        if not self._started or not (self._done or self._stop):
            reason, raw = StopReason.ERROR, RAW_REASON_TRUNCATED
        elif self._stop is None and not blocks:
            reason, raw = StopReason.ERROR, RAW_REASON_MISSING
        else:
            reason, raw = map_anthropic_stop(self._stop), self._stop or RAW_REASON_MISSING
            if reason in (StopReason.END, StopReason.TOOL_USE):
                reason = StopReason.TOOL_USE if has_tools else StopReason.END
        output_chars = sum(len(json.dumps(block, ensure_ascii=False, default=str)) for block in blocks)
        usage = self.reported_usage() or estimate_usage(self._prompt_chars, output_chars)
        events.append(StreamEvent("usage", usage=usage))
        events.append(StreamEvent("stop", reason=reason, raw_reason=raw))
        return events

    def reported_usage(self) -> Usage | None:
        return usage_from_anthropic(self._usage)

    def native_content(self) -> list[dict[str, Any]]:
        """The content blocks exactly as received (thinking and unknown blocks included)."""
        return [copy.deepcopy(block) for block in self._content if block]

    @property
    def void_tool_calls(self) -> frozenset[str]:
        """Ids of the tool calls a refused model made before another one took over the turn. They may not
        be sent back (see ``sanitize_fallback_turn``), so they must not be executed either."""
        kinds = [block.get("type") for block in self._content]
        last = max((index for index, kind in enumerate(kinds) if kind == "fallback"), default=0)
        return frozenset(
            str(block.get("id") or "") for block in self._content[:last] if block.get("type") == "tool_use"
        )

    @property
    def fallback_model(self) -> str:
        """The model that served the turn after a server-side refusal fallback, else ``""``.

        Signalled by a ``fallback`` content block or, on later turns routed straight to the fallback
        model, by a ``fallback_message`` entry in ``usage.iterations``.
        """
        for block in reversed(self._content):
            if block.get("type") == "fallback":
                target = _mapping(block.get("to")).get("model")
                return target if isinstance(target, str) and target else self.model
        iterations = self._usage.get("iterations")
        for entry in iterations if isinstance(iterations, list) else []:
            if isinstance(entry, Mapping) and entry.get("type") == "fallback_message":
                return self.model
        return ""
