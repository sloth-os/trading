"""LLM provider routes: write-only keys, tenancy, session-only access, the egress guard, system providers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from app.api.state import AppContext
from tests.conftest import API, ApiClient
from tests.integration.api_ai.api_ai_support import API_KEY, PROVIDER, bearer_client, create_provider


async def test_provider_crud_never_returns_the_key(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await create_provider(user_client)
    provider_id = created["id"]
    assert created["has_key"] and created["api_key_hint"] == "…" + API_KEY[-4:] and created["is_default"]
    assert created["request_url"] == "https://llm.example.com/v1/chat/completions" and "api_key" not in created

    listed = await user_client.get(f"{API}/llm/providers")
    assert listed.status_code == 200 and API_KEY not in listed.text
    own, demo = listed.json()
    assert own["id"] == provider_id and demo["demo"] and demo["system"] and not demo["editable"]

    patched = await user_client.patch(
        f"{API}/llm/providers/{provider_id}", json={"default_model": "model-y", "params": {"effort": "low"}}
    )
    assert patched.status_code == 200 and patched.json()["default_model"] == "model-y" and patched.json()["has_key"]
    moved = await user_client.patch(
        f"{API}/llm/providers/{provider_id}", json={"base_url": "https://other.example.org/v1"}
    )
    assert moved.status_code == 200 and not moved.json()["has_key"] and moved.json()["api_key_hint"] == ""

    assert (
        await user_client.post(f"{API}/llm/providers", json={**PROVIDER, "name": "Two", "key": "x"})
    ).status_code == 422
    insecure = await user_client.post(
        f"{API}/llm/providers", json={**PROVIDER, "name": "Plain", "base_url": "http://llm.example.com/v1"}
    )
    assert (
        insecure.status_code == 422
        and insecure.json()["error"]["code"] == "invalid_base_url"
        and API_KEY not in insecure.text
    )
    duplicate = await user_client.post(f"{API}/llm/providers", json=PROVIDER)
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "already_exists"

    # Another user's provider does not exist for you.
    for response in (
        await other_client.patch(f"{API}/llm/providers/{provider_id}", json={"name": "Stolen"}),
        await other_client.delete(f"{API}/llm/providers/{provider_id}"),
        await other_client.post(f"{API}/llm/providers/{provider_id}/test"),
        await other_client.get(f"{API}/llm/providers/{provider_id}/models"),
    ):
        assert response.status_code == 404 and response.json()["error"]["code"] == "provider_not_found"
    assert [item["name"] for item in (await other_client.get(f"{API}/llm/providers")).json()] != ["Mine"]

    assert (await user_client.delete(f"{API}/llm/providers/{provider_id}")).status_code == 204
    assert (await user_client.delete(f"{API}/llm/providers/{provider_id}")).status_code == 404
    presets = await user_client.get(f"{API}/llm/presets")
    assert presets.status_code == 200 and any(item["id"] == "anthropic" for item in presets.json())


async def test_api_tokens_never_reach_provider_routes(
    user_client: ApiClient, client_factory: Callable[..., Awaitable[ApiClient]]
) -> None:
    provider_id = (await create_provider(user_client))["id"]
    bearer = await bearer_client(client_factory, user_client, ["read", "trade", "quant", "ai"])
    for response in (
        await bearer.get(f"{API}/llm/providers"),
        await bearer.get(f"{API}/llm/presets"),
        await bearer.post(f"{API}/llm/providers", json={**PROVIDER, "name": "By token"}),
        await bearer.patch(f"{API}/llm/providers/{provider_id}", json={"api_key": "sk-replaced-by-a-token"}),
        await bearer.delete(f"{API}/llm/providers/{provider_id}"),
        await bearer.post(f"{API}/llm/providers/{provider_id}/test"),
        await bearer.get(f"{API}/llm/providers/{provider_id}/models"),
        await bearer.post(
            f"{API}/llm/providers/probe", json={"protocol": "openai", "base_url": "https://x.example.com"}
        ),
        await bearer.get(f"{API}/admin/llm/providers"),
    ):
        assert response.status_code == 403, response.text
    usage = await bearer.get(f"{API}/llm/usage")
    assert usage.status_code == 200 and usage.json()["quota"]["limit"] == 300_000
    assert (await user_client.get(f"{API}/llm/providers")).json()[0]["has_key"], "the key was not touched"
    anonymous = await client_factory()
    assert (await anonymous.get(f"{API}/llm/providers")).status_code == 401


async def test_a_private_address_is_refused_by_the_egress_guard(user_client: ApiClient, context: AppContext) -> None:
    for address in (
        "https://10.0.0.5/v1",
        "https://127.0.0.1:8443/v1",
        "https://[::1]/v1",
        "https://169.254.169.254/v1",
    ):
        probe = await user_client.post(
            f"{API}/llm/providers/probe",
            json={"protocol": "openai", "base_url": address, "api_key": API_KEY, "model": "m"},
        )
        assert probe.status_code == 200, probe.text
        body = probe.json()
        assert not body["ok"] and body["error_kind"] == "egress_blocked" and body["hint"], address
        assert API_KEY not in probe.text
    listing = await user_client.post(
        f"{API}/llm/providers/probe",
        json={"protocol": "anthropic", "base_url": "https://192.168.1.10", "api_key": API_KEY},
    )
    assert listing.status_code == 200 and listing.json()["error_kind"] == "egress_blocked"
    plain = await user_client.post(
        f"{API}/llm/providers/probe", json={"protocol": "openai", "base_url": "http://localhost:11434/v1", "model": "m"}
    )
    assert plain.status_code == 422 and plain.json()["error"]["code"] == "invalid_base_url"

    # A stored provider that points at a private address fails its test the same way, and says so.
    stored = await create_provider(user_client, base_url="https://10.1.2.3/v1")
    tested = await user_client.post(f"{API}/llm/providers/{stored['id']}/test")
    assert tested.status_code == 200 and tested.json()["error_kind"] == "egress_blocked"
    after = (await user_client.get(f"{API}/llm/providers")).json()[0]
    assert after["last_test_ok"] is False and after["last_error"] and API_KEY not in after["last_error"]
    models = await user_client.get(f"{API}/llm/providers/{stored['id']}/models")
    assert models.status_code == 502 and models.json()["error"]["details"]["kind"] == "egress_blocked"
    usage = (await user_client.get(f"{API}/llm/usage?range=1d")).json()
    assert usage["totals"]["requests"] >= 5 and {bucket["feature"] for bucket in usage["buckets"]} == {"test"}


async def test_administrators_manage_system_providers(
    admin_client: ApiClient, user_client: ApiClient, context: AppContext
) -> None:
    for response in (
        await user_client.get(f"{API}/admin/llm/providers"),
        await user_client.post(f"{API}/admin/llm/providers", json=PROVIDER),
    ):
        assert response.status_code == 403
    created = await admin_client.post(f"{API}/admin/llm/providers", json={**PROVIDER, "name": "House model"})
    assert created.status_code == 201, created.text
    system = created.json()
    assert system["system"] and system["shared"] and system["has_key"] and API_KEY not in created.text
    names = {item["name"]: item for item in (await admin_client.get(f"{API}/admin/llm/providers")).json()}
    assert names["House model"]["base_url"] == PROVIDER["base_url"] and any(item["demo"] for item in names.values())

    # Users may use it, see that it exists, and learn nothing else about it.
    seen = {item["name"]: item for item in (await user_client.get(f"{API}/llm/providers")).json()}
    house = seen["House model"]
    assert (
        house["base_url"] == "" and house["request_url"] == "" and house["api_key_hint"] == "" and not house["editable"]
    )
    for response in (
        await user_client.patch(
            f"{API}/llm/providers/{system['id']}", json={"base_url": "https://evil.example.net/v1"}
        ),
        await user_client.delete(f"{API}/llm/providers/{system['id']}"),
        await user_client.post(f"{API}/llm/providers/{system['id']}/test"),
    ):
        assert response.status_code == 404
    resolved = await context.service("llm_providers").resolve(user_client.user["id"])
    assert resolved.provider_id == system["id"] and resolved.metered

    unshared = await admin_client.patch(f"{API}/admin/llm/providers/{system['id']}", json={"shared": False})
    assert unshared.status_code == 200 and not unshared.json()["shared"]
    assert "House model" not in {item["name"] for item in (await user_client.get(f"{API}/llm/providers")).json()}
    assert (await context.service("llm_providers").resolve(user_client.user["id"])).demo
    assert (await admin_client.delete(f"{API}/admin/llm/providers/{system['id']}")).status_code == 204


@pytest.mark.settings(demo_llm_enabled=False)
async def test_without_a_provider_ai_features_answer_409(user_client: ApiClient) -> None:
    assert (await user_client.get(f"{API}/llm/providers")).json() == []
    for path, body in (
        ("/ai/strategy", {"prompt": "A trend strategy"}),
        ("/ai/analyses", {"symbol": "SYN-ALFA"}),
    ):
        response = await user_client.post(f"{API}{path}", json=body)
        assert response.status_code == 409 and response.json()["error"]["code"] == "no_llm_provider", response.text
