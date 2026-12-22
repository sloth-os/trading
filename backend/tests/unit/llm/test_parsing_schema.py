"""Think-tag filtering, strict JSON extraction, tool argument normalization and schema transforms."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.llm.parsing import (
    JSONExtractError,
    ThinkTagFilter,
    ToolArgsError,
    extract_json,
    normalize_tool_args,
    split_think,
)
from app.llm.schema import (
    SchemaNotStrictable,
    check_portable,
    is_portable,
    is_valid_tool_name,
    to_anthropic_strict,
    to_openai_strict,
)

ORDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string", "maxLength": 12},
        "side": {"type": "string", "enum": ["buy", "sell"]},
        "qty": {"type": "integer", "minimum": 1, "maximum": 10000},
        "note": {"type": "string"},
        "legs": {
            "type": "array",
            "minItems": 2,
            "items": {"type": "object", "properties": {"ratio": {"type": "number"}}, "required": ["ratio"]},
        },
    },
    "required": ["symbol", "side", "qty"],
}


def _filtered(pieces: list[str], **options: Any) -> tuple[str, str]:
    think = ThinkTagFilter(**options)
    segments = [segment for piece in pieces for segment in think.feed(piece)] + think.flush()
    text = "".join(value for kind, value in segments if kind == "text")
    reasoning = "".join(value for kind, value in segments if kind == "reasoning")
    return text, reasoning


def test_split_think_handles_only_leading_blocks() -> None:
    assert split_think("<think>a</think>\n<thinking>b</thinking>Answer") == ("Answer", "a\n\nb")
    assert split_think("Answer with a literal <think>tag</think>") == ("Answer with a literal <think>tag</think>", "")
    assert split_think("<think>never closed") == ("", "never closed")
    assert split_think("pre-opened</think>Answer", implicit_open=True) == ("Answer", "pre-opened")
    assert split_think("pre-opened</think>Answer") == ("pre-opened</think>Answer", "")


@pytest.mark.parametrize("size", [1, 2, 3, 7, 50])
def test_streaming_think_filter_matches_split_think_for_any_chunking(size: int) -> None:
    raw = "  <think>step one\nstep two</think>\n\nThe answer is <b>42</b>."
    pieces = [raw[start : start + size] for start in range(0, len(raw), size)]
    text, reasoning = _filtered(pieces)
    assert text == "The answer is <b>42</b>."
    assert reasoning == "step one\nstep two"


def test_streaming_think_filter_passes_plain_text_and_unclosed_blocks() -> None:
    assert _filtered(["<b>bold", "</b> text"]) == ("<b>bold</b> text", "")
    assert _filtered(["<think>only ", "reasoning"]) == ("", "only reasoning")
    assert _filtered(["implied", " reasoning</think>", "Answer"], implicit_open=True) == ("Answer", "implied reasoning")


def test_extract_json_is_tolerant_of_wrapping_but_strict_about_values() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('<think>hm</think>Sure:\n```json\n{"a": [1, 2,],}\n```\nDone') == {"a": [1, 2]}
    assert extract_json('The result is {"a": {"b": "}"}} as requested.') == {"a": {"b": "}"}}
    assert extract_json("\ufeff[1, 2]") == [1, 2]
    for bad in ('{"a": NaN}', '{"a": 1', "42", "no json here", ""):
        with pytest.raises(JSONExtractError):
            extract_json(bad)


def test_normalize_tool_args_accepts_the_shapes_seen_in_the_wild() -> None:
    assert normalize_tool_args('{"symbol": "AAPL"}') == {"symbol": "AAPL"}
    assert normalize_tool_args({"symbol": "AAPL"}) == {"symbol": "AAPL"}
    assert normalize_tool_args(b'{"n": 1}') == {"n": 1}
    assert normalize_tool_args('"{\\"n\\": 1}"') == {"n": 1}  # double-encoded
    for empty in (None, "", "   ", "null"):
        assert normalize_tool_args(empty) == {}
    for bad in ("[1]", '{"n": Infinity}', '{"n": ', "7", 7):
        with pytest.raises(ToolArgsError):
            normalize_tool_args(bad)


def test_openai_strict_transform() -> None:
    strict = to_openai_strict(ORDER_SCHEMA)
    assert strict["required"] == ["symbol", "side", "qty", "note", "legs"]
    assert strict["additionalProperties"] is False
    assert strict["properties"]["note"]["type"] == ["string", "null"]  # optional became nullable
    assert strict["properties"]["legs"]["items"]["additionalProperties"] is False
    assert ORDER_SCHEMA["required"] == ["symbol", "side", "qty"]  # the input is not mutated
    rewritten = to_openai_strict({"type": "object", "properties": {"x": {"oneOf": [{"type": "string"}]}}})
    assert "anyOf" in rewritten["properties"]["x"] and "oneOf" not in rewritten["properties"]["x"]
    for bad in ({"type": "array"}, {"type": "object", "properties": {"a": {"allOf": [{"type": "string"}]}}}):
        with pytest.raises(SchemaNotStrictable):
            to_openai_strict(bad)


def test_anthropic_strict_transform_moves_bounds_into_descriptions() -> None:
    strict = to_anthropic_strict(ORDER_SCHEMA)
    assert strict["additionalProperties"] is False and strict["required"] == ["symbol", "side", "qty"]
    quantity = strict["properties"]["qty"]
    assert "minimum" not in quantity and "minimum=1" in quantity["description"]
    assert "maximum=10000" in quantity["description"]
    assert "maxLength" not in strict["properties"]["symbol"]
    assert "minItems" not in strict["properties"]["legs"]
    assert strict["properties"]["legs"]["items"]["additionalProperties"] is False
    recursive = {"type": "object", "properties": {"child": {"$ref": "#"}}}
    with pytest.raises(SchemaNotStrictable):
        to_anthropic_strict(recursive)


@pytest.mark.parametrize("open_object", [{"type": "object", "additionalProperties": True}, {"type": "object"}])
@pytest.mark.parametrize("transform", [to_openai_strict, to_anthropic_strict])
def test_an_object_with_free_keys_has_no_strict_form(
    transform: Callable[[dict[str, Any]], dict[str, Any]], open_object: dict[str, Any]
) -> None:
    # Closing it would leave the empty object as the only valid answer.
    with pytest.raises(SchemaNotStrictable):
        transform({"type": "object", "properties": {"spec": open_object}, "required": ["spec"]})


def test_portable_subset_check() -> None:
    portable = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "required": ["symbol", "limit"],
        "additionalProperties": False,
    }
    assert check_portable(portable) == [] and is_portable(portable)
    problems = check_portable(ORDER_SCHEMA)
    assert problems and not is_portable(ORDER_SCHEMA)
    assert not is_portable({"type": "object", "properties": {"x": {"oneOf": [{"type": "string"}]}}})
    assert not is_portable({"type": "array", "items": {"type": "string"}})
    assert is_valid_tool_name("get_quote-2") and not is_valid_tool_name("get quote") and not is_valid_tool_name("")


@given(
    pieces=st.lists(
        st.sampled_from(
            ["<think>", "</think>", "<Reasoning>", "</reasoning>", "</thi", "nk>", "<", "a", " ", "\n", "\u0130"]
        ),
        max_size=25,
    ),
    implicit_open=st.booleans(),
)
def test_think_filter_does_not_depend_on_how_the_text_was_cut(pieces: list[str], implicit_open: bool) -> None:
    whole = _filtered(["".join(pieces)], implicit_open=implicit_open)
    assert _filtered(pieces, implicit_open=implicit_open) == whole
    assert _filtered(list("".join(pieces)), implicit_open=implicit_open) == whole


def test_hostile_output_does_not_occupy_the_event_loop() -> None:
    blocks = "<think>a</think>" * 200_000
    started = time.perf_counter()
    assert ThinkTagFilter().feed(blocks)[-1] == ("reasoning", "a")
    assert split_think(blocks)[0] == ""
    assert time.perf_counter() - started < 3.0


@pytest.mark.parametrize("text", ["[" * 200_000, "[" * 200_000 + "]" * 200_000, '{"a":' * 100_000])
def test_endless_nesting_is_malformed_json_not_a_crash(text: str) -> None:
    with pytest.raises(JSONExtractError):
        extract_json(text)
    with pytest.raises(ToolArgsError):
        normalize_tool_args(text)
