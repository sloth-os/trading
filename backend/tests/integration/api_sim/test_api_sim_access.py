"""Token scopes, tenant isolation, the opt-in leaderboard and the OpenAPI document of the simulator API."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from statistics import fmean, stdev
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import delete

from app.api.routers.leaderboard import get_leaderboard
from app.api.state import AppContext
from app.db.models.sim import Account, EquitySnapshot
from app.sim.mapping import PUBLIC_SINCE_KEY
from tests.conftest import API, ApiClient
from tests.integration.api_sim.support import SYMBOL, create_account, replay_account, submit

ClientFactory = Callable[..., Awaitable[ApiClient]]
ORDER = {"symbol": SYMBOL, "side": "buy", "qty": "1"}
RESTING = {**ORDER, "type": "limit", "limit_price": "1.00", "tif": "gtc"}
SIM_TAGS = {"market", "watchlists", "worlds", "accounts", "trading", "leaderboard"}


async def token_client(client: ApiClient, factory: ClientFactory, *scopes: str) -> ApiClient:
    created = await client.post(
        f"{API}/auth/tokens",
        json={"current_password": client.password, "name": "-".join(scopes), "scopes": list(scopes)},
    )
    assert created.status_code == 201, created.text
    return await factory(headers={"Authorization": f"Bearer {created.json()['token']}"})


async def test_read_tokens_cannot_mutate_and_trade_tokens_can(
    user_client: ApiClient, client_factory: ClientFactory
) -> None:
    world, account = await replay_account(user_client)
    watchlist = (await user_client.post(f"{API}/watchlists", json={"name": "Mine"})).json()
    base = f"{API}/accounts/{account['id']}"
    reader = await token_client(user_client, client_factory, "read")
    trader = await token_client(user_client, client_factory, "read", "trade")

    for path in (
        "/worlds",
        f"/worlds/{world['id']}",
        "/accounts",
        f"/accounts/{account['id']}/positions",
        f"/accounts/{account['id']}/orders",
        f"/accounts/{account['id']}/performance",
        f"/accounts/{account['id']}/habits",
        "/watchlists",
        "/leaderboard",
        f"/market/clock?world_id={world['id']}",
        f"/market/quotes?symbols={SYMBOL}&world_id={world['id']}",
    ):
        assert (await reader.get(f"{API}{path}")).status_code == 200, path
    preview = await reader.post(f"{base}/orders/preview", json=ORDER)
    assert preview.status_code == 200 and preview.json()["accepted"]

    mutations: list[tuple[str, str, dict[str, Any] | None]] = [
        ("POST", "/worlds", {"data_mode": "synthetic", "start": "2023-03-01"}),
        ("PATCH", f"/worlds/{world['id']}", {"name": "x"}),
        ("POST", f"/worlds/{world['id']}/step", None),
        ("DELETE", f"/worlds/{world['id']}", None),
        ("POST", "/accounts", {"name": "x", "world_id": world["id"]}),
        ("PATCH", f"/accounts/{account['id']}", {"name": "x"}),
        ("POST", f"/accounts/{account['id']}/cash", {"action": "deposit", "amount": "1"}),
        ("POST", f"/accounts/{account['id']}/reset", {}),
        ("POST", f"/accounts/{account['id']}/orders", ORDER),
        ("DELETE", f"/accounts/{account['id']}/orders", None),
        ("POST", f"/accounts/{account['id']}/positions/{SYMBOL}/close", None),
        ("POST", "/watchlists", {"name": "x"}),
        ("PUT", f"/watchlists/{watchlist['id']}/items/{SYMBOL}", None),
        ("DELETE", f"/watchlists/{watchlist['id']}", None),
    ]
    for method, path, body in mutations:
        denied = await reader.request(method, f"{API}{path}", json=body)
        assert denied.status_code == 403, (method, path, denied.text)
        assert denied.json()["error"]["code"] == "insufficient_scope"
        assert denied.json()["error"]["details"] == {"required": ["trade"]}

    placed = await trader.post(f"{base}/orders", json=ORDER)
    assert placed.status_code == 201 and placed.json()["source"] == "api"
    by_hand = await submit(user_client, account["id"])
    assert by_hand["source"] == "user"
    assert (await trader.delete(f"{base}/orders/{placed.json()['id']}")).status_code == 200

    anonymous = await client_factory()
    assert (await anonymous.get(f"{API}/accounts")).status_code == 401
    assert (await anonymous.get(f"{API}/market/clock")).status_code == 401
    assert (await anonymous.post(f"{base}/orders", json=ORDER)).status_code in {401, 403}


async def test_another_users_resources_answer_404_on_every_route(
    app: FastAPI, user_client: ApiClient, other_client: ApiClient
) -> None:
    world, account = await replay_account(user_client)
    order = await submit(user_client, account["id"], **RESTING)
    watchlist = (await user_client.post(f"{API}/watchlists", json={"name": "Mine", "symbols": [SYMBOL]})).json()
    values = {
        "world_id": world["id"],
        "account_id": account["id"],
        "order_id": order["id"],
        "watchlist_id": watchlist["id"],
        "symbol": SYMBOL,
    }
    bodies: dict[tuple[str, str], dict[str, Any]] = {
        ("PATCH", "/worlds/{world_id}"): {"name": "Taken"},
        ("POST", "/worlds/{world_id}/step"): {"steps": 1},
        ("POST", "/worlds/{world_id}/play"): {},
        ("POST", "/worlds/{world_id}/run-to"): {"date": "2023-03-10"},
        ("PATCH", "/accounts/{account_id}"): {"name": "Taken"},
        ("POST", "/accounts/{account_id}/reset"): {},
        ("POST", "/accounts/{account_id}/cash"): {"action": "withdraw", "amount": "1"},
        ("POST", "/accounts/{account_id}/orders/preview"): ORDER,
        ("POST", "/accounts/{account_id}/orders"): ORDER,
        ("PATCH", "/accounts/{account_id}/orders/{order_id}"): {"qty": "2"},
        ("PATCH", "/watchlists/{watchlist_id}"): {"name": "Taken"},
        ("POST", "/watchlists/{watchlist_id}/items"): {"symbols": [SYMBOL]},
    }

    checked = 0
    for path, item in app.openapi()["paths"].items():
        template = path.removeprefix(API)
        if not any(f"{{{name}}}" in template for name in ("world_id", "account_id", "watchlist_id")):
            continue
        for method in sorted(name.upper() for name in item):
            response = await other_client.request(
                method, API + template.format(**values), json=bodies.get((method, template))
            )
            assert response.status_code == 404, (method, template, response.text)
            assert response.json()["error"]["code"].endswith("_not_found"), (method, template)
            checked += 1
    assert checked >= 28

    market_reads = [
        ("/market/search", {"q": "syn"}),
        (f"/market/instruments/{SYMBOL}", {}),
        ("/market/quotes", {"symbols": SYMBOL}),
        ("/market/bars", {"symbol": SYMBOL}),
        ("/market/news", {}),
        (f"/market/fundamentals/{SYMBOL}", {}),
        ("/market/overview", {}),
        ("/market/clock", {}),
    ]
    for path, params in market_reads:
        hidden = await other_client.get(f"{API}{path}", params={**params, "world_id": world["id"]})
        assert hidden.status_code == 404 and hidden.json()["error"]["code"] == "world_not_found", path
    indicators = {"symbol": SYMBOL, "world_id": world["id"], "expressions": [{"name": "c", "expr": "close"}]}
    assert (await other_client.post(f"{API}/market/indicators", json=indicators)).status_code == 404
    foreign_world = await other_client.post(f"{API}/accounts", json={"name": "Squat", "world_id": world["id"]})
    assert foreign_world.status_code == 404

    assert [row["id"] for row in (await other_client.get(f"{API}/worlds")).json()["items"]] == [1]
    assert (await other_client.get(f"{API}/accounts", params={"include_closed": True})).json()["items"] == []
    assert (await other_client.get(f"{API}/watchlists")).json()["items"] == []
    assert (await other_client.get(f"{API}/accounts", params={"world_id": world["id"]})).json()["items"] == []

    untouched = (await user_client.get(f"{API}/accounts/{account['id']}/orders/{order['id']}")).json()
    assert untouched["status"] == "new" and untouched["qty"] == "1"
    assert (await user_client.get(f"{API}/worlds/{world['id']}")).json()["last_session"] == "2023-03-01"
    assert (await user_client.get(f"{API}/watchlists")).json()["items"][0]["name"] == "Mine"


async def seed_history(context: AppContext, account_id: int, equities: list[float]) -> None:
    """Replace the account's snapshots by one end-of-day point per day, ending yesterday."""
    first = datetime.now(UTC).replace(hour=21, minute=0, second=0, microsecond=0) - timedelta(days=len(equities))
    async with context.db.write_session() as session:
        await session.execute(delete(EquitySnapshot).where(EquitySnapshot.account_id == account_id))
        session.add_all(
            EquitySnapshot(
                account_id=account_id, ts=first + timedelta(days=day), kind="eod", equity=equity, cash=equity
            )
            for day, equity in enumerate(equities)
        )


async def published_long_ago(context: AppContext, account_id: int) -> None:
    async with context.db.write_session() as session:
        account = await session.get_one(Account, account_id)
        account.settings = {**account.settings, PUBLIC_SINCE_KEY: "2020-01-01T00:00:00+00:00"}
    get_leaderboard(context).invalidate()


async def test_leaderboard_ranks_only_opted_in_accounts_of_sufficient_age(
    user_client: ApiClient, other_client: ApiClient, context: AppContext
) -> None:
    board = f"{API}/leaderboard"
    steady = await create_account(user_client, 1, name="Steady")
    young = await create_account(user_client, 1, name="Young")
    winner = await create_account(other_client, 1, name="Winner")
    await seed_history(context, steady["id"], [100_000, 101_000, 99_990, 102_000, 103_000, 104_000, 105_000])
    await seed_history(context, winner["id"], [100_000, 104_000, 108_000, 112_000, 116_000, 118_000, 120_000])
    await seed_history(context, young["id"], [100_000, 150_000, 200_000])

    empty = (await user_client.get(board)).json()
    assert empty["entries"] == [] and empty["pending_account_ids"] == [] and empty["min_sessions"] == 5

    for client, account in ((user_client, steady), (user_client, young), (other_client, winner)):
        opted_in = await client.patch(f"{API}/accounts/{account['id']}", json={"is_public": True})
        assert opted_in.status_code == 200 and opted_in.json()["is_public"] is True
    # What the accounts did before nobody could follow, so none of it counts.
    fresh = (await user_client.get(board)).json()
    assert fresh["entries"] == [] and fresh["pending_account_ids"] == [steady["id"], young["id"]]

    for account in (steady, young, winner):
        await published_long_ago(context, account["id"])
    mine = (await user_client.get(board)).json()
    assert [(row["rank"], row["account_name"], row["is_mine"]) for row in mine["entries"]] == [
        (1, "Winner", False),
        (2, "Steady", True),
    ]
    assert mine["pending_account_ids"] == [young["id"]] and mine["period"] == "all"
    first, second = mine["entries"]
    assert abs(first["return_pct"] - 0.20) < 1e-9 and abs(second["return_pct"] - 0.05) < 1e-9
    assert first["trader"] == "bob" and first["max_drawdown"] == 0.0
    assert (first["attempts"], second["attempts"]) == (1, 2)  # Alice has two accounts there
    assert abs(second["max_drawdown"] - (99_990 / 101_000 - 1)) < 1e-9
    assert second["sessions"] == second["age_sessions"] == 6 and second["since_ts"].endswith("Z")
    theirs = (await other_client.get(board)).json()
    assert [row["is_mine"] for row in theirs["entries"]] == [True, False] and theirs["pending_account_ids"] == []

    for period in ("1m", "3m", "ytd"):
        ranked = (await user_client.get(board, params={"period": period})).json()
        assert [row["account_name"] for row in ranked["entries"]] == ["Winner", "Steady"], period
    assert (await user_client.get(board, params={"period": "5y"})).status_code == 422
    top = (await user_client.get(board, params={"limit": 1})).json()
    assert [row["account_name"] for row in top["entries"]] == ["Winner", "Steady"]
    assert [row["account_name"] for row in (await other_client.get(board, params={"limit": 1})).json()["entries"]] == [
        "Winner"
    ]

    reset = await other_client.post(f"{API}/accounts/{winner['id']}/reset", json={})
    assert reset.status_code == 200 and reset.json()["reset_count"] == 1
    after_reset = (await other_client.get(board)).json()
    assert [row["account_name"] for row in after_reset["entries"]] == ["Steady"]
    assert after_reset["pending_account_ids"] == [winner["id"]]

    await user_client.patch(f"{API}/accounts/{steady['id']}", json={"is_public": False})
    assert (await other_client.get(board)).json()["entries"] == []


async def test_leaderboard_neutralizes_deposits(user_client: ApiClient, context: AppContext) -> None:
    account = await create_account(user_client, 1, name="Funded", is_public=True)
    first = datetime.now(UTC).replace(hour=21, minute=0, second=0, microsecond=0) - timedelta(days=7)
    equities = [100_000.0, 100_000.0, 150_000.0, 150_000.0, 150_000.0, 150_000.0, 165_000.0]
    async with context.db.write_session() as session:
        await session.execute(delete(EquitySnapshot).where(EquitySnapshot.account_id == account["id"]))
        session.add_all(
            EquitySnapshot(
                account_id=account["id"],
                ts=first + timedelta(days=day),
                kind="eod",
                equity=equity,
                cash=equity,
                net_flow=50_000.0 if day == 2 else 0.0,
            )
            for day, equity in enumerate(equities)
        )
    await user_client.patch(f"{API}/accounts/{account['id']}", json={"name": "Funded twice"})

    entries = (await user_client.get(f"{API}/leaderboard")).json()["entries"]
    assert [row["account_name"] for row in entries] == ["Funded twice"]
    assert abs(entries[0]["return_pct"] - 0.10) < 1e-9


async def test_an_account_has_one_sharpe_ratio(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leaderboard and the account's own report subtract the same risk-free rate."""

    async def bills(on: date | None = None) -> float:
        return 0.05

    monkeypatch.setattr(context.market_data, "risk_free_rate", bills)
    account = await create_account(user_client, 1, name="Shown twice", is_public=True)
    equities = [100_000 * 1.001**day * (1.004 if day % 2 else 1.0) for day in range(25)]
    await seed_history(context, account["id"], equities)

    returns = [after / before - 1 for before, after in pairwise(equities)]
    expected = (fmean(returns) - 0.05 / 252) / stdev(returns) * 252**0.5
    report = (await user_client.get(f"{API}/accounts/{account['id']}/performance")).json()
    entry = (await user_client.get(f"{API}/leaderboard")).json()["entries"][0]
    assert report["metrics"]["sharpe"] == pytest.approx(expected)
    assert entry["sharpe"] == pytest.approx(expected)


async def test_the_openapi_document_builds_with_unique_operation_ids(client: ApiClient) -> None:
    response = await client.get(f"{API}/openapi.json")
    assert response.status_code == 200, response.text
    document = response.json()
    operations = [
        (path, method, operation)
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    identifiers = [operation["operationId"] for _, _, operation in operations]
    assert len(identifiers) == len(set(identifiers))

    simulator = {
        (method.upper(), path.removeprefix(API)) for path, method, op in operations if SIM_TAGS & set(op["tags"])
    }
    assert len(simulator) >= 45
    assert {
        ("GET", "/market/quotes"),
        ("POST", "/market/indicators"),
        ("PUT", "/watchlists/{watchlist_id}/items/{symbol}"),
        ("POST", "/worlds/{world_id}/run-to"),
        ("POST", "/accounts/{account_id}/orders/preview"),
        ("POST", "/accounts/{account_id}/positions/{symbol}/close"),
        ("GET", "/accounts/{account_id}/performance"),
        ("GET", "/accounts/{account_id}/habits"),
        ("GET", "/leaderboard"),
    } <= simulator
    order = document["components"]["schemas"]["OrderOut"]["properties"]
    assert {"type": "string", "pattern": r"^-?\d+(\.\d+)?$"}.items() <= order["qty"]["anyOf"][0].items()
