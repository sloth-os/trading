"""Connection test hints and the capability probe."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from app.core.config import Settings
from app.llm import conntest
from app.llm.capabilities import Capabilities, pack_layers, resolve_capabilities
from app.llm.conntest import ConnectionReport, hint_for, probe_capabilities
from app.llm.demo import DemoClient, ScriptedClient, ScriptStep
from app.llm.types import EndpointConfig, LLMClient, LLMError, LLMErrorKind, StopReason

from .helpers import OPENAI_KEY, Upstream, chunk, make_factory, no_sleep_recorder, openai_endpoint, sse, text_stream

OPENAI = EndpointConfig(protocol="openai", base_url="https://llm.example.test/v1", api_key="", model="m", key="k")


async def check(client: LLMClient, **options: Any) -> ConnectionReport:
    return await conntest.test_connection(client, **options)


async def test_success_reports_latency_model_and_sends_a_minimal_request() -> None:
    client = ScriptedClient(["OK"], endpoint=OPENAI)
    report = await check(client)
    assert report.ok and report.error_kind is None and report.note == "" and report.hint == ""
    assert report.latency_ms >= 0 and report.model == "m"
    sent = client.requests[0]
    assert sent.max_output_tokens == 64 and not sent.tools and sent.response_schema is None and sent.system == ""
    assert report.to_dict()["ok"] is True
    assert conntest.check_connection is conntest.test_connection


async def test_empty_answer_at_the_test_limit_still_counts_as_connected() -> None:
    thinking = await check(ScriptedClient([ScriptStep(reasoning="hmm", stop=StopReason.MAX_TOKENS)]))
    assert thinking.ok and "larger output limit" in thinking.note
    empty = await check(ScriptedClient([""]))
    assert empty.ok and "empty answer" in empty.note
    refused = await check(ScriptedClient([ScriptStep(text="No.", stop=StopReason.REFUSAL)]))
    assert refused.ok and "declined" in refused.note
    broken = await check(ScriptedClient([ScriptStep(text="x", stop=StopReason.ERROR)]))
    assert not broken.ok and broken.error_kind == "protocol"


@pytest.mark.parametrize(
    ("kind", "fragment"),
    [
        (LLMErrorKind.AUTH, "Check the API key"),
        (LLMErrorKind.NOT_FOUND, "base URL and the model id"),
        (LLMErrorKind.CONNECTION, "could not be reached"),
        (LLMErrorKind.EGRESS_BLOCKED, "egress policy"),
        (LLMErrorKind.TIMEOUT, "did not answer in time"),
        (LLMErrorKind.RATE_LIMIT, "rate limiting"),
        (LLMErrorKind.QUOTA, "out of credit"),
        (LLMErrorKind.PROTOCOL, "not a model response"),
        (LLMErrorKind.INVALID_REQUEST, "protocol"),
    ],
)
async def test_each_failure_class_has_its_own_hint(kind: LLMErrorKind, fragment: str) -> None:
    client = ScriptedClient([ScriptStep(error=LLMError(kind, "It failed.", status=418))])
    report = await check(client)
    assert not report.ok and report.error_kind == kind.value and report.status == 418
    assert fragment in report.hint and report.message == "It failed."
    assert hint_for(kind.value) == report.hint


def test_unknown_kinds_get_the_default_hint() -> None:
    assert hint_for("no-such-kind") == hint_for(LLMErrorKind.STEP_LIMIT)
    assert len({hint_for(kind) for kind in (LLMErrorKind.AUTH, LLMErrorKind.NOT_FOUND, LLMErrorKind.CONNECTION)}) == 3


async def test_the_key_never_appears_in_the_report(settings: Settings) -> None:
    body = {"error": {"message": f"Incorrect API key provided: {OPENAI_KEY}", "code": "invalid_api_key"}}
    upstream = Upstream(httpx2.Response(401, json=body))
    report = await check(make_factory(settings, upstream).client_for(openai_endpoint()))
    assert not report.ok and report.error_kind == "auth" and report.status == 401
    assert OPENAI_KEY not in json.dumps(report.to_dict()) and OPENAI_KEY not in repr(report)
    assert "Check the API key" in report.hint


async def test_not_found_tries_the_other_v1_form_once_and_suggests_it(settings: Settings) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx2.Response(404, json={"error": {"message": "Not Found"}})
        return text_stream("OK")

    upstream = Upstream(reply)
    factory = make_factory(settings, upstream)
    delays, sleep = no_sleep_recorder()
    report = await check(factory.client_for(openai_endpoint()), alternative=factory.client_for, sleep=sleep)
    assert not report.ok and report.error_kind == "not_found"
    assert report.suggested_base_url == "https://llm.example.test"
    assert "https://llm.example.test" in report.hint and delays == [conntest.PROBE_SPACING_SECONDS]
    assert [request.url.path for request in upstream.requests] == ["/v1/chat/completions", "/chat/completions"]

    nowhere = Upstream(httpx2.Response(404, json={"error": {"message": "Not Found"}}))
    factory = make_factory(settings, nowhere)
    report = await check(factory.client_for(openai_endpoint()), alternative=factory.client_for, sleep=sleep)
    assert report.suggested_base_url is None and "base URL and the model id" in report.hint
    assert len(nowhere.requests) == 2


def _probe_upstream(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    kind = body.get("response_format", {}).get("type")
    if kind == "json_schema":
        error = {"message": "response_format of type json_schema is not supported", "param": "response_format"}
        return httpx2.Response(400, json={"error": error})
    if kind == "json_object":
        return sse([chunk({"role": "assistant", "content": '{"answer": "ok"}'}), chunk({}, "stop")])
    if "tools" in body:
        call = {
            "index": 0,
            "id": "c1",
            "type": "function",
            "function": {"name": "echo", "arguments": '{"text":"ping"}'},
        }
        return sse([chunk({"role": "assistant", "tool_calls": [call]}), chunk({}, "tool_calls")])
    return text_stream("OK", usage="stream_options" in body)


async def test_probe_discovers_flags_through_purpose_built_clients(settings: Settings) -> None:
    upstream = Upstream(_probe_upstream)
    factory = make_factory(settings, upstream)
    stored = pack_layers(user={"tools": False, "stream_usage": "none"})
    endpoint = openai_endpoint(capabilities=stored)
    delays, sleep = no_sleep_recorder()
    report = await probe_capabilities(factory.client_for(endpoint), client_for=factory.client_for, sleep=sleep)
    assert report.flags["stream_usage"] == "stream_options"
    assert report.flags["tools"] is True
    assert report.flags["json_schema"] is False and report.flags["json_object"] is True
    outcomes = {probe.name: probe.passed for probe in report.probes}
    assert outcomes == {
        "stream_usage": True,
        "tools": True,
        "parallel_tools": False,
        "json_schema": False,
        "json_mode": True,
    }
    assert report.requests == 5 and delays == [1.0] * 4
    assert report.usage.total > 0 and json.dumps(report.to_dict())
    effective = resolve_capabilities("openai", endpoint.base_url, endpoint.model, pack_layers(probed=report.flags))
    assert effective.json_schema is False and effective.tools is True


async def test_probe_without_a_builder_only_tests_what_is_switched_on() -> None:
    flags = Capabilities(stream_usage="none", tools=True, json_schema=False, json_object=True)
    client = ScriptedClient(
        ["I would rather answer in prose.", ScriptStep(text='{"answer": "ok"}')], endpoint=OPENAI, capabilities=flags
    )
    delays, sleep = no_sleep_recorder()
    report = await probe_capabilities(client, sleep=sleep, spacing_s=2.5)
    outcomes = {probe.name: probe.passed for probe in report.probes}
    assert outcomes == {"stream_usage": None, "tools": False, "json_schema": None, "json_mode": True}
    assert report.flags == {"tools": False, "json_object": True}
    assert delays == [2.5] and report.requests == 2


async def test_transient_failures_are_inconclusive_and_rejections_switch_the_flag_off() -> None:
    busy = LLMError(LLMErrorKind.RATE_LIMIT, "Slow down.", status=429)
    unsupported = LLMError(LLMErrorKind.TOOLS_UNSUPPORTED, "This model does not support tools.", status=400)
    flags = Capabilities(stream_usage="stream_options", tools=True, json_schema=True, json_object=False)
    client = ScriptedClient(
        [ScriptStep(error=busy), ScriptStep(error=unsupported), "not json"], endpoint=OPENAI, capabilities=flags
    )
    _, sleep = no_sleep_recorder()
    report = await probe_capabilities(client, sleep=sleep)
    outcomes = {probe.name: probe.passed for probe in report.probes}
    assert outcomes == {"stream_usage": None, "tools": False, "json_schema": False, "json_mode": None}
    assert report.flags == {"tools": False, "json_schema": False}
    assert report.probes[0].detail.startswith("Inconclusive")


async def test_demo_provider_is_reported_without_requests() -> None:
    endpoint = EndpointConfig(protocol="demo", base_url="", api_key="", model="demo")
    client = DemoClient(endpoint)
    report = await probe_capabilities(client)
    assert report.requests == 0 and report.flags["tools"] is True and report.flags["json_schema"] is True
    connection = await check(client)
    assert connection.ok and connection.model == "demo"
