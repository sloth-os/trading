"""AI feature routes on the demo provider: the streamed strategy builder and analyst jobs end to end."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import select

from app.api.state import AppContext
from app.db.models import LLMUsage
from app.llm.demo import DemoReply, register_demo_handler, unregister_demo_handler
from app.llm.types import LLMRequest, StopReason
from tests.conftest import API, ApiClient
from tests.integration.api_ai.api_ai_support import bearer_client, sse_events

SYMBOL = "SYN-ALFA"
SPEC: dict[str, Any] = {
    "schema_version": 1,
    "name": "Trend",
    "universe": [SYMBOL],
    "params": {
        "fast": {"value": 5, "type": "int", "min": 5, "max": 10, "step": 5},
        "slow": {"value": 20, "type": "int", "min": 20, "max": 30, "step": 10},
    },
    "indicators": {"fast_ma": "sma(close, fast)", "slow_ma": "sma(close, slow)"},
    "signals": {"long_entry": "fast_ma > slow_ma", "long_exit": "fast_ma < slow_ma"},
    "sizing": {"method": "percent_equity", "value": 0.5, "max_positions": 1},
    "risk": {"stop_loss_pct": 0.2},
}
SIGNAL: dict[str, Any] = {
    "rating": "buy",
    "confidence": 0.6,
    "horizon": "swing",
    "thesis": "Uptrend intact.",
    "bull_points": ["Above the 50-day average."],
    "bear_points": ["Extended."],
    "key_levels": {"support": [], "resistance": []},
    "catalysts": [],
    "risks": ["Volatility."],
    "plan": {"action": "none", "entry": None, "stop": None, "target": None, "position_size_pct": None},
    "data_gaps": [],
    "report_markdown": "## Summary\nThe trend is up.",
}

Brain = Callable[[LLMRequest], DemoReply | None]


@pytest.fixture
def brains() -> Iterator[Callable[[str, Brain], list[LLMRequest]]]:
    """Install a demo handler for one feature; returns the list of requests it has answered."""
    installed: list[str] = []

    def install(feature: str, brain: Brain) -> list[LLMRequest]:
        seen: list[LLMRequest] = []

        def handler(request: LLMRequest) -> DemoReply | None:
            seen.append(request)
            return brain(request)

        register_demo_handler(feature, handler)
        installed.append(feature)
        return seen

    yield install
    for feature in installed:
        unregister_demo_handler(feature)


def _draft(spec: dict[str, Any]) -> DemoReply:
    return DemoReply(data={"spec": spec, "explanation": "Two moving averages.", "assumptions": ["Daily bars."]})


async def _wait(client: ApiClient, analysis_id: int, *, timeout: float = 60.0) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await client.get(f"{API}/ai/analyses/{analysis_id}")
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        if body["status"] not in ("queued", "running"):
            return body
        assert asyncio.get_running_loop().time() < deadline, f"analysis did not finish: {body}"
        await asyncio.sleep(0.05)


async def _usage(context: AppContext) -> list[LLMUsage]:
    async with context.db.read_session() as session:
        return list((await session.scalars(select(LLMUsage).order_by(LLMUsage.id))).all())


async def test_strategy_stream_delivers_a_valid_draft(
    user_client: ApiClient, context: AppContext, brains: Callable[[str, Brain], list[LLMRequest]]
) -> None:
    seen = brains("strategy", lambda _request: _draft(SPEC))
    response = await user_client.post(f"{API}/ai/strategy", json={"prompt": "Trend following on SYN-ALFA"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "message.start" and names[-2:] == ["usage", "message.end"]
    assert [data["stage"] for name, data in events if name == "status"] == [
        "calling_model",
        "validating",
        "checking_data",
    ]
    payload = dict(events)
    assert payload["message.start"]["provider"]["demo"] and "api_key" not in json.dumps(payload["message.start"])
    draft = payload["draft"]
    assert draft["valid"] and draft["spec"]["universe"] == [SYMBOL] and draft["explanation"] == "Two moving averages."
    assert payload["message.end"]["stop_reason"] == "end_turn" and payload["usage"]["output_tokens"] > 0
    assert len(seen) == 1 and "Trend following on SYN-ALFA" in seen[0].messages[0].text
    rows = await _usage(context)
    assert [(row.user_id, row.feature, row.status) for row in rows] == [(user_client.user["id"], "strategy", "ok")]
    # The draft is not saved anywhere.
    assert (await user_client.get(f"{API}/strategies")).json()["items"] == []


async def test_strategy_stream_repairs_and_reports_give_up_and_refusal(
    user_client: ApiClient, brains: Callable[[str, Brain], list[LLMRequest]]
) -> None:
    broken = copy.deepcopy(SPEC)
    broken["signals"]["long_entry"] = "fast_ma > no_such_indicator"

    def repairing(request: LLMRequest) -> DemoReply:
        return _draft(SPEC if len(request.messages) > 1 else broken)

    seen = brains("strategy", repairing)
    events = sse_events((await user_client.post(f"{API}/ai/strategy", json={"prompt": "Trend following"})).text)
    assert "repairing" in [data["stage"] for name, data in events if name == "status"]
    assert dict(events)["draft"]["valid"] and len(seen) == 2
    assert "no_such_indicator" in seen[1].messages[-1].text

    seen = brains("strategy", lambda _request: _draft(broken))
    events = sse_events((await user_client.post(f"{API}/ai/strategy", json={"prompt": "Trend following"})).text)
    draft = dict(events)["draft"]
    assert len(seen) == 3 and not draft["valid"]
    assert any(issue["level"] == "error" and "no_such_indicator" in issue["message"] for issue in draft["issues"])

    brains("strategy", lambda _request: DemoReply(text="I cannot help with that.", stop=StopReason.REFUSAL))
    events = sse_events((await user_client.post(f"{API}/ai/strategy", json={"prompt": "Something else"})).text)
    names = [name for name, _ in events]
    assert "draft" not in names and "text.delta" in names
    assert dict(events)["message.end"]["stop_reason"] == "refusal"


async def test_strategy_stream_reports_a_model_failure_as_an_error_event(
    user_client: ApiClient, context: AppContext, brains: Callable[[str, Brain], list[LLMRequest]]
) -> None:
    def failing(_request: LLMRequest) -> DemoReply:
        raise RuntimeError("secret internals")

    brains("strategy", failing)
    response = await user_client.post(f"{API}/ai/strategy", json={"prompt": "Trend following"})
    assert response.status_code == 200
    events = sse_events(response.text)
    assert events[-1][0] == "error" and events[-1][1]["code"] and "secret internals" not in response.text
    assert [row.status for row in await _usage(context)][-1] != "ok"

    for body in ({"prompt": "x"}, {"prompt": "Trend following", "provider_id": 999_999}):
        refused = await user_client.post(f"{API}/ai/strategy", json=body)
        assert refused.status_code in (404, 422) and refused.headers["content-type"].startswith("application/json")


async def test_an_analysis_runs_as_a_job_end_to_end(
    user_client: ApiClient,
    other_client: ApiClient,
    context: AppContext,
    brains: Callable[[str, Brain], list[LLMRequest]],
) -> None:
    seen = brains("analysis", lambda _request: DemoReply(data=SIGNAL))
    created = await user_client.post(f"{API}/ai/analyses", json={"symbol": "syn-alfa", "horizon": "swing"})
    assert created.status_code == 202, created.text
    queued = created.json()
    assert queued["status"] in ("queued", "running", "done") and queued["symbol"] == SYMBOL and queued["job_id"]

    done = await _wait(user_client, queued["id"])
    assert done["status"] == "done", done
    assert done["signal"]["rating"] == "buy" and "report_markdown" not in done["signal"]
    assert done["report_md"].startswith("## Summary") and done["finished_at"] and done["error"] == ""
    pack = done["data_pack"]
    assert pack["instrument"]["symbol"] == SYMBOL and pack["prices"]["last_close"] > 0 and pack["as_of"]
    assert done["usage"]["output_tokens"] > 0 and done["usage"]["provider"]["demo"]

    (request,) = seen
    assert request.system.startswith("[feature: analysis]\n") and not request.tools
    assert "<data_pack>" in request.messages[0].text and pack["prices"]["last_date"] in request.messages[0].text
    rows = await _usage(context)
    assert [(row.feature, row.status, row.ref_type, row.ref_id) for row in rows] == [
        ("analysis", "ok", "analysis", str(done["id"]))
    ]

    listed = (await user_client.get(f"{API}/ai/analyses?symbol={SYMBOL}")).json()["items"]
    assert [item["id"] for item in listed] == [done["id"]]
    assert "outcomes" not in listed[0]
    assert [(item["sessions"], item["status"]) for item in done["outcomes"]] == [
        (5, "open"),
        (21, "open"),
        (63, "open"),
    ]
    assert all(item["entry_day"] < item["exit_day"] and item["symbol_return"] is None for item in done["outcomes"])
    card = (await user_client.get(f"{API}/ai/analyses/scorecard", params={"sessions": 5, "world": "live"})).json()
    assert (card["analyses"], card["open"], card["summary"]["measured"], card["minimum"]) == (1, 1, 0, 20)
    assert [item["analyses"] for item in card["models"]] == [1] and card["worlds"][0]["kind"] == "live"
    assert (await other_client.get(f"{API}/ai/analyses/scorecard")).json()["analyses"] == 0
    refused = await user_client.get(f"{API}/ai/analyses/scorecard", params={"sessions": 7})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_sessions"
    # Another user sees nothing of it.
    assert (await other_client.get(f"{API}/ai/analyses")).json()["items"] == []
    assert (await other_client.get(f"{API}/ai/analyses/{done['id']}")).status_code == 404
    assert (await other_client.delete(f"{API}/ai/analyses/{done['id']}")).status_code == 404
    assert (await user_client.delete(f"{API}/ai/analyses/{done['id']}")).status_code == 204
    assert (await user_client.get(f"{API}/ai/analyses/{done['id']}")).status_code == 404


async def test_analysis_refusal_failure_and_bad_requests(
    user_client: ApiClient, brains: Callable[[str, Brain], list[LLMRequest]]
) -> None:
    brains("analysis", lambda _request: DemoReply(text="No.", stop=StopReason.REFUSAL))
    created = await user_client.post(f"{API}/ai/analyses", json={"symbol": SYMBOL})
    refused = await _wait(user_client, created.json()["id"])
    assert refused["status"] == "refused" and refused["signal"] == {} and refused["error"]
    assert refused["data_pack"]["instrument"]["symbol"] == SYMBOL

    def failing(_request: LLMRequest) -> DemoReply:
        raise RuntimeError("secret internals")

    brains("analysis", failing)
    created = await user_client.post(f"{API}/ai/analyses", json={"symbol": SYMBOL, "horizon": "position"})
    failed = await _wait(user_client, created.json()["id"])
    assert failed["status"] == "failed" and failed["error"] and "secret internals" not in json.dumps(failed)
    assert failed["signal"] == {} and failed["report_md"] == ""

    for body, status in (
        ({"symbol": SYMBOL, "horizon": "decade"}, 422),
        ({"symbol": SYMBOL, "world_id": 999_999}, 404),
        ({"symbol": SYMBOL, "provider_id": 999_999}, 404),
    ):
        response = await user_client.post(f"{API}/ai/analyses", json=body)
        assert response.status_code == status, response.text


async def test_ai_routes_need_the_ai_scope(
    client: ApiClient,
    client_factory: Callable[..., Awaitable[ApiClient]],
    user_client: ApiClient,
    brains: Callable[[str, Brain], list[LLMRequest]],
) -> None:
    brains("analysis", lambda _request: DemoReply(data=SIGNAL))
    assert (await client.post(f"{API}/ai/analyses", json={"symbol": SYMBOL})).status_code == 401
    reader = await bearer_client(client_factory, user_client, ["read"])
    assert (await reader.post(f"{API}/ai/analyses", json={"symbol": SYMBOL})).status_code == 403
    assert (await reader.post(f"{API}/ai/strategy", json={"prompt": "Trend following"})).status_code == 403
    assert (await reader.get(f"{API}/ai/analyses")).status_code == 200
    writer = await bearer_client(client_factory, user_client, ["read", "ai"])
    created = await writer.post(f"{API}/ai/analyses", json={"symbol": SYMBOL})
    assert created.status_code == 202, created.text
    assert (await _wait(user_client, created.json()["id"]))["status"] == "done"


async def test_a_chat_stays_readable_whatever_text_the_model_sends(
    user_client: ApiClient, brains: Callable[[str, Brain], list[LLMRequest]]
) -> None:
    """JSON can spell half a surrogate pair; stored as it is, the thread could never be sent again."""
    brains("chat", lambda _request: DemoReply(text="Up \ud800 and \ud83d\ude80, not \0 or \\u0000"))
    thread = (await user_client.post(f"{API}/chat/threads", json={})).json()
    turn = await user_client.post(f"{API}/chat/threads/{thread['id']}/messages", json={"text": "Hello"})
    assert turn.status_code == 200, turn.text
    stored = await user_client.get(f"{API}/chat/threads/{thread['id']}")
    assert stored.status_code == 200, stored.text
    assert "Up \ufffd and \U0001f680, not \ufffd or \\\\u0000" in json.dumps(stored.json(), ensure_ascii=False)
