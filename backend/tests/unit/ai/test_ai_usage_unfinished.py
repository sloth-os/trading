"""Tokens a provider spent on an answer nobody waited for still count: cancelled, broken and repeated requests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest

from app.core.config import Settings
from app.core.errors import RateLimited
from app.db.models import User
from app.db.session import Database
from app.llm.factory import LLMFactory
from app.llm.toolloop import LoopLimits
from app.llm.types import LLMError, LLMRequest, Message
from tests.unit.ai.ai_support import AIStack, make_stack
from tests.unit.sim.fakes import make_user

PROMPT = "p" * 4000


def _chunk(text: str) -> bytes:
    choice = {"index": 0, "delta": {"content": text}, "finish_reason": None}
    return f"data: {json.dumps({'id': 'c1', 'choices': [choice]})}\n\n".encode()


def _anthropic(kind: str, **fields: Any) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **fields})}\n\n".encode()


def _stream(*pieces: bytes, hang: bool) -> Callable[[httpx2.Request], httpx2.Response]:
    async def body() -> AsyncIterator[bytes]:
        for piece in pieces:
            yield piece
        if hang:
            await asyncio.sleep(3600)

    return lambda _request: httpx2.Response(200, content=body(), headers={"content-type": "text/event-stream"})


BROKEN = b'data: {"error":{"message":"overloaded","type":"server_error"}}\n\n'


@pytest.fixture
async def alice(db: Database) -> int:
    return await make_user(db, "alice")


@pytest.fixture
def stack(db: Database, settings: Settings) -> AIStack:
    return make_stack(db, settings)


def _serve(stack: AIStack, settings: Settings, handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
    factory = LLMFactory(settings, transport=httpx2.MockTransport(handler))
    stack.providers._factory = lambda: factory  # type: ignore[assignment]
    stack.llm._factory = lambda: factory  # type: ignore[assignment]


async def _disconnect_after_text(stack: AIStack, user_id: int, provider_id: int) -> None:
    """Read the first text and go away, like a client that closes its event stream."""
    call = await stack.llm.begin(user_id, "copilot", provider_id=provider_id)
    seen = asyncio.Event()
    turn = asyncio.create_task(
        stack.llm.tool_loop(
            call,
            system="",
            messages=[Message.user(PROMPT)],
            tools=[],
            execute=lambda _call: None,
            limits=LoopLimits(),
            on_event=lambda event: seen.set() if event.type == "text" else None,
        )
    )
    await asyncio.wait_for(seen.wait(), 30)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn


async def test_disconnecting_early_does_not_get_around_the_allowance(
    stack: AIStack, alice: int, settings: Settings, db: Database
) -> None:
    _serve(stack, settings, _stream(_chunk("x" * 400), hang=True))
    shared = await stack.add_provider(None, "Shared", default_model="m", shared=True)
    await _disconnect_after_text(stack, alice, shared)
    (row,) = await stack.usage_rows()
    assert row.status == "canceled"
    assert row.input_tokens >= 1000 and row.output_tokens == 100
    async with db.write_session() as session:
        user = await session.get(User, alice)
        assert user is not None
        user.llm_daily_token_limit = 1100
    with pytest.raises(RateLimited) as used_up:
        await stack.llm.begin(alice, "copilot", provider_id=shared)
    assert used_up.value.code == "llm_quota_exceeded"


async def test_reported_input_tokens_are_used_when_an_answer_is_cut(
    stack: AIStack, alice: int, settings: Settings
) -> None:
    start = {"id": "m", "type": "message", "role": "assistant", "model": "claude-test", "content": []}
    usage = {"input_tokens": 700, "cache_read_input_tokens": 300, "output_tokens": 1}
    _serve(
        stack,
        settings,
        _stream(
            _anthropic("message_start", message={**start, "usage": usage}),
            _anthropic("content_block_start", index=0, content_block={"type": "text", "text": ""}),
            _anthropic("content_block_delta", index=0, delta={"type": "text_delta", "text": "y" * 200}),
            hang=True,
        ),
    )
    shared = await stack.add_provider(None, "Claude", protocol="anthropic", default_model="claude-test", shared=True)
    await _disconnect_after_text(stack, alice, shared)
    (row,) = await stack.usage_rows()
    assert (row.input_tokens, row.cache_read_tokens, row.output_tokens) == (700, 300, 50)


async def test_a_broken_answer_and_the_attempts_before_success_are_counted(
    stack: AIStack, alice: int, settings: Settings, db: Database
) -> None:
    shared = await stack.add_provider(None, "Shared", default_model="m", shared=True)
    async with db.write_session() as session:
        user = await session.get(User, alice)
        assert user is not None
        user.llm_daily_token_limit = 1_000_000  # enough for all of them
    request = LLMRequest(messages=[Message.user(PROMPT)])
    _serve(stack, settings, _stream(_chunk("z" * 80), BROKEN, hang=False))
    call = await stack.llm.begin(alice, "copilot", provider_id=shared)
    with pytest.raises(LLMError):
        await stack.llm.complete(call, request, on_event=lambda _event: None)
    (row,) = await stack.usage_rows()
    assert row.status == "error" and row.input_tokens >= 1000 and row.output_tokens == 20

    answers = [
        _stream(_chunk("z" * 80), BROKEN, hang=False),
        _stream(
            _chunk("fine"),
            b'data: {"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":900,"completion_tokens":3}}\n\ndata: [DONE]\n\n',
            hang=False,
        ),
    ]
    _serve(stack, settings, lambda upstream: answers.pop(0)(upstream))
    call = await stack.llm.begin(alice, "copilot", provider_id=shared)
    result = await stack.llm.complete(call, request)
    assert result.message.text == "fine" and result.attempts == 2
    _first, good, broken = await stack.usage_rows()
    assert (good.status, good.input_tokens, good.output_tokens) == ("ok", 900, 3)
    assert (broken.status, broken.error_code, broken.output_tokens) == ("error", "incomplete", 20)


async def test_a_request_that_never_reached_the_provider_costs_nothing(
    stack: AIStack, alice: int, settings: Settings
) -> None:
    shared = await stack.add_provider(None, "Shared", default_model="m", shared=True)
    _serve(stack, settings, lambda _request: httpx2.Response(401, json={"error": {"message": "bad key"}}))
    call = await stack.llm.begin(alice, "copilot", provider_id=shared)
    with pytest.raises(LLMError):
        await stack.llm.complete(call, LLMRequest(messages=[Message.user(PROMPT)]))
    (row,) = await stack.usage_rows()
    assert row.status == "error" and row.input_tokens == row.output_tokens == 0


@pytest.mark.parametrize("flow", ["complete", "tool_loop"])
@pytest.mark.parametrize("failure", ["refused key", "unreachable"])
async def test_errors_of_a_shared_provider_do_not_describe_its_connection(
    stack: AIStack, alice: int, settings: Settings, flow: str, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Users may use a shared provider but not read where it is or which account pays for it."""

    def answer(_request: httpx2.Request) -> httpx2.Response:
        if failure == "unreachable":
            raise httpx2.ConnectError("connect call failed ('10.9.8.7', 443)")
        return httpx2.Response(401, json={"error": {"message": "key of org-acme rejected"}})

    async def failed(provider_id: int) -> str:
        call = await stack.llm.begin(alice, "copilot", provider_id=provider_id)
        request = LLMRequest(messages=[Message.user("Hello")])
        if flow == "complete":
            with pytest.raises(LLMError) as raised:
                await stack.llm.complete(call, request)
            return f"{raised.value.message} {raised.value} {raised.value.to_dict()}"
        result = await stack.llm.tool_loop(
            call, system="", messages=request.messages, tools=[], execute=lambda _call: None
        )
        assert result.error is not None
        return f"{result.error.message} {result.error} {result.notice}"

    _serve(stack, settings, answer)
    shared = await stack.add_provider(None, "House model", default_model="m", shared=True)
    shown = await failed(shared)
    assert "House model" in shown
    assert not [secret for secret in ("llm.example.com", "10.9.8.7", "org-acme") if secret in shown]
    assert "llm.example.com" in caplog.text, "the operator finds the details in the log"
    # On an own provider the details are what the user needs.
    assert "llm.example.com" in await failed(await stack.add_provider(alice, "Own", default_model="m"))
