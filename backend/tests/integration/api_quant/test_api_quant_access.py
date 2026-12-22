"""Tenant isolation and token scopes of the quant routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, BACKTEST_CONFIG, create_strategy, spec, wait_done
from tests.integration.api_sim.support import replay_account

ClientFactory = Callable[..., Awaitable[ApiClient]]


async def token_client(client: ApiClient, factory: ClientFactory, *scopes: str) -> ApiClient:
    created = await client.post(
        f"{API}/auth/tokens",
        json={"current_password": client.password, "name": "-".join(scopes), "scopes": list(scopes)},
    )
    assert created.status_code == 201, created.text
    return await factory(headers={"Authorization": f"Bearer {created.json()['token']}"})


async def test_quant_resources_of_another_user_answer_404(user_client: ApiClient, other_client: ApiClient) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    backtest = (
        await user_client.post(f"{API}/backtests", json={"strategy_id": strategy["id"], "config": BACKTEST_CONFIG})
    ).json()
    optimization_body = {"spec": spec(), "config": {"backtest": BACKTEST_CONFIG, "max_trials": 2, "oos_fraction": 0}}
    optimization = (await user_client.post(f"{API}/optimizations", json=optimization_body)).json()
    bot = (
        await user_client.post(
            f"{API}/deployments", json={"name": "Bot", "strategy_id": strategy["id"], "account_id": account["id"]}
        )
    ).json()

    for method, path, body in [
        ("GET", f"/backtests/{backtest['id']}", None),
        ("GET", f"/backtests/{backtest['id']}/artifacts", None),
        ("POST", f"/backtests/{backtest['id']}/cancel", None),
        ("DELETE", f"/backtests/{backtest['id']}", None),
        ("GET", f"/optimizations/{optimization['id']}", None),
        ("POST", f"/optimizations/{optimization['id']}/cancel", None),
        ("POST", f"/optimizations/{optimization['id']}/apply", None),
        ("DELETE", f"/optimizations/{optimization['id']}", None),
        ("GET", f"/deployments/{bot['id']}", None),
        ("GET", f"/deployments/{bot['id']}/runs", None),
        ("POST", f"/deployments/{bot['id']}/run", None),
        ("PATCH", f"/deployments/{bot['id']}", {"status": "paused"}),
        ("DELETE", f"/deployments/{bot['id']}", None),
        ("GET", f"/jobs/{backtest['job_id']}", None),
    ]:
        response = await other_client.request(method, f"{API}{path}", json=body)
        assert response.status_code == 404, f"{method} {path}: {response.status_code} {response.text}"
    for path in ("/backtests", "/optimizations", "/deployments", "/strategies"):
        assert (await other_client.get(f"{API}{path}")).json()["items"] == []

    # Nor can another user's strategy or account be used as an input.
    foreign_run = await other_client.post(
        f"{API}/backtests", json={"strategy_id": strategy["id"], "config": BACKTEST_CONFIG}
    )
    assert foreign_run.status_code == 404
    own = await create_strategy(other_client, spec(ALWAYS_LONG))
    foreign_account = await other_client.post(
        f"{API}/deployments", json={"name": "Bot", "strategy_id": own["id"], "account_id": account["id"]}
    )
    assert foreign_account.status_code == 404 and foreign_account.json()["error"]["code"] == "account_not_found"

    # The owner's resources are untouched.
    assert (await wait_done(user_client, f"/backtests/{backtest['id']}"))["status"] == "done"
    assert (await wait_done(user_client, f"/optimizations/{optimization['id']}"))["status"] == "done"
    assert (await user_client.get(f"{API}/deployments/{bot['id']}")).json()["status"] == "active"


async def test_token_scopes_of_the_quant_routes(user_client: ApiClient, client_factory: ClientFactory) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    reader = await token_client(user_client, client_factory, "read")
    trader = await token_client(user_client, client_factory, "read", "trade")
    quant = await token_client(user_client, client_factory, "quant")

    for path in ("/quant/reference", "/quant/templates", "/strategies", "/strategies/public", "/backtests",
                 "/optimizations", "/deployments", f"/strategies/{strategy['id']}/versions"):  # fmt: skip
        assert (await reader.get(f"{API}{path}")).status_code == 200, path
    assert (await reader.post(f"{API}/quant/validate", json={"spec": spec()})).status_code == 200

    writes = [
        ("POST", "/strategies", {"spec": spec()}),
        ("PATCH", f"/strategies/{strategy['id']}", {"name": "x"}),
        ("POST", f"/strategies/{strategy['id']}/fork", None),
        ("DELETE", f"/strategies/{strategy['id']}", None),
        ("POST", "/backtests", {"strategy_id": strategy["id"], "config": BACKTEST_CONFIG}),
        ("POST", "/optimizations", {"spec": spec(), "config": {"backtest": BACKTEST_CONFIG}}),
        ("POST", "/deployments", {"name": "Bot", "strategy_id": strategy["id"], "account_id": account["id"]}),
    ]
    for client in (reader, trader):
        for method, path, body in writes:
            response = await client.request(method, f"{API}{path}", json=body)
            assert response.status_code == 403, f"{method} {path}: {response.status_code}"
    assert (await user_client.get(f"{API}/strategies")).json()["items"][0]["name"] == "Always long"
    assert (await user_client.get(f"{API}/jobs")).json()["items"] == []

    created = await quant.post(f"{API}/strategies", json={"spec": spec()})
    assert created.status_code == 201, created.text
    queued = await quant.post(f"{API}/backtests", json={"strategy_id": strategy["id"], "config": BACKTEST_CONFIG})
    assert queued.status_code == 202
    assert (await quant.post(f"{API}/backtests/{queued.json()['id']}/cancel")).status_code == 200

    anonymous = await client_factory()
    assert (await anonymous.get(f"{API}/strategies")).status_code == 401
    assert (await anonymous.get(f"{API}/quant/reference")).status_code == 401


async def test_a_bot_needs_the_trade_scope(user_client: ApiClient, client_factory: ClientFactory) -> None:
    _world, account = await replay_account(user_client)
    strategy = await create_strategy(user_client, spec(ALWAYS_LONG))
    quant = await token_client(user_client, client_factory, "quant")
    both = await token_client(user_client, client_factory, "quant", "trade")

    async def refused(method: str, path: str, body: dict[str, Any] | None = None) -> None:
        response = await quant.request(method, f"{API}{path}", json=body)
        assert response.status_code == 403, (method, path, response.text)
        error = response.json()["error"]
        assert error["code"] == "insufficient_scope" and error["details"] == {"required": ["trade"]}

    body = {"name": "Bot", "strategy_id": strategy["id"], "account_id": account["id"]}
    for active in (True, False):
        await refused("POST", "/deployments", {**body, "active": active})
    created = await both.post(f"{API}/deployments", json=body)
    assert created.status_code == 201, created.text
    path = f"/deployments/{created.json()['id']}"

    await refused("POST", f"{path}/run")
    await refused("PATCH", path, {"symbols": ["SYN-BYTE"]})
    await refused("PATCH", path, {"params": {}, "status": "active"})
    assert (await quant.patch(f"{API}{path}", json={"name": "Renamed"})).json()["name"] == "Renamed"
    assert (await both.post(f"{API}{path}/run")).status_code == 200
    assert (await quant.patch(f"{API}{path}", json={"status": "paused"})).json()["status"] == "paused"
    assert (await quant.patch(f"{API}{path}", json={"symbols": ["SYN-BYTE"]})).status_code == 200
    await refused("PATCH", path, {"status": "active"})
    assert (await user_client.patch(f"{API}{path}", json={"status": "active"})).json()["status"] == "active"
    stopped = await quant.patch(f"{API}{path}", json={"status": "stopped", "cancel_orders": True})
    assert stopped.json()["status"] == "stopped"
    assert (await quant.delete(f"{API}{path}")).status_code == 204
