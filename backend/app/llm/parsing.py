"""Tolerant parsing of model output: leading think tags, strict JSON, tool-call arguments.

Everything here is pure and provider-neutral. The rules follow ``docs/research/04-llm-api-compatibility.md``
§5.6: reasoning is separated from the visible answer only when it *leads* the answer, JSON is parsed
strictly (``NaN`` / ``Infinity`` are rejected) and never repaired by guessing missing closers, and tool
arguments are normalized to a JSON object or reported as an argument error.
"""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar, Literal

__all__ = [
    "JSONExtractError",
    "ThinkTagFilter",
    "ToolArgsError",
    "extract_json",
    "loads_strict",
    "normalize_tool_args",
    "split_think",
]

_TAGS = ("think", "thinking", "thought", "reasoning")
_TAG_ALTERNATION = "|".join(_TAGS)
_LEADING_BLOCK = re.compile(rf"\s*<({_TAG_ALTERNATION})>(.*?)</\1>\s*", re.S | re.I)
_LEADING_OPEN = re.compile(rf"\s*<({_TAG_ALTERNATION})>", re.I)
_ORPHAN_CLOSE = re.compile(rf"^(.*?)</({_TAG_ALTERNATION})>\s*", re.S | re.I)
_FENCE = re.compile(r"```[a-zA-Z0-9_-]*[ \t]*\r?\n(.*?)```", re.S)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_NOT_SPACE = re.compile(r"\S")
_BYTE_ORDER_MARK = "\ufeff"
_MAX_ARGUMENT_DEPTH = 100

SegmentKind = Literal["text", "reasoning"]


class JSONExtractError(ValueError):
    """No JSON object or array could be read from the model output."""


class ToolArgsError(ValueError):
    """Tool-call arguments are not a JSON object."""


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite JSON constant {name!r} is not allowed")


def loads_strict(text: str) -> Any:
    """``json.loads`` that rejects ``NaN`` and ``Infinity`` (Python accepts them by default). Every failure
    is a ``ValueError``, nesting beyond the interpreter's limit included."""
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except RecursionError:
        raise ValueError("the JSON is nested too deeply") from None


def split_think(text: str, *, implicit_open: bool = False) -> tuple[str, str]:
    """Split ``text`` into ``(visible, reasoning)``.

    Only *leading* ``<think>`` / ``<thinking>`` / ``<thought>`` / ``<reasoning>`` blocks count as
    reasoning, so a literal tag later in an answer is left alone. Several leading blocks are joined; an
    unclosed leading block (truncated output) makes everything reasoning. With ``implicit_open`` a text
    that only carries the closing tag (chat templates that pre-open the block) is split at that tag.
    """
    reasoning: list[str] = []
    position = 0
    while (match := _LEADING_BLOCK.match(text, position)) is not None:
        reasoning.append(match.group(2).strip())
        position = match.end()
    text = text[position:]
    if _LEADING_OPEN.match(text):
        reasoning.append(_LEADING_OPEN.sub("", text, count=1).strip())
        text = ""
    elif implicit_open and not reasoning:
        match = _ORPHAN_CLOSE.match(text)
        if match is not None:
            reasoning.append(match.group(1).strip())
            text = text[match.end() :]
    return text, "\n\n".join(block for block in reasoning if block)


class ThinkTagFilter:
    """Streaming form of :func:`split_think`.

    ``feed(delta)`` returns ``(kind, text)`` segments with ``kind`` in ``{"text", "reasoning"}``. At most
    the length of the longest tag is held back to recognise a tag split across deltas; once visible text
    has started, everything is passed through untouched.
    """

    _OPEN = tuple(f"<{tag}>" for tag in _TAGS)
    _CLOSERS: ClassVar[dict[str, re.Pattern[str]]] = {
        f"<{tag}>": re.compile(re.escape(f"</{tag}>"), re.I) for tag in _TAGS
    }
    _ANY_CLOSER = re.compile(rf"</(?:{_TAG_ALTERNATION})>", re.I)
    _LONGEST = max(len(tag) for tag in _TAGS) + len("</>")

    def __init__(self, *, implicit_open: bool = False) -> None:
        self._state: Literal["start", "think", "text"] = "think" if implicit_open else "start"
        self._buffer = ""
        self._closer = self._ANY_CLOSER
        self._closed_any = False

    def feed(self, delta: str) -> list[tuple[SegmentKind, str]]:
        out: list[tuple[SegmentKind, str]] = []
        buffer = self._buffer + delta
        position = 0  # what lies before it has been handed out; the rest is cut off once, at the end
        while True:
            if self._state == "start":
                start = _NOT_SPACE.search(buffer, position)
                if start is None:
                    break  # undecided: only whitespace so far
                low = buffer[start.start() : start.start() + self._LONGEST].lower()
                tag = next((t for t in self._OPEN if low.startswith(t)), None)
                if tag is not None:
                    self._closer = self._CLOSERS[tag]
                    position = start.start() + len(tag)
                    self._state = "think"
                    continue
                if any(t.startswith(low) for t in self._OPEN):
                    break  # undecided: a tag may still be arriving
                if self._closed_any:
                    position = start.start()  # whitespace that followed a reasoning block
                self._state = "text"
            elif self._state == "think":
                close = self._closer.search(buffer, position)
                if close is not None:
                    if close.start() > position:
                        out.append(("reasoning", buffer[position : close.start()]))
                    position = close.end()
                    self._state, self._closed_any = "start", True
                    continue
                ready = len(buffer) - (self._LONGEST - 1)  # the rest may be a partial closing tag
                if ready > position:
                    out.append(("reasoning", buffer[position:ready]))
                    position = ready
                break
            else:
                if position < len(buffer):
                    out.append(("text", buffer[position:]))
                    position = len(buffer)
                break
        self._buffer = buffer[position:]
        return out

    def flush(self) -> list[tuple[SegmentKind, str]]:
        """Release what is still held back at the end of the stream."""
        kind: SegmentKind = "reasoning" if self._state == "think" else "text"
        held, self._buffer = self._buffer, ""
        return [(kind, held)] if held.strip() else []


def _first_balanced(text: str) -> str | None:
    """The first balanced ``{...}`` or ``[...]`` span, or ``None`` when it never closes (truncated)."""
    start = next((i for i, char in enumerate(text) if char in "{["), None)
    if start is None:
        return None
    depth, in_string, escaped = 0, False, False
    for position in range(start, len(text)):
        char = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return text[start : position + 1]
    return None


def extract_json(text: str, *, implicit_open: bool = False) -> Any:
    """Read a JSON object or array from model output.

    Tried in order: the whole text, each fenced code block, the first balanced object or array; every
    candidate raw and then with trailing commas removed. Leading think blocks are ignored. Raises
    :class:`JSONExtractError`; missing closers are never invented.
    """
    visible, _ = split_think(text.lstrip(_BYTE_ORDER_MARK), implicit_open=implicit_open)
    candidates = [visible.strip()]
    candidates.extend(match.group(1).strip() for match in _FENCE.finditer(visible))
    span = _first_balanced(visible)
    if span is not None:
        candidates.append(span)
    for candidate in candidates:
        if not candidate:
            continue
        for attempt in (candidate, _TRAILING_COMMA.sub(r"\1", candidate)):
            try:
                value = loads_strict(attempt)
            except ValueError:
                continue
            if isinstance(value, (dict, list)):
                return value
    raise JSONExtractError("no JSON object or array found in the model output")


def _bounded(args: dict[str, Any]) -> dict[str, Any]:
    """``args`` unless they are nested so deeply that no answer of the API could carry the stored call."""
    pending: list[tuple[Any, int]] = [(args, 1)]
    while pending:
        value, depth = pending.pop()
        if depth > _MAX_ARGUMENT_DEPTH:
            raise ToolArgsError(f"tool arguments are nested more than {_MAX_ARGUMENT_DEPTH} levels deep")
        inner = value.values() if isinstance(value, dict) else value
        pending.extend((item, depth + 1) for item in inner if isinstance(item, (dict, list)))
    return args


def normalize_tool_args(raw: Any) -> dict[str, Any]:
    """Normalize provider tool-call arguments to a ``dict``.

    The OpenAI protocol defines ``arguments`` as a JSON string; servers also send an object, ``""``,
    ``null``, bytes or a double-encoded string. ``null`` and empty mean ``{}``. Anything that is not a
    JSON object, or is nested absurdly deep, raises :class:`ToolArgsError`: arguments are never repaired.
    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return _bounded(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", "replace")
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            value = loads_strict(raw)
            if isinstance(value, str):
                value = loads_strict(value)
        except ValueError as exc:
            raise ToolArgsError(f"tool arguments are not valid JSON: {exc}") from exc
        if value is None:
            return {}
        if isinstance(value, dict):
            return _bounded(value)
        raise ToolArgsError(f"tool arguments must be a JSON object, got {type(value).__name__}")
    raise ToolArgsError(f"tool arguments must be a JSON object, got {type(raw).__name__}")
