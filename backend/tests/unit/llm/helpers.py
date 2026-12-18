"""Offline fixtures for the LLM wire tests: recorded-style SSE bodies and a scripted upstream."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2

from app.core.config import Settings
from app.llm.factory import LLMFactory
from app.llm.guard import Resolver
from app.llm.types import EndpointConfig, ToolSpec

OPENAI_KEY = "sk-test-0123456789abcdef"
ANTHROPIC_KEY = "sk-ant-test-0123456789abcdef"

QUOTE_TOOL = ToolSpec(
    name="get_quote",
    description="Latest price of a symbol.",
    input_schema={
        "type": "object",
        "properties": {"symbol": {"type": "string"}, "limit": {"type": "integer", "minimum": 1}},
        "required": ["symbol", "limit"],
        "additionalProperties": False,
    },
)

Reply = httpx2.Response | Exception | Callable[[httpx2.Request], httpx2.Response]


def sse(chunks: list[dict[str, Any]], *, done: bool = True) -> httpx2.Response:
    """An OpenAI-style event stream."""
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + ("data: [DONE]\n\n" if done else "")
    return httpx2.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def anthropic_sse(events: list[dict[str, Any]]) -> httpx2.Response:
    """An Anthropic-style event stream (``event:`` and ``data:`` lines)."""
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def chunk(delta: dict[str, Any] | None = None, finish: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": "c1", "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}], **extra}


def text_stream(text: str = "Hello", *, usage: bool = True) -> httpx2.Response:
    chunks = [chunk({"role": "assistant", "content": text}), chunk({}, "stop")]
    if usage:
        chunks.append({"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}})
    return sse(chunks)


def message_start(model: str = "claude-test", **usage: int) -> dict[str, Any]:
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": []}
    return {"type": "message_start", "message": {**message, "usage": usage or {"input_tokens": 11, "output_tokens": 1}}}


def text_block(index: int, text: str) -> list[dict[str, Any]]:
    return [
        {"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": index},
    ]


def tool_block(index: int, call_id: str, name: str, *fragments: str) -> list[dict[str, Any]]:
    start = {"type": "tool_use", "id": call_id, "name": name, "input": {}}
    deltas = [
        {"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": piece}}
        for piece in fragments
    ]
    return [
        {"type": "content_block_start", "index": index, "content_block": start},
        *deltas,
        {"type": "content_block_stop", "index": index},
    ]


def message_end(stop_reason: str = "end_turn", **usage: int) -> list[dict[str, Any]]:
    delta = {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None}}
    return [{**delta, "usage": usage or {"output_tokens": 9}}, {"type": "message_stop"}]


def anthropic_text(text: str = "Hello") -> httpx2.Response:
    return anthropic_sse([message_start(), *text_block(0, text), *message_end()])


class Upstream:
    """A scripted endpoint: replies are served in order (the last one repeats); requests are recorded."""

    def __init__(self, *replies: Reply) -> None:
        self._replies = list(replies)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        position = min(len(self.requests), len(self._replies)) - 1
        reply = self._replies[position]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx2.Response):
            # A fresh object per request: a response body can be consumed only once.
            return httpx2.Response(reply.status_code, headers=reply.headers, content=reply.content)
        return reply(request)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]

    @property
    def body(self) -> dict[str, Any]:
        return self.bodies[-1]

    @property
    def headers(self) -> httpx2.Headers:
        return self.requests[-1].headers


def make_factory(settings: Settings, upstream: Upstream, *, resolver: Resolver | None = None) -> LLMFactory:
    return LLMFactory(settings, transport=httpx2.MockTransport(upstream), resolver=resolver)


def openai_endpoint(**overrides: Any) -> EndpointConfig:
    fields: dict[str, Any] = {
        "protocol": "openai",
        "base_url": "https://llm.example.test/v1",
        "api_key": OPENAI_KEY,
        "model": "test-model",
        "key": "p1:test-model",
    }
    return EndpointConfig(**{**fields, **overrides})


def anthropic_endpoint(**overrides: Any) -> EndpointConfig:
    fields: dict[str, Any] = {
        "protocol": "anthropic",
        "base_url": "https://claude.example.test",
        "api_key": ANTHROPIC_KEY,
        "model": "claude-test",
        "key": "p2:claude-test",
    }
    return EndpointConfig(**{**fields, **overrides})


def no_sleep_recorder() -> tuple[list[float], Callable[[float], Any]]:
    """A sleep replacement that records the requested delays and returns at once."""
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    return delays, sleep
