"""The routes of the agent trials on a running application: demo model, generated market, worker processes."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from sqlalchemy import func, select

from app.api.state import AppContext
from app.db.models import Agent, AgentRun, AgentTrial
from app.db.models.sim import Account, World
from tests.conftest import API, ApiClient
from tests.integration.api_ai.api_ai_support import create_provider

ASKED = {"market": "generated", "symbols": ["SYN-TREND", "SYN-MKTX"], "sessions": 6, "decide_every": 3}


async def new_agent(client: ApiClient, **fields: Any) -> dict[str, Any]:
    account = await client.post(f"{API}/accounts", json={"name": "Main", "starting_cash": "20000"})
    assert account.status_code == 201, account.text
    config = {"universe": {"symbols": ["SYN-TREND"]}, **fields.pop("config", {})}
    body = {"name": "Repeater", "account_id": account.json()["id"], "config": config, **fields}
    response = await client.post(f"{API}/agents", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def finished(client: ApiClient, trial_id: int) -> dict[str, Any]:
    for _ in range(600):
        found = (await client.get(f"{API}/agent-trials/{trial_id}")).json()
        if found["status"] not in ("queued", "running"):
            return dict(found)
        await asyncio.sleep(0.1)
    raise TimeoutError("the trial did not end")


async def test_a_trial_from_the_plan_to_its_deletion(user_client: ApiClient, context: AppContext) -> None:
    agent = await new_agent(user_client)
    url = f"{API}/agents/{agent['id']}/trials"
    plan = await user_client.post(f"{url}/plan", json={**ASKED, "repetitions": 2})
    assert plan.status_code == 200, plan.text
    planned = plan.json()
    assert (planned["decisions"], planned["runs"], planned["sessions"]) == (2, 4, 6)
    assert planned["tokens"] == {"per_run": 200_000, "total": 800_000, "basis": "budget", "measured_runs": 0}
    assert planned["provider"]["demo"] and planned["training"] == {"state": "untrained", "until": None}
    assert planned["trades_directly"] and planned["starting_cash"] == "20000.00" and planned["allowance"] is None
    assert (await user_client.get(f"{API}/agent-trials")).json()["items"] == []

    strategy = await user_client.post(
        f"{API}/strategies",
        json={
            "name": "Half",
            "spec": {
                "name": "Half",
                "mode": "rebalance",
                "universe": ["SYN-MKTX"],
                "rebalance": {"schedule": "monthly", "cash_buffer": 0.5},
            },
        },
    )
    assert strategy.status_code == 201, strategy.text
    asked = {**ASKED, "repetitions": 2, "strategy_id": strategy.json()["id"]}
    started = await user_client.post(url, json=asked)
    assert started.status_code == 202, started.text
    refused = await user_client.post(url, json=asked)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "trial_active")
    trial = await finished(user_client, started.json()["id"])
    assert (trial["status"], trial["error"]) == ("done", ""), trial
    assert trial["finished_repetitions"] == 2 and trial["failed_runs"] == 0 and len(trial["days"]) == 7

    one, two = trial["results"]
    assert one["curve"] == two["curve"] == trial["median_curve"] and len(one["curve"]) == 7
    spread = trial["spreads"]["total_return"]
    assert spread["low"] == spread["median"] == spread["high"] == one["figures"]["total_return"]
    assert [item["key"] for item in trial["alternatives"]] == ["benchmark", "equal_parts", "strategy"]
    for item in trial["alternatives"]:
        assert item["note"] == "" and len(item["curve"]) == 7 and item["better"] in (0, 2)
    assert trial["usage"]["runs"] == 4

    detail = await user_client.get(f"{API}/agent-trials/{trial['id']}/repetitions/1")
    assert detail.status_code == 200, detail.text
    assert len(detail.json()["runs"]) == 2 and detail.json()["runs"][0]["summary"]

    # The seed is in no answer, and what was hidden is gone.
    async with context.db.read_session() as session:
        seed = await session.scalar(select(AgentTrial.market_seed))
        assert list(await session.scalars(select(World).where(World.trial_id.is_not(None)))) == []
    assert seed
    listed = await user_client.get(f"{API}/agent-trials", params={"agent_id": agent["id"]})
    assert [item["id"] for item in listed.json()["items"]] == [trial["id"]]
    assert "curve" not in listed.text and "results" not in listed.json()["items"][0]
    for text in (started.text, listed.text, detail.text, json.dumps(trial)):
        assert seed not in text and "seed" not in text

    again = await user_client.post(url, json={"same_market_as_id": trial["id"], "repetitions": 2})
    assert again.status_code == 202, again.text
    second = await finished(user_client, again.json()["id"])
    found = await user_client.get(f"{API}/agent-trials", params={"comparable_to_id": trial["id"]})
    assert [item["id"] for item in found.json()["items"]] == [second["id"]]

    assert (await user_client.delete(f"{API}/agent-trials/{trial['id']}")).status_code == 204
    assert (await user_client.get(f"{API}/agent-trials/{trial['id']}")).status_code == 404


async def test_the_training_date_is_a_field_of_the_provider(user_client: ApiClient) -> None:
    provider = await create_provider(user_client, training_until="2024-06")
    assert provider["training_until"] == "2024-06"
    url = f"{API}/llm/providers/{provider['id']}"
    assert (await user_client.patch(url, json={"training_until": "June"})).status_code == 422
    assert (await user_client.patch(url, json={"training_until": "2024-07"})).json()["training_until"] == "2024-07"
    assert (await user_client.patch(url, json={"default_model": "other"})).json()["training_until"] is None

    live = await new_agent(user_client, provider_id=provider["id"])
    assert live["training"] is None
    world = (await user_client.post(f"{API}/worlds", json={"start": "2024-01-02", "end": "2024-06-28"})).json()
    account = await user_client.post(f"{API}/accounts", json={"name": "Replay", "world_id": world["id"]})
    agent = await user_client.post(
        f"{API}/agents",
        json={"name": "R", "account_id": account.json()["id"], "config": {"universe": {"symbols": ["SYN-TREND"]}}},
    )
    assert agent.json()["training"] == {"state": "generated", "until": None}  # the whole installation is generated


#: What changes with the trial, its job, its model requests and the price sources it reads: that is no secret.
_OF_THE_TRIAL = {
    "/agent-trials",
    "/jobs",
    "/llm/usage",
    "/admin/jobs",
    "/admin/llm/usage",
    "/admin/market/providers",
    "/admin/stats",
}


async def test_nothing_of_a_running_repetition_can_be_seen(
    user_client: ApiClient, admin_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every route of the API, for the owner and for an administrator, while the hidden world exists."""
    agent = await new_agent(user_client)
    paths: dict[str, Any] = (await user_client.get(f"{API}/openapi.json")).json()["paths"]
    plain = [path for path, item in paths.items() if "get" in item and "{" not in path and "stream" not in path]
    assert len(plain) > 25

    async def answers() -> dict[tuple[str, str], str]:
        clients = {"owner": user_client, "admin": admin_client}
        return {
            (who, path): re.sub(r'"[-0-9]{10}T[^"]+"', "", (await client.get(path)).text)
            for who, client in clients.items()
            for path in plain
        }

    before = await answers()
    held, go_on, step = asyncio.Event(), asyncio.Event(), context.simulator.replay.step

    async def slow_step(user_id: int | None, world_id: int, count: int = 1) -> Any:
        async with context.db.read_session() as session:
            decided = await session.scalar(select(func.count(AgentRun.id)))
        if user_id is None and decided == 2:
            held.set()
            await go_on.wait()
        return await step(user_id, world_id, count)

    monkeypatch.setattr(context.simulator.replay, "step", slow_step)
    started = await user_client.post(f"{API}/agents/{agent['id']}/trials", json={**ASKED, "repetitions": 2})
    assert started.status_code == 202, started.text
    await asyncio.wait_for(held.wait(), 30)
    async with context.db.read_session() as session:
        world = (await session.scalars(select(World).where(World.trial_id.is_not(None)))).one()
        account = (await session.scalars(select(Account).where(Account.world_id == world.id))).one()
        copy = (await session.scalars(select(Agent).where(Agent.account_id == account.id))).one()
        run = await session.scalar(select(func.min(AgentRun.id)).where(AgentRun.agent_id == copy.id))
    ids = {"world_id": world.id, "account_id": account.id, "agent_id": copy.id, "run_id": run, "order_id": 1}

    during = await answers()
    changed = {path for key in during if (path := key[1].removeprefix(API)) and during[key] != before[key]}
    assert changed <= _OF_THE_TRIAL
    stats = json.loads(during["admin", f"{API}/admin/stats"])
    assert (stats["accounts"], stats["orders"]) == (1, 0)

    async def outcome(client: ApiClient, method: str, path: str, known: dict[str, int], **query: Any) -> Any:
        answer = await client.request(
            method.upper(), path.format(**known), params=query, json=None if method == "get" else {}
        )
        return answer.status_code, answer.json().get("error", answer.text)

    unknown = dict.fromkeys(ids, 10**6)
    asked = 0
    for client in (user_client, admin_client):
        for path, item in paths.items():
            for method in set(item) & {"get", "post", "put", "patch", "delete"} if "stream" not in path else ():
                named = set(re.findall(r"{(\w+)}", path))
                query = {field["name"] for field in item[method].get("parameters", ()) if field["in"] == "query"}
                if not (named or query & set(ids)) or not named <= set(ids):
                    continue
                hidden = await outcome(client, method, path, ids, **{key: ids[key] for key in query & set(ids)})
                nothing = await outcome(client, method, path, unknown, **dict.fromkeys(query & set(ids), 10**6))
                assert hidden == nothing, (method, path)
                assert hidden[0] >= 400 or not named, (method, path)
                asked += 1
    assert asked > 80
    go_on.set()
    trial = await finished(user_client, started.json()["id"])
    assert trial["status"] == "done"


async def test_plans_are_rate_limited(user_client: ApiClient, context: AppContext) -> None:
    """A plan reads the price history of every symbol, as a report does."""
    agent = await new_agent(user_client)
    context.limits.define("write", capacity=1, period_seconds=60)
    url = f"{API}/agents/{agent['id']}/trials/plan"
    assert (await user_client.post(url, json=ASKED)).status_code == 200
    assert (await user_client.post(url, json=ASKED)).status_code == 429
