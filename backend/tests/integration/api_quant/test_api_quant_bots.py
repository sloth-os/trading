"""Bots over HTTP: a deployment trading in a replay world, the one-automation rule, failures."""

from __future__ import annotations

from typing import Any

import pytest

from app.api.deps import encode_cursor
from app.api.state import AppContext
from app.core.errors import UpstreamError
from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, SYMBOL, create_strategy, spec
from tests.integration.api_sim.support import replay_account, step


async def deploy(client: ApiClient, strategy_id: int, account_id: int, **fields: Any) -> dict[str, Any]:
    body = {"name": "Bot", "strategy_id": strategy_id, "account_id": account_id, **fields}
    response = await client.post(f"{API}/deployments", json=body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def runs_of(client: ApiClient, deployment_id: int) -> list[dict[str, Any]]:
    response = await client.get(f"{API}/deployments/{deployment_id}/runs")
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def test_a_bot_trades_across_the_steps_of_a_replay_world(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    account_id = account["id"]
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    bot = await deploy(user_client, strategy["id"], account_id)
    assert bot["status"] == "active" and bot["strategy_version"] == 1 and bot["last_run_ts"] is None
    claimed = (await user_client.get(f"{API}/accounts/{account_id}")).json()["automation"]
    assert claimed == {"kind": "bot", "ref_id": str(bot["id"])}
    assert await runs_of(user_client, bot["id"]) == []

    # First completed bar: the entry rule fires and the bot submits a bracket order.
    await step(user_client, world["id"])
    (first,) = await runs_of(user_client, bot["id"])
    assert first["status"] == "done" and first["world_ts"].startswith("2023-03-02T00:00:00")
    assert first["signals"]["fired"] == {SYMBOL: ["long_entry"]}
    assert first["signals"]["rejections"] == [] and len(first["order_ids"]) == 1
    assert "order" in first["log"]
    order = (await user_client.get(f"{API}/accounts/{account_id}/orders/{first['order_ids'][0]}")).json()
    assert (order["source"], order["source_ref"], order["status"]) == ("bot", f"deployment:{bot['id']}", "new")
    assert order["side"] == "buy" and order["symbol"] == SYMBOL and order["legs"]

    # Second bar: the order fills at the open; the bot holds and has nothing more to do.
    await step(user_client, world["id"])
    second, _ = await runs_of(user_client, bot["id"])
    assert second["world_ts"].startswith("2023-03-03") and second["status"] == "done" and second["order_ids"] == []
    detail = (await user_client.get(f"{API}/accounts/{account_id}")).json()
    assert [position["symbol"] for position in detail["positions"]] == [SYMBOL]
    equity = float(detail["equity"])
    assert float(detail["positions"][0]["market_value"]) == pytest.approx(equity / 2, rel=0.1)

    await step(user_client, world["id"], 3)
    history = await runs_of(user_client, bot["id"])
    assert len(history) == 5 and {run["status"] for run in history} == {"done"}
    current = (await user_client.get(f"{API}/deployments/{bot['id']}")).json()
    assert current["last_run_ts"] == history[0]["world_ts"] and current["consecutive_failures"] == 0
    orders = (await user_client.get(f"{API}/accounts/{account_id}/orders")).json()["items"]
    assert orders and {item["source"] for item in orders} == {"bot"}

    # Run now evaluates the latest bar again without moving the clock.
    manual = await user_client.post(f"{API}/deployments/{bot['id']}/run")
    assert manual.status_code == 200, manual.text
    assert manual.json()["signals"]["manual"] is True and manual.json()["world_ts"] == history[0]["world_ts"]
    assert len(await runs_of(user_client, bot["id"])) == 6
    page = (await user_client.get(f"{API}/deployments/{bot['id']}/runs", params={"limit": 4})).json()
    assert len(page["items"]) == 4 and page["next_cursor"]


async def test_one_automation_per_account_and_pausing(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    account_id = account["id"]
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    first = await deploy(user_client, strategy["id"], account_id, name="First")

    refused = await user_client.post(
        f"{API}/deployments", json={"name": "Second", "strategy_id": strategy["id"], "account_id": account_id}
    )
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "automation_active"
    assert [item["id"] for item in (await user_client.get(f"{API}/deployments")).json()["items"]] == [first["id"]]
    second = await deploy(user_client, strategy["id"], account_id, name="Second", active=False)
    assert second["status"] == "paused"
    resume = await user_client.patch(f"{API}/deployments/{second['id']}", json={"status": "active"})
    assert resume.status_code == 409 and resume.json()["error"]["code"] == "automation_active"

    await step(user_client, world["id"])
    open_orders = (await user_client.get(f"{API}/accounts/{account_id}/orders", params={"status": "open"})).json()
    assert open_orders["items"]
    paused = await user_client.patch(
        f"{API}/deployments/{first['id']}", json={"status": "paused", "cancel_orders": True}
    )
    assert paused.status_code == 200 and paused.json()["status"] == "paused"
    after = (await user_client.get(f"{API}/accounts/{account_id}/orders", params={"status": "open"})).json()
    assert after["items"] == []
    assert (await user_client.get(f"{API}/accounts/{account_id}")).json()["automation"] is None
    not_active = await user_client.post(f"{API}/deployments/{first['id']}/run")
    assert not_active.status_code == 409 and not_active.json()["error"]["code"] == "deployment_not_active"

    # A paused bot is not evaluated; the slot is free for the other one.
    await step(user_client, world["id"])
    assert len(await runs_of(user_client, first["id"])) == 1
    resumed = await user_client.patch(f"{API}/deployments/{second['id']}", json={"status": "active"})
    assert resumed.status_code == 200 and resumed.json()["status"] == "active"
    back = await user_client.patch(f"{API}/deployments/{first['id']}", json={"status": "active"})
    assert back.status_code == 409
    await step(user_client, world["id"])
    assert len(await runs_of(user_client, second["id"])) == 1 and len(await runs_of(user_client, first["id"])) == 1

    active = (await user_client.get(f"{API}/deployments", params={"status": "active"})).json()["items"]
    assert [item["id"] for item in active] == [second["id"]]
    assert (await user_client.delete(f"{API}/deployments/{second['id']}")).status_code == 204
    assert (await user_client.get(f"{API}/accounts/{account_id}")).json()["automation"] is None
    assert (await user_client.get(f"{API}/deployments/{second['id']}/runs")).status_code == 404


async def test_the_list_begins_with_the_bots_that_trade_and_ends_with_the_stopped_ones(user_client: ApiClient) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    running = await deploy(user_client, strategy["id"], account["id"], name="Running")
    others = [
        await deploy(user_client, strategy["id"], account["id"], name=f"Bot {number}", active=False)
        for number in range(5)
    ]
    paused, stopped = [others[1], others[4]], [others[0], others[2], others[3]]
    for bot in stopped:
        response = await user_client.patch(f"{API}/deployments/{bot['id']}", json={"status": "stopped"})
        assert response.status_code == 200, response.text

    seen: list[int] = []
    cursor: str | None = None
    pages = 0
    while pages == 0 or cursor:
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (await user_client.get(f"{API}/deployments", params=params)).json()
        seen += [item["id"] for item in page["items"]]
        cursor, pages = page["next_cursor"], pages + 1
    assert pages == 3
    assert seen == [bot["id"] for bot in (running, *reversed(paused), *reversed(stopped))]
    of_another_list = await user_client.get(f"{API}/deployments", params={"cursor": encode_cursor(7)})
    assert of_another_list.status_code == 400 and of_another_list.json()["error"]["code"] == "invalid_cursor"


async def test_deployment_requests_are_validated(user_client: ApiClient) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client)
    base = {"name": "Bot", "strategy_id": strategy["id"], "account_id": account["id"]}

    async def post(**changes: Any) -> tuple[int, str]:
        response = await user_client.post(f"{API}/deployments", json={**base, **changes})
        return response.status_code, response.json()["error"]["code"]

    assert await post(params={"nope": 3}) == (422, "invalid_strategy")
    assert await post(symbols=["AAPL"]) == (422, "unknown_symbol")  # a synthetic world only knows SYN-...
    assert await post(version=7) == (404, "strategy_version_not_found")
    assert await post(account_id=987654) == (404, "account_not_found")
    assert await post(strategy_id=987654) == (404, "strategy_not_found")
    assert (await user_client.get(f"{API}/deployments")).json()["items"] == []

    bot = await deploy(user_client, strategy["id"], account["id"], params={"fast": 10}, symbols=["syn-byte"])
    assert bot["params"] == {"fast": 10} and bot["symbols"] == ["SYN-BYTE"]
    changed = spec()
    changed["params"]["slow"]["value"] = 40
    await user_client.patch(f"{API}/strategies/{strategy['id']}", json={"spec": changed})
    rebound = await user_client.patch(f"{API}/deployments/{bot['id']}", json={"version": 2, "name": "Renamed"})
    assert rebound.status_code == 200, rebound.text
    assert rebound.json()["strategy_version"] == 2 and rebound.json()["spec"]["params"]["slow"]["value"] == 40
    bad = await user_client.patch(f"{API}/deployments/{bot['id']}", json={"params": {"fast": 10, "x": 1}})
    assert bad.status_code == 422


@pytest.mark.settings(max_deployments_per_user=1)
async def test_the_number_of_bots_is_limited(user_client: ApiClient) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    bot = await deploy(user_client, strategy["id"], account["id"], active=False)
    body = {"name": "More", "strategy_id": strategy["id"], "account_id": account["id"], "active": False}
    refused = await user_client.post(f"{API}/deployments", json=body)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "deployment_limit_reached"
    assert refused.json()["error"]["message"] == "You already have 1 bot. Stop or delete one first."
    await user_client.patch(f"{API}/deployments/{bot['id']}", json={"status": "stopped"})
    assert (await user_client.post(f"{API}/deployments", json=body)).status_code == 201


@pytest.mark.settings(max_deployments_per_user=0)
async def test_a_server_without_bots_says_that_they_are_turned_off(user_client: ApiClient) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    body = {"name": "First", "strategy_id": strategy["id"], "account_id": account["id"]}
    refused = await user_client.post(f"{API}/deployments", json=body)
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == "Strategy bots are turned off on this server."


async def test_three_failed_runs_stop_the_bot_and_notify_the_owner(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    bot = await deploy(user_client, strategy["id"], account["id"])
    bots = context.service("bots")
    healthy = bots._evaluate

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise UpstreamError("The market data source is down.", code="market_data_unavailable")

    monkeypatch.setattr(bots, "_evaluate", broken)
    await step(user_client, world["id"], 2)
    state = (await user_client.get(f"{API}/deployments/{bot['id']}")).json()
    assert (state["status"], state["consecutive_failures"]) == ("active", 2)
    assert "market data source is down" in state["error"] and state["last_run_ts"] is None

    # A good run in between resets the count.
    monkeypatch.setattr(bots, "_evaluate", healthy)
    await step(user_client, world["id"])
    assert (await user_client.get(f"{API}/deployments/{bot['id']}")).json()["consecutive_failures"] == 0

    monkeypatch.setattr(bots, "_evaluate", broken)
    await step(user_client, world["id"], 4)
    state = (await user_client.get(f"{API}/deployments/{bot['id']}")).json()
    assert (state["status"], state["consecutive_failures"]) == ("error", 3)
    history = await runs_of(user_client, bot["id"])
    assert [run["status"] for run in history] == ["failed"] * 3 + ["done"] + ["failed"] * 2
    assert history[0]["log"].startswith("market_data_unavailable")
    assert (await user_client.get(f"{API}/accounts/{account['id']}")).json()["automation"] is None
    notifications = (await user_client.get(f"{API}/notifications")).json()["items"]
    assert [item["kind"] for item in notifications if item["kind"] == "bot_error"] == ["bot_error"]

    # The owner fixes the cause and resumes the bot.
    monkeypatch.setattr(bots, "_evaluate", healthy)
    resumed = await user_client.patch(f"{API}/deployments/{bot['id']}", json={"status": "active"})
    assert resumed.json()["status"] == "active" and resumed.json()["consecutive_failures"] == 0


async def test_a_text_that_is_no_symbol_is_refused(user_client: ApiClient) -> None:
    strategy = await create_strategy(user_client)
    account = (await user_client.post(f"{API}/accounts", json={"name": "Desk", "world_id": 1})).json()
    body = {"name": "Bot", "strategy_id": strategy["id"], "account_id": account["id"]}
    response = await user_client.post(f"{API}/deployments", json=body | {"symbols": ["not a symbol!"]})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid_symbols"
    created = (
        await user_client.post(f"{API}/deployments", json=body | {"symbols": ["SYN-ALFA"], "active": False})
    ).json()
    response = await user_client.patch(f"{API}/deployments/{created['id']}", json={"symbols": ["!!"]})
    assert response.status_code == 422, response.text
