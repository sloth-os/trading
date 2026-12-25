"""Administration routes: gates, users, invitations, run-time settings, statistics."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from app.api.state import AppContext
from app.jobs.runner import JobContext
from tests.conftest import ADMIN_NAME, API, OTHER_NAME, PASSWORD, USER_NAME, ApiClient

ClientFactory = Callable[..., Awaitable[ApiClient]]

ADMIN_GETS = ("stats", "users", "invites", "settings", "jobs", "audit", "market/providers")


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


@pytest.mark.settings(registration_mode="invite")
async def test_an_invitation_for_a_class(admin_client: ApiClient, client_factory: ClientFactory) -> None:
    for wrong in (0, 501, "3 pupils"):
        assert (await admin_client.post(f"{API}/admin/invites", json={"max_uses": wrong})).status_code == 422
    created = (await admin_client.post(f"{API}/admin/invites", json={"note": "class 9b", "max_uses": 3})).json()
    uses = f"{API}/admin/invites/{created['id']}/uses"
    assert (created["max_uses"], created["uses"], created["state"]) == (3, 0, "active")
    assert (await admin_client.get(uses)).json() == {"items": [], "next_cursor": None}

    # A refused name costs nothing.
    pupils = [await client_factory() for _ in range(6)]
    assert (await pupils[0].register(ADMIN_NAME, invite_code=created["code"])).status_code == 409
    # Six at the same moment: three get in, whoever they are.
    answers = await asyncio.gather(
        *(pupil.register(f"pupil{number}", invite_code=created["code"]) for number, pupil in enumerate(pupils))
    )
    assert sorted(answer.status_code for answer in answers) == [201] * 3 + [403] * 3
    assert {answer.json()["error"]["code"] for answer in answers if answer.status_code == 403} == {"invalid_invite"}
    names = {answer.json()["user"]["username"] for answer in answers if answer.status_code == 201}

    (listed,) = (await admin_client.get(f"{API}/admin/invites")).json()["items"]
    assert (listed["uses"], listed["max_uses"], listed["state"]) == (3, 3, "used")
    first = (await admin_client.get(uses, params={"limit": 2})).json()
    second = (await admin_client.get(uses, params={"limit": 2, "cursor": first["next_cursor"]})).json()
    assert [len(first["items"]), len(second["items"]), second["next_cursor"]] == [2, 1, None]
    assert {row["username"] for row in first["items"] + second["items"]} == names

    # An account that is gone since still counts.
    leaver = next(pupil for pupil, answer in zip(pupils, answers, strict=True) if answer.status_code == 201)
    assert (await leaver.request("DELETE", f"{API}/auth/me", json={"password": leaver.password})).status_code in (
        200,
        204,
    )
    assert len((await admin_client.get(uses)).json()["items"]) == 2
    assert (await admin_client.get(f"{API}/admin/invites")).json()["items"][0]["uses"] == 3
    assert (await admin_client.get(f"{API}/admin/invites/424242/uses")).status_code == 404

    # Revoked or expired with places left: the same answer as a code that never existed.
    other = (await admin_client.post(f"{API}/admin/invites", json={"max_uses": 2})).json()
    assert (await (await client_factory()).register("early", invite_code=other["code"])).status_code == 201
    await admin_client.delete(f"{API}/admin/invites/{other['id']}")
    late = await (await client_factory()).register("late", invite_code=other["code"])
    assert late.status_code == 403 and late.json()["error"]["code"] == "invalid_invite"


async def test_admin_manages_users(admin_client: ApiClient, user_client: ApiClient, other_client: ApiClient) -> None:
    users = (await admin_client.get(f"{API}/admin/users")).json()["items"]
    assert [row["username"] for row in users] == [OTHER_NAME, USER_NAME, ADMIN_NAME]  # newest first
    assert "password_hash" not in users[0]
    found = (await admin_client.get(f"{API}/admin/users", params={"q": "ALI"})).json()["items"]
    assert [row["username"] for row in found] == [USER_NAME]
    assert (await other_client.patch(f"{API}/auth/me", json={"display_name": "Özil_10 %"})).status_code == 200
    for query in ("özil", "ÖZIL_1", "0 %"):
        found = (await admin_client.get(f"{API}/admin/users", params={"q": query})).json()["items"]
        assert [row["username"] for row in found] == [OTHER_NAME], query
    user_id, admin_id = user_client.user["id"], admin_client.user["id"]

    own = await admin_client.patch(f"{API}/admin/users/{admin_id}", json={"status": "disabled"})
    assert own.status_code == 409 and own.json()["error"]["code"] == "cannot_modify_self"
    assert (
        await admin_client.patch(
            f"{API}/admin/users/424242", json={"role": "admin", "current_password": admin_client.password}
        )
    ).status_code == 404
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

    promoted = await admin_client.patch(
        f"{API}/admin/users/{other_client.user['id']}",
        json={"role": "admin", "current_password": admin_client.password},
    )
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

    # Beside the value in effect stands what the configuration says; choosing that ends the difference, as null does.
    assert changed.json()["configured"]["registration_mode"] == "open"
    assert changed.json()["configured"]["max_accounts_per_user"] == before["max_accounts_per_user"]
    restored = await admin_client.patch(f"{API}/admin/settings", json={"registration_mode": "open"})
    assert restored.json()["registration_mode"] == "open"
    assert restored.json()["overridden"] == ["max_accounts_per_user"]
    assert (await client.register("carol")).status_code == 201
    cleared = await admin_client.patch(f"{API}/admin/settings", json={"max_accounts_per_user": None})
    assert cleared.json() == before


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


async def test_the_audit_log_and_the_jobs_name_the_people(
    admin_client: ApiClient, user_client: ApiClient, client: ApiClient, context: AppContext
) -> None:
    admin, user = admin_client.user["id"], user_client.user["id"]

    async def log(part: str) -> list[tuple[Any, ...]]:
        answer = await admin_client.get(f"{API}/admin/audit", params={"action": part})
        columns = ("action", "user_id", "username", "target_id", "target_name")
        return [tuple(row[column] for column in columns) for row in answer.json()["items"]]

    async def noop(ctx: JobContext) -> None:
        return None

    context.jobs.register("noop", noop)
    await context.jobs.enqueue("noop", user)
    await context.jobs.enqueue("noop", None)
    # A part of the kind or of the action finds them, in any case.
    jobs = (await admin_client.get(f"{API}/admin/jobs", params={"kind": "NOO"})).json()["items"]
    assert [(row["user_id"], row["username"]) for row in jobs] == [(None, None), (user, USER_NAME)]

    assert (await admin_client.patch(f"{API}/admin/users/{user}", json={"llm_daily_token_limit": 5})).is_success
    assert (await client.login(USER_NAME, "not-this-password")).status_code == 401
    assert await log("user_update") == [("admin.user_update", admin, ADMIN_NAME, str(user), USER_NAME)]
    assert await log("Login_F") == [("user.login_failed", user, USER_NAME, "", None)]
    assert await log("%") == [] and len(await log("login")) > 1

    # The name of a deleted user is still there to read: beside the deletion, and beside what was done to the account.
    assert (await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})).status_code == 204
    assert await log("delete") == [("user.delete", None, None, str(user), USER_NAME)]
    assert await log("user_update") == [("admin.user_update", admin, ADMIN_NAME, str(user), USER_NAME)]
    assert await log("login_failed") == [("user.login_failed", None, None, "", None)]


async def test_market_sources_are_listed_and_reset(admin_client: ApiClient, context: AppContext) -> None:
    providers = f"{API}/admin/market/providers"
    pacer = context.market_data._pacer
    pacer.record_blocked("api.nasdaq.com", "HTTP 403")
    pacer.record_blocked("api.exchange.coinbase.com", "HTTP 403")

    sources = {row["name"]: row for row in (await admin_client.get(providers)).json()}
    assert sources["synthetic"]["enabled"] and sources["synthetic"]["cooldown_until"] is None
    assert "daily_bars" in sources["nasdaq"]["capabilities"]
    assert sources["nasdaq"]["cooldown_until"].endswith("Z") and "api.nasdaq.com: blocked" in sources["nasdaq"]["note"]

    reset = await admin_client.post(f"{providers}/nasdaq/reset")
    assert reset.status_code == 200 and reset.json()["name"] == "nasdaq" and reset.json()["cooldown_until"] is None
    assert not pacer.is_open("api.nasdaq.com") and pacer.is_open("api.exchange.coinbase.com")
    audit = (await admin_client.get(f"{API}/admin/audit", params={"action": "admin.market_provider_reset"})).json()
    assert [(row["target_type"], row["target_id"], row["user_id"]) for row in audit["items"]] == [
        ("market_provider", "nasdaq", admin_client.user["id"])
    ]

    unknown = await admin_client.post(f"{providers}/yahoo/reset")
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_provider"
    audit = (await admin_client.get(f"{API}/admin/audit", params={"action": "admin.market_provider_reset"})).json()
    assert len(audit["items"]) == 1


async def test_market_source_routes_refuse_users_and_api_tokens(
    admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    reset = f"{API}/admin/market/providers/nasdaq/reset"
    assert (await user_client.post(reset)).status_code == 403
    created = await admin_client.post(
        f"{API}/auth/tokens",
        json={"current_password": admin_client.password, "name": "script", "scopes": ["read", "trade"]},
    )
    headers = {"Authorization": f"Bearer {created.json()['token']}"}
    for method, url in (("GET", f"{API}/admin/market/providers"), ("POST", reset)):
        refused = await client.request(method, url, headers=headers)
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "token_not_allowed", url


@pytest.mark.settings(market_providers_disabled=["coinbase"])
async def test_a_disabled_market_source_is_listed_with_its_reason(admin_client: ApiClient) -> None:
    sources = (await admin_client.get(f"{API}/admin/market/providers")).json()
    disabled = next(row for row in sources if row["name"] == "coinbase")
    assert not disabled["enabled"] and disabled["note"] == "disabled by configuration"
    reset = await admin_client.post(f"{API}/admin/market/providers/coinbase/reset")
    assert reset.status_code == 200 and reset.json() == disabled
