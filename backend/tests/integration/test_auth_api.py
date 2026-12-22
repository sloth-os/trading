"""Authentication and profile routes over HTTP."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from types import SimpleNamespace

import pytest

from app.api.state import AppContext
from tests.conftest import ADMIN_NAME, API, PASSWORD, USER_NAME, ApiClient

ClientFactory = Callable[..., Awaitable[ApiClient]]


async def test_register_login_me_logout(client: ApiClient, client_factory: ClientFactory) -> None:
    assert (await client.get(f"{API}/auth/me")).status_code == 401

    registered = await client.register("Carol", display_name="Carol C.")
    assert registered.status_code == 201
    body = registered.json()
    assert body["user"]["username"] == "carol" and body["user"]["role"] == "user"
    assert body["auth"] == "session" and body["csrf_token"]
    assert PASSWORD not in registered.text and "$argon2" not in registered.text
    assert [key for key in body["user"] if "password" in key] == ["must_change_password"]
    cookie = registered.headers["set-cookie"]
    assert cookie.startswith("sq_session=") and "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Secure" not in cookie  # plain HTTP deployment

    me = await client.get(f"{API}/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["display_name"] == "Carol C."
    assert me.json()["csrf_token"] == body["csrf_token"]

    assert (await client.post(f"{API}/auth/logout")).status_code == 204
    expired = await client.get(f"{API}/auth/me")
    assert expired.status_code == 401
    assert (await client.post(f"{API}/auth/logout")).status_code == 204  # idempotent

    second = await client_factory()
    assert (await second.login("carol")).status_code == 200
    wrong = await (await client_factory()).login("carol", "not-the-password")
    unknown = await (await client_factory()).login("nobody-here", PASSWORD)
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.settings(public_url="https://quant.example.com")
async def test_secure_cookie_and_revoked_session_code(client: ApiClient, context: AppContext) -> None:
    registered = await client.register("carol")
    assert "Secure" in registered.headers["set-cookie"]
    assert "strict-transport-security" in registered.headers

    await context.identity.revoke_all_sessions(registered.json()["user"]["id"])

    stale = await client.get(f"{API}/auth/me")
    assert stale.status_code == 401 and stale.json()["error"]["code"] == "session_expired"


async def test_unsafe_requests_need_the_csrf_token(user_client: ApiClient, other_client: ApiClient) -> None:
    payload = {"display_name": "New name"}

    missing = await user_client.patch(f"{API}/auth/me", json=payload, headers={"X-CSRF-Token": ""})
    foreign = await user_client.patch(
        f"{API}/auth/me", json=payload, headers={"X-CSRF-Token": other_client.csrf_token or ""}
    )
    accepted = await user_client.patch(f"{API}/auth/me", json=payload)

    for rejected in (missing, foreign):
        assert rejected.status_code == 403
        assert rejected.json()["error"]["code"] == "csrf_failed"
    assert accepted.status_code == 200 and accepted.json()["display_name"] == "New name"
    # Logging out is an unsafe request too.
    assert (await user_client.post(f"{API}/auth/logout", headers={"X-CSRF-Token": "x"})).status_code == 403


async def test_origin_must_match_the_request_host(user_client: ApiClient, client: ApiClient) -> None:
    payload = {"display_name": "New name"}

    same = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Origin": "http://testserver"})
    cross = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Origin": "https://evil.example"})
    opaque = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Origin": "null"})
    referer = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Referer": "https://evil.example/page"})
    login_csrf = await client.post(
        f"{API}/auth/login",
        json={"username": USER_NAME, "password": PASSWORD},
        headers={"Origin": "https://evil.example"},
    )

    assert same.status_code == 200
    for rejected in (cross, opaque, referer, login_csrf):
        assert rejected.status_code == 403
        assert rejected.json()["error"]["code"] == "csrf_failed"


@pytest.mark.settings(public_url="https://quant.example.com")
async def test_origin_must_match_the_configured_public_url(user_client: ApiClient) -> None:
    payload = {"locale": "de"}

    good = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Origin": "https://quant.example.com"})
    explicit_port = await user_client.patch(
        f"{API}/auth/me", json=payload, headers={"Origin": "https://quant.example.com:443"}
    )
    downgraded = await user_client.patch(f"{API}/auth/me", json=payload, headers={"Origin": "http://quant.example.com"})
    request_host = await user_client.patch(
        f"{API}/auth/me", json=payload, headers={"Origin": "https://other.example.com"}
    )

    assert good.status_code == explicit_port.status_code == 200
    assert downgraded.status_code == request_host.status_code == 403


async def test_bearer_tokens_are_limited_to_their_scopes(
    user_client: ApiClient, admin_client: ApiClient, client_factory: ClientFactory
) -> None:
    created = await user_client.post(
        f"{API}/auth/tokens", json={"current_password": user_client.password, "name": "script", "scopes": ["read"]}
    )
    assert created.status_code == 201
    secret = created.json()["token"]
    assert secret.startswith("sqt_")
    listed = await user_client.get(f"{API}/auth/tokens")
    assert [row["name"] for row in listed.json()] == ["script"]
    assert secret not in listed.text and "token" not in listed.json()[0]

    bearer = await client_factory(headers={"Authorization": f"Bearer {secret}"})
    me = await bearer.get(f"{API}/auth/me")
    assert me.status_code == 200
    assert me.json()["auth"] == "token" and me.json()["scopes"] == ["read"] and me.json()["csrf_token"] is None
    assert (await bearer.get(f"{API}/jobs")).status_code == 200
    assert (await bearer.get(f"{API}/notifications")).status_code == 200

    # Credentials, sessions, tokens and administration are out of reach for any token.
    forbidden = [
        await bearer.get(f"{API}/auth/tokens"),
        await bearer.post(
            f"{API}/auth/tokens",
            json={"current_password": bearer.password, "name": "more", "scopes": ["read", "trade", "quant", "ai"]},
        ),
        await bearer.get(f"{API}/auth/sessions"),
        await bearer.patch(f"{API}/auth/me", json={"display_name": "x"}),
        await bearer.post(
            f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": "another-password-1"}
        ),
        await bearer.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD}),
        await bearer.post(f"{API}/notifications/read", json={}),
        await bearer.get(f"{API}/admin/users"),
    ]
    for response in forbidden:
        assert response.status_code == 403, response.request.url
        assert response.json()["error"]["code"] == "token_not_allowed"

    # An administrator's token does not open the administration either.
    admin_secret = (
        await admin_client.post(f"{API}/auth/tokens", json={"current_password": admin_client.password, "name": "ops"})
    ).json()["token"]
    admin_bearer = await client_factory(headers={"Authorization": f"Bearer {admin_secret}"})
    assert (await admin_bearer.get(f"{API}/admin/stats")).status_code == 403

    # A read-only token cannot cancel jobs (needs quant or ai); the check runs before the lookup.
    denied = await bearer.post(f"{API}/jobs/1/cancel")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "insufficient_scope"

    revoked = await user_client.delete(f"{API}/auth/tokens/{created.json()['id']}")
    assert revoked.status_code == 204
    after = await bearer.get(f"{API}/auth/me")
    assert after.status_code == 401 and after.json()["error"]["code"] == "invalid_token"
    garbage = await (await client_factory(headers={"Authorization": "Basic abc"})).get(f"{API}/auth/me")
    assert garbage.status_code == 401


@pytest.mark.settings(login_max_failures=3, login_lock_minutes=10)
async def test_account_locks_after_repeated_failures(user_client: ApiClient, client: ApiClient) -> None:
    for _ in range(3):
        assert (await client.login(USER_NAME, "wrong-password")).status_code == 401

    locked = await client.login(USER_NAME, PASSWORD)

    assert locked.status_code == 401
    assert locked.json()["error"]["code"] == "invalid_credentials"
    assert (await user_client.get(f"{API}/auth/me")).status_code == 200  # existing sessions keep working


@pytest.mark.parametrize("allowance", ["auth", "auth_failures"])
async def test_authentication_routes_are_rate_limited_per_address(
    client: ApiClient, context: AppContext, allowance: str
) -> None:
    context.limits.define(allowance, capacity=2, period_seconds=60)

    statuses = [(await client.login("nobody", "wrong-password")).status_code for _ in range(2)]
    limited = await client.login("nobody", "wrong-password")

    assert statuses == [401, 401]
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1


@pytest.fixture
def still_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock of the rate limits stands still: on a busy machine they would refill during the test."""
    now = time.monotonic()
    monkeypatch.setattr("app.core.ratelimit.time", SimpleNamespace(monotonic=lambda: now))


@pytest.mark.usefixtures("still_limits")
async def test_a_class_behind_one_address_registers_and_signs_in(
    context: AppContext, client_factory: ClientFactory
) -> None:
    """Right passwords leave the allowance for guessing alone; wrong ones use it up, whatever comes in between."""
    context.limits.define("auth_failures", capacity=3, period_seconds=300)
    context.limits.define("register", capacity=6, period_seconds=3600)
    pupils = [await client_factory() for _ in range(6)]
    for number, pupil in enumerate(pupils):
        assert (await pupil.register(f"pupil{number}")).status_code == 201
    assert (await pupils[0].register("another")).status_code == 429  # each account counts when anybody may register

    for number, pupil in enumerate(pupils):
        assert (await pupil.login(f"pupil{number}")).status_code == 200
    assert (await pupils[0].login("pupil0", "wrong-password")).status_code == 401
    for number, pupil in enumerate(pupils):
        assert (await pupil.login(f"pupil{number}")).status_code == 200
    assert (await pupils[1].login("pupil1", "wrong-password")).status_code == 401
    assert (await pupils[2].login("nobody", "wrong-password")).status_code == 401
    assert (await pupils[3].login("pupil3")).status_code == 429


@pytest.mark.usefixtures("still_limits")
async def test_guesses_at_the_same_time_count_as_well(context: AppContext, client_factory: ClientFactory) -> None:
    context.limits.define("auth_failures", capacity=4, period_seconds=300)
    browsers = [await client_factory() for _ in range(10)]
    answers = await asyncio.gather(*(browser.login("nobody", "wrong-password") for browser in browsers))
    assert sorted(answer.status_code for answer in answers) == [401] * 4 + [429] * 6


@pytest.mark.settings(registration_mode="invite")
@pytest.mark.usefixtures("still_limits")
async def test_accounts_created_with_an_invitation_do_not_use_up_the_allowance(
    context: AppContext, admin_client: ApiClient, client_factory: ClientFactory
) -> None:
    context.limits.define("register", capacity=2, period_seconds=3600)
    for number in range(5):
        invited = await admin_client.post(f"{API}/admin/invites", json={"note": f"pupil {number}"})
        pupil = await client_factory()
        assert (await pupil.register(f"pupil{number}", invite_code=invited.json()["code"])).status_code == 201
    stranger = await client_factory()
    statuses = [(await stranger.register("stranger", invite_code=f"guess-{n}")).status_code for n in range(3)]
    assert statuses == [403, 403, 429]


async def test_password_change_and_session_management(user_client: ApiClient, client_factory: ClientFactory) -> None:
    second = await client_factory()
    await second.login(USER_NAME)
    third = await client_factory()
    await third.login(USER_NAME)

    sessions = (await user_client.get(f"{API}/auth/sessions")).json()
    assert len(sessions) == 3
    assert [row["current"] for row in sessions].count(True) == 1
    third_id = next(row["id"] for row in (await third.get(f"{API}/auth/sessions")).json() if row["current"])

    assert (await user_client.delete(f"{API}/auth/sessions/{third_id}")).status_code == 204
    assert (await third.get(f"{API}/auth/me")).status_code == 401
    assert (await user_client.delete(f"{API}/auth/sessions/999999")).status_code == 404

    short = await user_client.post(f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": "short"})
    assert short.status_code == 422
    assert short.json()["error"]["details"]["fields"][0]["field"] == "body.new_password"
    changed = await user_client.post(
        f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": "a-brand-new-password"}
    )
    assert changed.status_code == 200 and changed.json() == {"revoked_sessions": 1, "revoked_tokens": 0}
    assert (await user_client.get(f"{API}/auth/me")).status_code == 200
    assert (await second.get(f"{API}/auth/me")).status_code == 401
    assert (await (await client_factory()).login(USER_NAME, "a-brand-new-password")).status_code == 200


async def test_sessions_of_other_users_are_not_found(user_client: ApiClient, other_client: ApiClient) -> None:
    other_session = (await other_client.get(f"{API}/auth/sessions")).json()[0]["id"]
    other_token = (
        await other_client.post(f"{API}/auth/tokens", json={"current_password": other_client.password, "name": "t"})
    ).json()["id"]

    assert (await user_client.delete(f"{API}/auth/sessions/{other_session}")).status_code == 404
    assert (await user_client.delete(f"{API}/auth/tokens/{other_token}")).status_code == 404
    assert (await other_client.get(f"{API}/auth/me")).status_code == 200


async def test_account_deletion_requires_the_password(user_client: ApiClient, admin_client: ApiClient) -> None:
    wrong = await user_client.request("DELETE", f"{API}/auth/me", json={"password": "wrong-password"})
    assert wrong.status_code == 401

    deleted = await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})

    assert deleted.status_code == 204
    assert (await user_client.get(f"{API}/auth/me")).status_code == 401
    names = [row["username"] for row in (await admin_client.get(f"{API}/admin/users")).json()["items"]]
    assert names == [ADMIN_NAME]


async def test_notifications_are_private_and_can_be_marked_read(
    user_client: ApiClient, other_client: ApiClient, context: AppContext
) -> None:
    for index in range(3):
        await context.identity.notify(user_client.user["id"], "info", f"Note {index}")
    await context.identity.notify(other_client.user["id"], "info", "For Bob")

    first = (await user_client.get(f"{API}/notifications", params={"limit": 2})).json()
    assert [row["title"] for row in first["items"]] == ["Note 2", "Note 1"]
    rest = (await user_client.get(f"{API}/notifications", params={"limit": 2, "cursor": first["next_cursor"]})).json()
    assert [row["title"] for row in rest["items"]] == ["Note 0"] and rest["next_cursor"] is None
    assert first["items"][0]["created_at"].endswith("Z")

    bobs = (await other_client.get(f"{API}/notifications")).json()["items"][0]["id"]
    marked = await user_client.post(f"{API}/notifications/read", json={"ids": [first["items"][0]["id"], bobs]})
    assert marked.json() == {"updated": 1, "unread": 2}
    assert (await user_client.post(f"{API}/notifications/read", json={})).json() == {"updated": 2, "unread": 0}
    assert len((await other_client.get(f"{API}/notifications", params={"unread": True})).json()["items"]) == 1
    bad_cursor = await user_client.get(f"{API}/notifications", params={"cursor": "%%%"})
    assert bad_cursor.status_code == 400 and bad_cursor.json()["error"]["code"] == "invalid_cursor"
