"""The structured-output ladder on scripted clients, plus one pass through the real OpenAI wire client."""

from __future__ import annotations

import json
from typing import Any, Literal

import httpx2
import pytest
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.llm.capabilities import Capabilities
from app.llm.demo import DemoClient, ScriptedClient, ScriptStep
from app.llm.openai_chat import OpenAIChatClient
from app.llm.structured import (
    MAX_OUTPUT_TOKENS_CEILING,
    Refused,
    StructuredError,
    response_schema,
    schema_violations,
    structured,
)
from app.llm.types import (
    EndpointConfig,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMResult,
    Message,
    StopReason,
    StreamEvent,
    ToolSpec,
    Usage,
)

from .helpers import Upstream, chunk, make_factory, no_sleep_recorder, openai_endpoint, sse, text_stream


class Plan(BaseModel):
    action: Literal["buy", "sell", "hold"]
    size_pct: float = Field(ge=0, le=100)


class Idea(BaseModel):
    symbol: str
    plan: Plan
    notes: list[str]


GOOD = '{"symbol": "AAPL", "plan": {"action": "buy", "size_pct": 5}, "notes": ["momentum"]}'
BAD = '{"symbol": "AAPL", "plan": {"action": "yolo", "size_pct": 500}, "notes": []}'
OPENAI = EndpointConfig(protocol="openai", base_url="https://llm.example.test/v1", api_key="", model="m", key="k")
NATIVE = Capabilities(json_schema=True)
JSON_MODE = Capabilities(json_schema=False, json_object=True)
PROMPT_ONLY = Capabilities(json_schema=False, json_object=False)
USAGE = Usage(input_tokens=10, output_tokens=4)


def ask(**fields: Any) -> LLMRequest:
    return LLMRequest(messages=[Message.user("Give me one idea.")], system="You are an analyst.", **fields)


def scripted(steps: list[Any], capabilities: Capabilities = NATIVE) -> ScriptedClient:
    return ScriptedClient(steps, endpoint=OPENAI, capabilities=capabilities)


async def test_native_rung_sends_the_schema_and_keeps_the_prompt_small() -> None:
    client = scripted([ScriptStep(text=GOOD, usage=USAGE)])
    idea, result = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea) and idea.plan.action == "buy"
    sent = client.requests[0]
    assert sent.response_schema == response_schema(Idea) and sent.response_schema_name == "Idea"
    assert "$ref" not in json.dumps(sent.response_schema)
    assert sent.system.startswith("You are an analyst.") and '"properties"' not in sent.system
    assert result.usage == USAGE and result.attempts == 1


async def test_json_mode_rung_pastes_the_schema_into_the_prompt() -> None:
    client = scripted([GOOD], JSON_MODE)
    idea, _ = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea)
    sent = client.requests[0]
    assert sent.response_schema is not None  # the wire client turns it into JSON mode
    assert "JSON" in sent.system and '"size_pct"' in sent.system


async def test_prompt_rung_sends_no_parameter_and_extracts_from_prose() -> None:
    answer = f"<think>let me see</think>Sure, here it is:\n```json\n{GOOD}\n```\nHope that helps."
    client = scripted([answer], PROMPT_ONLY)
    idea, _ = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea) and idea.notes == ["momentum"]
    assert client.requests[0].response_schema is None and '"size_pct"' in client.requests[0].system


async def test_anthropic_protocol_without_native_schema_uses_the_prompt_rung() -> None:
    endpoint = EndpointConfig(protocol="anthropic", base_url="https://c.example.test", api_key="", model="m")
    client = ScriptedClient([GOOD], endpoint=endpoint, capabilities=JSON_MODE)
    await structured(client, ask(), Idea)
    assert client.requests[0].response_schema is None


async def test_a_schema_with_free_keys_is_pasted_into_the_prompt_on_the_anthropic_protocol() -> None:
    class Document(BaseModel):
        body: dict[str, Any]

    answer = '{"body": {"any": "key"}}'
    official = EndpointConfig(protocol="anthropic", base_url="https://api.anthropic.com", api_key="", model="m")
    client = ScriptedClient([answer], endpoint=official, capabilities=NATIVE)
    document, _ = await structured(client, ask(), Document)
    assert isinstance(document, Document) and document.body == {"any": "key"}
    assert client.requests[0].response_schema is None and '"body"' in client.requests[0].system

    # The OpenAI protocol has a non-strict form of the native parameter.
    client = scripted([answer])
    await structured(client, ask(), Document)
    assert client.requests[0].response_schema is not None


async def test_one_repair_turn_feeds_the_validation_errors_back() -> None:
    client = scripted([ScriptStep(text=BAD, usage=USAGE), ScriptStep(text=GOOD, usage=USAGE)])
    upstream: list[LLMResult] = []
    idea, result = await structured(client, ask(), Idea, on_result=upstream.append)
    assert isinstance(idea, Idea)
    repair = client.requests[1].messages
    assert [message.role for message in repair] == ["user", "assistant", "user"]
    assert repair[1].text == BAD
    assert "plan.action" in repair[2].text and "plan.size_pct" in repair[2].text
    assert "500" not in repair[2].text.replace(BAD, "")  # error text carries no input values
    assert result.usage == USAGE + USAGE and result.attempts == 2 and len(upstream) == 2


async def test_still_invalid_after_the_repair_raises_with_the_raw_text_and_usage() -> None:
    client = scripted([ScriptStep(text=BAD, usage=USAGE), ScriptStep(text="not json at all", usage=USAGE)])
    with pytest.raises(StructuredError) as raised:
        await structured(client, ask(), Idea)
    error = raised.value
    assert error.kind is LLMErrorKind.STRUCTURED_OUTPUT and isinstance(error, LLMError)
    assert error.raw_text == "not json at all"
    assert error.usage == USAGE + USAGE and error.problems == ["The answer is not a complete JSON object."]
    assert client.remaining == 0


async def test_max_repairs_zero_and_two() -> None:
    with pytest.raises(StructuredError):
        await structured(scripted([BAD, GOOD]), ask(), Idea, max_repairs=0)
    idea, result = await structured(scripted([BAD, "", GOOD]), ask(), Idea, max_repairs=2)
    assert isinstance(idea, Idea) and result.attempts == 3


async def test_truncation_is_retried_once_with_a_doubled_limit() -> None:
    client = scripted([ScriptStep(text=GOOD[:30], stop=StopReason.MAX_TOKENS), GOOD])
    idea, _ = await structured(client, ask(max_output_tokens=500), Idea)
    assert isinstance(idea, Idea)
    assert [request.max_output_tokens for request in client.requests] == [500, 1000]
    assert len(client.requests[1].messages) == 1  # same rung, same conversation


async def test_second_truncation_raises_output_truncated() -> None:
    cut = ScriptStep(text=GOOD[:30], stop=StopReason.MAX_TOKENS, usage=USAGE)
    client = scripted([cut, cut])
    with pytest.raises(StructuredError) as raised:
        await structured(client, ask(max_output_tokens=500), Idea)
    assert raised.value.kind is LLMErrorKind.OUTPUT_TRUNCATED
    assert raised.value.raw_text == GOOD[:30] and raised.value.usage == USAGE + USAGE


async def test_truncation_retry_is_bounded_by_the_ceiling_and_the_model_limit() -> None:
    cut = ScriptStep(text="{", stop=StopReason.MAX_TOKENS)
    at_ceiling = scripted([cut])
    with pytest.raises(StructuredError):
        await structured(at_ceiling, ask(max_output_tokens=MAX_OUTPUT_TOKENS_CEILING), Idea)
    assert len(at_ceiling.requests) == 1
    small_model = scripted([cut, GOOD], NATIVE.replace(max_output_tokens=600))
    await structured(small_model, ask(max_output_tokens=500), Idea)
    assert small_model.requests[1].max_output_tokens == 600


async def test_refusal_is_a_typed_outcome_and_is_not_retried() -> None:
    client = scripted([ScriptStep(text="I can't help with that.", stop=StopReason.REFUSAL, usage=USAGE), GOOD])
    outcome, result = await structured(client, ask(), Idea)
    assert outcome == Refused(text="I can't help with that.", raw_reason="refusal")
    assert result.stop_reason is StopReason.REFUSAL and result.usage == USAGE and client.remaining == 1


async def test_in_flight_degradation_moves_one_rung_down_without_spending_the_repair() -> None:
    client = scripted(
        [
            ScriptStep(text="Here is an idea: buy AAPL.", degraded=["response_format"], learned={"json_schema": False}),
            BAD,
            GOOD,
        ]
    )
    idea, result = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea)
    first, second, third = client.requests
    assert '"size_pct"' not in first.system and '"size_pct"' in second.system
    assert len(second.messages) == 1 and len(third.messages) == 3
    assert result.degraded == ["response_format"]


async def test_rejected_structured_parameter_falls_back_to_the_prompt_rung() -> None:
    rejected = LLMError(LLMErrorKind.INVALID_REQUEST, "response_format is not supported", status=400)
    client = scripted([ScriptStep(error=rejected), GOOD])
    idea, _ = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea)
    assert client.requests[0].response_schema is not None and client.requests[1].response_schema is None


async def test_provider_errors_propagate_unchanged() -> None:
    client = scripted([ScriptStep(error=LLMError(LLMErrorKind.AUTH, "key rejected", status=401))])
    with pytest.raises(LLMError) as raised:
        await structured(client, ask(), Idea)
    assert raised.value.kind is LLMErrorKind.AUTH and len(client.requests) == 1


async def test_semantic_check_problems_go_through_the_repair_turn() -> None:
    client = scripted([GOOD, GOOD.replace("AAPL", "MSFT")])

    def check(idea: Idea) -> list[str]:
        return ["symbol: AAPL is not in the universe"] if idea.symbol == "AAPL" else []

    idea, _ = await structured(client, ask(), Idea, check=check)
    assert isinstance(idea, Idea) and idea.symbol == "MSFT"
    assert "not in the universe" in client.requests[1].messages[-1].text


async def test_pause_is_resent_and_events_are_forwarded() -> None:
    client = scripted([ScriptStep(text='{"symbol": "AAPL",', stop=StopReason.PAUSE), GOOD])
    seen: list[StreamEvent] = []
    idea, _ = await structured(client, ask(), Idea, on_event=seen.append)
    assert isinstance(idea, Idea)
    assert [message.role for message in client.requests[1].messages] == ["user", "assistant"]
    assert sum(1 for event in seen if event.type == "stop") == 2


async def test_tools_and_negative_repairs_are_rejected() -> None:
    tool = ToolSpec(name="t", description="", input_schema={"type": "object"})
    with pytest.raises(ValueError):
        await structured(scripted([GOOD]), ask(tools=[tool]), Idea)
    with pytest.raises(ValueError):
        await structured(scripted([GOOD]), ask(), Idea, max_repairs=-1)


async def test_demo_provider_fills_any_model() -> None:
    endpoint = EndpointConfig(protocol="demo", base_url="", api_key="", model="demo")
    idea, result = await structured(DemoClient(endpoint), ask(), Idea)
    assert isinstance(idea, Idea) and idea.plan.action in ("buy", "sell", "hold")
    assert result.attempts == 1


async def test_openai_wire_client_degrades_to_json_mode_and_the_ladder_follows(settings: Settings) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if body.get("response_format", {}).get("type") == "json_schema":
            error = {"message": "response_format json_schema is not supported", "param": "response_format"}
            return httpx2.Response(400, json={"error": error})
        if "size_pct" not in json.dumps(body["messages"]):
            return text_stream("An idea in prose.")
        return sse([chunk({"role": "assistant", "content": GOOD}), chunk({}, "stop")])

    upstream = Upstream(reply)
    _, sleep = no_sleep_recorder()
    client = OpenAIChatClient(openai_endpoint(), make_factory(settings, upstream).http_client, sleep=sleep)
    idea, result = await structured(client, ask(), Idea)
    assert isinstance(idea, Idea)
    formats = [body.get("response_format", {}).get("type") for body in upstream.bodies]
    assert formats == ["json_schema", "json_object", "json_object"]
    assert client.learned_capabilities().get("json_schema") is False
    assert "response_format" in result.degraded or "json_schema" in result.degraded


def test_schema_violations_reports_structure_and_optionally_bounds() -> None:
    schema = response_schema(Idea)
    good = json.loads(GOOD)
    assert schema_violations(schema, good, bounds=True) == []
    problems = schema_violations(schema, {"symbol": 7, "plan": {"action": "yolo", "size_pct": 500}, "extra": 1})
    assert any("symbol: expected string, got number" in problem for problem in problems)
    assert any("plan.action: must be one of" in problem for problem in problems)
    assert any("missing required property 'notes'" in problem for problem in problems)
    assert not any("size_pct" in problem for problem in problems)
    bounded = schema_violations(schema, json.loads(BAD), bounds=True)
    assert any("plan.size_pct: must be <= 100" in problem for problem in bounded)
    strict = {"type": "object", "properties": {"a": {"type": ["integer", "null"]}}, "additionalProperties": False}
    assert schema_violations(strict, {"a": None}) == []
    assert schema_violations(strict, {"a": True, "b": 1}) == [
        "a: expected integer or null, got boolean",
        "(root): unknown property 'b'",
    ]
    assert len(schema_violations({"type": "array", "items": {"type": "string"}}, list(range(50)), limit=5)) == 6
