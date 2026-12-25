"""Chat, proposal and agent routes: tenant isolation, token scopes and errors before a stream starts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from tests.conftest import API, ApiClient
from tests.integration.api_ai.api_ai_support import bearer_client, create_provider, sse_events
from tests.integration.api_sim.support import replay_account

AGENT_CONFIG = {"universe": {"symbols": ["SYN-ALFA"]}}


async def _thread(client: ApiClient, world_id: int, account_id: int) -> dict[str, Any]:
    response = await client.post(
        f"{API}/chat/threads",
        json={"context": {"world_id": world_id, "account_id": account_id}, "trade_permission": "propose"},
    )
    assert response.status_code == 201, response.text
    thread: dict[str, Any] = response.json()
    return thread


async def _proposal(client: ApiClient, thread_id: int, text: str = "Buy 10 SYN-ALFA") -> dict[str, Any]:
    response = await client.post(f"{API}/chat/threads/{thread_id}/messages", json={"text": text})
    assert response.status_code == 200, response.text
    proposal: dict[str, Any] = dict(sse_events(response.text))["proposal.created"]
    return proposal


async def test_another_users_threads_proposals_and_agents_answer_404(
    user_client: ApiClient, other_client: ApiClient
) -> None:
    world, account = await replay_account(user_client)
    thread = await _thread(user_client, world["id"], account["id"])
    proposal = await _proposal(user_client, thread["id"])
    created = await user_client.post(
        f"{API}/agents", json={"name": "Mine", "account_id": account["id"], "config": AGENT_CONFIG}
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    run = (await user_client.post(f"{API}/agents/{agent['id']}/run")).json()

    attempts: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", f"/chat/threads/{thread['id']}", None),
        ("PATCH", f"/chat/threads/{thread['id']}", {"title": "Taken"}),
        ("DELETE", f"/chat/threads/{thread['id']}", None),
        ("POST", f"/chat/threads/{thread['id']}/messages", {"text": "Show the portfolio"}),
        ("POST", f"/proposals/{proposal['id']}/approve", None),
        ("POST", f"/proposals/{proposal['id']}/reject", None),
        ("GET", f"/agents/{agent['id']}", None),
        ("PATCH", f"/agents/{agent['id']}", {"name": "Taken"}),
        ("DELETE", f"/agents/{agent['id']}", None),
        ("POST", f"/agents/{agent['id']}/start", None),
        ("POST", f"/agents/{agent['id']}/pause", None),
        ("POST", f"/agents/{agent['id']}/stop", None),
        ("POST", f"/agents/{agent['id']}/run", None),
        ("GET", f"/agents/{agent['id']}/runs", None),
        ("GET", f"/agents/{agent['id']}/runs/{run['id']}", None),
        ("GET", f"/agents/{agent['id']}/memories", None),
        ("DELETE", f"/agents/{agent['id']}/memories/1", None),
        # Resources of one's own cannot be pointed at somebody else's world or account either.
        ("POST", "/chat/threads", {"context": {"world_id": world["id"]}}),
        ("POST", "/chat/threads", {"context": {"account_id": account["id"]}}),
        ("POST", "/agents", {"name": "Theirs", "account_id": account["id"], "config": AGENT_CONFIG}),
    ]
    for method, path, body in attempts:
        response = await other_client.request(method, f"{API}{path}", json=body)
        assert response.status_code == 404, (method, path, response.text)
    for path in ("/chat/threads", "/proposals", "/agents"):
        assert (await other_client.get(f"{API}{path}", params={"limit": 50})).json()["items"] == []
    # Nothing of the owner's changed.
    assert (await user_client.get(f"{API}/chat/threads/{thread['id']}")).json()["title"] == "Buy 10 SYN-ALFA"
    assert (await user_client.get(f"{API}/proposals")).json()["items"][0]["status"] == "pending"
    assert (await user_client.get(f"{API}/agents/{agent['id']}")).json()["name"] == "Mine"


async def test_token_scopes_separate_reading_ai_and_trading(
    client: ApiClient, client_factory: Callable[..., Awaitable[ApiClient]], user_client: ApiClient
) -> None:
    world, account = await replay_account(user_client)
    thread = await _thread(user_client, world["id"], account["id"])
    first = await _proposal(user_client, thread["id"])
    second = await _proposal(user_client, thread["id"], "Buy 5 SYN-ALFA")
    for path in ("/chat/threads", "/proposals", "/agents"):
        assert (await client.get(f"{API}{path}")).status_code == 401

    reader = await bearer_client(client_factory, user_client, ["read"])
    for path in ("/chat/threads", f"/chat/threads/{thread['id']}", "/proposals", "/agents"):
        assert (await reader.get(f"{API}{path}")).status_code == 200
    agent_body = {"name": "Agent", "account_id": account["id"], "config": AGENT_CONFIG}
    for method, path, body in (
        ("POST", "/chat/threads", {}),
        ("POST", f"/chat/threads/{thread['id']}/messages", {"text": "Hello"}),
        ("PATCH", f"/chat/threads/{thread['id']}", {"title": "No"}),
        ("POST", "/agents", agent_body),
        ("POST", f"/proposals/{first['id']}/approve", None),
        ("POST", f"/proposals/{first['id']}/reject", None),
    ):
        response = await reader.request(method, f"{API}{path}", json=body)
        assert response.status_code == 403 and response.json()["error"]["code"] == "insufficient_scope", path

    # The ai scope chats, runs agents and declines proposals, but approving an order needs trade.
    assistant = await bearer_client(client_factory, user_client, ["read", "ai"])
    created = await assistant.post(f"{API}/agents", json=agent_body)
    assert created.status_code == 201, created.text
    assert (await assistant.post(f"{API}/agents/{created.json()['id']}/start")).status_code == 200
    assert (await assistant.post(f"{API}/proposals/{first['id']}/approve")).status_code == 403
    assert (await assistant.post(f"{API}/proposals/{first['id']}/reject")).json()["status"] == "rejected"
    trader = await bearer_client(client_factory, user_client, ["trade"])
    approved = await trader.post(f"{API}/proposals/{second['id']}/approve")
    assert approved.status_code == 200 and approved.json()["status"] == "executed"
    assert (await trader.post(f"{API}/chat/threads", json={})).status_code == 403


async def test_an_agent_that_executes_its_orders_needs_the_trade_scope(
    client_factory: Callable[..., Awaitable[ApiClient]], user_client: ApiClient
) -> None:
    _world, account = await replay_account(user_client)
    executing = {**AGENT_CONFIG, "autonomy": "execute"}
    assistant = await bearer_client(client_factory, user_client, ["ai"])
    both = await bearer_client(client_factory, user_client, ["ai", "trade"])

    async def refused(method: str, path: str, body: dict[str, Any] | None = None) -> None:
        response = await assistant.request(method, f"{API}{path}", json=body)
        assert response.status_code == 403, (method, path, response.text)
        error = response.json()["error"]
        assert error["code"] == "insufficient_scope" and error["details"] == {"required": ["trade"]}
        assert "trade" in error["message"]

    body = {"name": "Agent", "account_id": account["id"], "config": executing}
    await refused("POST", "/agents", body)
    assert (await user_client.get(f"{API}/agents")).json()["items"] == []

    created = await assistant.post(f"{API}/agents", json={**body, "config": AGENT_CONFIG})
    path = f"/agents/{created.json()['id']}"
    await refused("PATCH", path, {"config": executing})
    assert (await user_client.get(f"{API}{path}")).json()["config"]["autonomy"] == "propose"
    assert (await both.patch(f"{API}{path}", json={"config": executing})).status_code == 200

    await refused("POST", f"{path}/start")
    await refused("POST", f"{path}/run")
    # What it trades on is as good as an order; its name is not.
    await refused("PATCH", path, {"instructions": "Buy as much as you can."})
    await refused("PATCH", path, {"config": {**executing, "universe": {"symbols": ["SYN-BYTE"]}}})
    await refused("PATCH", path, {"default_provider": True})
    assert (await assistant.patch(f"{API}{path}", json={"name": "Renamed"})).json()["name"] == "Renamed"
    assert (await user_client.get(f"{API}{path}/runs")).json()["items"] == []

    assert (await both.post(f"{API}{path}/start")).status_code == 200
    assert (await assistant.post(f"{API}{path}/pause")).json()["status"] == "paused"
    assert (await user_client.post(f"{API}{path}/start")).status_code == 200  # a browser session has every scope
    assert (await assistant.post(f"{API}{path}/stop")).json()["status"] == "stopped"
    # Taking the right to trade away needs none, and the agent can then be started again.
    assert (await assistant.patch(f"{API}{path}", json={"config": AGENT_CONFIG})).status_code == 200
    assert (await assistant.post(f"{API}{path}/start")).status_code == 200
    assert (await assistant.delete(f"{API}{path}")).status_code == 204


async def test_problems_known_before_the_stream_answer_as_json_errors(user_client: ApiClient) -> None:
    world, account = await replay_account(user_client)
    thread = await _thread(user_client, world["id"], account["id"])
    url = f"{API}/chat/threads/{thread['id']}/messages"
    for body, status in (({"text": ""}, 422), ({"text": "Hi", "surprise": 1}, 422), ({"text": "x" * 8001}, 422)):
        response = await user_client.post(url, json=body)
        assert response.status_code == status and response.headers["content-type"].startswith("application/json")
    missing = await user_client.post(f"{API}/chat/threads/999999/messages", json={"text": "Hi"})
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "thread_not_found"
    foreign = await user_client.post(url, json={"text": "Hi", "context": {"account_id": 999_999}})
    assert foreign.status_code == 404
    assert (await user_client.post(f"{API}/chat/threads", json={"provider_id": 999_999})).status_code == 404
    assert (await user_client.post(f"{API}/proposals/999999/approve")).status_code == 404

    archived = await user_client.patch(f"{API}/chat/threads/{thread['id']}", json={"archived": True})
    assert archived.status_code == 200 and archived.json()["archived"]
    refused = await user_client.post(url, json={"text": "Hi"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "thread_archived"
    assert (await user_client.get(f"{API}/chat/threads")).json()["items"] == []
    listed = (await user_client.get(f"{API}/chat/threads", params={"archived": "true"})).json()["items"]
    assert [item["id"] for item in listed] == [thread["id"]]
    assert (await user_client.delete(f"{API}/chat/threads/{thread['id']}")).status_code == 204
    assert (await user_client.get(f"{API}/chat/threads/{thread['id']}")).status_code == 404


async def test_what_a_user_writes_goes_to_no_other_provider_than_the_one_named(user_client: ApiClient) -> None:
    """The page names the provider that answers. When another tab or an administrator changed that meanwhile, the
    request is refused instead of going elsewhere."""
    world, account = await replay_account(user_client)
    demo = (await user_client.get(f"{API}/llm/providers")).json()[0]
    thread = await _thread(user_client, world["id"], account["id"])
    body = {"name": "Agent", "account_id": account["id"], "instructions": "Buy strength.", "config": AGENT_CONFIG}
    agent = (await user_client.post(f"{API}/agents", json=body)).json()["id"]
    await create_provider(user_client)  # a user's first provider is the default

    named = {"expected_provider_id": demo["id"]}
    trial = {"market": "generated", "symbols": ["SYN-ALFA"], "sessions": 6, "decide_every": 3, **named}
    for path, request in (
        (f"/chat/threads/{thread['id']}/messages", {"text": "How is my account doing?", **named}),
        (f"/agents/{agent}/run", named),
        (f"/agents/{agent}/trials", trial),
    ):
        refused = await user_client.post(f"{API}{path}", json=request)
        error = refused.json()["error"]
        assert (refused.status_code, error["code"]) == (409, "provider_changed"), (path, refused.text)
        assert error["details"]["provider"]["name"] == "Mine" and "Nothing was sent" in error["message"]
    assert (await user_client.get(f"{API}/chat/threads/{thread['id']}")).json()["messages"] == []
    assert (await user_client.get(f"{API}/agents/{agent}/runs")).json()["items"] == []
    assert (await user_client.get(f"{API}/agent-trials")).json()["items"] == []

    chosen = await user_client.patch(f"{API}/chat/threads/{thread['id']}", json={"provider_id": demo["id"]})
    assert chosen.status_code == 200, chosen.text
    answered = await user_client.post(
        f"{API}/chat/threads/{thread['id']}/messages", json={"text": "How is my account doing?", **named}
    )
    assert answered.status_code == 200 and dict(sse_events(answered.text))["message.start"]["provider"]["demo"]
