"""Every AI feature end to end over HTTP on the built-in demo provider: no key, no configured provider."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.llm.demo import DEMO_LABEL
from tests.conftest import API, ApiClient
from tests.integration.api_ai.api_ai_support import sse_events
from tests.integration.api_sim.support import create_account, replay_account, step

UNIVERSE = ["SYN-ALFA", "SYN-TECX", "SYN-MKTX", "SYN-DIVX"]


async def _draft(client: ApiClient, prompt: str, **extra: Any) -> dict[str, Any]:
    response = await client.post(f"{API}/ai/strategy", json={"prompt": prompt, **extra})
    assert response.status_code == 200, response.text
    events = sse_events(response.text)
    payload = dict(events)
    assert payload["message.start"]["provider"]["demo"] and "error" not in payload, events
    draft: dict[str, Any] = payload["draft"]
    return draft


async def _say(client: ApiClient, thread_id: int, text: str, **extra: Any) -> list[tuple[str, Any]]:
    response = await client.post(f"{API}/chat/threads/{thread_id}/messages", json={"text": text, **extra})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return sse_events(response.text)


async def _wait(client: ApiClient, url: str, *, busy: tuple[str, ...], timeout: float = 60.0) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await client.get(url)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        if body["status"] not in busy:
            return body
        assert asyncio.get_running_loop().time() < deadline, f"still {body['status']}: {url}"
        await asyncio.sleep(0.05)


@pytest.mark.parametrize(
    ("prompt", "check"),
    [
        (
            "A moving average crossover with 10 and 50 day averages on SYN-ALFA and SYN-TECX, stop 6%",
            lambda spec: (
                spec["universe"] == ["SYN-ALFA", "SYN-TECX"]
                and (spec["params"]["fast"]["value"], spec["params"]["slow"]["value"]) == (10, 50)
                and spec["risk"]["stop_loss_pct"] == 0.06
                and "crossover" in spec["signals"]["long_entry"]
            ),
        ),
        (
            "Buy when the 7 day RSI drops below 30 and sell above 60",
            lambda spec: (
                (spec["params"]["rsi_len"]["value"], spec["params"]["oversold"]["value"]) == (7, 30)
                and spec["params"]["exit_level"]["value"] == 60
                and "rsi" in spec["indicators"]["rsi_value"]
            ),
        ),
        (
            "Breakout above the 40 day high for SYN-ALFA",
            lambda spec: spec["params"]["entry_len"]["value"] == 40 and spec["universe"] == ["SYN-ALFA"],
        ),
        (
            "Monthly momentum rotation between SYN-MKTX, SYN-TECX and SYN-DIVX",
            lambda spec: (
                spec["mode"] == "rebalance"
                and spec["universe"] == ["SYN-MKTX", "SYN-TECX", "SYN-DIVX"]
                and spec["rebalance"]["rank_by"] == "momentum"
            ),
        ),
    ],
)
async def test_the_strategy_builder_brain_turns_phrases_into_valid_specs(
    user_client: ApiClient, prompt: str, check: Any
) -> None:
    draft = await _draft(user_client, prompt)
    assert draft["valid"], draft["issues"]
    assert check(draft["spec"]), draft["spec"]
    assert DEMO_LABEL in draft["explanation"] and any("Demo output" in caveat for caveat in draft["caveats"])
    assert draft["suggested_symbols"] == draft["spec"]["universe"]


async def test_the_strategy_builder_brain_edits_the_current_spec(user_client: ApiClient) -> None:
    draft = await _draft(user_client, "Trend following with moving averages on SYN-ALFA")
    stop = draft["spec"]["risk"]["stop_loss_pct"]
    edited = await _draft(user_client, "Tighten the stop and add SYN-TECX", current_spec=draft["spec"])
    assert edited["valid"], edited["issues"]
    assert edited["spec"]["risk"]["stop_loss_pct"] == round(stop * 0.7, 4)
    assert edited["spec"]["universe"] == ["SYN-ALFA", "SYN-TECX"]
    assert edited["spec"]["params"] == draft["spec"]["params"]


async def test_the_analyst_brain_derives_the_signal_from_the_data_pack(user_client: ApiClient) -> None:
    created = await user_client.post(f"{API}/ai/analyses", json={"symbol": "SYN-ALFA", "horizon": "swing"})
    assert created.status_code == 202, created.text
    analysis = await _wait(user_client, f"{API}/ai/analyses/{created.json()['id']}", busy=("queued", "running"))
    assert analysis["status"] == "done", analysis
    signal, pack = analysis["signal"], analysis["data_pack"]
    assert signal["rating"] in ("strong_buy", "buy", "hold", "sell", "strong_sell")
    assert DEMO_LABEL in signal["thesis"] and DEMO_LABEL in analysis["report_md"]
    # The reading follows the pack: an uptrend can never come out as a sell, and vice versa.
    trend = pack["technicals"]["flags"]["trend"]
    assert not (trend == "uptrend" and "sell" in signal["rating"])
    assert not (trend == "downtrend" and "buy" in signal["rating"])
    last = pack["prices"]["last_close"]
    for level in signal["key_levels"]["support"]:
        assert level < last
    if signal["plan"] and signal["plan"]["action"] == "buy":
        assert signal["plan"]["stop"] < signal["plan"]["entry"] < signal["plan"]["target"]
    assert not any("dropped by the platform" in gap for gap in signal["data_gaps"])


async def test_the_copilot_brain_answers_with_read_tools_and_proposes_an_order(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    created = await user_client.post(
        f"{API}/chat/threads",
        json={"context": {"world_id": world["id"], "account_id": account["id"]}, "trade_permission": "propose"},
    )
    assert created.status_code == 201, created.text
    thread = created.json()
    assert thread["context"]["account_id"] == account["id"] and thread["trade_permission"] == "propose"

    events = await _say(user_client, thread["id"], "How are SYN-ALFA and SYN-TECX doing? And my portfolio?")
    names = [name for name, _ in events]
    assert names[0] == "message.start" and names[-1] == "message.end"
    started = [data["name"] for name, data in events if name == "tool.start"]
    assert {"get_quotes", "get_price_history", "get_account"} <= set(started)
    assert all(data["ok"] for name, data in events if name == "tool.end")
    answer = "".join(data["text"] for name, data in events if name == "text.delta")
    assert DEMO_LABEL in answer and "SYN-ALFA" in answer
    assert dict(events)["message.start"]["provider"]["demo"]

    events = await _say(user_client, thread["id"], "Buy 10 SYN-ALFA")
    proposal = dict(events)["proposal.created"]
    assert proposal["status"] == "pending" and proposal["orders"][0]["symbol"] == "SYN-ALFA"
    assert "waits for your approval" in "".join(data["text"] for name, data in events if name == "text.delta")
    assert (await user_client.get(f"{API}/accounts/{account['id']}/orders")).json()["items"] == []
    listed = (await user_client.get(f"{API}/proposals")).json()["items"]
    assert [item["id"] for item in listed] == [proposal["id"]]

    approved = await user_client.post(f"{API}/proposals/{proposal['id']}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "executed"
    (order,) = (await user_client.get(f"{API}/accounts/{account['id']}/orders")).json()["items"]
    assert order["symbol"] == "SYN-ALFA" and order["source"] == "copilot"
    await step(user_client, world["id"])
    positions = (await user_client.get(f"{API}/accounts/{account['id']}")).json()["positions"]
    assert [(position["symbol"], float(position["qty"])) for position in positions] == [("SYN-ALFA", 10.0)]

    # The world moved on: a new proposal is made for the new bar, and this one is rejected.
    events = await _say(user_client, thread["id"], "Sell 4 SYN-ALFA")
    second = dict(events)["proposal.created"]
    rejected = await user_client.post(f"{API}/proposals/{second['id']}/reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert (await user_client.post(f"{API}/proposals/{second['id']}/approve")).status_code == 409
    assert (await user_client.get(f"{API}/proposals")).json()["items"] == []
    assert len((await user_client.get(f"{API}/proposals", params={"status": "all"})).json()["items"]) == 2

    detail = (await user_client.get(f"{API}/chat/threads/{thread['id']}")).json()
    assert detail["title"].startswith("How are SYN-ALFA")
    assert [message["role"] for message in detail["messages"]][:4] == ["user", "assistant", "tool", "assistant"]
    assert detail["messages"][0]["text"] == "How are SYN-ALFA and SYN-TECX doing? And my portfolio?"
    assert "provider_raw" not in detail["messages"][1]
    assert [item["id"] for item in (await user_client.get(f"{API}/chat/threads")).json()["items"]] == [thread["id"]]


async def test_the_agent_brain_trades_a_replay_world_within_its_limits(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    body = {
        "name": "Momentum",
        "account_id": account["id"],
        "instructions": "Follow momentum.",
        "config": {"universe": {"symbols": UNIVERSE}, "autonomy": "execute"},
    }
    created = await user_client.post(f"{API}/agents", json=body)
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["status"] == "paused" and agent["config"]["risk"]["max_order_pct"] == 0.1
    started = await user_client.post(f"{API}/agents/{agent['id']}/start")
    assert started.status_code == 200 and started.json()["status"] == "active"
    assert (await user_client.get(f"{API}/accounts/{account['id']}")).json()["automation"] == {
        "kind": "agent",
        "ref_id": str(agent["id"]),
    }

    # Each step waits for the agent: when it returns, the run of that bar is on record.
    for _ in range(3):
        await step(user_client, world["id"])
    runs = (await user_client.get(f"{API}/agents/{agent['id']}/runs")).json()["items"]
    assert [run["status"] for run in runs] == ["done", "done", "done"]
    assert all(run["trigger"] == "replay" and run["decision"]["reported"] for run in runs)
    assert all(DEMO_LABEL in run["summary"] for run in runs)
    orders = (await user_client.get(f"{API}/accounts/{account['id']}/orders")).json()["items"]
    run_orders = sorted(order_id for run in runs for order_id in run["order_ids"])
    assert orders and sorted(order["id"] for order in orders) == run_orders
    assert all(order["source"] == "agent" for order in orders)
    equity = float((await user_client.get(f"{API}/accounts/{account['id']}")).json()["equity"])
    for order in orders:
        # Inside the hard limit of 10 % of equity per order.
        assert float(order["qty"]) * float(order["avg_fill_price"] or 0) <= 0.1 * equity * 1.05
    detail = (await user_client.get(f"{API}/agents/{agent['id']}/runs/{runs[-1]['id']}")).json()
    assert [entry["role"] for entry in detail["transcript"]][:2] == ["system", "user"]
    assert "transcript" not in runs[0]
    journal = (await user_client.get(f"{API}/agents/{agent['id']}/memories")).json()["items"]
    assert len(journal) == 3 and all(note["kind"] == "journal" for note in journal)

    # Run once on demand: 202 and a run that finishes in the background.
    accepted = await user_client.post(f"{API}/agents/{agent['id']}/run")
    assert accepted.status_code == 202 and accepted.json()["status"] in ("running", "done")
    manual = await _wait(user_client, f"{API}/agents/{agent['id']}/runs/{accepted.json()['id']}", busy=("running",))
    assert (manual["status"], manual["trigger"]) == ("done", "manual")

    paused = await user_client.post(f"{API}/agents/{agent['id']}/pause")
    assert paused.json()["status"] == "paused"
    assert (await user_client.get(f"{API}/accounts/{account['id']}")).json()["automation"] is None
    removed = await user_client.delete(f"{API}/agents/{agent['id']}/memories/{journal[0]['id']}")
    assert removed.status_code == 204
    patched = await user_client.patch(f"{API}/agents/{agent['id']}", json={"name": "Renamed"})
    assert patched.status_code == 200 and patched.json()["name"] == "Renamed"
    assert (await user_client.post(f"{API}/agents/{agent['id']}/stop")).json()["status"] == "stopped"
    assert (await user_client.delete(f"{API}/agents/{agent['id']}")).status_code == 204
    assert (await user_client.get(f"{API}/agents")).json()["items"] == []


async def test_agent_requests_are_validated(user_client: ApiClient) -> None:
    account = await create_account(user_client)
    base = {"name": "Agent", "account_id": account["id"]}
    for config, status in (
        ({"universe": {"symbols": []}}, 422),
        ({"universe": {"symbols": ["SYN-ALFA"]}, "risk": {"max_order_pct": 2}}, 422),
        ({"universe": {"symbols": ["SYN-ALFA"]}, "schedule": {"kind": "interval", "minutes": 1}}, 422),
        ({"universe": {"symbols": ["SYN-ALFA"]}, "risk": {"allowed_symbols": ["SYN-ALFA"]}}, 422),
        ({"universe": {"symbols": ["SYN-ALFA"]}, "autonomy": "yolo"}, 422),
    ):
        response = await user_client.post(f"{API}/agents", json={**base, "config": config})
        assert response.status_code == status, response.text
    assert (await user_client.post(f"{API}/agents", json={**base, "account_id": 999_999})).status_code == 404
    created = await user_client.post(
        f"{API}/agents",
        json={**base, "config": {"universe": {"mode": "any"}, "schedule": {"kind": "daily", "time": "08:00"}}},
    )
    assert created.status_code == 201, created.text
    started = (await user_client.post(f"{API}/agents/{created.json()['id']}/start")).json()
    assert started["next_run_at"].endswith("T08:00:00Z")
