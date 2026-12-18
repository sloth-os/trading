"""Administration routes: gates, users, invitations, run-time settings, statistics."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from app.api.state import AppContext
from app.jobs.runner import JobContext
from tests.conftest import ADMIN_NAME, API, OTHER_NAME, PASSWORD, USER_NAME, ApiClient

ClientFactory = Callable[..., Awaitable[ApiClient]]

ADMIN_GETS = ("stats", "users", "invites", "settings", "jobs", "audit")


async def test_admin_routes_are_closed_to_everyone_else(
    client: ApiClient, user_client: ApiClient, admin_client: ApiClient
) -> None:
    for path in ADMIN_GETS:
        assert (await client.get(f"{API}/admin/{path}")).status_code == 401, path
        denied = await user_client.get(f"{API}/admin/{path}")
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden", path
        assert (await admin_client.get(f"{API}/admin/{path}")).status_code == 200, path
    assert (await user_client.post(f"{API}/admin/invites", json={})).status_code == 403
    assert (await user_client.patch(f"{API}/admin/settings", json={"registration_mode": "open"})).status_code == 403
    assert (await user_client.patch(f"{API}/admin/users/1", json={"role": "admin"})).status_code == 403


@pytest.mark.settings(registration_mode="invite")
async def test_invite_flow(admin_client: ApiClient, client_factory: ClientFactory) -> None:
    assert (await admin_client.get(f"{API}/meta")).json()["registration_mode"] == "invite"
    created = await admin_client.post(f"{API}/admin/invites", json={"note": "for carol", "expires_in_hours": 24})
    assert created.status_code == 201
    code = created.json()["code"]
    assert created.json()["state"] == "active"
    listed = await admin_client.get(f"{API}/admin/invites")
    assert code not in listed.text and "code" not in listed.json()["items"][0]

    without = await (await client_factory()).register("carol")
    wrong = await (await client_factory()).register("carol", invite_code="not-a-code")
    assert without.status_code == 403 and without.json()["error"]["code"] == "invite_required"
    assert wrong.status_code == 403 and wrong.json()["error"]["code"] == "invalid_invite"

    assert (await (await client_factory()).register("carol", invite_code=code)).status_code == 201
    reused = await (await client_factory()).register("dave", invite_code=code)
    assert reused.status_code == 403 and reused.json()["error"]["code"] == "invalid_invite"
    assert (await admin_client.get(f"{API}/admin/invites")).json()["items"][0]["state"] == "used"

    revocable = (await admin_client.post(f"{API}/admin/invites", json={})).json()
    assert (await admin_client.delete(f"{API}/admin/invites/{revocable['id']}")).status_code == 204
    assert (await (await client_factory()).register("erin", invite_code=revocable["code"])).status_code == 403
    assert (await admin_client.delete(f"{API}/admin/invites/424242")).status_code == 404


async def test_admin_manages_users(admin_client: ApiClient, user_client: ApiClient, other_client: ApiClient) -> None:
    users = (await admin_client.get(f"{API}/admin/users")).json()["items"]
    assert [row["username"] for row in users] == [OTHER_NAME, USER_NAME, ADMIN_NAME]  # newest first
    assert "password_hash" not in users[0]
    found = (await admin_client.get(f"{API}/admin/users", params={"q": "ALI"})).json()["items"]
    assert [row["username"] for row in found] == [USER_NAME]
    user_id, admin_id = user_client.user["id"], admin_client.user["id"]

    own = await admin_client.patch(f"{API}/admin/users/{admin_id}", json={"status": "disabled"})
    assert own.status_code == 409 and own.json()["error"]["code"] == "cannot_modify_self"
    assert (await admin_client.patch(f"{API}/admin/users/424242", json={"role": "admin"})).status_code == 404
    assert (await admin_client.patch(f"{API}/admin/users/{user_id}", json={"role": "owner"})).status_code == 422

    disabled = await admin_client.patch(
        f"{API}/admin/users/{user_id}", json={"status": "disabled", "llm_daily_token_limit": 1000}
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled" and disabled.json()["llm_daily_token_limit"] == 1000
    assert (await user_client.get(f"{API}/auth/me")).status_code == 401
    refused = await user_client.login(USER_NAME, PASSWORD)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "account_disabled"

    revoked = await admin_client.post(f"{API}/admin/users/{other_client.user['id']}/revoke-sessions")
    assert revoked.json() == {"revoked": 1}
    assert (await other_client.get(f"{API}/auth/me")).status_code == 401
    kept = await admin_client.post(f"{API}/admin/users/{admin_id}/revoke-sessions")
    assert kept.json() == {"revoked": 0}
    assert (await admin_client.get(f"{API}/auth/me")).status_code == 200

    promoted = await admin_client.patch(f"{API}/admin/users/{other_client.user['id']}", json={"role": "admin"})
    assert promoted.json()["role"] == "admin"
    actions = [row["action"] for row in (await admin_client.get(f"{API}/admin/audit")).json()["items"]]
    assert actions.count("admin.user_update") == 2 and "admin.revoke_sessions" in actions


async def test_runtime_settings_take_effect_immediately(admin_client: ApiClient, client: ApiClient) -> None:
    before = (await admin_client.get(f"{API}/admin/settings")).json()
    assert before["registration_mode"] == "open" and before["overridden"] == []

    changed = await admin_client.patch(
        f"{API}/admin/settings", json={"registration_mode": "closed", "max_accounts_per_user": 3}
    )

    assert changed.status_code == 200
    assert changed.json()["registration_mode"] == "closed" and changed.json()["max_accounts_per_user"] == 3
    assert changed.json()["overridden"] == ["max_accounts_per_user", "registration_mode"]
    assert (await client.get(f"{API}/meta")).json()["registration_mode"] == "closed"
    closed = await client.register("carol")
    assert closed.status_code == 403 and closed.json()["error"]["code"] == "registration_closed"

    invalid = await admin_client.patch(f"{API}/admin/settings", json={"max_accounts_per_user": 0})
    unknown = await admin_client.patch(f"{API}/admin/settings", json={"secret_key": "x"})
    assert invalid.status_code == unknown.status_code == 422

    restored = await admin_client.patch(f"{API}/admin/settings", json={"registration_mode": None})
    assert restored.json()["registration_mode"] == "open"
    assert restored.json()["overridden"] == ["max_accounts_per_user"]
    assert (await client.register("carol")).status_code == 201


async def test_stats_and_job_overview(admin_client: ApiClient, user_client: ApiClient, context: AppContext) -> None:
    async def noop(ctx: JobContext) -> None:
        return None

    context.jobs.register("noop", noop)
    job = await context.jobs.enqueue("noop", user_client.user["id"])
    await context.jobs.wait(job.id)

    stats = (await admin_client.get(f"{API}/admin/stats")).json()
    assert stats["users"] == {"total": 2, "active": 2, "disabled": 0, "admins": 1}
    assert stats["jobs"] == {"done": 1} and stats["jobs_running_now"] == 0
    assert stats["accounts"] == 0 and stats["model_usage"]["requests_total"] == 0

    jobs = (await admin_client.get(f"{API}/admin/jobs", params={"status": "done"})).json()["items"]
    assert [(row["id"], row["user_id"], row["kind"]) for row in jobs] == [(job.id, user_client.user["id"], "noop")]
    assert (await admin_client.get(f"{API}/admin/jobs", params={"user_id": 424242})).json()["items"] == []
