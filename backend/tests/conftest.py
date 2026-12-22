"""Shared fixtures for the whole backend test-suite.

Everything is offline and isolated per test: a temporary data directory with its own SQLite file,
settings in env ``test`` (cheap password hashing, synthetic market data, scheduler and poller off).

Fixture overview
----------------
``data_dir``            temporary data directory of the test
``settings``            :class:`Settings` for the test; change fields with ``@pytest.mark.settings(...)``
``db``                  a migrated :class:`Database` without an application (service-level tests)
``context_overrides``   dict passed to ``create_app``; override this fixture to inject fakes
``app``                 a started application (lifespan running); ``context`` is its ``AppContext``
``client_factory``      ``await client_factory()`` -> a fresh anonymous :class:`ApiClient`
``client``              anonymous client
``user_client``         signed in as the ordinary user ``alice``
``other_client``        signed in as a second ordinary user ``bob`` (tenant isolation tests)
``admin_client``        signed in as the bootstrap administrator ``root``

Authenticated clients send the CSRF header automatically; ``client.user`` is the user's JSON.
In tests that use ``app``, reach the database through ``context.db`` rather than the ``db`` fixture.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from app.api.migrations import upgrade_database
from app.api.state import AppContext
from app.core.config import Settings, reset_settings_cache
from app.db.session import Database, make_database
from app.main import create_app

API = "/api/v1"
BASE_URL = "http://testserver"

USER_NAME = "alice"
OTHER_NAME = "bob"
ADMIN_NAME = "root"
PASSWORD = "correct-horse-battery"
ADMIN_PASSWORD = "admin-horse-battery"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "settings(**fields): override Settings fields for one test")


class ApiClient(httpx2.AsyncClient):
    """An HTTP client bound to the application under test.

    After :meth:`register` or :meth:`login` the session cookie is kept and the CSRF header is sent with
    every request; ``user`` holds the signed-in user's JSON.
    """

    user: dict[str, Any]
    #: The password it signed in with, for the operations that ask for it again.
    password: str = ""
    csrf_token: str | None = None

    def _signed_in(self, response: httpx2.Response, password: str) -> httpx2.Response:
        if response.is_success:
            self.password = password
            body = response.json()
            self.user = body["user"]
            self.csrf_token = body["csrf_token"]
            self.headers["X-CSRF-Token"] = body["csrf_token"]
        return response

    async def register(self, username: str, password: str = PASSWORD, **fields: Any) -> httpx2.Response:
        payload = {"username": username, "password": password, **fields}
        return self._signed_in(await self.post(f"{API}/auth/register", json=payload), password)

    async def login(self, username: str, password: str = PASSWORD) -> httpx2.Response:
        payload = {"username": username, "password": password}
        return self._signed_in(await self.post(f"{API}/auth/login", json=payload), password)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings must never pick up ``SQ_*`` variables of the machine running the tests."""
    for name in list(os.environ):
        if name.startswith("SQ_"):
            monkeypatch.delenv(name)
    reset_settings_cache()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


@pytest.fixture
def settings(request: pytest.FixtureRequest, data_dir: Path) -> Settings:
    fields: dict[str, Any] = {
        "env": "test",
        "data_dir": data_dir,
        "market_data_mode": "synthetic",
        "market_poller_enabled": False,
        "scheduler_enabled": False,
        "admin_username": ADMIN_NAME,
        "admin_password": ADMIN_PASSWORD,
        "worker_processes": 2,
    }
    marker = request.node.get_closest_marker("settings")
    if marker is not None:
        fields.update(marker.kwargs)
    return Settings(_env_file=None, **fields)


@pytest.fixture
async def db(settings: Settings) -> AsyncIterator[Database]:
    database = make_database(settings)
    await upgrade_database(database)
    yield database
    await database.dispose()


@pytest.fixture
def context_overrides() -> dict[str, Any]:
    """Replacements for ``AppContext`` attributes or services; override in a test module to inject fakes."""
    return {}


@pytest.fixture
async def app(settings: Settings, context_overrides: dict[str, Any]) -> AsyncIterator[FastAPI]:
    application = create_app(settings, context_overrides=context_overrides)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
def context(app: FastAPI) -> AppContext:
    ctx: AppContext = app.state.context
    return ctx


@pytest.fixture
async def client_factory(app: FastAPI) -> AsyncIterator[Callable[..., Awaitable[ApiClient]]]:
    clients: list[ApiClient] = []

    async def make(**kwargs: Any) -> ApiClient:
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        # With a public HTTPS origin the session cookie is ``Secure``: talk to the app at that origin.
        base_url = app.state.context.settings.public_url or BASE_URL
        api_client = ApiClient(transport=transport, base_url=base_url, **kwargs)
        clients.append(api_client)
        return api_client

    yield make
    for api_client in clients:
        await api_client.aclose()


@pytest.fixture
async def client(client_factory: Callable[..., Awaitable[ApiClient]]) -> ApiClient:
    return await client_factory()


@pytest.fixture
async def user_client(client_factory: Callable[..., Awaitable[ApiClient]], context: AppContext) -> ApiClient:
    return await _signed_up(await client_factory(), context, USER_NAME)


@pytest.fixture
async def other_client(client_factory: Callable[..., Awaitable[ApiClient]], context: AppContext) -> ApiClient:
    return await _signed_up(await client_factory(), context, OTHER_NAME)


@pytest.fixture
async def admin_client(client_factory: Callable[..., Awaitable[ApiClient]]) -> ApiClient:
    api_client = await client_factory()
    response = await api_client.login(ADMIN_NAME, ADMIN_PASSWORD)
    assert response.status_code == 200, response.text
    return api_client


async def _signed_up(api_client: ApiClient, context: AppContext, username: str) -> ApiClient:
    """Create the user through the service (works in every registration mode), then sign in over HTTP."""
    await context.identity.create_user(username, PASSWORD)
    response = await api_client.login(username)
    assert response.status_code == 200, response.text
    return api_client
