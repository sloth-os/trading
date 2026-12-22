"""Helpers of the simulator API tests: a synthetic replay world and an account in it, over HTTP."""

from __future__ import annotations

from typing import Any

from tests.conftest import API, ApiClient

#: A replay world on generated data: its present is the close of 1 March 2023 (a Wednesday).
WORLD_START = "2023-03-01"
WORLD_END = "2023-04-28"
SYMBOL = "SYN-ALFA"
NO_COSTS = {"slippage_bps": "0", "crypto_slippage_bps": "0"}


async def create_world(client: ApiClient, **fields: Any) -> dict[str, Any]:
    body = {"name": "Practice", "start": WORLD_START, "end": WORLD_END, "data_mode": "synthetic", **fields}
    response = await client.post(f"{API}/worlds", json=body)
    assert response.status_code == 201, response.text
    world: dict[str, Any] = response.json()
    return world


async def create_account(client: ApiClient, world_id: int = 1, **fields: Any) -> dict[str, Any]:
    body = {"name": "Paper", "world_id": world_id, "starting_cash": "100000", "settings": NO_COSTS, **fields}
    response = await client.post(f"{API}/accounts", json=body)
    assert response.status_code == 201, response.text
    account: dict[str, Any] = response.json()
    return account


async def replay_account(client: ApiClient, **fields: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """A fresh synthetic replay world with one account of ``client``'s user."""
    world = await create_world(client)
    return world, await create_account(client, world["id"], **fields)


async def step(client: ApiClient, world_id: int, steps: int = 1) -> dict[str, Any]:
    response = await client.post(f"{API}/worlds/{world_id}/step", json={"steps": steps})
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def submit(client: ApiClient, account_id: int, **order: Any) -> dict[str, Any]:
    body = {"symbol": SYMBOL, "side": "buy", "qty": "10", **order}
    response = await client.post(f"{API}/accounts/{account_id}/orders", json=body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def create_competition(client: ApiClient, **fields: Any) -> dict[str, Any]:
    """A private competition on a generated market of its own: ten sessions from 6 to 17 March 2023.

    Its prices are new every time: ``SYMBOL`` costs between about 15 and 800, so 100 units are what the starting
    cash always pays for.
    """
    body = {
        "name": "Spring cup",
        "market": "generated",
        "visibility": "private",
        "start": "2023-03-06",
        "end": "2023-03-17",
        "starting_cash": "100000",
        "settings": NO_COSTS,
        **fields,
    }
    response = await client.post(f"{API}/competitions", json=body)
    assert response.status_code == 201, response.text
    competition: dict[str, Any] = response.json()
    return competition


async def join(client: ApiClient, competition_id: int, code: str | None = None) -> dict[str, Any]:
    """Join, with ``code`` if given; the competition as the member sees it."""
    if code is None:
        response = await client.post(f"{API}/competitions/{competition_id}/join")
    else:
        response = await client.post(f"{API}/competitions/join", json={"code": code})
    assert response.status_code == 200, response.text
    joined: dict[str, Any] = response.json()
    return joined
