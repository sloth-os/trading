"""The OpenAI-compatible client driven through the real ``openai`` SDK over a mock transport."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest

from app.core.config import Settings
from app.llm.capabilities import pack_layers
from app.llm.openai_chat import OpenAIChatClient
from app.llm.types import (
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    NativeTurn,
    StopReason,
    StreamEvent,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)

from .helpers import (
    OPENAI_KEY,
    QUOTE_TOOL,
    Upstream,
    chunk,
    make_factory,
    no_sleep_recorder,
    openai_endpoint,
    sse,
    text_stream,
)

ASK = LLMRequest(messages=[Message.user("What is AAPL trading at?")], system="You are a trading assistant.")

ALL_FLAGS = {
    "stream_usage": "implicit",
    "max_tokens_param": "max_completion_tokens",
    "system_role": "developer",
    "tool_choice_modes": ["auto", "none", "required"],
    "parallel_tool_calls_param": True,
    "strict_tools": True,
    "reasoning_control": "reasoning_effort",
}


def client_for(settings: Settings, upstream: Upstream, **endpoint: Any) -> OpenAIChatClient:
    factory = make_factory(settings, upstream)
    _, sleep = no_sleep_recorder()
    return OpenAIChatClient(openai_endpoint(**endpoint), factory.http_client, sleep=sleep, rng=lambda: 0.0)


def json_reply(status: int, body: Any, **headers: str) -> httpx2.Response:
    return httpx2.Response(status, json=body, headers=headers)


def tool_call_stream() -> httpx2.Response:
    def call(index: int, **fields: Any) -> dict[str, Any]:
        return chunk({"tool_calls": [{"index": index, **fields}]})

    return sse(
        [
            chunk({"role": "assistant", "content": None, "reasoning_content": "Two quotes needed."}),
            call(0, id="call_a", type="function", function={"name": "get_quote", "arguments": ""}),
            call(1, id="call_b", type="function", function={"name": "get_quote", "arguments": ""}),
            call(0, function={"arguments": '{"symbol":"AAPL",'}),
            call(1, function={"arguments": '{"symbol":"MSFT","limit":1}'}),
            call(0, function={"arguments": '"limit":1}'}),
            chunk({}, "tool_calls"),
            {
                "choices": [],
                "usage": {"prompt_tokens": 50, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 20}},
            },
        ]
    )


async def test_plain_text_sends_the_minimal_request(settings: Settings) -> None:
    upstream = Upstream(text_stream("AAPL trades at 190."))
    client = client_for(settings, upstream)
    assert isinstance(client, LLMClient)
    result = await client.complete(ASK)

    assert result.text == "AAPL trades at 190." and result.stop_reason is StopReason.END
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.estimated) == (7, 3, False)
    assert result.attempts == 1 and result.degraded == [] and result.fallback_model == ""
    assert result.message.native == NativeTurn(
        "openai", "p1:test-model", {"role": "assistant", "content": "AAPL trades at 190."}
    )

    request = upstream.requests[0]
    assert str(request.url) == "https://llm.example.test/v1/chat/completions"
    assert upstream.body == {
        "model": "test-model",
        "messages": [
            {"role": "system", "content": "You are a trading assistant."},
            {"role": "user", "content": "What is AAPL trading at?"},
        ],
        "max_tokens": 4096,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert not any(name.startswith("openai-") for name in request.headers)

    # An endpoint flagged as sending no usage gets the bare lowest common denominator.
    bare = Upstream(text_stream("ok", usage=False))
    result = await client_for(settings, bare, capabilities={"stream_usage": "none"}).complete(ASK)
    assert set(bare.body) == {"model", "messages", "max_tokens", "stream"}
    assert result.usage.estimated and result.usage.input_tokens > 0


async def test_streaming_with_parallel_tool_calls_and_reasoning(settings: Settings) -> None:
    upstream = Upstream(tool_call_stream())
    client = client_for(settings, upstream)
    events = [event async for event in client.stream(LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL]))]

    kinds = [event.type for event in events]
    assert kinds.count("stop") == 1 and kinds[-2:] == ["usage", "stop"]
    assert kinds.count("tool_start") == kinds.count("tool_end") == 2
    assert [(e.index, e.id, e.args) for e in events if e.type == "tool_end"] == [
        (0, "call_a", {"symbol": "AAPL", "limit": 1}),
        (1, "call_b", {"symbol": "MSFT", "limit": 1}),
    ]
    assert events[-1].reason is StopReason.TOOL_USE

    seen: list[StreamEvent] = []
    result = await client.complete(LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL]), on_event=seen.append)
    assert [event.type for event in seen] == kinds  # the sink receives every event
    assert result.reasoning == "Two quotes needed." and result.text == ""
    assert [call.name for call in result.tool_calls] == ["get_quote", "get_quote"]
    assert (result.usage.input_tokens, result.usage.cache_read_tokens, result.usage.output_tokens) == (30, 20, 30)
    native = result.message.native
    assert native is not None and native.payload["reasoning_content"] == "Two quotes needed."
    assert [call["id"] for call in native.payload["tool_calls"]] == ["call_a", "call_b"]
    assert upstream.body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_quote",
                "description": QUOTE_TOOL.description,
                "parameters": QUOTE_TOOL.input_schema,
            },
        }
    ]
    assert "tool_choice" not in upstream.body and "parallel_tool_calls" not in upstream.body


async def test_flagged_parameters_are_sent(settings: Settings) -> None:
    upstream = Upstream(text_stream("{}"))
    client = client_for(settings, upstream, capabilities=ALL_FLAGS, params={"max_output_tokens": 1000, "effort": "low"})
    request = LLMRequest(
        messages=ASK.messages,
        system="Be brief.",
        tools=[QUOTE_TOOL],
        tool_choice="required",
        parallel_tool_calls=False,
        temperature=0.2,
        stop=["END"],
        response_schema={"type": "object", "properties": {"answer": {"type": "string"}}},
        response_schema_name="quote answer",
    )
    await client.complete(request)
    body = upstream.body
    assert body["messages"][0] == {"role": "developer", "content": "Be brief."}
    assert (
        body["max_completion_tokens"] == 1000 and "max_tokens" not in body
    )  # the provider's own limit caps the request
    assert "stream_options" not in body
    assert body["tool_choice"] == "required" and body["parallel_tool_calls"] is False
    assert body["reasoning_effort"] == "low" and body["temperature"] == 0.2 and body["stop"] == ["END"]
    function = body["tools"][0]["function"]
    assert function["strict"] is True and function["parameters"]["additionalProperties"] is False
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "quote_answer",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"answer": {"type": ["string", "null"]}},
                "required": ["answer"],
                "additionalProperties": False,
            },
        },
    }


async def test_unflagged_tool_choice_becomes_an_instruction(settings: Settings) -> None:
    upstream = Upstream(text_stream("ok"))
    request = LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL], tool_choice="none", temperature=None)
    await client_for(settings, upstream).complete(request)
    body = upstream.body
    assert "tool_choice" not in body and "temperature" not in body
    assert body["messages"][-1]["content"].endswith("Do not call any tool in this turn; answer directly.")
    assert request.messages[0].text == "What is AAPL trading at?"  # the caller's history is not modified


async def test_degradation_retries_once_per_named_parameter_and_learns(settings: Settings) -> None:
    upstream = Upstream(
        json_reply(
            400,
            {
                "error": {
                    "message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'.",
                    "param": "max_tokens",
                }
            },
        ),
        json_reply(422, {"detail": [{"loc": ["body", "stream_options"], "msg": "extra fields not permitted"}]}),
        text_stream("fine", usage=False),
    )
    client = client_for(settings, upstream)
    result = await client.complete(ASK)

    assert result.text == "fine" and result.attempts == 3
    assert result.degraded == ["max_tokens", "stream_options"]
    first, second, third = upstream.bodies
    assert "max_tokens" in first and "max_completion_tokens" in second and "stream_options" in second
    assert set(third) == {"model", "messages", "max_completion_tokens", "stream"}
    assert client.learned_capabilities() == {"max_tokens_param": "max_completion_tokens", "stream_usage": "none"}
    json.dumps(client.learned_capabilities())  # serializable for the caller to persist

    await client.complete(ASK)  # later calls start from what was learned
    assert len(upstream.requests) == 4 and set(upstream.body) == set(third)

    # At most two degradations per call: the third rejection is surfaced.
    stubborn = Upstream(
        json_reply(400, {"error": {"message": "max_tokens is not supported"}}),
        json_reply(400, {"error": {"message": "stream_options is not supported"}}),
        json_reply(400, {"error": {"message": "temperature is not supported", "param": "temperature"}}),
    )
    with pytest.raises(LLMError) as caught:
        await client_for(settings, stubborn).complete(LLMRequest(messages=ASK.messages, temperature=0.5))
    assert caught.value.kind is LLMErrorKind.INVALID_REQUEST and len(stubborn.requests) == 3

    # A context-length error that mentions the limit parameter is not a parameter problem.
    too_long = Upstream(
        json_reply(
            400, {"error": {"message": "This model's maximum context length is 8192 tokens; reduce max_tokens."}}
        )
    )
    with pytest.raises(LLMError) as overflow:
        await client_for(settings, too_long).complete(ASK)
    assert overflow.value.kind is LLMErrorKind.CONTEXT_LENGTH and len(too_long.requests) == 1

    # An error that names nothing we sent is not retried.
    unnamed = Upstream(json_reply(400, {"error": {"message": "messages: something is wrong"}}))
    with pytest.raises(LLMError):
        await client_for(settings, unnamed).complete(ASK)
    assert len(unnamed.requests) == 1


async def test_structured_output_steps_down_the_ladder(settings: Settings) -> None:
    upstream = Upstream(
        json_reply(
            400,
            {
                "error": {
                    "message": "response_format.json_schema is not supported",
                    "param": "response_format.json_schema",
                }
            },
        ),
        text_stream('{"answer": "x"}'),
    )
    client = client_for(settings, upstream)
    request = LLMRequest(messages=ASK.messages, response_schema={"type": "object", "properties": {}})
    result = await client.complete(request)
    assert upstream.bodies[0]["response_format"]["type"] == "json_schema"
    assert upstream.bodies[1]["response_format"] == {"type": "json_object"}
    assert result.degraded == ["response_format"] and client.learned_capabilities() == {"json_schema": False}

    neither = Upstream(text_stream("{}"))
    await client_for(settings, neither, capabilities={"json_schema": False, "json_object": False}).complete(request)
    assert "response_format" not in neither.body


async def test_tools_rejected_by_the_endpoint(settings: Settings) -> None:
    upstream = Upstream(
        json_reply(400, {"error": {"message": "tools is not supported by this model", "param": "tools"}})
    )
    client = client_for(settings, upstream)
    request = LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL])
    with pytest.raises(LLMError) as caught:
        await client.complete(request)
    assert caught.value.kind is LLMErrorKind.TOOLS_UNSUPPORTED
    assert client.learned_capabilities() == {"tools": False}
    with pytest.raises(LLMError) as again:
        await client.complete(request)  # refused locally from now on
    assert again.value.kind is LLMErrorKind.TOOLS_UNSUPPORTED and len(upstream.requests) == 1

    # A complaint about one tool's schema does not switch tools off.
    schema = Upstream(
        json_reply(
            400,
            {"error": {"message": "Invalid schema for function 'get_quote'", "param": "tools[0].function.parameters"}},
        )
    )
    picky = client_for(settings, schema)
    with pytest.raises(LLMError) as invalid:
        await picky.complete(request)
    assert invalid.value.kind is LLMErrorKind.INVALID_REQUEST and picky.learned_capabilities() == {}

    # A rejected ``strict`` inside the tools path degrades strict mode only.
    strict = Upstream(
        json_reply(
            400,
            {
                "error": {
                    "message": "Unknown parameter: 'tools[0].function.strict'.",
                    "param": "tools[0].function.strict",
                }
            },
        ),
        text_stream("ok"),
    )
    lenient = client_for(settings, strict, capabilities={"strict_tools": True})
    await lenient.complete(request)
    assert (
        "strict" in strict.bodies[0]["tools"][0]["function"]
        and "strict" not in strict.bodies[1]["tools"][0]["function"]
    )
    assert lenient.learned_capabilities() == {"strict_tools": False}


def history(key: str) -> list[Message]:
    native = {
        "role": "assistant",
        "content": None,
        "reasoning_content": "Two quotes needed.",
        "tool_calls": [
            {
                "id": "call:a",
                "type": "function",
                "function": {"name": "get_quote", "arguments": '{"symbol": "AAPL"}'},
                "extra_content": {"google": {"thought_signature": "sig"}},
            },
            {"id": "call:b", "type": "function", "function": {"name": "get_quote", "arguments": '{"symbol": "MSFT"}'}},
        ],
    }
    assistant = Message(
        role="assistant",
        parts=[
            TextPart(""),
            ToolCallPart("call:a", "get_quote", {"symbol": "AAPL"}),
            ToolCallPart("call:b", "get_quote", {"symbol": "MSFT"}),
        ],
        native=NativeTurn("openai", key, native),
    )
    results = Message.tool_results(
        [
            ToolResultPart("call:b", "get_quote", "", is_error=False),
            ToolResultPart("call:a", "get_quote", "symbol not found", is_error=True),
            ToolResultPart("call:zzz", "get_quote", "orphan"),
        ]
    )
    return [
        Message.user("Compare AAPL and MSFT"),
        assistant,
        results,
        Message.user("And now?"),
        Message.user("Briefly."),
    ]


async def test_native_replay_for_the_same_endpoint_and_tool_result_messages(settings: Settings) -> None:
    upstream = Upstream(text_stream("ok"))
    await client_for(settings, upstream).complete(LLMRequest(messages=history("p1:test-model")))
    messages = upstream.body["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "tool", "tool", "user"]
    assistant = messages[1]
    assert assistant["reasoning_content"] == "Two quotes needed."  # replayed verbatim
    assert assistant["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig"}}
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"symbol": "AAPL"}'
    # One tool message per call, in call order, ids as the endpoint issued them; orphans dropped.
    assert messages[2] == {"role": "tool", "tool_call_id": "call:a", "content": '{"error": "symbol not found"}'}
    assert messages[3] == {"role": "tool", "tool_call_id": "call:b", "content": "(empty)"}
    assert messages[4] == {"role": "user", "content": "And now?\n\nBriefly."}  # adjacent user turns merged

    stripped = Upstream(text_stream("ok"))
    await client_for(settings, stripped, capabilities={"reasoning_replay": "none"}).complete(
        LLMRequest(messages=history("p1:test-model"))
    )
    assert "reasoning_content" not in stripped.body["messages"][1]


async def test_turns_of_another_endpoint_are_rebuilt_from_parts(settings: Settings) -> None:
    upstream = Upstream(text_stream("ok"))
    messages = history("p9:other-model")[:2]  # the tool results are missing altogether
    await client_for(settings, upstream).complete(LLMRequest(messages=[*messages, Message.user("Go on")]))
    rendered = upstream.body["messages"]
    assert rendered[1] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": "get_quote", "arguments": '{"symbol":"AAPL"}'}},
            {"id": "call_1", "type": "function", "function": {"name": "get_quote", "arguments": '{"symbol":"MSFT"}'}},
        ],
    }
    assert [(m["role"], m.get("tool_call_id")) for m in rendered[2:]] == [
        ("tool", "call_0"),
        ("tool", "call_1"),
        ("user", None),
    ]
    assert json.loads(rendered[2]["content"]) == {"error": "The tool call was not executed."}

    # A history that starts with an assistant turn gets an opening user turn.
    opening = Upstream(text_stream("ok"))
    await client_for(settings, opening).complete(
        LLMRequest(messages=[Message.assistant("Welcome!"), Message.user("Hi")])
    )
    assert [m["role"] for m in opening.body["messages"]] == ["user", "assistant", "user"]


async def test_mid_stream_error_is_raised_after_forwarded_output_or_retried_when_buffered(settings: Settings) -> None:
    broken = sse(
        [chunk({"content": "Partial"}), {"error": {"message": "Rate limit exceeded", "code": 429}}], done=False
    )
    upstream = Upstream(broken, text_stream("Complete"))
    client = client_for(settings, upstream)

    received: list[StreamEvent] = []
    with pytest.raises(LLMError) as caught:
        async for event in client.stream(ASK):
            received.append(event)
    assert [event.text for event in received] == ["Partial"]  # forwarded, so nothing was retried
    assert caught.value.kind is LLMErrorKind.RATE_LIMIT and len(upstream.requests) == 1

    buffered = Upstream(broken, text_stream("Complete"))
    result = await client_for(settings, buffered).complete(ASK)
    assert result.text == "Complete" and result.attempts == 2  # nothing had been forwarded yet


async def test_truncated_and_malformed_streams(settings: Settings) -> None:
    # Output without a finish reason is accepted and flagged; no output at all is a protocol error.
    cut = Upstream(sse([chunk({"content": "Half an ans"})], done=False))
    result = await client_for(settings, cut).complete(ASK)
    assert (result.stop_reason, result.raw_reason, result.text) == (StopReason.END, "missing", "Half an ans")

    silent = Upstream(sse([chunk({"role": "assistant"})], done=False))
    with pytest.raises(LLMError) as caught:
        await client_for(settings, silent).complete(ASK)
    assert caught.value.kind is LLMErrorKind.PROTOCOL
    assert len(silent.requests) == 2  # retried once, then surfaced

    garbage = httpx2.Response(200, content=b"data: {not json\n\n", headers={"content-type": "text/event-stream"})
    invalid = Upstream(garbage, text_stream("recovered"))
    result = await client_for(settings, invalid).complete(ASK)
    assert result.text == "recovered" and result.attempts == 2

    generation_error = Upstream(sse([chunk({"content": "x"}), chunk({}, "network_error")]))
    with pytest.raises(LLMError) as failed:
        await client_for(settings, generation_error).complete(ASK, on_event=lambda event: None)
    assert failed.value.kind is LLMErrorKind.SERVER and failed.value.provider_code == "network_error"


async def test_http_200_error_body_and_non_sse_endpoints(settings: Settings) -> None:
    disguised = Upstream(json_reply(200, {"error": {"message": f"Invalid token {OPENAI_KEY}", "code": 401}}))
    with pytest.raises(LLMError) as caught:
        await client_for(settings, disguised).complete(ASK)
    assert caught.value.kind is LLMErrorKind.AUTH and OPENAI_KEY not in caught.value.message
    assert "stream" not in disguised.bodies[1]  # the body was read again without streaming

    completion = {
        "model": "served-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Plain JSON answer"}],
                    "reasoning": "Because.",
                },
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 4},
    }
    upstream = Upstream(json_reply(200, completion))
    client = client_for(settings, upstream)
    result = await client.complete(ASK)
    assert result.text == "Plain JSON answer" and result.reasoning == "Because." and result.model == "served-model"
    assert result.attempts == 2 and client.learned_capabilities() == {"streaming": False}
    await client.complete(ASK)
    assert "stream" not in upstream.body and "stream_options" not in upstream.body and len(upstream.requests) == 3


async def test_http_errors_are_mapped_and_redacted(settings: Settings) -> None:
    rejected = Upstream(
        json_reply(
            401,
            {"error": {"message": f"Incorrect API key provided: {OPENAI_KEY}", "code": "invalid_api_key"}},
            **{"x-request-id": "req_42"},
        )
    )
    with pytest.raises(LLMError) as caught:
        await client_for(settings, rejected).complete(ASK)
    error = caught.value
    assert error.kind is LLMErrorKind.AUTH and error.status == 401 and error.request_id == "req_42"
    assert OPENAI_KEY not in error.message and OPENAI_KEY not in repr(error) and "llm.example.test" in error.message
    assert len(rejected.requests) == 1

    html = Upstream(httpx2.Response(404, content=b"<html><body><h1>Not Found</h1></body></html>"))
    with pytest.raises(LLMError) as missing:
        await client_for(settings, html).complete(ASK)
    assert missing.value.kind is LLMErrorKind.NOT_FOUND and "<h1>" not in missing.value.message

    for endpoint, message in (({"model": ""}, "model"), ({"base_url": ""}, "base URL")):
        with pytest.raises(LLMError) as config:
            await client_for(settings, Upstream(text_stream()), **endpoint).complete(ASK)
        assert config.value.kind is LLMErrorKind.CONFIG and message in config.value.message


async def test_deadline_and_model_listing(settings: Settings) -> None:
    async def slow(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(5)
        return text_stream()

    hanging = httpx2.AsyncClient(transport=httpx2.MockTransport(slow))
    client = OpenAIChatClient(openai_endpoint(params={"timeout_s": 0.05}), hanging)
    with pytest.raises(LLMError) as caught:
        await client.complete(ASK)
    assert caught.value.kind is LLMErrorKind.TIMEOUT and not caught.value.retryable
    await hanging.aclose()

    listing = Upstream(
        json_reply(200, {"object": "list", "data": [{"id": "b-model"}, {"id": "a-model"}, {"id": "b-model"}]})
    )
    assert await client_for(settings, listing).list_models() == ["b-model", "a-model"]
    assert str(listing.requests[0].url) == "https://llm.example.test/v1/models"
    ollama = Upstream(json_reply(200, {"models": [{"name": "llama3"}, {"model": "qwen"}]}))
    assert await client_for(settings, ollama).list_models() == ["llama3", "qwen"]
    assert await client_for(settings, Upstream(json_reply(404, {"detail": "Not Found"}))).list_models() == []
    with pytest.raises(LLMError) as denied:
        await client_for(settings, Upstream(json_reply(401, {"error": {"message": "bad key"}}))).list_models()
    assert denied.value.kind is LLMErrorKind.AUTH


async def test_azure_style_key_header(settings: Settings) -> None:
    upstream = Upstream(text_stream("ok"))
    endpoint = {
        "base_url": "https://res.openai.azure.com/openai/v1",
        "capabilities": pack_layers(user={"stream_usage": "none"}),
    }
    await client_for(settings, upstream, **endpoint).complete(ASK)
    assert upstream.headers["api-key"] == OPENAI_KEY
    assert "max_completion_tokens" in upstream.body  # host preset
