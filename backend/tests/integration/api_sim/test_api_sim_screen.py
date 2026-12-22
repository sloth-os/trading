"""``POST /market/screen`` over HTTP, on generated data in a replay world."""

from __future__ import annotations

from typing import Any

import pytest

from app.api.state import AppContext
from tests.conftest import API, ApiClient
from tests.integration.api_sim.support import SYMBOL, WORLD_START, create_world, step

SCREEN = f"{API}/market/screen"


def request(world_id: int = 1, **fields: Any) -> dict[str, Any]:
    universe = {"kind": "symbols", "symbols": [SYMBOL, "syn-byte", "SYN-MKTX", "AAPL"]}
    return {"world_id": world_id, "universe": universe, "rank": "roc(close, 20)", **fields}


async def closes(client: ApiClient, world_id: int, symbol: str) -> list[float]:
    params = {"world_id": world_id, "symbol": symbol, "limit": 60}
    return [bar["c"] for bar in (await client.get(f"{API}/market/bars", params=params)).json()["bars"]]


async def test_a_screen_in_a_replay_world(user_client: ApiClient, other_client: ApiClient) -> None:
    world = await create_world(user_client)
    body = request(world["id"], columns=[{"label": "Average", "expr": "sma(close, 50)"}])
    response = await user_client.post(SCREEN, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["world_id"] == world["id"] and result["last_session"] == WORLD_START
    assert result["as_of_ts"] == "2023-03-01T21:00:00Z" and result["sources"] == ["synthetic"]
    assert (result["requested"], result["evaluated"], result["passed"], result["loading"]) == (4, 3, 3, 0)
    assert [(item["symbol"], item["reason"]) for item in result["skipped"]] == [("AAPL", "unknown_symbol")]
    ranks = [row["rank"] for row in result["rows"]]
    assert len(ranks) == 3 and ranks == sorted(ranks, reverse=True)
    for row in result["rows"]:
        series = await closes(user_client, world["id"], row["symbol"])
        assert row["bar_date"] == WORLD_START and row["close"] == pytest.approx(series[-1])
        assert row["change_pct"] == pytest.approx(series[-1] / series[-2] - 1)
        assert row["rank"] == pytest.approx((series[-1] / series[-21] - 1) * 100)
        assert row["values"] == [pytest.approx(sum(series[-50:]) / 50)]

    await step(user_client, world["id"])
    later = (await user_client.post(SCREEN, json=body)).json()
    assert {row["bar_date"] for row in later["rows"]} == {"2023-03-02"}

    foreign = await other_client.post(SCREEN, json=body)
    assert foreign.status_code == 404


async def test_invalid_expressions_answer_like_indicators(user_client: ApiClient) -> None:
    body = request(filter="close > smaa(close, 5)", rank="close")
    result = (await user_client.post(SCREEN, json=body)).json()
    assert result["rows"] == [] and result["evaluated"] == 0
    condition, rank = result["expressions"]
    indicators = {"symbol": SYMBOL, "expressions": [{"name": "x", "expr": body["filter"]}]}
    expected = (await user_client.post(f"{API}/market/indicators", json=indicators)).json()["series"][0]["error"]
    assert not condition["ok"] and condition["error"] == expected and expected["position"] == 8
    assert rank["ok"] and rank["type"] == "series" and rank["error"] is None


async def test_watchlist_universe_belongs_to_its_owner(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await user_client.post(f"{API}/watchlists", json={"name": "Mine", "symbols": [SYMBOL]})
    body = request(universe={"kind": "watchlist", "watchlist_id": created.json()["id"]})
    result = (await user_client.post(SCREEN, json=body)).json()
    assert result["universe"] == "Mine" and [row["symbol"] for row in result["rows"]] == [SYMBOL]
    foreign = await other_client.post(SCREEN, json=body)
    assert foreign.status_code == 404 and foreign.json()["error"]["code"] == "watchlist_not_found"


async def test_request_limits(user_client: ApiClient, client: ApiClient, context: AppContext) -> None:
    assert (await client.post(SCREEN, json=request())).status_code == 401
    column = {"label": "c", "expr": "close"}
    too_many = {"kind": "symbols", "symbols": [f"SYN-{index}" for index in range(201)]}
    for invalid in (
        request(rank=None),
        request(columns=[column] * 7),
        request(limit=201),
        request(universe=too_many),
        request(universe={"kind": "preset", "preset": "everything"}),
        request(universe={"kind": "watchlist", "watchlist_id": 1, "symbols": ["A"]}),
    ):
        assert (await user_client.post(SCREEN, json=invalid)).status_code == 422, invalid

    context.limits.define("expensive", capacity=2, period_seconds=60)
    body = request(universe={"kind": "symbols", "symbols": [SYMBOL]})
    assert [(await user_client.post(SCREEN, json=body)).status_code for _ in range(3)] == [200, 200, 429]


async def test_a_read_token_may_screen(user_client: ApiClient, client: ApiClient) -> None:
    created = await user_client.post(f"{API}/auth/tokens", json={"name": "script", "scopes": ["read"]})
    headers = {"Authorization": f"Bearer {created.json()['token']}"}
    assert (await client.post(SCREEN, json=request(), headers=headers)).status_code == 200


async def test_the_whole_synthetic_market(user_client: ApiClient) -> None:
    world = await create_world(user_client)
    body = request(world["id"], universe={"kind": "preset", "preset": "synthetic"}, limit=200)
    result = (await user_client.post(SCREEN, json=body)).json()
    assert result["requested"] == 40 and result["evaluated"] + len(result["skipped"]) == 40
