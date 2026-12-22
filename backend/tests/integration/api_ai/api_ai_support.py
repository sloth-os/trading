"""Helpers of the AI API tests."""

from __future__ import annotations

import json
from typing import Any

from tests.conftest import API, ApiClient

API_KEY = "sk-test-0123456789abcdefSECRET"
PROVIDER = {
    "name": "Mine",
    "protocol": "openai",
    "base_url": "https://llm.example.com/v1",
    "api_key": API_KEY,
    "default_model": "model-x",
}


async def create_provider(client: ApiClient, **fields: Any) -> dict[str, Any]:
    response = await client.post(f"{API}/llm/providers", json={**PROVIDER, **fields})
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def sse_events(body: str) -> list[tuple[str, Any]]:
    """Parse a Server-Sent Events body into ``(event, data)`` pairs; comment frames are skipped."""
    events: list[tuple[str, Any]] = []
    for frame in body.split("\n\n"):
        name, data = "", None
        for line in frame.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: ") :])
        if name:
            events.append((name, data))
    return events


async def bearer_client(client_factory: Any, user_client: ApiClient, scopes: list[str]) -> ApiClient:
    created = await user_client.post(
        f"{API}/auth/tokens", json={"current_password": user_client.password, "name": "script", "scopes": scopes}
    )
    assert created.status_code == 201, created.text
    return await client_factory(headers={"Authorization": f"Bearer {created.json()['token']}"})  # type: ignore[no-any-return]
