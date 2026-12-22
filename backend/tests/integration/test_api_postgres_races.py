"""Credential and administrator races on PostgreSQL, where transactions really overlap (SQLite has one writer).

Opt-in, because the project ships no PostgreSQL driver: install ``asyncpg`` and set ``TEST_POSTGRES_URL`` to an
administrative database of a scratch server, e.g. ``postgresql+asyncpg://postgres@127.0.0.1:5432/postgres``.
Every test gets a database of its own, which is dropped afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.state import AppContext
from app.core.config import Settings
from app.db.models import ApiToken, User
from app.identity.service import MAX_TOKENS_PER_USER
from tests.conftest import ADMIN_NAME, ADMIN_PASSWORD, API, PASSWORD, ApiClient

SERVER_URL = os.environ.get("TEST_POSTGRES_URL", "")

pytestmark = pytest.mark.skipif(
    not SERVER_URL or importlib.util.find_spec("asyncpg") is None,
    reason="needs asyncpg and a PostgreSQL server in TEST_POSTGRES_URL",
)


@pytest.fixture
async def settings(data_dir: Path) -> AsyncIterator[Settings]:
    name = f"slothquant_test_{uuid4().hex}"
    server = create_async_engine(SERVER_URL, isolation_level="AUTOCOMMIT")
    async with server.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name}"))
    yield Settings(
        _env_file=None,
        env="test",
        data_dir=data_dir,
        database_url=make_url(SERVER_URL).set(database=name).render_as_string(hide_password=False),
        market_data_mode="synthetic",
        market_poller_enabled=False,
        scheduler_enabled=False,
        admin_username=ADMIN_NAME,
        admin_password=ADMIN_PASSWORD,
    )
    async with server.connect() as connection:
        await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await server.dispose()


@pytest.fixture
async def second_admin(admin_client: ApiClient, user_client: ApiClient) -> ApiClient:
    promoted = await admin_client.patch(
        f"{API}/admin/users/{user_client.user['id']}", json={"role": "admin", "current_password": admin_client.password}
    )
    assert promoted.status_code == 200, promoted.text
    return user_client


def overlap(context: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two transactions wait for each other after their first statement, unless one is waiting for a lock."""
    entered = 0
    both = asyncio.Event()
    write_session = context.db._write_factory

    class Paused(write_session.class_):  # type: ignore[misc,name-defined]
        met = False

        async def _meet(self) -> None:
            nonlocal entered
            if self.met:
                return
            self.met = True
            entered += 1
            if entered == 2:
                both.set()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(both.wait(), 0.5)

        async def get(self, *args: Any, **kwargs: Any) -> Any:
            row = await super().get(*args, **kwargs)
            await self._meet()
            return row

        async def scalars(self, *args: Any, **kwargs: Any) -> Any:
            rows = await super().scalars(*args, **kwargs)
            await self._meet()
            return rows

    write_session.class_ = Paused
    monkeypatch.setattr(context.db, "_write_factory", write_session)


async def _active_administrators(context: AppContext) -> int:
    async with context.db.read_session() as session:
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.role == "admin", User.status == "active")
        )
    return int(count or 0)


async def test_two_administrators_cannot_remove_each_other(
    admin_client: ApiClient, second_admin: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlap(context, monkeypatch)
    answers = await asyncio.gather(
        admin_client.patch(f"{API}/admin/users/{second_admin.user['id']}", json={"role": "user"}),
        second_admin.patch(f"{API}/admin/users/{admin_client.user['id']}", json={"status": "disabled"}),
    )
    assert sorted(answer.status_code for answer in answers) == [200, 403]
    assert await _active_administrators(context) == 1


async def test_the_last_two_administrators_cannot_both_leave(
    admin_client: ApiClient, second_admin: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlap(context, monkeypatch)
    answers = await asyncio.gather(
        admin_client.request("DELETE", f"{API}/auth/me", json={"password": ADMIN_PASSWORD}),
        second_admin.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD}),
    )
    assert sorted(answer.status_code for answer in answers) == [204, 409]
    assert await _active_administrators(context) == 1


async def test_two_password_changes_at_once_cannot_both_win(
    user_client: ApiClient, client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await client.login("alice")).status_code == 200
    overlap(context, monkeypatch)
    answers = await asyncio.gather(
        *(
            caller.post(f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": new})
            for caller, new in ((user_client, "chosen-by-the-owner"), (client, "chosen-by-a-thief"))
        )
    )
    assert sorted(answer.status_code for answer in answers) == [200, 401]


async def test_parallel_requests_cannot_exceed_the_token_limit(user_client: ApiClient, context: AppContext) -> None:
    await asyncio.gather(
        *(
            user_client.post(f"{API}/auth/tokens", json={"current_password": user_client.password, "name": str(n)})
            for n in range(MAX_TOKENS_PER_USER + 5)
        )
    )
    async with context.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(ApiToken)) == MAX_TOKENS_PER_USER


async def test_numbers_beyond_the_database_range_are_client_errors(admin_client: ApiClient) -> None:
    for path in (f"/jobs/{2**63}", f"/admin/audit?user_id={10**30}"):
        answer = await admin_client.get(f"{API}{path}")
        assert answer.status_code == 422, answer.text
        assert answer.json()["error"]["code"] == "number_out_of_range"
