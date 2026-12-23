"""Signing in: locks and known browsers, what the audit log keeps, the password again, cookies, tokens."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, select, update

from app.api.refusals import LINES_PER_MINUTE
from app.api.state import AppContext
from app.core.clock import utcnow
from app.core.errors import NotAuthenticated
from app.db.models import ApiToken, AuditLog, AuthSession, KnownBrowser, User
from app.identity import attempts
from app.identity.attempts import MAX_BROWSERS_PER_USER
from app.identity.service import IdentityService
from tests.conftest import API, OTHER_NAME, PASSWORD, USER_NAME, ApiClient
from tests.integration.test_stream import Stream

ClientFactory = Callable[..., Awaitable[ApiClient]]
WRONG = "a-wrong-password"


def code(response: Any) -> str:
    return str(response.json()["error"]["code"])


def field(response: Any) -> tuple[str, str]:
    assert response.status_code == 422, response.text
    first = response.json()["error"]["details"]["fields"][0]
    return first["field"], first["message"]


async def fail(client: ApiClient, times: int, username: str = USER_NAME) -> None:
    for _ in range(times):
        answer = await client.login(username, WRONG)
        assert (answer.status_code, code(answer)) == (401, "invalid_credentials")


async def end_locks(context: AppContext) -> None:
    """As if the time of every lock had passed."""
    async with context.db.write_session() as session:
        for model in (User, KnownBrowser):
            await session.execute(update(model).values(locked_until=None))


async def audit(context: AppContext, action: str) -> list[AuditLog]:
    async with context.db.read_session() as session:
        rows = await session.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        return list(rows.all())


# --- locks ------------------------------------------------------------------------------------------


@pytest.mark.settings(login_max_failures=2)
async def test_the_lock_grows_until_a_right_password(
    context: AppContext, user_client: ApiClient, client: ApiClient
) -> None:
    for _ in range(4):
        await fail(client, 2)
        await fail(client, 1)  # while locked: neither checked nor counted
        await end_locks(context)
    assert [(row.meta["minutes"], row.meta["known_browser"]) for row in await audit(context, "user.locked")] == [
        (15, False),
        (60, False),
        (360, False),
        (360, False),
    ]
    await fail(client, 1)
    assert (await client.login(USER_NAME)).status_code == 200
    fresh = ApiClient(transport=client._transport, base_url=client.base_url)
    await fail(fresh, 1)
    assert (await fresh.login(USER_NAME)).status_code == 200  # the count began anew
    await fresh.aclose()
    assert len(await audit(context, "user.locked")) == 4


@pytest.mark.settings(login_max_failures=2)
async def test_a_lock_by_others_does_not_keep_the_owner_out_of_a_known_browser(
    context: AppContext, user_client: ApiClient, client: ApiClient, client_factory: ClientFactory
) -> None:
    await fail(client, 3)
    stranger = await client.login(USER_NAME)
    assert (stranger.status_code, code(stranger)) == (401, "invalid_credentials")

    assert (await user_client.post(f"{API}/auth/logout")).status_code == 204
    assert (await user_client.login(USER_NAME)).status_code == 200
    # Signing in there does not open the account for the others.
    assert (await client.login(USER_NAME)).status_code == 401

    # The known browser has a lock of its own, is told so, and shares it with nobody.
    await fail(user_client, 2)
    locked = await user_client.login(USER_NAME)
    assert (locked.status_code, code(locked)) == (403, "account_locked")
    assert 14 * 60 < int(locked.headers["retry-after"]) <= 15 * 60
    assert "Try again in 15 minutes" in locked.json()["error"]["message"]
    async with context.db.write_session() as session:
        await session.execute(update(User).values(locked_until=None))
    assert (await (await client_factory()).login(USER_NAME)).status_code == 200
    # Another account in the same browser is not concerned and stays unknown there.
    await fail(user_client, 2, OTHER_NAME)
    assert (await user_client.login(OTHER_NAME)).status_code == 401


async def test_a_browser_is_known_to_each_of_its_users_and_its_cookie_changes_with_every_sign_in(
    context: AppContext, user_client: ApiClient, client_factory: ClientFactory
) -> None:
    await context.identity.create_user(OTHER_NAME, PASSWORD)
    first = user_client.cookies["sq_browser"]
    assert (await user_client.login(OTHER_NAME)).status_code == 200
    second = user_client.cookies["sq_browser"]
    assert first != second
    async with context.db.read_session() as session:
        rows = (await session.scalars(select(KnownBrowser).order_by(KnownBrowser.id))).all()
        assert [row.user_id for row in rows] == [user_client.user["id"] - 1, user_client.user["id"]]
        assert len({row.token_hash for row in rows}) == 1 and second not in rows[0].token_hash
        for user_id, expected in ((rows[0].user_id, rows[0].id), (rows[1].user_id, rows[1].id)):
            known = await attempts.find_browser(session, user_id, second)
            assert known is not None and known.id == expected
            assert await attempts.find_browser(session, user_id, first) is None

    for _ in range(MAX_BROWSERS_PER_USER + 2):
        await context.identity.login(USER_NAME, PASSWORD)
    async with context.db.read_session() as session:
        assert (
            await session.scalar(select(func.count()).where(KnownBrowser.user_id == rows[0].user_id))
            == MAX_BROWSERS_PER_USER
        )
        assert await attempts.find_browser(session, rows[0].user_id, second) is None  # the oldest went first
        assert await attempts.find_browser(session, rows[1].user_id, second) is not None


@pytest.mark.settings(login_max_failures=2)
async def test_a_reset_forgets_the_browsers(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    user_id = user_client.user["id"]
    temporary = (await context.identity.reset_password(user_id)).temporary_password
    await fail(client, 2)
    refused = await user_client.login(USER_NAME, temporary)
    assert (refused.status_code, code(refused)) == (401, "invalid_credentials")


@pytest.mark.settings(login_max_failures=2)
async def test_no_answer_and_no_work_tells_whether_a_name_exists(
    context: AppContext, user_client: ApiClient, client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[str] = []
    original = IdentityService._verify

    async def counted(self: IdentityService, password_hash: str, password: str) -> tuple[bool, bool]:
        checks.append(password_hash)
        return await original(self, password_hash, password)

    monkeypatch.setattr(IdentityService, "_verify", counted)
    answers = [
        await client.login("nobody-here", WRONG),
        await client.login(USER_NAME, WRONG),
        await client.login(USER_NAME, WRONG),
        await client.login(USER_NAME, WRONG),  # locked
        await client.login(USER_NAME, PASSWORD),  # right, but locked
    ]
    assert len(checks) == len(answers)  # each cost one password check
    assert {(answer.status_code, answer.text) for answer in answers} == {(401, answers[0].text)}
    ignored = {"x-request-id"}
    headers = [{name: value for name, value in answer.headers.items() if name not in ignored} for answer in answers]
    assert headers == [headers[0]] * len(answers)


async def test_a_browser_is_looked_up_for_unknown_names_as_well(context: AppContext, user_client: ApiClient) -> None:
    """Otherwise anyone who sends an invented cookie learns from the time of the answer whether a name exists."""
    identity, reads = context.identity, []

    def note(_connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        reads.append(statement)

    engine = context.db.read_engine.sync_engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        seen = []
        for username in (USER_NAME, "nobody-here"):
            reads.clear()
            with pytest.raises(NotAuthenticated):
                await identity.login(username, WRONG, browser_token="invented")
            seen.append([statement for statement in reads if statement.startswith("SELECT")])
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert seen[0] == seen[1]
    assert any("known_browsers" in statement for statement in seen[0])


# --- failed sign-ins in the audit log ---------------------------------------------------------------


@pytest.mark.settings(login_max_failures=50)
async def test_failed_sign_ins_are_recorded_without_the_name_and_within_bounds(
    context: AppContext, user_client: ApiClient, admin_client: ApiClient, client: ApiClient, monkeypatch: Any
) -> None:
    moment = utcnow().replace(minute=7)
    monkeypatch.setattr(attempts, "utcnow", lambda: moment)
    monkeypatch.setattr(attempts, "_AUDIT_MAX_ENTRIES", 5)

    async def attempt(username: str, address: str) -> None:
        with pytest.raises(Exception, match="not correct"):
            await context.identity.login(username, WRONG, ip=address)

    for _ in range(3):
        await attempt(USER_NAME, "203.0.113.5")
    await attempt("my-secret-password", "203.0.113.5")
    await attempt("another-typed-secret", "203.0.113.5")
    await attempt(USER_NAME, "2001:db8:1:2::1")
    await attempt(USER_NAME, "2001:db8:1:2:ffff::9")
    rows = (await admin_client.get(f"{API}/admin/audit", params={"action": "user.login_failed"})).json()["items"]
    seen = [(row["user_id"], row["ip"], row["meta"]["attempts"], "unknown_name" in row["meta"]) for row in rows]
    alice = user_client.user["id"]
    assert seen == [
        (alice, "2001:db8:1:2::/64", 2, False),
        (None, "203.0.113.5", 2, True),
        (alice, "203.0.113.5", 3, False),
    ]
    assert "secret" not in str(rows) and rows[0]["meta"]["last_at"].endswith("Z")

    for number in range(20):  # many addresses: five entries, and one for all the others
        await attempt("whoever", f"198.51.100.{number}")
    entries = await audit(context, "user.login_failed")
    assert len(entries) == 6
    assert (entries[-1].user_id, entries[-1].ip) == (None, "")
    assert entries[-1].meta["more_addresses"] is True and entries[-1].meta["attempts"] == 18

    moment += timedelta(minutes=15)
    await attempt(USER_NAME, "203.0.113.5")
    entries = await audit(context, "user.login_failed")
    assert len(entries) == 7 and entries[-1].meta["attempts"] == 1


async def test_the_user_is_told_once_how_many_sign_ins_failed(user_client: ApiClient, client: ApiClient) -> None:
    await fail(client, 3)
    assert "failed_sign_ins" not in (await user_client.get(f"{API}/auth/me")).json()
    assert (await user_client.login(USER_NAME)).json()["failed_sign_ins"] == 3
    assert (await user_client.login(USER_NAME)).json()["failed_sign_ins"] == 0


# --- the password again -----------------------------------------------------------------------------


@pytest.mark.settings(login_max_failures=3)
async def test_what_outlasts_a_session_needs_the_password(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    alice = user_client.user["id"]
    operations: list[tuple[ApiClient, str, str, dict[str, Any], str]] = [
        (user_client, "POST", "/auth/tokens", {"name": "script"}, "Field required"),
        (
            user_client,
            "PATCH",
            "/auth/me",
            {"email": "alice@example.org"},
            "Your password is needed to change the e-mail address.",
        ),
        (
            admin_client,
            "PATCH",
            f"/admin/users/{alice}",
            {"role": "admin"},
            "Your password is needed to change somebody's role to administrator.",
        ),
        (admin_client, "POST", f"/admin/users/{alice}/reset-password", {}, "Field required"),
    ]
    for actor, method, path, body, reason in operations:
        missing = await actor.request(method, f"{API}{path}", json=body)
        assert field(missing) == ("body.current_password", reason), path
        wrong = await actor.request(method, f"{API}{path}", json={**body, "current_password": WRONG})
        assert (wrong.status_code, code(wrong)) == (401, "invalid_credentials"), path
        right = await actor.request(method, f"{API}{path}", json={**body, "current_password": actor.password})
        assert right.is_success, right.text
    assert [(row.user_id, row.meta["attempts"]) for row in await audit(context, "user.password_refused")] == [
        (alice, 2),
        (admin_client.user["id"], 2),
    ]
    # Everything else in these forms needs none.
    demoted = await admin_client.patch(f"{API}/admin/users/{alice}", json={"role": "user"})
    assert demoted.status_code == 200
    assert (await admin_client.patch(f"{API}/auth/me", json={"display_name": "Root", "email": None})).is_success


@pytest.mark.settings(login_max_failures=3)
async def test_wrong_answers_count_like_failed_sign_ins_of_that_browser(
    context: AppContext, user_client: ApiClient, client: ApiClient
) -> None:
    async def ask(password: str) -> Any:
        return await user_client.post(f"{API}/auth/tokens", json={"name": "script", "current_password": password})

    await fail(user_client, 1)
    del user_client.cookies["sq_browser"]  # leaving the cookie out does not lead to another counter
    for _ in range(2):
        assert (await ask(WRONG)).status_code == 401
    for answer in (
        await ask(PASSWORD),
        await user_client.post(f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": WRONG}),
        await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD}),
    ):
        assert (answer.status_code, code(answer)) == (403, "account_locked")
    assert (await client.login(USER_NAME)).status_code == 200  # other browsers are not concerned
    async with context.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(ApiToken)) == 0


async def test_the_deletion_of_an_account_is_recorded_with_its_address(
    context: AppContext, user_client: ApiClient
) -> None:
    [registered] = await audit(context, "user.register") or await audit(context, "user.login")
    answer = await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
    assert answer.status_code == 204
    [entry] = await audit(context, "user.delete")
    assert (entry.target_id, entry.ip) == (str(user_client.user["id"]), registered.ip) and entry.ip


# --- common passwords -------------------------------------------------------------------------------


async def test_common_passwords_are_refused_wherever_one_is_chosen(
    context: AppContext, user_client: ApiClient, client: ApiClient
) -> None:
    refused = await client.register("carol", "1234567890")
    assert field(refused) == (
        "body.password",
        "The password must not be one of the most common passwords, which are tried first.",
    )
    assert (
        field(await client.register("carol", "carol-2026"))[1]
        == "The password must not be your user name with little added."
    )
    assert "e-mail" in field(await client.register("carol", "c.lopez2026", email="c.lopez@example.org"))[1]
    assert field(await client.register("carol", "slothquant1"))[1].startswith(
        "The password must not be the name of this platform"
    )

    async def change(client: ApiClient, current: str, new: str) -> Any:
        return await client.post(f"{API}/auth/password", json={"current_password": current, "new_password": new})

    assert field(await change(user_client, PASSWORD, "Password1234"))[0] == "body.new_password"
    temporary = (await context.identity.reset_password(user_client.user["id"])).temporary_password
    assert (await user_client.login(USER_NAME, temporary)).status_code == 200
    assert field(await change(user_client, temporary, "qwertyuiop"))[0] == "body.new_password"
    assert (await change(user_client, temporary, "horse-staple-battery")).status_code == 200


# --- cookies ----------------------------------------------------------------------------------------


@pytest.mark.settings(public_url="https://quant.example.com")
async def test_cookies_over_tls_belong_to_this_host_only(client: ApiClient, client_factory: ClientFactory) -> None:
    registered = await client.register("carol")
    cookies = registered.headers.get_list("set-cookie")
    assert [cookie.partition("=")[0] for cookie in cookies] == ["__Host-sq_session", "__Host-sq_browser"]
    for cookie in cookies:
        assert "; Path=/;" in cookie and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
        assert "domain" not in cookie.lower()
    token = client.cookies["__Host-sq_session"]
    assert (await client.get(f"{API}/auth/me")).headers.get_list("set-cookie") == []

    # Under the former names they are cleared and not accepted.
    former = await client_factory(headers={"Cookie": f"sq_session={token}; sq_browser=x"})
    answer = await former.get(f"{API}/auth/me")
    assert answer.status_code == 401 and code(answer) == "not_authenticated"
    assert answer.headers.get_list("set-cookie") == [
        f"{name}=; Path=/; Max-Age=0; HttpOnly; SameSite=lax; Secure" for name in ("sq_session", "sq_browser")
    ]


async def test_cookies_without_tls_have_plain_names(user_client: ApiClient) -> None:
    assert set(user_client.cookies) == {"sq_session", "sq_browser"}
    signed_out = await user_client.post(f"{API}/auth/logout")
    assert [cookie.partition("=")[0] for cookie in signed_out.headers.get_list("set-cookie")] == ["sq_session"]


# --- sessions and tokens ----------------------------------------------------------------------------


async def test_signing_in_ends_the_session_the_browser_had(
    app: FastAPI, context: AppContext, user_client: ApiClient, client: ApiClient
) -> None:
    await context.identity.create_user(OTHER_NAME, PASSWORD)
    alice = user_client.user["id"]
    cookie = {"Cookie": f"sq_session={user_client.cookies['sq_session']}"}
    assert (await client.login(USER_NAME)).status_code == 200
    async with (
        Stream(app, cookie) as ended,
        Stream(app, {"Cookie": f"sq_session={client.cookies['sq_session']}"}) as untouched,
    ):
        for stream in (ended, untouched):
            assert await stream.chunk() == ": connected\n\n"
        assert (await user_client.login(OTHER_NAME, WRONG)).status_code == 401
        assert (await user_client.get(f"{API}/auth/me")).status_code == 200  # a failed sign-in ends nothing

        assert (await user_client.login(OTHER_NAME)).status_code == 200
        assert await ended.chunk() == ""
        assert context.bus.subscriber_count(alice) == 1
    async with context.db.read_session() as session:
        revoked = (
            await session.execute(
                select(AuthSession.user_id, AuthSession.revoked_at.is_not(None)).order_by(AuthSession.id)
            )
        ).all()
    assert [tuple(row) for row in revoked] == [(alice, True), (alice, False), (user_client.user["id"], False)]


async def test_api_tokens_end_after_90_days_unless_told_otherwise(context: AppContext, user_client: ApiClient) -> None:
    async def create(**fields: Any) -> Any:
        body = {"name": "script", "current_password": PASSWORD, **fields}
        answer = await user_client.post(f"{API}/auth/tokens", json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()

    created = await create()
    async with context.db.read_session() as session:
        row = await session.get(ApiToken, created["id"])
    assert row is not None and row.expires_at is not None
    assert abs(row.expires_at - utcnow() - timedelta(days=90)) < timedelta(minutes=1)
    assert (await create(expires_in_days=None))["expires_at"] is None
    schema = (await user_client.get(f"{API}/openapi.json")).json()["components"]["schemas"]["TokenCreate"]
    assert schema["properties"]["expires_in_days"]["default"] == 90 and "current_password" in schema["required"]


@pytest.mark.parametrize("keep", [False, True])
async def test_a_password_change_ends_the_api_tokens_unless_told_otherwise(
    context: AppContext, user_client: ApiClient, keep: bool
) -> None:
    created = await user_client.post(f"{API}/auth/tokens", json={"name": "script", "current_password": PASSWORD})
    assert created.status_code == 201
    body = {"current_password": PASSWORD, "new_password": "horse-staple-battery"}
    changed = await user_client.post(f"{API}/auth/password", json={**body, "revoke_tokens": False} if keep else body)
    assert changed.json() == {"revoked_sessions": 0, "revoked_tokens": 0 if keep else 1}
    assert len((await user_client.get(f"{API}/auth/tokens")).json()) == int(keep)


# --- refused requests in the log --------------------------------------------------------------------


async def test_refused_requests_write_one_line_without_anything_the_caller_sent(
    user_client: ApiClient, client: ApiClient, client_factory: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.api.refused")
    await client.get(f"{API}/auth/me")  # nothing was presented: not a refusal worth a line
    await client.login("typed-secret-name", "typed-secret-word")
    bearer = await client_factory(headers={"Authorization": "Bearer sqt_typed-secret-token"})
    await bearer.get(f"{API}/accounts", params={"q": "typed-secret-query"})
    await user_client.patch(f"{API}/admin/users/4711", json={"status": "active"})
    lines = [record.getMessage() for record in caplog.records if record.name == "app.api.refused"]
    user_id = user_client.user["id"]
    assert lines == [
        "refused POST /auth/login: 401 invalid_credentials, user -",
        "refused GET /accounts: 401 invalid_token, user -",
        f"refused PATCH /admin/users/{{user_id}}: 403 forbidden, user {user_id}",
    ]
    assert "typed-secret" not in caplog.text and "4711" not in caplog.text

    for _ in range(LINES_PER_MINUTE * 2):
        await user_client.get(f"{API}/admin/stats")
    lines = [record for record in caplog.records if record.name == "app.api.refused"]
    assert len(lines) <= LINES_PER_MINUTE * 2 + 1  # two minutes at most
