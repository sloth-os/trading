"""Hostile or unlucky callers: races around credentials, forged headers, requests no client would send."""

from __future__ import annotations

import asyncio
import contextlib
import json
import traceback
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import func, null, select, update
from sqlalchemy.exc import IntegrityError
from starlette.requests import ClientDisconnect

from app.api.routers.stream import MAX_STREAMS_PER_USER, event_stream
from app.api.state import AppContext
from app.core import security
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import RateLimited
from app.db.models import AuthSession, Job, User
from app.jobs.runner import JobContext
from app.main import create_app
from tests.conftest import API, BASE_URL, PASSWORD, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, BACKTEST_CONFIG
from tests.integration.test_stream import Stream

ClientFactory = Callable[..., Awaitable[ApiClient]]
NEW_PASSWORD = "another-horse-battery"


def _cookie(client: ApiClient) -> dict[str, str]:
    return {"Cookie": f"sq_session={client.cookies['sq_session']}"}


async def _live_sessions(context: AppContext, user_id: int) -> int:
    async with context.db.read_session() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        )
    return int(count or 0)


class PausedVerification:
    """Holds ``IdentityService`` between the (slow) password check and what it does with the answer."""

    def __init__(self, context: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
        self.verified = asyncio.Event()
        self.go_on = asyncio.Event()
        self._original = context.identity._verify
        self._armed = True
        monkeypatch.setattr(context.identity, "_verify", self._verify)

    async def _verify(self, password_hash: str, password: str) -> tuple[bool, bool]:
        answer = await self._original(password_hash, password)
        if self._armed:
            self._armed = False
            self.verified.set()
            await self.go_on.wait()
        return answer


# --- credentials ------------------------------------------------------------------------------------


@pytest.mark.parametrize("outdated_hash", [False, True])
async def test_a_sign_in_that_overlaps_a_password_change_gets_no_session(
    user_client: ApiClient,
    client: ApiClient,
    context: AppContext,
    monkeypatch: pytest.MonkeyPatch,
    outdated_hash: bool,
) -> None:
    """The old password was right when it was checked, but not any more when the session would start."""
    user_id = user_client.user["id"]
    if outdated_hash:  # the sign-in would also store a fresh hash of the old password
        old = security.PasswordHasher(time_cost=2, memory_cost=8, parallelism=1).hash(PASSWORD)
        async with context.db.write_session() as session:
            await session.execute(update(User).where(User.id == user_id).values(password_hash=old))
    paused = PausedVerification(context, monkeypatch)
    thief = asyncio.create_task(client.login("alice"))
    await asyncio.wait_for(paused.verified.wait(), 30)
    changed = await user_client.post(
        f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    )
    assert changed.status_code == 200, changed.text
    paused.go_on.set()

    assert (await thief).status_code == 401
    assert await _live_sessions(context, user_id) == 1
    assert (await client.login("alice", NEW_PASSWORD)).status_code == 200


@pytest.mark.parametrize("password", [PASSWORD, "wrong-horse-battery"])
async def test_a_sign_in_that_overlaps_a_lock_is_refused(
    user_client: ApiClient, client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    """The right password and a wrong one get the same answer: parallel guesses learn nothing after the lock."""
    paused = PausedVerification(context, monkeypatch)
    guess = asyncio.create_task(client.login("alice", password))
    await asyncio.wait_for(paused.verified.wait(), 30)
    async with context.db.write_session() as session:
        await session.execute(
            update(User).where(User.id == user_client.user["id"]).values(locked_until=utcnow() + timedelta(minutes=15))
        )
    paused.go_on.set()
    refused = await guess
    assert refused.status_code == 401 and refused.json()["error"]["code"] == "invalid_credentials"
    assert await _live_sessions(context, user_client.user["id"]) == 1


async def test_two_password_changes_at_once_cannot_both_win(
    user_client: ApiClient, client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody else in the account must not overwrite the password the owner just chose."""
    assert (await client.login("alice")).status_code == 200
    paused = PausedVerification(context, monkeypatch)
    body = {"current_password": PASSWORD}
    thief = asyncio.create_task(client.post(f"{API}/auth/password", json={**body, "new_password": "thief-password"}))
    await asyncio.wait_for(paused.verified.wait(), 30)
    owner = await user_client.post(f"{API}/auth/password", json={**body, "new_password": NEW_PASSWORD})
    assert owner.status_code == 200
    paused.go_on.set()
    assert (await thief).status_code == 401
    assert (await user_client.get(f"{API}/auth/me")).status_code == 200


async def test_a_password_that_was_just_replaced_cannot_delete_the_account(
    user_client: ApiClient, client_factory: ClientFactory, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    thief = await client_factory()
    assert (await thief.login("alice")).status_code == 200
    paused = PausedVerification(context, monkeypatch)
    deletion = asyncio.create_task(thief.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD}))
    await asyncio.wait_for(paused.verified.wait(), 30)
    changed = await user_client.post(
        f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    )
    assert changed.status_code == 200, changed.text
    paused.go_on.set()

    assert (await deletion).status_code == 401
    assert (await user_client.get(f"{API}/auth/me")).status_code == 200


async def test_database_errors_do_not_quote_the_values_of_a_row(context: AppContext, user_client: ApiClient) -> None:
    """Unhandled errors are logged with their traceback: it must not carry hashes, sealed keys or private texts."""
    for values in ({"username": "alice"}, {"username": "albert", "role": null()}):
        with pytest.raises(IntegrityError) as caught:
            async with context.db.write_session() as session:
                session.add(User(password_hash="a-password-hash", **values))
        logged = "".join(traceback.format_exception(caught.value))
        assert "users" in logged and "a-password-hash" not in logged and values["username"] not in logged


@pytest.mark.settings(registration_mode="invite")
async def test_an_invalid_invitation_reveals_no_user_names(client: ApiClient, user_client: ApiClient) -> None:
    taken = await client.register("alice", invite_code="guess")
    free = await client.register("nobody-here", invite_code="guess")
    assert taken.status_code == free.status_code == 403
    assert taken.json() == free.json()


@pytest.mark.settings(registration_mode="invite")
async def test_an_invitation_is_not_spent_on_a_taken_name(
    admin_client: ApiClient, client: ApiClient, user_client: ApiClient
) -> None:
    code = (await admin_client.post(f"{API}/admin/invites", json={})).json()["code"]
    assert (await client.register("alice", invite_code=code)).status_code == 409
    results = await asyncio.gather(*(client.register(f"new-{n}", invite_code=code) for n in range(5)))
    assert sorted(result.status_code for result in results) == [201, 403, 403, 403, 403]


@pytest.mark.settings(admin_username="", registration_mode="open")
async def test_only_one_of_many_first_registrations_becomes_the_administrator(client_factory: ClientFactory) -> None:
    clients = [await client_factory() for _ in range(6)]
    results = await asyncio.gather(*(one.register(f"user-{n}") for n, one in enumerate(clients)))
    assert sorted(result.json()["user"]["role"] for result in results) == ["admin"] + ["user"] * 5


async def test_two_administrators_cannot_remove_each_other(
    admin_client: ApiClient, user_client: ApiClient, context: AppContext
) -> None:
    """Both requests pass the role check before either is applied; one administrator must remain."""
    root, alice = admin_client.user["id"], user_client.user["id"]
    promoted = await admin_client.patch(
        f"{API}/admin/users/{alice}", json={"role": "admin", "current_password": admin_client.password}
    )
    assert promoted.status_code == 200
    held = asyncio.Event()

    async def hold_the_writer() -> None:
        async with context.db.write_session() as session:
            await session.scalar(select(func.count()).select_from(User))
            held.set()
            await asyncio.sleep(0.3)

    blocker = asyncio.create_task(hold_the_writer())
    await held.wait()
    first, second = await asyncio.gather(
        admin_client.patch(f"{API}/admin/users/{alice}", json={"role": "user"}),
        user_client.patch(f"{API}/admin/users/{root}", json={"status": "disabled"}),
    )
    await blocker
    assert sorted([first.status_code, second.status_code]) == [200, 403]
    async with context.db.read_session() as session:
        remaining = await session.scalar(
            select(func.count()).select_from(User).where(User.role == "admin", User.status == "active")
        )
    assert remaining == 1


async def test_a_wrong_password_at_account_deletion_leaves_the_jobs_alone(
    user_client: ApiClient, context: AppContext
) -> None:
    started, stopped = asyncio.Event(), asyncio.Event()

    async def work(_job: JobContext) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()

    context.jobs.register("slow", work)
    context.jobs.cancel_grace_seconds = 0.0
    job = await context.jobs.enqueue("slow", user_client.user["id"])
    await asyncio.wait_for(started.wait(), 30)
    refused = await user_client.request("DELETE", f"{API}/auth/me", json={"password": "wrong"})
    assert refused.status_code == 401
    row = await context.jobs.get(job.id)
    assert row.status == "running" and not row.cancel_requested

    deleted = await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
    assert deleted.status_code == 204
    await asyncio.wait_for(stopped.wait(), 30)


async def test_a_sign_out_from_another_site_is_refused(user_client: ApiClient, client: ApiClient) -> None:
    """A cross-site form post carries no cookie (SameSite), but its answer could still clear the cookie."""
    forged = await client.post(f"{API}/auth/logout", headers={"Origin": "https://evil.example"})
    assert forged.status_code == 403 and "set-cookie" not in forged.headers
    assert (await user_client.post(f"{API}/auth/logout", headers={"Origin": BASE_URL})).status_code == 204


# --- identifiers after a deletion -------------------------------------------------------------------


async def test_a_new_user_never_inherits_what_was_open_for_a_deleted_one(
    app: FastAPI, context: AppContext, user_client: ApiClient, client: ApiClient
) -> None:
    """User and job ids are not used again: open streams and running jobs are addressed by them."""
    started, release = asyncio.Event(), asyncio.Event()

    async def work(_job: JobContext) -> dict[str, Any]:
        started.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:  # as slow to stop as a job in a worker process
                continue
        return {"secret": "of alice"}

    context.jobs.register("stubborn", work)
    alice = user_client.user["id"]
    old_job = await context.jobs.enqueue("stubborn", alice)
    try:
        async with Stream(app, _cookie(user_client)) as stream:
            assert await stream.chunk() == ": connected\n\n"
            await asyncio.wait_for(started.wait(), 30)
            gone = await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
            assert gone.status_code == 204
            registered = await client.register("mallory")
            assert registered.status_code == 201
            mallory = registered.json()["user"]["id"]
            assert mallory != alice
            new_job = await context.jobs.enqueue("stubborn", mallory)
            assert new_job.id != old_job.id
    finally:
        release.set()
    assert (await context.jobs.wait(new_job.id)).status == "done"
    async with context.db.read_session() as session:
        assert await session.get(Job, old_job.id) is None


# --- requests ---------------------------------------------------------------------------------------


async def test_a_stream_counts_from_the_moment_it_is_granted(context: AppContext, user_client: ApiClient) -> None:
    """No request gets in between the check of the limit and the subscription."""
    principal = await context.identity.authenticate_session(_cookie(user_client)["Cookie"].partition("=")[2])
    granted = [await event_stream(principal, context) for _ in range(MAX_STREAMS_PER_USER)]
    with pytest.raises(RateLimited):
        await event_stream(principal, context)

    async def disconnected() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def closed(_message: Any) -> None:
        raise OSError("the client is gone")

    for response in granted:
        with contextlib.suppress(OSError, ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, disconnected, closed)
    assert context.bus.subscriber_count(principal.user.id) == 0


async def test_parallel_requests_cannot_open_more_streams_than_allowed(app: FastAPI, user_client: ApiClient) -> None:
    streams = [Stream(app, _cookie(user_client)) for _ in range(MAX_STREAMS_PER_USER + 3)]
    try:
        await asyncio.gather(*(stream.__aenter__() for stream in streams))
        assert sorted(stream.status for stream in streams) == [200] * MAX_STREAMS_PER_USER + [429] * 3
    finally:
        await asyncio.gather(*(stream.close() for stream in streams))
    async with Stream(app, _cookie(user_client)) as again:
        assert again.status == 200


@pytest.mark.parametrize("path", ["/auth/me", "/auth/login"])
async def test_preferences_that_cannot_be_sent_back_are_refused(user_client: ApiClient, path: str) -> None:
    """A lone surrogate is valid JSON but not valid Unicode: stored, it would break every later sign-in."""
    for value in ('"\\ud800"', "NaN"):
        refused = await user_client.patch(
            f"{API}/auth/me",
            content='{"settings": {"theme": ' + value + "}}",
            headers={"Content-Type": "application/json"},
        )
        assert refused.status_code == 422, refused.text
    if path == "/auth/login":
        assert (await user_client.login("alice")).status_code == 200
    else:
        assert (await user_client.get(f"{API}/auth/me")).status_code == 200


@pytest.mark.parametrize("bad", ["\ud800", "\0"])  # json.dumps writes both as an escape, which is valid JSON
async def test_text_that_cannot_be_sent_back_or_stored_is_refused_everywhere(
    user_client: ApiClient, other_client: ApiClient, bad: str
) -> None:
    """Half a surrogate pair in the tags of a published strategy would break the gallery for every user."""
    for path, body in (
        ("/strategies", {"spec": ALWAYS_LONG, "visibility": "public", "tags": [bad]}),
        ("/backtests", {"spec": ALWAYS_LONG, "config": {**BACKTEST_CONFIG, "settings": {bad: 1}}}),
        ("/auth/register", {"username": "carol", "password": PASSWORD, "email": f"{bad}@example.com"}),
    ):
        refused = await user_client.post(
            f"{API}{path}", content=json.dumps(body), headers={"Content-Type": "application/json"}
        )
        assert refused.status_code == 422, (path, refused.text)
        assert refused.json()["error"]["code"] == "validation_failed", path
    assert (await other_client.get(f"{API}/strategies/public")).json()["items"] == []
    paired = await user_client.post(f"{API}/watchlists", json={"name": "Rockets \U0001f680", "symbols": []})
    assert paired.status_code == 201 and paired.json()["name"] == "Rockets \U0001f680"


async def test_cursors_and_filters_beyond_the_database_range_are_client_errors(admin_client: ApiClient) -> None:
    huge = "99999999999999999999999"
    for path, params in (
        ("/jobs", {"cursor": "OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5"}),
        ("/admin/audit", {"user_id": huge}),
        ("/market/clock", {"world_id": huge}),
        ("/backtests", {"strategy_id": huge}),
    ):
        answer = await admin_client.get(f"{API}{path}", params=params)
        assert answer.status_code == 422, (path, answer.text)
        assert answer.json()["error"]["code"] == "number_out_of_range"
    # The transaction that failed left nothing behind that would disturb the next one.
    assert (await admin_client.get(f"{API}/jobs")).status_code == 200


async def test_static_paths_that_no_file_system_accepts_are_not_found(settings: Settings, tmp_path: Path) -> None:
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>SlothQuant</title>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside the static directory", encoding="utf-8")
    (static / "link.txt").symlink_to(tmp_path / "secret.txt")
    application = create_app(settings.model_copy(update={"static_dir": str(static)}))
    transport = httpx2.ASGITransport(app=application, raise_app_exceptions=False)
    async with (
        application.router.lifespan_context(application),
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as http,
    ):
        for path in (
            "/%00",
            "/a%00.js",
            "/" + "x" * 5000,
            "/" + "x" * 300 + ".js",
            "/%2e%2e/secret.txt",
            "/..%2f..%2fetc%2fpasswd",
            "/%2fetc%2fpasswd",
            "/..%5csecret.txt",
            "/link.txt",
        ):
            answer = await http.get(path)
            assert answer.status_code in {200, 404}, (path[:40], answer.status_code)
            assert "outside" not in answer.text and "root:" not in answer.text, path[:40]
            if answer.status_code == 200:
                assert "SlothQuant" in answer.text
            assert "script-src 'self'" in answer.headers["content-security-policy"]
            assert answer.headers["x-content-type-options"] == "nosniff"
