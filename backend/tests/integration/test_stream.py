"""The Server-Sent Events endpoint, driven at the ASGI level (the HTTP test client buffers responses)."""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Any, Self

import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.api.routers.stream import MAX_STREAMS_PER_USER
from app.api.state import AppContext
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.events import Event
from app.db.models import AuthSession
from app.main import create_app
from tests.conftest import API, ApiClient


class Stream:
    """One open request against the application; chunks are read as they are sent."""

    def __init__(self, app: FastAPI, headers: dict[str, str]) -> None:
        self._app = app
        self._headers = [(b"host", b"testserver"), *((k.lower().encode(), v.encode()) for k, v in headers.items())]
        self._messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._disconnect = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.status = 0
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> Self:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"{API}/stream",
            "raw_path": f"{API}/stream".encode(),
            "query_string": b"",
            "root_path": "",
            "headers": self._headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "state": {},
        }
        request_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self._disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            await self._messages.put(message)

        self._task = asyncio.create_task(self._app(scope, receive, send))
        start = await asyncio.wait_for(self._messages.get(), 30)
        self.status = start["status"]
        self.headers = {key.decode(): value.decode() for key, value in start["headers"]}
        return self

    async def chunk(self) -> str:
        message = await asyncio.wait_for(self._messages.get(), 30)
        assert message["type"] == "http.response.body"
        return bytes(message.get("body", b"")).decode()

    async def close(self) -> None:
        self._disconnect.set()
        if self._task is not None:
            await asyncio.wait_for(self._task, 30)
            self._task = None

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.close()


def _cookie(api_client: ApiClient) -> dict[str, str]:
    return {"Cookie": f"sq_session={api_client.cookies['sq_session']}"}


async def test_stream_delivers_only_the_users_own_events(
    app: FastAPI, context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    alice, bob = user_client.user["id"], other_client.user["id"]

    async with Stream(app, _cookie(user_client)) as stream:
        assert stream.status == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["cache-control"] == "no-store" and stream.headers["x-accel-buffering"] == "no"
        assert await stream.chunk() == ": connected\n\n"
        assert context.bus.subscriber_count(alice) == 1

        context.bus.emit("order", bob, account_id=9, order_id=1, status="filled", symbol="MSFT")
        context.bus.emit("order", alice, account_id=4, order_id=2, status="filled", symbol="AAPL")
        await context.identity.notify(bob, "info", "For Bob only")
        notification = await context.identity.notify(alice, "info", "Line one\nLine two")

        first, second = await stream.chunk(), await stream.chunk()

    assert first.startswith("event: order\ndata: ") and first.endswith("\n\n")
    assert json.loads(first.split("data: ", 1)[1]) == {
        "account_id": 4,
        "order_id": 2,
        "status": "filled",
        "symbol": "AAPL",
    }
    assert second.startswith("event: notification\n")
    assert second.count("\n") == 3  # a line break inside the payload cannot split the frame
    assert json.loads(second.split("data: ", 1)[1]) == {
        "id": notification.id,
        "kind": "info",
        "title": "Line one\nLine two",
        "ref_type": "",
        "ref_id": "",
    }
    assert "MSFT" not in first + second and "Bob" not in first + second
    assert context.bus.subscriber_count() == 0  # the subscription ends with the connection


async def test_broadcasts_pass_through_the_registered_filters(
    app: FastAPI, context: AppContext, user_client: ApiClient
) -> None:
    context.broadcast_filters.append(lambda _user_id, event: event.data.get("symbol") == "AAPL")
    # The simulator's own filter delivers quotes only for symbols the user asked for.
    context.simulator.live.watch(["AAPL", "TSLA"], user_id=int(user_client.user["id"]))

    async with Stream(app, _cookie(user_client)) as stream:
        await stream.chunk()
        context.bus.publish(Event("quote", {"symbol": "TSLA", "price": 1.0}))
        context.bus.publish(Event("quote", {"symbol": "AAPL", "price": 2.0}))

        received = await stream.chunk()

    assert '"symbol":"AAPL"' in received


async def revoke_in_the_database(context: AppContext, user_id: int) -> None:
    """What another process does, such as the operator's command line: this one is not told."""
    async with context.db.write_session() as session:
        await session.execute(update(AuthSession).where(AuthSession.user_id == user_id).values(revoked_at=utcnow()))


async def test_stream_sends_heartbeats_and_closes_when_the_session_was_revoked_by_another_process(
    app: FastAPI, context: AppContext, user_client: ApiClient, monkeypatch: Any
) -> None:
    context.stream_heartbeat_seconds = 0.02
    monkeypatch.setattr("app.api.routers.stream.REVALIDATE_SECONDS", 0.05)

    async with Stream(app, _cookie(user_client)) as stream:
        assert await stream.chunk() == ": connected\n\n"
        assert await stream.chunk() == ": ping\n\n"

        await revoke_in_the_database(context, user_client.user["id"])

        while (chunk := await stream.chunk()) != "":  # the final empty body ends the response
            assert chunk == ": ping\n\n"
    assert context.bus.subscriber_count() == 0


@pytest.mark.parametrize("how", ["sign out", "end that session", "change the password", "disable", "end all"])
async def test_the_streams_of_a_session_end_with_it(
    app: FastAPI,
    context: AppContext,
    admin_client: ApiClient,
    user_client: ApiClient,
    client_factory: Callable[[], Awaitable[ApiClient]],
    how: str,
) -> None:
    """The other tabs of the browser would otherwise go on showing the data of the one who has left."""
    alice = user_client.user["id"]
    other = await client_factory()
    await other.login(user_client.user["username"], user_client.password)
    ends, stays = (user_client, other) if how == "sign out" else (other, user_client)
    async with (
        Stream(app, _cookie(ends)) as tab,
        Stream(app, _cookie(ends)) as second,
        Stream(app, _cookie(stays)) as rest,
    ):
        for stream in (tab, second, rest):
            assert await stream.chunk() == ": connected\n\n"
        match how:
            case "sign out":
                answer = await user_client.post(f"{API}/auth/logout")
            case "end that session":
                sessions = (await user_client.get(f"{API}/auth/sessions")).json()
                [session_id] = [row["id"] for row in sessions if not row["current"]]
                answer = await user_client.delete(f"{API}/auth/sessions/{session_id}")
            case "change the password":
                new = {"current_password": user_client.password, "new_password": "another-good-password-1"}
                answer = await user_client.post(f"{API}/auth/password", json=new)
            case "disable":
                answer = await admin_client.patch(f"{API}/admin/users/{alice}", json={"status": "disabled"})
            case _:
                answer = await admin_client.post(f"{API}/admin/users/{alice}/revoke-sessions")
        assert answer.is_success, answer.text
        context.bus.emit("order", alice, order_id=1)

        assert await tab.chunk() == "" and await second.chunk() == ""  # the end of the response
        everything = how in ("disable", "end all")
        assert ('"order_id":1' in await rest.chunk()) is not everything


async def test_a_password_reset_closes_the_users_streams_at_once(
    app: FastAPI, context: AppContext, admin_client: ApiClient, user_client: ApiClient, other_client: ApiClient
) -> None:
    alice, bob = user_client.user["id"], other_client.user["id"]
    async with (
        Stream(app, _cookie(user_client)) as first,
        Stream(app, _cookie(user_client)) as second,
        Stream(app, _cookie(other_client)) as others,
    ):
        for stream in (first, second, others):
            assert await stream.chunk() == ": connected\n\n"
        reset = await admin_client.post(
            f"{API}/admin/users/{alice}/reset-password", json={"current_password": admin_client.password}
        )
        assert reset.json()["closed_streams"] == 2
        context.bus.emit("order", alice, order_id=1)
        context.bus.emit("order", bob, order_id=2)

        assert await first.chunk() == "" and await second.chunk() == ""  # the end of the response
        assert '"order_id":2' in await others.chunk()
        assert context.bus.subscriber_count(alice) == 0 and context.bus.subscriber_count(bob) == 1


async def test_stream_requires_authentication_and_limits_connections(
    app: FastAPI, context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    async with Stream(app, {}) as anonymous:
        assert anonymous.status == 401
        assert json.loads(await anonymous.chunk())["error"]["code"] == "not_authenticated"

    streams = [Stream(app, _cookie(user_client)) for _ in range(MAX_STREAMS_PER_USER)]
    try:
        for stream in streams:
            await stream.__aenter__()
            assert stream.status == 200
            await stream.chunk()

        async with Stream(app, _cookie(user_client)) as extra:
            assert extra.status == 429
            assert json.loads(await extra.chunk())["error"]["code"] == "too_many_streams"
        async with Stream(app, _cookie(other_client)) as other:
            assert other.status == 200  # the limit is per user
    finally:
        for stream in streams:
            await stream.close()
    assert context.bus.subscriber_count() == 0


async def test_stop_signal_ends_open_streams_and_reaches_the_server(settings: Settings) -> None:
    received: list[int] = []
    previous = signal.signal(signal.SIGTERM, lambda signum, _frame: received.append(signum))
    try:
        server_handler = signal.getsignal(signal.SIGTERM)
        application = create_app(settings)
        async with application.router.lifespan_context(application):
            bus = application.state.context.bus
            subscription = bus.subscribe(1)
            bus.emit("order", 1, order_id=1)
            signal.raise_signal(signal.SIGTERM)
            delivered = [event.kind async for event in subscription]  # ends instead of waiting for ever

            assert delivered == ["order"]
            assert received == [signal.SIGTERM]
            bus.emit("order", 1, order_id=2)  # dropped, not an error
            assert [event async for event in bus.subscribe(1)] == []
        assert signal.getsignal(signal.SIGTERM) is server_handler
    finally:
        signal.signal(signal.SIGTERM, previous)


async def test_stream_response_finishes_when_the_server_stops(
    app: FastAPI, context: AppContext, user_client: ApiClient
) -> None:
    async with Stream(app, _cookie(user_client)) as stream:
        await stream.chunk()
        context.bus.close()
        assert await stream.chunk() == ""  # the final, empty body message
    assert context.bus.subscriber_count() == 0


async def test_a_reader_that_was_too_slow_is_told_that_it_missed_events(
    app: FastAPI, context: AppContext, user_client: ApiClient
) -> None:
    alice = user_client.user["id"]
    async with Stream(app, _cookie(user_client)) as stream:
        await stream.chunk()
        for order_id in range(600):  # more than the queue of a subscription holds, without a pause to deliver them
            context.bus.emit("order", alice, account_id=4, order_id=order_id, status="new", symbol="AAPL")
        assert await stream.chunk() == "event: missed\ndata: {}\n\n"
        assert json.loads((await stream.chunk()).split("data: ", 1)[1])["order_id"] == 100
        assert (await stream.chunk()).startswith("event: order\n")
