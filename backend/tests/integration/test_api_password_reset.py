"""An administrator gives a user who forgot the password a temporary one."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.api.state import AppContext
from app.core.clock import utcnow
from app.db.models import AuditLog, Notification, User
from app.identity.service import PasswordProof
from tests.conftest import ADMIN_NAME, ADMIN_PASSWORD, API, PASSWORD, USER_NAME, ApiClient

ClientFactory = Callable[..., Awaitable[ApiClient]]
NEW_PASSWORD = "chosen-by-alice-herself"


async def reset(admin: ApiClient, user_id: int) -> dict[str, Any]:
    answer = await admin.post(f"{API}/admin/users/{user_id}/reset-password", json={"current_password": admin.password})
    assert answer.status_code == 200, answer.text
    return answer.json()


def code(response: Any) -> str:
    return str(response.json()["error"]["code"])


async def change(client: ApiClient, current: str, new: str) -> Any:
    return await client.post(f"{API}/auth/password", json={"current_password": current, "new_password": new})


async def expire(context: AppContext, user_id: int) -> None:
    async with context.db.write_session() as session:
        row = await session.get(User, user_id)
        assert row is not None and row.temporary_password_expires_at is not None
        row.temporary_password_expires_at = utcnow() - timedelta(seconds=1)


async def test_the_whole_way_back_into_an_account(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client_factory: ClientFactory
) -> None:
    user_id = user_client.user["id"]
    created = await user_client.post(
        f"{API}/auth/tokens", json={"current_password": user_client.password, "name": "script", "scopes": ["read"]}
    )
    script = await client_factory(headers={"Authorization": f"Bearer {created.json()['token']}"})
    assert (await script.get(f"{API}/auth/me")).status_code == 200
    await context.identity.notify(user_id, "test", "Still here")

    answer = await reset(admin_client, user_id)
    temporary = answer.pop("temporary_password")
    expires_at = answer.pop("expires_at")
    assert answer == {"revoked_sessions": 1, "revoked_tokens": 1, "closed_streams": 0}
    assert expires_at.endswith("Z") and len(temporary) == 23
    row = (await admin_client.get(f"{API}/admin/users", params={"q": USER_NAME})).json()["items"][0]
    assert row["must_change_password"] is True and row["temporary_password_expires_at"] == expires_at

    assert (await user_client.get(f"{API}/auth/me")).status_code == 401
    assert (await script.get(f"{API}/auth/me")).status_code == 401
    returning = await client_factory()
    assert code(await returning.login(USER_NAME, PASSWORD)) == "invalid_credentials"
    signed_in = await returning.login(USER_NAME, temporary)
    assert signed_in.status_code == 200 and signed_in.json()["user"]["must_change_password"] is True
    assert (await returning.get(f"{API}/auth/me")).json()["user"]["must_change_password"] is True
    assert code(await returning.get(f"{API}/accounts")) == "password_change_required"

    assert code(await change(returning, PASSWORD, NEW_PASSWORD)) == "invalid_credentials"
    for unusable in (temporary, "short", USER_NAME):
        refused = await change(returning, temporary, unusable)
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["details"]["fields"][0]["field"] == "body.new_password"
    assert code(await returning.get(f"{API}/accounts")) == "password_change_required"
    assert (await change(returning, temporary, NEW_PASSWORD)).json() == {"revoked_sessions": 0, "revoked_tokens": 0}

    assert (await returning.get(f"{API}/auth/me")).json()["user"]["must_change_password"] is False
    assert (await returning.get(f"{API}/accounts")).status_code == 200
    assert [n["title"] for n in (await returning.get(f"{API}/notifications")).json()["items"]] == ["Still here"]
    fresh = await client_factory()
    for old in (PASSWORD, temporary):
        assert code(await fresh.login(USER_NAME, old)) == "invalid_credentials"
    assert (await fresh.login(USER_NAME, NEW_PASSWORD)).status_code == 200
    row = (await admin_client.get(f"{API}/admin/users", params={"q": USER_NAME})).json()["items"][0]
    assert row["must_change_password"] is False and row["temporary_password_expires_at"] is None


async def test_signing_out_is_possible_with_a_temporary_password(
    admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    temporary = (await reset(admin_client, user_client.user["id"]))["temporary_password"]
    await client.login(USER_NAME, temporary)
    assert (await client.post(f"{API}/auth/logout")).status_code == 204
    assert (await client.get(f"{API}/auth/me")).status_code == 401


@pytest.mark.settings(login_max_failures=2)
async def test_a_reset_ends_the_lock_and_a_temporary_password_can_be_locked_too(
    admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    async def lock() -> None:
        for _ in range(2):
            assert code(await client.login(USER_NAME, "a-wrong-password")) == "invalid_credentials"

    await lock()
    assert code(await client.login(USER_NAME, PASSWORD)) == "invalid_credentials"  # the right one, while locked
    temporary = (await reset(admin_client, user_client.user["id"]))["temporary_password"]
    # The failure counter is cleared as well: one more failure does not lock the account again.
    assert code(await client.login(USER_NAME, "a-wrong-password")) == "invalid_credentials"
    assert (await client.login(USER_NAME, temporary)).status_code == 200
    await lock()  # in a browser that signed in before, which is told
    assert code(await client.login(USER_NAME, temporary)) == "account_locked"


async def test_an_expired_temporary_password_is_named_only_to_who_knows_it(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    user_id = user_client.user["id"]
    temporary = (await reset(admin_client, user_id))["temporary_password"]
    assert (await client.login(USER_NAME, temporary)).status_code == 200
    await expire(context, user_id)

    guess = await user_client.login(USER_NAME, "a-wrong-password")
    assert guess.status_code == 401 and code(guess) == "invalid_credentials"
    right = await user_client.login(USER_NAME, temporary)
    assert right.status_code == 403 and code(right) == "temporary_password_expired"
    # A session that began in time cannot stretch the period either.
    assert code(await change(client, "a-wrong-password", NEW_PASSWORD)) == "invalid_credentials"
    assert code(await change(client, temporary, NEW_PASSWORD)) == "temporary_password_expired"

    again = (await reset(admin_client, user_id))["temporary_password"]
    assert (await user_client.login(USER_NAME, again)).status_code == 200


async def test_who_can_reset_whom(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    own = await admin_client.post(
        f"{API}/admin/users/{admin_client.user['id']}/reset-password", json={"current_password": admin_client.password}
    )
    assert own.status_code == 409 and code(own) == "cannot_modify_self"
    assert (
        await admin_client.post(
            f"{API}/admin/users/424242/reset-password", json={"current_password": admin_client.password}
        )
    ).status_code == 404
    assert (await admin_client.get(f"{API}/auth/me")).status_code == 200
    target = f"{API}/admin/users/{admin_client.user['id']}/reset-password"
    assert code(await user_client.post(target)) == "forbidden"

    colleague = await context.identity.create_user("carol", PASSWORD, role="admin")
    assert (await client.login("carol")).status_code == 200
    await reset(admin_client, colleague.id)
    assert (await client.get(f"{API}/admin/users")).status_code == 401


async def test_resets_are_rate_limited(context: AppContext, admin_client: ApiClient, user_client: ApiClient) -> None:
    context.limits.define("write", capacity=1, period_seconds=60)
    await reset(admin_client, user_client.user["id"])
    answer = await admin_client.post(
        f"{API}/admin/users/{user_client.user['id']}/reset-password", json={"current_password": admin_client.password}
    )
    assert answer.status_code == 429 and "temporary_password" not in answer.text


async def test_the_temporary_password_is_stored_and_logged_nowhere(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    user_id = user_client.user["id"]
    temporary = (await reset(admin_client, user_id))["temporary_password"]
    outcome = await context.identity.reset_password(user_id)
    assert outcome.temporary_password not in repr(outcome)

    async with context.db.read_session() as session:
        user = await session.get(User, user_id)
        entries = (await session.scalars(select(AuditLog).where(AuditLog.action == "admin.password_reset"))).all()
        notes = (await session.scalars(select(Notification))).all()
    assert user is not None and user.password_hash.startswith("$argon2id$")
    assert [(entry.user_id, entry.target_id, entry.meta) for entry in entries] == [
        (admin_client.user["id"], str(user_id), {"revoked_sessions": 1, "revoked_tokens": 0}),
        (None, str(user_id), {"revoked_sessions": 0, "revoked_tokens": 0, "command_line": True}),
    ]
    assert entries[0].ip
    everything = " ".join([caplog.text, repr(user.as_dict()), *(repr(row.as_dict()) for row in (*entries, *notes))])
    assert temporary not in everything and outcome.temporary_password not in everything


async def test_requests_in_flight_during_a_reset_keep_no_way_in(
    context: AppContext, admin_client: ApiClient, user_client: ApiClient, client: ApiClient
) -> None:
    """The password check is slow and tokens are created after the session was checked: what finishes after the
    reset must not leave a session or a token behind."""
    user_id = user_client.user["id"]
    identity = context.identity
    answers = await asyncio.gather(
        reset(admin_client, user_id),
        client.login(USER_NAME, PASSWORD),
        change(user_client, PASSWORD, NEW_PASSWORD),
        *(
            user_client.post(f"{API}/auth/tokens", json={"current_password": user_client.password, "name": str(n)})
            for n in range(5)
        ),
        return_exceptions=True,
    )
    assert not [answer for answer in answers if isinstance(answer, BaseException)]
    assert await identity.list_sessions(user_id) == []
    assert await identity.list_tokens(user_id) == []
    # The late token request itself, after its session was accepted.
    late = PasswordProof(user_id, (await identity.get_user(user_id)).password_hash)
    with pytest.raises(Exception, match="Choose a new password"):
        await identity.create_token(user_id, "late", ["read"], None, late)


async def test_the_bootstrap_password_does_not_come_back(
    context: AppContext, client: ApiClient, admin_client: ApiClient
) -> None:
    outcome = await context.identity.reset_password(admin_client.user["id"])
    await context.identity.ensure_bootstrap_admin()  # what a restart does
    assert code(await client.login(ADMIN_NAME, ADMIN_PASSWORD)) == "invalid_credentials"
    assert (await client.login(ADMIN_NAME, outcome.temporary_password)).status_code == 200
