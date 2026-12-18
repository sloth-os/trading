"""The demo provider: determinism, schema-driven generation, the handler registry, the scripted client."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal

import pytest
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.llm import demo
from app.llm.demo import (
    DEMO_LABEL,
    DemoClient,
    DemoReply,
    ScriptedClient,
    ScriptStep,
    fill_schema,
    mentioned_symbols,
    register_demo_handler,
    unregister_demo_handler,
)
from app.llm.factory import LLMFactory
from app.llm.structured import response_schema, schema_violations
from app.llm.types import (
    EndpointConfig,
    LLMClient,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    Message,
    StopReason,
    StreamEvent,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
    Usage,
)

ENDPOINT = EndpointConfig(protocol="demo", base_url="", api_key="", model="demo", key="demo")

QUOTE = ToolSpec(
    name="get_quote",
    description="Latest price.",
    input_schema={
        "type": "object",
        "properties": {"symbol": {"type": "string"}},
        "required": ["symbol"],
        "additionalProperties": False,
    },
)
BARS = ToolSpec(
    name="get_bars",
    description="Price history.",
    input_schema={
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "interval": {"type": "string", "enum": ["1d", "1h"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        "required": ["symbol", "interval", "limit"],
        "additionalProperties": False,
    },
)
PLACE = ToolSpec(
    name="place_order",
    description="Place an order.",
    input_schema={"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
    effect="write",
)


class Level(BaseModel):
    price: float = Field(gt=0, le=1000)
    label: str = Field(min_length=3, max_length=12)


class Signal(BaseModel):
    rating: Literal["buy", "hold", "sell"]
    confidence: float = Field(ge=0, le=1)
    horizon_days: int = Field(ge=1, le=90)
    thesis: str
    as_of: str = Field(json_schema_extra={"format": "date"})
    levels: list[Level] = Field(min_length=1, max_length=3)
    stop: float | None
    tags: list[str]
    active: bool


@pytest.fixture
def handler_names() -> Iterator[list[str]]:
    names: list[str] = []
    yield names
    for name in names:
        unregister_demo_handler(name)


async def _events(client: LLMClient, request: LLMRequest) -> list[StreamEvent]:
    return [event async for event in client.stream(request)]


def test_demo_client_satisfies_the_client_protocol_and_is_built_by_the_factory() -> None:
    client = LLMFactory(Settings()).client_for(ENDPOINT)
    assert isinstance(client, DemoClient)
    assert isinstance(client, LLMClient)
    assert client.learned_capabilities() == {}
    assert client.capabilities.json_schema is True


async def test_same_request_gives_the_same_events() -> None:
    request = LLMRequest(messages=[Message.user("How is AAPL doing versus MSFT?")], tools=[QUOTE, BARS])
    first = await _events(DemoClient(ENDPOINT), request)
    second = await _events(DemoClient(ENDPOINT), request)
    assert first == second
    assert first[-1].type == "stop" and first[-2].type == "usage"
    assert [event.type for event in first].count("stop") == 1


async def test_chat_brain_calls_read_tools_for_mentioned_symbols_only() -> None:
    request = LLMRequest(messages=[Message.user("Compare AAPL and $MSFT for me")], tools=[QUOTE, BARS, PLACE])
    result = await DemoClient(ENDPOINT).complete(request)
    assert result.stop_reason is StopReason.TOOL_USE
    assert DEMO_LABEL in result.text
    calls = [(call.name, call.args["symbol"]) for call in result.tool_calls]
    assert calls == [("get_quote", "AAPL"), ("get_quote", "MSFT"), ("get_bars", "AAPL"), ("get_bars", "MSFT")]
    assert len({call.id for call in result.tool_calls}) == 4
    for call in result.tool_calls:
        spec = QUOTE if call.name == "get_quote" else BARS
        assert schema_violations(spec.input_schema, call.args, bounds=True) == []
    assert result.usage.estimated and result.usage.output_tokens > 0


async def test_chat_brain_streams_tool_events_in_order() -> None:
    request = LLMRequest(messages=[Message.user("Quote NVDA")], tools=[QUOTE])
    events = await _events(DemoClient(ENDPOINT), request)
    kinds = [event.type for event in events if event.type.startswith("tool")]
    assert kinds[0] == "tool_start" and kinds[-1] == "tool_end" and "tool_delta" in kinds
    end = next(event for event in events if event.type == "tool_end")
    assert end.args == {"symbol": "NVDA"} and end.name == "get_quote"
    assert sum(1 for event in events if event.type == "text") > 1  # chunked


async def test_chat_brain_summarizes_tool_results_with_the_demo_label() -> None:
    client = DemoClient(ENDPOINT)
    history = [Message.user("Quote AAPL and TSLA")]
    first = await client.complete(LLMRequest(messages=history, tools=[QUOTE]))
    results = [
        ToolResultPart(first.tool_calls[0].id, "get_quote", '{"symbol": "AAPL", "last": 187.5, "bars": [1, 2]}'),
        ToolResultPart(first.tool_calls[1].id, "get_quote", "unknown symbol", is_error=True),
    ]
    history += [first.message, Message.tool_results(results)]
    final = await client.complete(LLMRequest(messages=history, tools=[QUOTE]))
    assert final.stop_reason is StopReason.END and not final.tool_calls
    assert DEMO_LABEL in final.text
    assert "(AAPL)" in final.text and "last 187.5" in final.text
    assert "failed: unknown symbol" in final.text


async def test_chat_brain_without_symbols_or_with_tools_disabled_answers_in_text() -> None:
    client = DemoClient(ENDPOINT)
    plain = await client.complete(LLMRequest(messages=[Message.user("what is the RSI?")], tools=[QUOTE]))
    assert plain.stop_reason is StopReason.END and DEMO_LABEL in plain.text
    disabled = await client.complete(
        LLMRequest(messages=[Message.user("Quote AAPL")], tools=[QUOTE], tool_choice="none")
    )
    assert not disabled.tool_calls


def test_mentioned_symbols_ignores_common_words() -> None:
    assert mentioned_symbols("I think THE RSI of AAPL and BRK.B beats $IT, AAPL again") == ["AAPL", "BRK.B", "IT"]
    assert mentioned_symbols("nothing here") == []


async def test_schema_driven_answer_validates_against_the_model() -> None:
    schema = response_schema(Signal)
    request = LLMRequest(messages=[Message.user("Analyse AAPL")], response_schema=schema, response_schema_name="Signal")
    client = DemoClient(ENDPOINT)
    result = await client.complete(request)
    signal = Signal.model_validate_json(result.text)
    assert signal.thesis.startswith("Demo")
    assert 1 <= len(signal.levels) <= 3
    assert (await client.complete(request)).text == result.text


@pytest.mark.parametrize("seed", ["", "a", "another seed"])
def test_fill_schema_respects_types_bounds_enums_and_references(seed: str) -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "$defs": {"leg": {"type": "object", "properties": {"qty": {"type": "integer", "exclusiveMinimum": 0}}}},
        "properties": {
            "side": {"enum": ["buy", "sell"]},
            "kind": {"const": "limit"},
            "price": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 0.5},
            "lots": {"type": "integer", "minimum": 10, "maximum": 100, "multipleOf": 10},
            "when": {"type": "string", "format": "date-time"},
            "note": {"type": ["string", "null"], "minLength": 20, "maxLength": 30},
            "legs": {"type": "array", "items": {"$ref": "#/$defs/leg"}, "minItems": 3, "maxItems": 4},
            "none": {"type": "array", "items": {"type": "string"}, "maxItems": 0},
            "maybe": {"anyOf": [{"type": "null"}, {"type": "boolean"}]},
            "both": {"allOf": [{"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}]},
        },
        "required": ["side", "kind", "price", "lots", "when", "note", "legs", "none", "maybe", "both"],
        "additionalProperties": False,
    }
    value = fill_schema(schema, seed=seed)
    assert schema_violations(schema, value, bounds=True) == []
    assert value == fill_schema(schema, seed=seed)
    assert value["lots"] % 10 == 0 and len(value["legs"]) == 3 and value["none"] == []


def test_fill_schema_terminates_on_recursive_schemas() -> None:
    schema = {
        "$defs": {
            "node": {"type": "object", "properties": {"children": {"type": "array", "items": {"$ref": "#/$defs/node"}}}}
        },
        "$ref": "#/$defs/node",
    }
    value = fill_schema(schema)
    assert isinstance(value, dict)
    assert schema_violations(schema, value) == []


async def test_handlers_are_found_by_feature_tag_then_schema_name(handler_names: list[str]) -> None:
    handler_names += ["analyst", "Signal"]
    seen: list[str] = []

    def by_feature(request: LLMRequest) -> DemoReply | None:
        seen.append("feature")
        if "skip" in request.messages[-1].text:
            return None
        return DemoReply(data={"from": "feature", "question": request.messages[-1].text})

    def by_schema(request: LLMRequest) -> DemoReply | None:
        seen.append("schema")
        return DemoReply(data={"from": "schema"})

    register_demo_handler("analyst", by_feature)
    register_demo_handler("Signal", by_schema)
    assert {"analyst", "Signal"} <= set(demo.demo_handler_names())
    client = DemoClient(ENDPOINT)
    system = "You are the analyst.\n[feature: analyst]\nBe brief."
    schema = {"type": "object", "properties": {"from": {"type": "string"}}}

    tagged = await client.complete(LLMRequest(messages=[Message.user("go")], system=system))
    assert '"from": "feature"' in tagged.text and '"question": "go"' in tagged.text

    fallthrough = await client.complete(
        LLMRequest(
            messages=[Message.user("skip")], system=system, response_schema=schema, response_schema_name="Signal"
        )
    )
    assert '"from": "schema"' in fallthrough.text
    assert seen == ["feature", "feature", "schema"]

    unregister_demo_handler("Signal")
    generated = await client.complete(
        LLMRequest(
            messages=[Message.user("skip")], system=system, response_schema=schema, response_schema_name="Signal"
        )
    )
    assert '"from": "Demo from"' in generated.text


async def test_handler_can_script_tool_calls_and_a_failing_handler_is_a_clean_error(handler_names: list[str]) -> None:
    handler_names += ["agent", "broken"]
    register_demo_handler(
        "agent", lambda request: DemoReply(text="Buying.", tool_calls=[("place_order", {"symbol": "AAPL"})])
    )
    register_demo_handler("broken", lambda request: DemoReply(text=str(1 // 0)))
    client = DemoClient(ENDPOINT)
    result = await client.complete(LLMRequest(messages=[Message.user("run")], system="[feature: agent]", tools=[PLACE]))
    assert result.stop_reason is StopReason.TOOL_USE
    assert result.tool_calls[0].name == "place_order" and result.tool_calls[0].id.startswith("call_")
    with pytest.raises(LLMError) as raised:
        await client.complete(LLMRequest(messages=[Message.user("run")], system="[feature: broken]"))
    assert raised.value.kind is LLMErrorKind.SERVER and "division" not in raised.value.message


def test_register_rejects_an_empty_name() -> None:
    with pytest.raises(ValueError):
        register_demo_handler(" ", lambda request: None)


async def test_scripted_client_plays_steps_in_order_and_records_requests() -> None:
    usage = Usage(input_tokens=5, output_tokens=2)
    client = ScriptedClient(
        [
            ScriptStep(text="thinking done", reasoning="hmm", tool_calls=[("get_quote", {"symbol": "AAPL"})]),
            ScriptStep(text="only after tools", when="187"),
            "plain text step",
            lambda request: ScriptStep(
                text=f"{len(request.messages)} messages", usage=usage, stop=StopReason.MAX_TOKENS
            ),
        ]
    )
    seen: list[StreamEvent] = []
    first = await client.complete(LLMRequest(messages=[Message.user("hi")]), on_event=seen.append)
    assert first.stop_reason is StopReason.TOOL_USE and first.reasoning == "hmm"
    assert seen[-1].type == "stop" and seen[0].type == "reasoning"
    second = await client.complete(LLMRequest(messages=[Message.user("no match")]))
    assert second.text == "plain text step"
    third = await client.complete(
        LLMRequest(messages=[Message.tool_results([ToolResultPart("c", "get_quote", "last 187")])])
    )
    assert third.text == "only after tools"
    fourth = await client.complete(LLMRequest(messages=[Message.user("a"), Message.user("b")]))
    assert fourth.text == "2 messages" and fourth.usage == usage and fourth.stop_reason is StopReason.MAX_TOKENS
    assert len(client.requests) == 4 and client.remaining == 0
    with pytest.raises(LLMError) as raised:
        await client.complete(LLMRequest(messages=[Message.user("more")]))
    assert raised.value.kind is LLMErrorKind.PROTOCOL


async def test_scripted_client_raises_errors_reports_degradation_and_bad_arguments() -> None:
    client = ScriptedClient(
        [
            ScriptStep(error=LLMError(LLMErrorKind.RATE_LIMIT, "slow down", retryable=True)),
            ScriptStep(text="{}", degraded=["response_format"], learned={"json_schema": False}),
            ScriptStep(tool_calls=[ToolCallPart(id="x1", name="get_quote", args_error="not JSON")]),
        ]
    )
    request = LLMRequest(messages=[Message.user("hi")])
    with pytest.raises(LLMError):
        await client.complete(request)
    assert client.capabilities.json_schema is True
    result = await client.complete(request)
    assert result.degraded == ["response_format"]
    assert client.capabilities.json_schema is False and client.learned_capabilities() == {"json_schema": False}
    broken = await client.complete(request)
    assert broken.tool_calls[0].args_error == "not JSON" and broken.tool_calls[0].id == "x1"
