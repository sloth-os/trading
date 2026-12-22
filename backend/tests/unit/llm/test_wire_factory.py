"""The retry loop, history repair, the factory, environment scrubbing and start-up registration."""

from __future__ import annotations

import json
import sys
import types
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from app.api.state import AppContext
from app.core.config import Settings
from app.llm.anthropic_messages import AnthropicMessagesClient
from app.llm.factory import LLMFactory, scrub_sdk_environment
from app.llm.openai_chat import OpenAIChatClient
from app.llm.retry import BACKGROUND
from app.llm.types import (
    EndpointConfig,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    StreamEvent,
    ToolCallPart,
    ToolResultPart,
)
from app.llm.wire import SafeIds, repair_history

from .helpers import (
    Upstream,
    anthropic_endpoint,
    anthropic_text,
    make_factory,
    no_sleep_recorder,
    openai_endpoint,
    text_stream,
)

ASK = LLMRequest(messages=[Message.user("hi")])


def error_reply(status: int, message: str = "try later", **headers: str) -> httpx2.Response:
    return httpx2.Response(status, json={"error": {"message": message}}, headers=headers)


def retrying_client(settings: Settings, upstream: Upstream, **options: Any) -> tuple[OpenAIChatClient, list[float]]:
    delays, sleep = no_sleep_recorder()
    factory = make_factory(settings, upstream)
    client = OpenAIChatClient(openai_endpoint(), factory.http_client, sleep=sleep, rng=lambda: 1.0, **options)
    return client, delays


async def test_transient_failures_are_retried_with_backoff(settings: Settings) -> None:
    upstream = Upstream(error_reply(529), httpx2.ConnectError("connection refused"), text_stream("ok"))
    client, delays = retrying_client(settings, upstream)
    result = await client.complete(ASK)
    assert result.text == "ok" and result.attempts == 3
    assert delays == [0.5, 1.0]  # exponential, jitter at its maximum

    exhausted = Upstream(error_reply(500))
    client, delays = retrying_client(settings, exhausted)
    with pytest.raises(LLMError) as caught:
        await client.complete(ASK)
    assert caught.value.kind is LLMErrorKind.SERVER and len(exhausted.requests) == 3 and len(delays) == 2

    background = Upstream(error_reply(503))
    client, _ = retrying_client(settings, background, retry_policy=BACKGROUND)
    with pytest.raises(LLMError):
        await client.complete(ASK)
    assert len(background.requests) == 5


async def test_retry_after_is_honoured_up_to_the_cap(settings: Settings) -> None:
    upstream = Upstream(error_reply(429, "slow down", **{"retry-after": "4"}), text_stream("ok"))
    client, delays = retrying_client(settings, upstream)
    assert (await client.complete(ASK)).text == "ok"
    assert delays == [4.25]

    long_wait = Upstream(error_reply(429, "slow down", **{"retry-after": "3600"}))
    client, delays = retrying_client(settings, long_wait)
    with pytest.raises(LLMError) as caught:
        await client.complete(ASK)
    assert caught.value.kind is LLMErrorKind.RATE_LIMIT and caught.value.retry_after == 3600.0
    assert len(long_wait.requests) == 1 and delays == []

    told_not_to = Upstream(error_reply(503, "down for maintenance", **{"x-should-retry": "false"}))
    client, _ = retrying_client(settings, told_not_to)
    with pytest.raises(LLMError):
        await client.complete(ASK)
    assert len(told_not_to.requests) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_request_problems_are_never_retried(settings: Settings, status: int) -> None:
    upstream = Upstream(error_reply(status, "no"))
    client, delays = retrying_client(settings, upstream)
    with pytest.raises(LLMError) as caught:
        await client.complete(ASK)
    assert not caught.value.retryable and len(upstream.requests) == 1 and delays == []


async def test_stream_retries_before_output_and_async_sinks_are_awaited(settings: Settings) -> None:
    upstream = Upstream(error_reply(502), text_stream("ok"))
    client, _ = retrying_client(settings, upstream)
    events = [event async for event in client.stream(ASK)]
    assert [event.type for event in events] == ["text", "usage", "stop"] and len(upstream.requests) == 2

    seen: list[str] = []

    async def sink(event: StreamEvent) -> None:
        seen.append(event.type)

    await client.complete(ASK, on_event=sink)
    assert seen == ["text", "usage", "stop"]
    with pytest.raises(LLMError) as empty:
        await client.complete(LLMRequest(messages=[]))
    assert empty.value.kind is LLMErrorKind.INVALID_REQUEST


async def test_stopping_early_closes_the_upstream_response(settings: Settings) -> None:
    closed: list[bool] = []

    class Body(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for number in range(1000):
                piece = {"choices": [{"index": 0, "delta": {"content": f"token {number} "}, "finish_reason": None}]}
                yield f"data: {json.dumps(piece)}\n\n".encode()

        async def aclose(self) -> None:
            closed.append(True)

    def endless(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    factory = LLMFactory(settings, transport=httpx2.MockTransport(endless))
    stream = factory.client_for(openai_endpoint()).stream(ASK)
    first = await anext(stream)
    assert first.type == "text" and not closed
    await stream.aclose()  # type: ignore[attr-defined]
    assert closed == [True]
    await factory.aclose()


def test_history_repair_and_safe_ids() -> None:
    calls = [ToolCallPart("a", "f"), ToolCallPart("b", "g")]
    assistant = Message(role="assistant", parts=list(calls))
    well_formed = [
        Message.user("q"),
        assistant,
        Message.tool_results([ToolResultPart("a", "f", "1"), ToolResultPart("b", "g", "2")]),
    ]
    assert repair_history(well_formed) == well_formed

    repaired = repair_history(
        [
            Message.user("q"),
            assistant,
            Message.tool_results([ToolResultPart("b", "g", "2"), ToolResultPart("x", "h", "?")]),
            Message.user("next"),
        ]
    )
    results = repaired[2].parts
    assert [(part.tool_call_id, part.is_error) for part in results if isinstance(part, ToolResultPart)] == [
        ("a", True),
        ("b", False),
    ]
    unanswered = repair_history([Message.user("q"), assistant, Message.user("next")])
    assert [message.role for message in unanswered] == ["user", "assistant", "tool", "user"]
    assert [message.role for message in repair_history([Message.user("q"), assistant])] == ["user", "assistant", "tool"]
    orphan_only = repair_history([Message.user("q"), Message.tool_results([ToolResultPart("x", "h", "?")])])
    assert [message.role for message in orphan_only] == ["user"]

    ids = SafeIds()
    ids.native("call:native.1")
    assert ids.result("call:native.1") == "call:native.1"  # the endpoint's own ids are never rewritten
    assert ids.rebuilt("toolu_01AbC") == "toolu_01AbC"
    assert ids.rebuilt("functions.get_quote:0") == "call_0" and ids.rebuilt("x" * 80) == "call_1"
    assert ids.result("functions.get_quote:0") == "call_0" and ids.known("x" * 80) and not ids.known("never-seen")


def test_environment_scrubbing(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    environment = {
        "OPENAI_ORG_ID": "org-operator",
        "OPENAI_CUSTOM_HEADERS": "X-Operator: 1",
        "ANTHROPIC_CUSTOM_HEADERS": "X-Operator: 1",
        "ANTHROPIC_BASE_URL": "https://internal-gateway.example.test",
        "anthropic_profile": "work",
        "SQ_LOG_LEVEL": "INFO",
        "PATH": "/usr/bin",
    }
    removed = scrub_sdk_environment(environment)
    assert removed == [
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_CUSTOM_HEADERS",
        "OPENAI_CUSTOM_HEADERS",
        "OPENAI_ORG_ID",
        "anthropic_profile",
    ]
    assert environment == {"SQ_LOG_LEVEL": "INFO", "PATH": "/usr/bin"}
    assert scrub_sdk_environment(environment) == []

    import os

    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-operator")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Operator: 1")
    LLMFactory(settings, transport=httpx2.MockTransport(Upstream(text_stream())))
    assert not [name for name in os.environ if name.startswith(("OPENAI_", "ANTHROPIC_"))]


async def test_operator_environment_never_reaches_a_request(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "org-operator")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-operator")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Operator-Secret: one")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Operator-Secret: two")
    openai_upstream, anthropic_upstream = Upstream(text_stream()), Upstream(anthropic_text())
    await make_factory(settings, openai_upstream).client_for(openai_endpoint()).complete(ASK)
    await make_factory(settings, anthropic_upstream).client_for(anthropic_endpoint()).complete(ASK)
    for upstream in (openai_upstream, anthropic_upstream):
        names = set(upstream.headers)
        assert "x-operator-secret" not in names and "openai-organization" not in names and "openai-project" not in names
        assert "cookie" not in names


@pytest.mark.settings(llm_request_timeout_seconds=42.0)
async def test_factory_builds_clients_per_protocol(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    factory = make_factory(settings, Upstream(text_stream()))
    assert isinstance(factory.client_for(openai_endpoint()), OpenAIChatClient)
    claude = factory.client_for(anthropic_endpoint(params={"timeout_s": 5}))
    assert isinstance(claude, AnthropicMessagesClient) and claude._deadline_seconds == 5.0
    default = factory.client_for(anthropic_endpoint())
    assert isinstance(default, AnthropicMessagesClient) and default._deadline_seconds == 42.0
    assert factory.http_client.follow_redirects is False and factory.http_client.trust_env is False

    demo = EndpointConfig(protocol="demo", base_url="", api_key="", model="demo")
    monkeypatch.setitem(sys.modules, "app.llm.demo", None)  # the demo module is not importable
    with pytest.raises(LLMError) as unavailable:
        factory.client_for(demo)
    assert unavailable.value.kind is LLMErrorKind.CONFIG

    module = types.ModuleType("app.llm.demo")
    module.create_client = lambda endpoint: ("demo client", endpoint)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.llm.demo", module)
    assert factory.client_for(demo) == ("demo client", demo)

    with pytest.raises(LLMError) as unknown:
        factory.client_for(EndpointConfig(protocol="responses", base_url="https://h.test", api_key="k", model="m"))
    assert unknown.value.kind is LLMErrorKind.CONFIG
    await factory.aclose()
    assert factory.http_client.is_closed


@pytest.mark.settings(demo_llm_enabled=False)
def test_demo_provider_can_be_disabled(settings: Settings) -> None:
    factory = LLMFactory(settings, transport=httpx2.MockTransport(Upstream(text_stream())))
    with pytest.raises(LLMError) as caught:
        factory.client_for(EndpointConfig(protocol="demo", base_url="", api_key="", model="demo"))
    assert caught.value.kind is LLMErrorKind.CONFIG and "disabled" in caught.value.message


def test_endpoint_configuration_never_shows_its_key() -> None:
    endpoint = openai_endpoint(api_key="sk-very-secret-value-123456")
    assert "sk-very-secret-value-123456" not in repr(endpoint) and "sk-very-secret-value-123456" not in str(endpoint)


async def test_the_application_registers_the_factory(app: FastAPI, context: AppContext) -> None:
    assert isinstance(context.llm_factory, LLMFactory)
    assert context.service("llm") is context.llm_factory
    assert not context.llm_factory.http_client.is_closed


@pytest.mark.parametrize("status", [400, 500])
async def test_an_endlessly_nested_error_body_is_an_ordinary_failure(settings: Settings, status: int) -> None:
    for body in (b"[" * 200_000, b'{"error":' * 100_000 + b"1" + b"}" * 100_000):
        upstream = Upstream(httpx2.Response(status, content=body, headers={"content-type": "application/json"}))
        client, _delays = retrying_client(settings, upstream)
        with pytest.raises(LLMError) as failure:
            await client.complete(ASK)
        assert failure.value.status == status
