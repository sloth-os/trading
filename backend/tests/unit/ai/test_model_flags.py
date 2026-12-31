"""What one model cannot do is no matter of the other models of its provider, nor of the users who share it. The calls
go through the wire client to an endpoint whose answers depend on the model."""

from __future__ import annotations

import functools
import json

import httpx2
import pytest

from app.ai import providers as providers_module
from app.ai.providers import ProviderService, ProviderUpdate
from app.ai.service import LLMService
from app.core.config import Settings
from app.db.models import LLMProvider
from app.db.session import Database
from app.llm.types import LLMError, LLMErrorKind, LLMRequest, Message
from tests.unit.ai.ai_support import AIStack, make_stack
from tests.unit.llm.helpers import QUOTE_TOOL, Upstream, chunk, make_factory, sse, text_stream
from tests.unit.sim.fakes import make_user

ABLE, TEXT_ONLY, PICKY = "able", "text-only", "picky"
WITH_TOOLS = LLMRequest(messages=[Message.user("What is AAA worth?")], tools=[QUOTE_TOOL])


class Endpoint(Upstream):
    """``text-only`` refuses calls with tools, as local servers do; ``picky`` knows another name for the token limit."""

    def __init__(self) -> None:
        super().__init__(self.answer)
        self.without_tools = {TEXT_ONLY}

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if body["model"] == PICKY and "max_tokens" in body:
            message = "Unsupported parameter: 'max_tokens' is not supported with this model."
            return httpx2.Response(400, json={"error": {"message": message, "param": "max_tokens"}})
        if "tools" not in body:
            return text_stream('{"answer": "ok"}')
        if body["model"] in self.without_tools:
            return httpx2.Response(400, json={"error": {"message": f"{body['model']} does not support tools"}})
        function = {"name": body["tools"][0]["function"]["name"], "arguments": '{"text": "ping"}'}
        call = {"index": 0, "id": "c1", "type": "function", "function": function}
        return sse([chunk({"role": "assistant", "tool_calls": [call]}), chunk({}, "tool_calls")])


@pytest.fixture
def endpoint() -> Endpoint:
    return Endpoint()


@pytest.fixture
def stack(db: Database, settings: Settings, endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch) -> AIStack:
    stack, factory = make_stack(db, settings), make_factory(settings, endpoint)
    stack.providers = ProviderService(db, stack.box, lambda: factory, lambda: settings, stack.meter)
    stack.llm = LLMService(stack.providers, stack.meter, lambda: factory)
    at_once = functools.partial(providers_module.probe_capabilities, spacing_s=0)
    monkeypatch.setattr(providers_module, "probe_capabilities", at_once)
    return stack


@pytest.fixture
async def alice(db: Database) -> int:
    return await make_user(db, "alice")


async def _works(stack: AIStack, user_id: int, provider_id: int, model: str | None = None) -> bool:
    """Whether a call with tools is answered."""
    try:
        call = await stack.llm.begin(user_id, "chat", provider_id=provider_id, model=model)
        await stack.llm.complete(call, WITH_TOOLS)
    except LLMError as error:
        assert error.kind is LLMErrorKind.TOOLS_UNSUPPORTED
        return False
    return True


@pytest.mark.parametrize("shared", [False, True])
async def test_a_model_without_tools_does_not_switch_them_off_for_the_others(
    stack: AIStack, db: Database, alice: int, shared: bool
) -> None:
    bob = await make_user(db, "bob") if shared else alice
    provider_id = await stack.add_provider(None if shared else alice, default_model=ABLE, shared=shared)
    assert not await _works(stack, bob, provider_id, TEXT_ONLY)
    assert await _works(stack, alice, provider_id) and await _works(stack, alice, provider_id, PICKY)


async def test_an_endpoint_that_has_learned_to_call_tools_is_believed(
    stack: AIStack, endpoint: Endpoint, alice: int
) -> None:
    provider_id = await stack.add_provider(alice, default_model=TEXT_ONLY)
    assert not await _works(stack, alice, provider_id)
    endpoint.without_tools.clear()
    assert await _works(stack, alice, provider_id)


async def test_a_check_speaks_of_the_model_it_was_made_with(stack: AIStack, endpoint: Endpoint, alice: int) -> None:
    provider_id = await stack.add_provider(alice, default_model=TEXT_ONLY)
    assert (await stack.providers.probe_capabilities(alice, alice, provider_id)).flags["tools"] is False
    asked = len(endpoint.requests)
    assert not await _works(stack, alice, provider_id) and len(endpoint.requests) == asked, "known: nothing is sent"
    assert not (await stack.providers.get(alice, provider_id)).effective_capabilities["tools"]

    assert await _works(stack, alice, provider_id, ABLE)
    changed = await stack.providers.update(alice, provider_id, ProviderUpdate(default_model=ABLE))
    assert changed.effective_capabilities["tools"] and await _works(stack, alice, provider_id)
    assert not await _works(stack, alice, provider_id, TEXT_ONLY)

    # A second check finds what the endpoint can do now.
    endpoint.without_tools.clear()
    await stack.providers.update(alice, provider_id, ProviderUpdate(default_model=TEXT_ONLY))
    assert (await stack.providers.probe_capabilities(alice, alice, provider_id)).flags["tools"] is True
    assert await _works(stack, alice, provider_id)


async def test_what_a_model_refuses_by_name_is_not_sent_to_it_again(
    stack: AIStack, endpoint: Endpoint, alice: int
) -> None:
    provider_id = await stack.add_provider(alice, default_model=ABLE)

    async def sent(model: str) -> list[str]:
        before = len(endpoint.requests)
        assert await _works(stack, alice, provider_id, model)
        return [name for body in endpoint.bodies[before:] for name in body if name.startswith("max_")]

    assert await sent(PICKY) == ["max_tokens", "max_completion_tokens"]
    assert await sent(PICKY) == ["max_completion_tokens"]
    assert await sent(ABLE) == ["max_tokens"]

    # The overrides of the user hold for every model and leave the rest alone, another address starts afresh.
    await stack.providers.update(alice, provider_id, ProviderUpdate(capabilities={"parallel_tool_calls_param": False}))
    for model in (PICKY, ABLE):
        kept = (await stack.providers.resolve(alice, provider_id, model=model)).endpoint.capabilities
        assert kept["user"] == {"parallel_tool_calls_param": False} and ("learned" in kept) == (model == PICKY)
    await stack.providers.update(alice, provider_id, ProviderUpdate(base_url="https://llm.example.com/v2"))
    async with stack.db.read_session() as session:
        row = await session.get(LLMProvider, provider_id)
    assert row is not None and row.capabilities == {"user": {"parallel_tool_calls_param": False}}


async def test_an_answer_of_the_old_address_teaches_nothing_about_the_new_one(stack: AIStack, alice: int) -> None:
    provider_id = await stack.add_provider(alice, default_model=PICKY)
    before = await stack.providers.resolve(alice)
    await stack.providers.update(alice, provider_id, ProviderUpdate(base_url="https://other.example.com/v1"))
    await stack.providers.record_learned(before, {"max_tokens_param": "max_completion_tokens"})
    assert "learned" not in (await stack.providers.resolve(alice)).endpoint.capabilities
