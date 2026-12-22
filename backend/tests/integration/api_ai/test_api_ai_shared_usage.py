"""The administrator's report on who uses the shared model providers."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from app.ai.usage import UsageMeter, UsageRecord
from app.api.deps import encode_cursor
from app.api.state import AppContext
from app.core.clock import utcnow
from app.llm.types import Usage
from tests.conftest import API, ApiClient

URL = f"{API}/admin/llm/usage"


async def _record(context: AppContext, user_id: int, tokens: int, *, days_ago: int = 0, **fields: Any) -> None:
    meter = UsageMeter(context.db, lambda: context.settings, clock=lambda: utcnow() - timedelta(days=days_ago))
    usage = fields.pop("usage", Usage(input_tokens=tokens))
    record: dict[str, Any] = {"feature": "chat", "protocol": "openai", "model": "secret-model", "shared": True}
    await meter.record([UsageRecord(user_id=user_id, usage=usage, **{**record, **fields})])


@pytest.mark.settings(llm_default_daily_token_limit=1000)
async def test_shared_usage_is_reported_per_user(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, other_client: ApiClient
) -> None:
    alice, bob, root = (client.user["id"] for client in (user_client, other_client, admin_client))
    empty = (await admin_client.get(URL)).json()
    assert empty["items"] == [] and empty["users"] == 0 and empty["days"] == 30
    assert empty["totals"] == {
        "requests": 0, "failed_requests": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0
    }  # fmt: skip

    everything = Usage(input_tokens=100, output_tokens=20, cache_read_tokens=30, cache_write_tokens=50)
    await _record(context, alice, 0, usage=everything)
    await _record(context, alice, 0, status="error", error_code="timeout")
    await _record(context, alice, 0, status="canceled")
    await _record(context, alice, 400, days_ago=1)
    await _record(context, bob, 300)
    await _record(context, bob, 5000, days_ago=8)
    # A provider of the user's own, however busy, is nobody else's business.
    await _record(context, bob, 70_000, shared=False)
    await _record(context, root, 80_000, shared=False, feature="test")
    limited = await admin_client.patch(f"{API}/admin/users/{bob}", json={"llm_daily_token_limit": 250})
    assert limited.status_code == 200

    week = (await admin_client.get(URL, params={"days": 7})).json()
    assert week["items"] == [
        {
            "user_id": alice, "username": "alice", "display_name": user_client.user["display_name"],
            "status": "active", "requests": 4, "failed_requests": 1, "input_tokens": 580, "output_tokens": 20,
            "total_tokens": 600, "tokens_today": 200, "daily_limit": 1000,
        },
        {
            "user_id": bob, "username": "bob", "display_name": other_client.user["display_name"],
            "status": "active", "requests": 1, "failed_requests": 0, "input_tokens": 300, "output_tokens": 0,
            "total_tokens": 300, "tokens_today": 300, "daily_limit": 250,
        },
    ]  # fmt: skip
    assert week["users"] == 2 and week["totals"]["total_tokens"] == 900 and week["totals"]["requests"] == 5
    assert week["next_cursor"] is None and week["start"].endswith("T00:00:00Z")
    # The same numbers the user sees and the allowance is checked against.
    own = (await user_client.get(f"{API}/llm/usage", params={"range": "7d"})).json()
    assert own["quota"]["used"] == 200 and own["quota"]["limit"] == 1000

    month = (await admin_client.get(URL, params={"days": 30})).json()
    assert [(row["username"], row["total_tokens"]) for row in month["items"]] == [("bob", 5300), ("alice", 600)]
    today = (await admin_client.get(URL, params={"days": 1})).json()
    assert [(row["username"], row["total_tokens"]) for row in today["items"]] == [("bob", 300), ("alice", 200)]


async def test_shared_usage_pages_keep_the_order_and_the_totals(context: AppContext, admin_client: ApiClient) -> None:
    ids = []
    for number, tokens in enumerate((10, 30, 20, 20, 20)):
        user = await context.identity.create_user(f"user{number}", "correct-horse-battery")
        ids.append(user.id)
        await _record(context, user.id, tokens)
    seen: list[int] = []
    cursor = None
    for _ in range(3):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await admin_client.get(URL, params=params)).json()
        assert page["users"] == 5 and page["totals"]["total_tokens"] == 100
        seen += [row["user_id"] for row in page["items"]]
        cursor = page["next_cursor"]
    assert cursor is None and seen == [ids[1], ids[4], ids[3], ids[2], ids[0]]

    for position in (5, [1], ["a", 2], [-1, 2], [2**70, 1], {"a": 1}):
        refused = await admin_client.get(URL, params={"cursor": encode_cursor(position)})
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "invalid_cursor", position
    for days in (0, 91, "x"):
        assert (await admin_client.get(URL, params={"days": days})).status_code == 422


async def test_shared_usage_is_for_administrators(user_client: ApiClient, client: ApiClient) -> None:
    assert (await client.get(URL)).status_code == 401
    assert (await user_client.get(URL)).status_code == 403
