"""Stream accumulators: event invariants and tolerance of provider deviations."""

from __future__ import annotations

from typing import Any

import pytest

from app.llm.accumulators import (
    AnthropicStreamAccumulator,
    OpenAIStreamAccumulator,
    ProviderStreamError,
    usage_from_anthropic,
    usage_from_openai,
)
from app.llm.types import StopReason, StreamEvent

from .helpers import chunk, message_end, message_start, text_block, tool_block


def run_openai(chunks: list[dict[str, Any]], **options: Any) -> tuple[OpenAIStreamAccumulator, list[StreamEvent]]:
    accumulator = OpenAIStreamAccumulator(**options)
    events = [event for item in chunks for event in accumulator.feed(item)]
    return accumulator, events + accumulator.finish()


def run_anthropic(events: list[dict[str, Any]], **options: Any) -> tuple[AnthropicStreamAccumulator, list[StreamEvent]]:
    accumulator = AnthropicStreamAccumulator(**options)
    out = [event for item in events for event in accumulator.feed(item)]
    return accumulator, out + accumulator.finish()


def assert_invariants(events: list[StreamEvent]) -> None:
    """One ``stop``, last; at most one ``usage`` directly before it; every tool call starts and ends once."""
    assert [event.type for event in events].count("stop") == 1 and events[-1].type == "stop"
    usage_positions = [position for position, event in enumerate(events) if event.type == "usage"]
    assert usage_positions in ([], [len(events) - 2])
    started = [event.index for event in events if event.type == "tool_start"]
    ended = [event.index for event in events if event.type == "tool_end"]
    assert sorted(started) == sorted(ended) and len(set(started)) == len(started)
    for index in started:
        positions = [p for p, event in enumerate(events) if event.index == index and event.type.startswith("tool_")]
        assert events[positions[0]].type == "tool_start" and events[positions[-1]].type == "tool_end"


def text_of(events: list[StreamEvent], kind: str = "text") -> str:
    return "".join(event.text for event in events if event.type == kind)


def tool_ends(events: list[StreamEvent]) -> list[tuple[str, str, dict[str, Any] | None, str | None]]:
    return [(event.id, event.name, event.args, event.error) for event in events if event.type == "tool_end"]


def test_openai_text_and_interleaved_parallel_tool_calls() -> None:
    def call(index: int, **fields: Any) -> dict[str, Any]:
        return chunk({"tool_calls": [{"index": index, **fields}]})

    accumulator, events = run_openai(
        [
            chunk({"role": "assistant", "content": ""}),
            chunk({"content": "Hel"}),
            chunk({"content": "lo"}),
            call(0, id="call_a", type="function", function={"name": "get_quote", "arguments": ""}),
            call(1, id="call_b", type="function", function={"name": "get_quote", "arguments": ""}),
            call(0, function={"arguments": '{"symbol":'}),
            call(1, function={"arguments": '{"symbol":"MSFT"}'}),
            call(0, function={"arguments": '"AAPL"}'}),
            chunk({}, "tool_calls"),
            {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 20}},
        ]
    )
    assert_invariants(events)
    assert text_of(events) == "Hello"
    assert tool_ends(events) == [
        ("call_a", "get_quote", {"symbol": "AAPL"}, None),
        ("call_b", "get_quote", {"symbol": "MSFT"}, None),
    ]
    assert events[-1].reason is StopReason.TOOL_USE and events[-1].raw_reason == "tool_calls"
    usage = events[-2].usage
    assert usage is not None and (usage.input_tokens, usage.output_tokens, usage.estimated) == (9, 20, False)
    native = accumulator.native_message()
    assert native["content"] == "Hello"
    assert [call["function"]["arguments"] for call in native["tool_calls"]] == [
        '{"symbol":"AAPL"}',
        '{"symbol":"MSFT"}',
    ]


def test_openai_tool_call_quirks_missing_index_id_object_arguments_wrong_finish() -> None:
    _, events = run_openai(
        [
            chunk({"tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}),
            chunk({"tool_calls": [{"function": {"name": "g", "arguments": ""}}]}),
            chunk({}, "stop", usage={"prompt_tokens": 1, "completion_tokens": 1}),
        ]
    )
    assert_invariants(events)
    assert tool_ends(events) == [("call_0", "f", {"a": 1}, None), ("call_1", "g", {}, None)]
    assert events[-1].reason is StopReason.TOOL_USE and events[-1].raw_reason == "stop"

    # A server that numbers every complete call 0.
    _, events = run_openai(
        [
            chunk({"tool_calls": [{"index": 0, "id": "x1", "function": {"name": "f", "arguments": "{}"}}]}),
            chunk(
                {"tool_calls": [{"index": 0, "id": "x2", "function": {"name": "g", "arguments": '{"b":2}'}}]}, "stop"
            ),
        ]
    )
    assert_invariants(events)
    assert tool_ends(events) == [("x1", "f", {}, None), ("x2", "g", {"b": 2}, None)]


def test_openai_reasoning_shapes_and_content_shapes() -> None:
    accumulator, events = run_openai(
        [
            chunk({"reasoning_content": "hmm "}),
            chunk({"reasoning": "more "}),
            chunk({"content": "<think>inner"}),
            chunk({"content": "</think>Hi"}),
            chunk({"content": [{"type": "thinking", "thinking": [{"type": "text", "text": " typed"}]}]}),
            chunk({"content": [{"type": "text", "text": " there"}]}),
            chunk({"content": None}, "STOP"),
        ]
    )
    assert_invariants(events)
    assert text_of(events, "reasoning") == "hmm more inner typed"
    assert text_of(events) == "Hi there"
    assert events[-1].reason is StopReason.END and events[-1].raw_reason == "STOP"
    native = accumulator.native_message()
    assert native["reasoning_content"] == "hmm " and native["reasoning"] == "more "
    assert native["content"] == "<think>inner</think>Hi there"  # replayed as received

    # With tag filtering off the content is untouched.
    _, events = run_openai([chunk({"content": "<think>x</think>Hi"}, "stop")], think_tags=False)
    assert text_of(events) == "<think>x</think>Hi" and text_of(events, "reasoning") == ""


@pytest.mark.parametrize(
    ("chunks", "reason", "raw"),
    [
        ([chunk({"content": "x"}, "length")], StopReason.MAX_TOKENS, "length"),
        ([chunk({"content": "x"}, "content_filter")], StopReason.REFUSAL, "content_filter"),
        ([chunk({"refusal": "I can't help with that."}, "stop")], StopReason.REFUSAL, "stop"),
        ([chunk({"content": "x"}, "eos_token")], StopReason.END, "eos_token"),
        ([chunk({"content": "x"}, "something_new")], StopReason.END, "something_new"),
        ([chunk({"content": "x"}, "tool_calls")], StopReason.END, "tool_calls"),  # claimed, but none parsed
        ([chunk({"content": "x"})], StopReason.END, "missing"),  # output seen, no finish reason
        ([chunk({"content": "x"}, "network_error")], StopReason.ERROR, "network_error"),
        ([chunk({"role": "assistant"})], StopReason.ERROR, "missing"),
        ([], StopReason.ERROR, "missing"),
    ],
)
def test_openai_finish_reason_mapping(chunks: list[dict[str, Any]], reason: StopReason, raw: str) -> None:
    _, events = run_openai(chunks)
    assert_invariants(events)
    assert (events[-1].reason, events[-1].raw_reason) == (reason, raw)


def test_openai_truncated_and_invalid_tool_arguments_become_argument_errors() -> None:
    call = {"index": 0, "id": "c1", "function": {"name": "f", "arguments": '{"a": '}}
    accumulator, events = run_openai([chunk({"tool_calls": [call]}, "length")])
    assert_invariants(events)
    assert tool_ends(events) == [("c1", "f", None, "truncated tool arguments")]
    assert events[-1].reason is StopReason.MAX_TOKENS
    assert accumulator.native_message()["tool_calls"][0]["function"]["arguments"] == "{}"  # replayable JSON

    _, events = run_openai([chunk({"tool_calls": [{**call, "function": {"name": "f", "arguments": "[1]"}}]}, "stop")])
    assert tool_ends(events)[0][2] is None and "JSON object" in str(tool_ends(events)[0][3])


def test_openai_usage_placement_variants_and_estimation() -> None:
    on_content_chunk = chunk({"content": "x"}, "stop", usage={"prompt_tokens": 4, "completion_tokens": 2})
    groq = {"choices": [], "x_groq": {"usage": {"prompt_tokens": 2, "completion_tokens": 3}}}
    for chunks, expected in (
        ([on_content_chunk], (4, 2)),
        (
            [chunk({"content": "x"}, "stop"), {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}],
            (5, 1),
        ),
        ([chunk({"content": "x"}, "stop"), groq], (2, 3)),
    ):
        usage = run_openai(chunks)[1][-2].usage
        assert usage is not None and (usage.input_tokens, usage.output_tokens, usage.estimated) == (*expected, False)

    estimated = run_openai([chunk({"content": "x" * 40}, "stop")], prompt_chars=400)[1][-2].usage
    assert estimated is not None and estimated.estimated
    assert (estimated.input_tokens, estimated.output_tokens) == (100, 10)

    cached = usage_from_openai(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_tokens_details": {"cached_tokens": 600},
            "completion_tokens_details": {"reasoning_tokens": 200},
        }
    )
    assert cached is not None
    assert (cached.input_tokens, cached.cache_read_tokens, cached.output_tokens, cached.reasoning_tokens) == (
        400,
        600,
        500,
        200,
    )
    deepseek = usage_from_openai({"prompt_tokens": 100, "completion_tokens": 1, "prompt_cache_hit_tokens": 80})
    assert deepseek is not None and (deepseek.input_tokens, deepseek.cache_read_tokens) == (20, 80)
    assert usage_from_openai(None) is None and usage_from_openai({"prompt_tokens": None}) is None


def test_openai_error_objects_and_complete_bodies() -> None:
    with pytest.raises(ProviderStreamError) as caught:
        run_openai([chunk({"content": "x"}), {"error": {"message": "Rate limit exceeded", "code": 429}}])
    assert caught.value.body["error"]["code"] == 429
    with pytest.raises(ProviderStreamError):
        run_openai([{"choices": [{"index": 0, "delta": {}, "finish_reason": "error", "error": {"message": "boom"}}]}])

    accumulator = OpenAIStreamAccumulator()
    with pytest.raises(ProviderStreamError):
        accumulator.feed_body({"error": {"message": "bad key", "code": 401}})

    accumulator = OpenAIStreamAccumulator()
    body = {
        "model": "served",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "reasoning_content": "thinking",
                    "tool_calls": [
                        {"id": "a", "type": "function", "function": {"name": "f", "arguments": {"x": 1}}},
                        {"type": "function", "function": {"name": "g", "arguments": "{}"}},
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4},
    }
    events = accumulator.feed_body(body) + accumulator.finish()
    assert_invariants(events)
    assert tool_ends(events) == [("a", "f", {"x": 1}, None), ("call_1", "g", {}, None)]
    assert text_of(events, "reasoning") == "thinking" and accumulator.model == "served"


def test_anthropic_standard_stream_with_thinking_and_parallel_tools() -> None:
    stream = [
        message_start(input_tokens=5, output_tokens=0),
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "ping"},
        *text_block(1, "Checking."),
        *tool_block(2, "toolu_1", "get_quote", '{"symbol":', ' "AAPL"}'),
        *tool_block(3, "toolu_2", "get_quote"),
        *message_end("tool_use", output_tokens=17),
    ]
    accumulator, events = run_anthropic(stream)
    assert_invariants(events)
    assert text_of(events, "reasoning") == "hmm" and text_of(events) == "Checking."
    assert tool_ends(events) == [
        ("toolu_1", "get_quote", {"symbol": "AAPL"}, None),
        ("toolu_2", "get_quote", {}, None),
    ]
    assert events[-1].reason is StopReason.TOOL_USE
    usage = events[-2].usage
    assert usage is not None and (usage.input_tokens, usage.output_tokens, usage.estimated) == (5, 17, False)
    content = accumulator.native_content()
    assert content[0] == {"type": "thinking", "thinking": "hmm", "signature": "sig"}  # replayable verbatim
    assert content[2]["input"] == {"symbol": "AAPL"} and content[3]["input"] == {}
    assert accumulator.model == "claude-test" and accumulator.fallback_model == ""


def test_anthropic_reduced_third_party_streams() -> None:
    # message_delta without usage, no message_stop, an unknown block type and an unknown event type.
    stream = [
        message_start(),
        {"type": "content_block_start", "index": 0, "content_block": {"type": "mystery", "x": 1}},
        {"type": "content_block_stop", "index": 0},
        *text_block(1, "ok"),
        {"type": "vendor_extension", "data": 1},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    ]
    accumulator, events = run_anthropic(stream)
    assert_invariants(events)
    assert events[-1].reason is StopReason.END and text_of(events) == "ok"
    assert accumulator.native_content()[0] == {"type": "mystery", "x": 1}
    usage = events[-2].usage
    assert usage is not None and usage.input_tokens == 11 and not usage.estimated

    # No usage anywhere: estimated.
    bare = [{"type": "message_start", "message": {"model": "m"}}, *text_block(0, "y" * 8), *message_end()]
    bare[-2] = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
    usage = run_anthropic(bare, prompt_chars=40)[1][-2].usage
    assert usage is not None and usage.estimated and usage.input_tokens == 10


@pytest.mark.parametrize(
    ("stop_reason", "expected"),
    [
        ("end_turn", StopReason.END),
        ("stop_sequence", StopReason.END),
        ("max_tokens", StopReason.MAX_TOKENS),
        ("model_context_window_exceeded", StopReason.MAX_TOKENS),
        ("pause_turn", StopReason.PAUSE),
        ("refusal", StopReason.REFUSAL),
        ("tool_use", StopReason.END),  # claimed, but no tool_use block
        ("brand_new_reason", StopReason.END),
    ],
)
def test_anthropic_stop_reason_mapping(stop_reason: str, expected: StopReason) -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    end = message_end(stop_reason)
    end[0]["delta"]["stop_details"] = details
    accumulator, events = run_anthropic([message_start(), *text_block(0, "partial"), *end])
    assert_invariants(events)
    assert (events[-1].reason, events[-1].raw_reason) == (expected, stop_reason)
    assert accumulator.stop_details == details


def test_anthropic_truncated_streams_and_error_events() -> None:
    cut_mid_tool = [
        message_start(),
        *text_block(0, "Let me check"),
        *tool_block(1, "toolu_1", "get_quote", '{"symbol": "AA')[:-1],
    ]
    accumulator, events = run_anthropic(cut_mid_tool)
    assert_invariants(events)
    assert events[-1].reason is StopReason.ERROR and events[-1].raw_reason == "truncated_stream"
    assert tool_ends(events) == [("toolu_1", "get_quote", None, "truncated tool arguments")]
    assert accumulator.native_content()[1]["input"] == {}

    assert run_anthropic([])[1][-1].reason is StopReason.ERROR
    assert run_anthropic([message_start(), {"type": "message_stop"}])[1][-1].reason is StopReason.ERROR
    with pytest.raises(ProviderStreamError) as caught:
        run_anthropic(
            [message_start(), {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}]
        )
    assert caught.value.body["error"]["type"] == "overloaded_error"


def test_anthropic_complete_bodies_fallback_blocks_and_usage_iterations() -> None:
    body = {
        "type": "message",
        "model": "claude-fallback",
        "content": [
            {"type": "fallback", "from": {"model": "claude-test"}, "to": {"model": "claude-fallback"}},
            {"type": "text", "text": "Answer"},
            {"type": "tool_use", "id": "toolu_9", "name": "get_quote", "input": {"symbol": "AAPL"}},
        ],
        "stop_reason": "tool_use",
        "usage": {
            "input_tokens": 100,
            "output_tokens": 30,
            "iterations": [
                {"type": "message", "input_tokens": 100, "output_tokens": 0},
                {"type": "fallback_message", "input_tokens": 100, "output_tokens": 30, "cache_read_input_tokens": 7},
            ],
        },
    }
    accumulator = AnthropicStreamAccumulator()
    events = accumulator.feed_body(body) + accumulator.finish()
    assert_invariants(events)
    assert text_of(events) == "Answer" and events[-1].reason is StopReason.TOOL_USE
    assert tool_ends(events) == [("toolu_9", "get_quote", {"symbol": "AAPL"}, None)]
    assert accumulator.fallback_model == "claude-fallback"
    usage = events[-2].usage  # every attempt is counted when a fallback ran
    assert usage is not None and (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens) == (200, 30, 7)

    with pytest.raises(ProviderStreamError):
        AnthropicStreamAccumulator().feed_body({"type": "error", "error": {"type": "authentication_error"}})
    not_a_message = AnthropicStreamAccumulator()
    assert not_a_message.feed_body({"result": "ok"}) == []
    assert not_a_message.finish()[-1].reason is StopReason.ERROR

    plain = usage_from_anthropic(
        {
            "input_tokens": 400,
            "cache_read_input_tokens": 600,
            "cache_creation_input_tokens": 50,
            "output_tokens": 500,
            "output_tokens_details": {"thinking_tokens": 200},
        }
    )
    assert plain is not None and plain.total_input == 1050 and plain.reasoning_tokens == 200
    assert usage_from_anthropic({}) is None


def test_calls_that_share_an_id_become_distinct() -> None:
    """Results are matched to calls by id: with one id for two calls, one result would be lost."""
    accumulator = OpenAIStreamAccumulator()
    calls = [
        {"index": index, "id": "same", "function": {"name": "get_quote", "arguments": f'{{"symbol":"S{index}"}}'}}
        for index in range(3)
    ]
    events = accumulator.feed(
        {"choices": [{"index": 0, "delta": {"tool_calls": calls}, "finish_reason": "tool_calls"}]}
    )
    events += accumulator.finish()
    ends = [event for event in events if event.type == "tool_end"]
    assert len({event.id for event in ends}) == 3 and [event.args for event in ends] == [
        {"symbol": f"S{index}"} for index in range(3)
    ]
    assert [call["id"] for call in accumulator.native_message()["tool_calls"]] == [event.id for event in ends]


def test_absurd_token_counts_stay_within_what_the_ledger_can_store_and_add() -> None:
    huge = 2**70
    details = {"cached_tokens": huge, "cache_write_tokens": huge}
    openai = usage_from_openai({"prompt_tokens": huge, "completion_tokens": huge, "prompt_tokens_details": details})
    counts = {"input_tokens": huge, "output_tokens": huge}
    cached = {"cache_read_input_tokens": huge, "cache_creation_input_tokens": huge}
    iterations = [{"type": "message", **counts, **cached}] * 3
    anthropic = usage_from_anthropic({**counts, **cached, "iterations": iterations})
    for usage in (openai, anthropic):
        assert usage is not None and 0 < usage.total < 2**31
