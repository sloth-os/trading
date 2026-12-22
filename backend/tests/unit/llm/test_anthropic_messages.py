"""The Claude-compatible client driven through the real ``anthropic`` SDK over a mock transport."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from app.core.config import Settings
from app.llm.anthropic_messages import FALLBACK_BETA, AnthropicMessagesClient, sanitize_fallback_turn
from app.llm.types import (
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
    ANTHROPIC_KEY,
    QUOTE_TOOL,
    Upstream,
    anthropic_endpoint,
    anthropic_sse,
    anthropic_text,
    make_factory,
    message_end,
    message_start,
    no_sleep_recorder,
    text_block,
    tool_block,
)

ASK = LLMRequest(messages=[Message.user("What is AAPL trading at?")], system="You are a trading assistant.")
OFFICIAL = "https://api.anthropic.com"


def client_for(settings: Settings, upstream: Upstream, **endpoint: Any) -> AnthropicMessagesClient:
    factory = make_factory(settings, upstream)
    _, sleep = no_sleep_recorder()
    return AnthropicMessagesClient(anthropic_endpoint(**endpoint), factory.http_client, sleep=sleep, rng=lambda: 0.0)


def json_reply(status: int, body: Any) -> httpx2.Response:
    return httpx2.Response(status, json=body)


def invalid_request(message: str) -> httpx2.Response:
    return json_reply(400, {"type": "error", "error": {"type": "invalid_request_error", "message": message}})


def thinking_tool_stream() -> httpx2.Response:
    return anthropic_sse(
        [
            message_start(input_tokens=40, output_tokens=1, cache_read_input_tokens=100),
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Two quotes."}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "c2ln"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "ping"},
            *text_block(1, "Checking both."),
            *tool_block(2, "toolu_a", "get_quote", '{"symbol": "AAPL",', ' "limit": 1}'),
            *tool_block(3, "toolu_b", "get_quote", '{"symbol": "MSFT", "limit": 1}'),
            *message_end("tool_use", output_tokens=55),
        ]
    )


async def test_third_party_host_gets_the_minimal_request_and_both_auth_headers(settings: Settings) -> None:
    upstream = Upstream(anthropic_text("AAPL trades at 190."))
    client = client_for(settings, upstream)
    request = LLMRequest(messages=ASK.messages, system=ASK.system, temperature=0.3, effort="high", stop=["END"])
    result = await client.complete(request)

    assert result.text == "AAPL trades at 190." and result.stop_reason is StopReason.END
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 9)
    assert result.model == "claude-test" and result.fallback_model == ""
    assert result.message.native == NativeTurn(
        "anthropic", "p2:claude-test", [{"type": "text", "text": "AAPL trades at 190."}]
    )

    sent = upstream.requests[0]
    assert str(sent.url) == "https://claude.example.test/v1/messages"
    assert upstream.body == {
        "model": "claude-test",
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": "What is AAPL trading at?"}],
        "system": "You are a trading assistant.",
        "stop_sequences": ["END"],
        "stream": True,
    }  # no temperature, no thinking, no output_config, no fallbacks
    assert sent.headers["authorization"] == f"Bearer {ANTHROPIC_KEY}" and sent.headers["x-api-key"] == ANTHROPIC_KEY
    assert "anthropic-beta" not in sent.headers and sent.headers["anthropic-version"]

    only_legacy = Upstream(anthropic_text())
    flags = {"auth_style": "x-api-key", "anthropic_version": "2023-06-01", "sampling_params": True}
    await client_for(settings, only_legacy, capabilities=flags).complete(request)
    assert "authorization" not in only_legacy.headers and only_legacy.headers["x-api-key"] == ANTHROPIC_KEY
    assert only_legacy.headers["anthropic-version"] == "2023-06-01"
    assert only_legacy.body["temperature"] == 0.3  # only where the endpoint is flagged for it


async def test_official_host_gets_fallbacks_effort_and_structured_output(settings: Settings) -> None:
    upstream = Upstream(anthropic_text("{}"))
    client = client_for(settings, upstream, base_url=OFFICIAL, model="claude-opus-5-5")
    request = LLMRequest(
        messages=ASK.messages,
        tools=[QUOTE_TOOL],
        tool_choice="required",
        parallel_tool_calls=False,
        temperature=0.3,
        effort="high",
        response_schema={
            "type": "object",
            "properties": {"price": {"type": "number", "minimum": 0}},
            "required": ["price"],
        },
    )
    await client.complete(request)
    sent, body = upstream.requests[0], upstream.body
    assert sent.url.host == "api.anthropic.com" and sent.url.path == "/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {ANTHROPIC_KEY}" and "x-api-key" not in sent.headers
    assert sent.headers["anthropic-beta"] == FALLBACK_BETA and body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "high"
    schema = body["output_config"]["format"]["schema"]
    assert body["output_config"]["format"]["type"] == "json_schema" and schema["additionalProperties"] is False
    assert "minimum" not in schema["properties"]["price"]
    assert (
        body["tools"][0]["strict"] is True and "minimum" not in body["tools"][0]["input_schema"]["properties"]["limit"]
    )
    # Never sampling parameters, never thinking, never a forced tool choice: the wish becomes an instruction.
    assert "temperature" not in body and "thinking" not in body
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert body["messages"][-1]["content"].endswith("You must call at least one of the available tools in this turn.")

    none = Upstream(anthropic_text())
    await client_for(settings, none, base_url=OFFICIAL, model="claude-opus-5-5").complete(
        LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL], tool_choice="none")
    )
    assert none.body["tool_choice"] == {"type": "none"}


@pytest.mark.parametrize(
    ("model", "capabilities"),
    [
        ("claude-opus-5-5", {"server_fallbacks": False}),
        ("claude-haiku-5-5", {}),
        ("claude-opus-5-5", {"betas_allowed": False}),
    ],
)
async def test_fallbacks_can_be_switched_off_and_are_never_sent_for_haiku(
    settings: Settings, model: str, capabilities: dict[str, Any]
) -> None:
    upstream = Upstream(anthropic_text())
    await client_for(settings, upstream, base_url=OFFICIAL, model=model, capabilities=capabilities).complete(ASK)
    assert "anthropic-beta" not in upstream.headers and "fallbacks" not in upstream.body


async def test_third_party_hosts_never_get_betas_even_when_flagged(settings: Settings) -> None:
    upstream = Upstream(anthropic_text())
    flags = {
        "betas_allowed": True,
        "server_fallbacks": True,
        "thinking": "adaptive",
        "reasoning_control": "output_config",
    }
    await client_for(settings, upstream, capabilities=flags).complete(LLMRequest(messages=ASK.messages, effort="low"))
    assert "anthropic-beta" not in upstream.headers and "fallbacks" not in upstream.body
    assert upstream.body["thinking"] == {"type": "adaptive"} and upstream.body["output_config"] == {"effort": "low"}


async def test_streaming_with_thinking_and_parallel_tool_calls(settings: Settings) -> None:
    upstream = Upstream(thinking_tool_stream())
    client = client_for(settings, upstream)
    request = LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL])
    events = [event async for event in client.stream(request)]
    kinds = [event.type for event in events]
    assert kinds[0] == "reasoning" and kinds[-2:] == ["usage", "stop"] and kinds.count("stop") == 1
    assert [(e.index, e.id, e.args) for e in events if e.type == "tool_end"] == [
        (2, "toolu_a", {"symbol": "AAPL", "limit": 1}),
        (3, "toolu_b", {"symbol": "MSFT", "limit": 1}),
    ]
    assert (
        "".join(e.text for e in events if e.type == "tool_delta" and e.index == 2) == '{"symbol": "AAPL", "limit": 1}'
    )

    result = await client.complete(request)
    assert (
        result.stop_reason is StopReason.TOOL_USE
        and result.reasoning == "Two quotes."
        and result.text == "Checking both."
    )
    assert (result.usage.input_tokens, result.usage.cache_read_tokens, result.usage.output_tokens) == (40, 100, 55)
    native = result.message.native
    assert native is not None and native.payload[0] == {
        "type": "thinking",
        "thinking": "Two quotes.",
        "signature": "c2ln",
    }
    assert upstream.body["tools"] == [
        {"name": "get_quote", "description": QUOTE_TOOL.description, "input_schema": QUOTE_TOOL.input_schema}
    ]
    assert "tool_choice" not in upstream.body


def history(key: str) -> list[Message]:
    blocks = [
        {"type": "thinking", "thinking": "Two quotes.", "signature": "c2ln"},
        {"type": "text", "text": "Checking both."},
        {"type": "tool_use", "id": "toolu_a", "name": "get_quote", "input": {"symbol": "AAPL"}},
        {"type": "tool_use", "id": "toolu_b", "name": "get_quote", "input": {"symbol": "MSFT"}},
    ]
    assistant = Message(
        role="assistant",
        parts=[
            TextPart("Checking both."),
            ToolCallPart("toolu_a", "get_quote", {"symbol": "AAPL"}),
            ToolCallPart("toolu_b", "get_quote", {"symbol": "MSFT"}),
        ],
        native=NativeTurn("anthropic", key, blocks),
    )
    results = Message.tool_results(
        [
            ToolResultPart("toolu_b", "get_quote", '{"price": 410.2}'),
            ToolResultPart("toolu_a", "get_quote", "symbol not found", is_error=True),
        ]
    )
    return [Message.user("Compare AAPL and MSFT"), assistant, results, Message.user("Keep it short.")]


async def test_native_replay_and_one_user_message_with_all_tool_results(settings: Settings) -> None:
    upstream = Upstream(anthropic_text())
    await client_for(settings, upstream).complete(LLMRequest(messages=history("p2:claude-test")))
    messages = upstream.body["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"][0] == {"type": "thinking", "thinking": "Two quotes.", "signature": "c2ln"}  # verbatim
    assert messages[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_a", "content": "symbol not found", "is_error": True},
        {"type": "tool_result", "tool_use_id": "toolu_b", "content": '{"price": 410.2}'},
        {"type": "text", "text": "Keep it short."},
    ]  # ONE user message: results in call order first, the user's text after

    other = Upstream(anthropic_text())
    await client_for(settings, other).complete(LLMRequest(messages=history("p7:another-model")))
    rebuilt = other.body["messages"][1]["content"]
    assert [block["type"] for block in rebuilt] == ["text", "tool_use", "tool_use"]  # reasoning dropped
    assert rebuilt[1] == {"type": "tool_use", "id": "toolu_a", "name": "get_quote", "input": {"symbol": "AAPL"}}

    # A turn produced by the other protocol is rebuilt as well, with ids both sides accept.
    foreign = history("p2:claude-test")
    foreign[1].native = NativeTurn("openai", "p2:claude-test", {"role": "assistant", "content": "x"})
    foreign[1].parts[1] = ToolCallPart("call:1.a", "get_quote", {"symbol": "AAPL"})
    foreign[2].parts[1] = ToolResultPart("call:1.a", "get_quote", "ok")
    mixed = Upstream(anthropic_text())
    await client_for(settings, mixed).complete(LLMRequest(messages=foreign))
    blocks = mixed.body["messages"]
    assert blocks[1]["content"][1]["id"] == "call_0" and blocks[2]["content"][0]["tool_use_id"] == "call_0"


async def test_rejected_parameters_are_dropped_and_learned(settings: Settings) -> None:
    upstream = Upstream(
        invalid_request("output_config.effort: Extra inputs are not permitted"),
        invalid_request("messages.1.content.0.thinking.signature: Invalid signature in thinking block"),
        anthropic_text("ok"),
    )
    client = client_for(settings, upstream, capabilities={"reasoning_control": "output_config"})
    result = await client.complete(LLMRequest(messages=history("p2:claude-test"), effort="high"))
    assert result.text == "ok" and result.attempts == 3 and result.degraded == ["output_config", "signature"]
    first, second, third = upstream.bodies
    assert "output_config" in first and "output_config" not in second
    assert second["messages"][1]["content"][0]["type"] == "thinking"
    assert [block["type"] for block in third["messages"][1]["content"]] == ["text", "tool_use", "tool_use"]
    assert client.learned_capabilities() == {"reasoning_control": "none", "reasoning_replay": "none"}

    version = Upstream(invalid_request("anthropic-version: 2026-10-21 is not a valid version"), anthropic_text())
    picky = client_for(settings, version)
    await picky.complete(ASK)
    assert version.requests[1].headers["anthropic-version"] == "2023-06-01"
    assert picky.learned_capabilities() == {"anthropic_version": "2023-06-01"}

    official = Upstream(invalid_request("fallbacks: Extra inputs are not permitted"), anthropic_text())
    await client_for(settings, official, base_url=OFFICIAL).complete(ASK)
    assert "fallbacks" in official.bodies[0] and "fallbacks" not in official.bodies[1]
    assert "anthropic-beta" not in official.requests[1].headers


async def test_refusal_pause_and_fallback_are_normal_outcomes(settings: Settings) -> None:
    end = message_end("refusal")
    end[0]["delta"]["stop_details"] = {"type": "refusal", "category": "cyber", "explanation": None}
    refused = Upstream(anthropic_sse([message_start(), *end]))
    result = await client_for(settings, refused).complete(ASK)
    assert result.stop_reason is StopReason.REFUSAL and result.text == "" and result.attempts == 1

    paused = Upstream(anthropic_sse([message_start(), *text_block(0, "Searching"), *message_end("pause_turn")]))
    result = await client_for(settings, paused).complete(ASK)
    assert result.stop_reason is StopReason.PAUSE and result.raw_reason == "pause_turn"

    fallback = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"}}
    served = Upstream(
        anthropic_sse(
            [
                message_start(model="claude-opus-4-8"),
                {"type": "content_block_start", "index": 0, "content_block": fallback},
                {"type": "content_block_stop", "index": 0},
                *text_block(1, "Here is the answer."),
                *message_end(),
            ]
        )
    )
    result = await client_for(settings, served, base_url=OFFICIAL, model="claude-opus-5-5").complete(ASK)
    assert result.fallback_model == "claude-opus-4-8" and result.model == "claude-opus-4-8"
    assert result.text == "Here is the answer."
    native = result.message.native
    assert native is not None and native.payload[0] == fallback  # kept in place for the echo rule

    turn = [
        {"type": "thinking", "thinking": "", "signature": "s1"},
        {"type": "text", "text": "Partial"},
        {"type": "tool_use", "id": "toolu_x", "name": "f", "input": {}},
        {"type": "server_tool_use", "id": "srv_1", "name": "web_search", "input": {}},
        {"type": "web_search_tool_result", "tool_use_id": "srv_1", "content": []},
        {"type": "server_tool_use", "id": "srv_2", "name": "web_search", "input": {}},
        fallback,
        {"type": "thinking", "thinking": "", "signature": "s2"},
        {"type": "text", "text": "Answer"},
    ]
    kept = [block["type"] for block in sanitize_fallback_turn(turn)]
    assert kept == ["text", "server_tool_use", "web_search_tool_result", "fallback", "thinking", "text"]
    assert sanitize_fallback_turn(turn[:3]) == turn[:3]


async def test_mid_stream_errors_and_truncated_streams(settings: Settings) -> None:
    overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    broken = anthropic_sse([message_start(), *text_block(0, "Partial"), overloaded])
    upstream = Upstream(broken, anthropic_text("Complete"))
    client = client_for(settings, upstream)
    received: list[StreamEvent] = []
    with pytest.raises(LLMError) as caught:
        async for event in client.stream(ASK):
            received.append(event)
    assert [event.text for event in received] == ["Partial"] and len(upstream.requests) == 1
    assert caught.value.kind is LLMErrorKind.OVERLOADED

    buffered = Upstream(broken, anthropic_text("Complete"))
    result = await client_for(settings, buffered).complete(ASK)
    assert result.text == "Complete" and result.attempts == 2

    cut = Upstream(anthropic_sse([message_start(), *text_block(0, "Half an ans")]))
    with pytest.raises(LLMError) as truncated:
        await client_for(settings, cut).complete(ASK)
    assert truncated.value.kind is LLMErrorKind.PROTOCOL and len(cut.requests) == 2  # retried once

    shown: list[StreamEvent] = []
    forwarding = Upstream(anthropic_sse([message_start(), *text_block(0, "Half an ans")]))
    with pytest.raises(LLMError):
        await client_for(settings, forwarding).complete(ASK, on_event=shown.append)
    assert len(forwarding.requests) == 1 and [event.text for event in shown] == ["Half an ans"]


async def test_non_sse_endpoints_and_http_200_error_bodies(settings: Settings) -> None:
    # ``data:`` lines without ``event:`` lines: the SDK yields nothing, so the body is fetched unstreamed.
    data_only = "".join(
        f"data: {json.dumps(event)}\n\n" for event in [message_start(), *text_block(0, "x"), *message_end()]
    )
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "third-party-model",
        "content": [
            {"type": "text", "text": "Unstreamed answer"},
            {"type": "tool_use", "id": "toolu_1", "name": "get_quote", "input": {"symbol": "AAPL", "limit": 1}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 20, "output_tokens": 8},
    }
    upstream = Upstream(
        httpx2.Response(200, content=data_only.encode(), headers={"content-type": "text/event-stream"}),
        json_reply(200, message),
    )
    client = client_for(settings, upstream)
    result = await client.complete(LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL]))
    assert result.text == "Unstreamed answer" and result.stop_reason is StopReason.TOOL_USE
    assert result.tool_calls == [ToolCallPart("toolu_1", "get_quote", {"symbol": "AAPL", "limit": 1})]
    assert "stream" not in upstream.bodies[1] and client.learned_capabilities() == {"streaming": False}

    disguised = Upstream(
        json_reply(200, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
    )
    with pytest.raises(LLMError) as caught:
        await client_for(settings, disguised).complete(ASK)
    assert caught.value.kind is LLMErrorKind.AUTH and len(disguised.requests) == 2


async def test_http_errors_and_model_listing(settings: Settings) -> None:
    body = {"type": "error", "error": {"type": "authentication_error", "message": f"invalid x-api-key {ANTHROPIC_KEY}"}}
    rejected = Upstream(httpx2.Response(401, json=body, headers={"request-id": "req_7"}))
    with pytest.raises(LLMError) as caught:
        await client_for(settings, rejected).complete(ASK)
    error = caught.value
    assert (
        error.kind is LLMErrorKind.AUTH
        and error.request_id == "req_7"
        and error.provider_code == "authentication_error"
    )
    assert ANTHROPIC_KEY not in error.message and len(rejected.requests) == 1

    listing = Upstream(
        json_reply(
            200, {"data": [{"id": "claude-opus-5-5", "type": "model"}, {"id": "claude-haiku-5-5"}], "has_more": False}
        )
    )
    assert await client_for(settings, listing).list_models() == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert listing.requests[0].url.path == "/v1/models" and listing.requests[0].headers["x-api-key"] == ANTHROPIC_KEY
    assert await client_for(settings, Upstream(json_reply(404, {"detail": "Not Found"}))).list_models() == []

    with pytest.raises(LLMError) as unsupported:
        await client_for(settings, Upstream(anthropic_text()), capabilities={"tools": False}).complete(
            LLMRequest(messages=ASK.messages, tools=[QUOTE_TOOL])
        )
    assert unsupported.value.kind is LLMErrorKind.TOOLS_UNSUPPORTED


@pytest.mark.parametrize("again", [True, False])
async def test_tool_calls_of_a_model_that_was_replaced_are_not_executed(settings: Settings, again: bool) -> None:
    """After a mid-output fallback the earlier model's tool calls are void: they must not be echoed, so an
    order placed for one of them would be placed a second time by the model that took over."""
    fallback = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"}}
    after = tool_block(3, "toolu_new", "get_quote", '{"symbol":"AAPL","limit":1}') if again else []
    upstream = Upstream(
        anthropic_sse(
            [
                message_start(model="claude-opus-5-5"),
                *tool_block(0, "toolu_old", "get_quote", '{"symbol":"AAPL","limit":1}'),
                {"type": "content_block_start", "index": 1, "content_block": fallback},
                {"type": "content_block_stop", "index": 1},
                *text_block(2, "Taking over."),
                *after,
                *message_end("tool_use" if again else "end_turn"),
            ]
        )
    )
    result = await client_for(settings, upstream, base_url=OFFICIAL, model="claude-opus-5-5").complete(ASK)
    assert [call.id for call in result.message.tool_calls] == (["toolu_new"] if again else [])
    assert result.stop_reason is (StopReason.TOOL_USE if again else StopReason.END)
    assert result.text == "Taking over."


async def test_ids_repeated_by_another_server_are_sent_as_distinct_calls(settings: Settings) -> None:
    """A server that sends no ids gets call_0 in every turn. Claude refuses a history with repeated ids."""
    messages = [Message.user("Go")]
    for turn in range(3):
        call = ToolCallPart(id="call_0", name="get_quote", args={"symbol": f"S{turn}", "limit": 1})
        answer = ToolResultPart(tool_call_id="call_0", name="get_quote", content=f"result {turn}")
        messages += [Message(role="assistant", parts=[call]), Message(role="tool", parts=[answer])]
    upstream = Upstream(anthropic_text())
    await client_for(settings, upstream).complete(LLMRequest(messages=messages))
    blocks = [block for message in upstream.body["messages"] for block in message["content"] if isinstance(block, dict)]
    calls = [block for block in blocks if block["type"] == "tool_use"]
    results = [block for block in blocks if block["type"] == "tool_result"]
    assert len({call["id"] for call in calls}) == 3
    assert [call["id"] for call in calls] == [result["tool_use_id"] for result in results]
    assert [call["input"]["symbol"] for call in calls] == ["S0", "S1", "S2"]
