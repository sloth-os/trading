"""Production start-up checks: unsafe configurations are refused before anything is started."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
import pytest
from cryptography.fernet import Fernet

from app.core.config import ConfigurationError, Settings, production_config_errors
from app.main import create_app

ADMIN_PASSWORD = "a-long-admin-password"


def production_settings(data_dir: Path, **changes: Any) -> Settings:
    fields: dict[str, Any] = {
        "env": "prod",
        "data_dir": data_dir,
        "secret_key": Fernet.generate_key().decode("ascii"),
        "public_url": "https://quant.example.test",
        "registration_mode": "invite",
        "market_data_mode": "synthetic",
        "market_poller_enabled": False,
        "scheduler_enabled": False,
        "worker_processes": 1,
    }
    fields.update(changes)
    return Settings(_env_file=None, **{name: value for name, value in fields.items() if value is not ...})


def test_safe_production_configuration_has_no_errors(data_dir: Path) -> None:
    assert production_config_errors(production_settings(data_dir), {}) == []


@pytest.mark.parametrize("env", ["dev", "test"])
def test_checks_apply_to_production_only(data_dir: Path, env: str) -> None:
    settings = Settings(_env_file=None, env=env, data_dir=data_dir, cookie_secure=False)
    assert production_config_errors(settings, {"WEB_CONCURRENCY": "4"}) == []


@pytest.mark.parametrize(("value", "expected"), [("production", "prod"), ("Development", "dev"), ("prod", "prod")])
def test_env_accepts_long_names(value: str, expected: str) -> None:
    assert Settings(_env_file=None, env=value).env == expected


@pytest.mark.parametrize(
    ("changes", "environ", "setting"),
    [
        ({"secret_key": ...}, {}, "SQ_SECRET_KEY"),
        ({"secret_key": "  "}, {}, "SQ_SECRET_KEY"),
        ({"public_url": ...}, {}, "SQ_PUBLIC_URL"),
        ({"public_url": "http://quant.example.test"}, {}, "SQ_PUBLIC_URL"),
        ({"cookie_secure": False}, {}, "SQ_COOKIE_SECURE"),
        ({"registration_mode": ...}, {}, "SQ_REGISTRATION_MODE"),
        ({}, {"WEB_CONCURRENCY": "2"}, "WEB_CONCURRENCY"),
    ],
)
def test_each_unsafe_setting_is_reported(
    data_dir: Path, changes: dict[str, Any], environ: dict[str, str], setting: str
) -> None:
    errors = production_config_errors(production_settings(data_dir, **changes), environ)
    assert len(errors) == 1
    assert errors[0].startswith(setting)


def test_explicit_open_registration_and_one_worker_are_accepted(data_dir: Path) -> None:
    settings = production_settings(data_dir, registration_mode="open", cookie_secure=True)
    assert production_config_errors(settings, {"WEB_CONCURRENCY": "1"}) == []


def test_settings_from_the_environment_count_as_explicit(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQ_ENV", "production")
    monkeypatch.setenv("SQ_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SQ_SECRET_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("SQ_PUBLIC_URL", "https://quant.example.test")
    assert [error.split(" ")[0] for error in production_config_errors(Settings(_env_file=None), {})] == [
        "SQ_REGISTRATION_MODE"
    ]
    monkeypatch.setenv("SQ_REGISTRATION_MODE", "open")
    assert production_config_errors(Settings(_env_file=None), {}) == []


@pytest.mark.parametrize(
    ("given", "used"),
    [
        ("sqlite:////srv/quant.db", "sqlite+aiosqlite:////srv/quant.db"),
        ("sqlite+aiosqlite:////srv/quant.db", "sqlite+aiosqlite:////srv/quant.db"),
        (
            "postgres://sq:p%40ss@db.example.test:5433/quant",
            "postgresql+asyncpg://sq:p%40ss@db.example.test:5433/quant",
        ),
        (" postgresql+asyncpg://sq@db.example.test/quant\n", "postgresql+asyncpg://sq@db.example.test/quant"),
        (
            "postgresql://sq@db.example.test/quant?sslmode=require",
            "postgresql+asyncpg://sq@db.example.test/quant?sslmode=require",
        ),
        (
            "postgresql+asyncpg://sq@db.example.test/quant?ssl=verify-full",
            "postgresql+asyncpg://sq@db.example.test/quant?sslmode=verify-full",
        ),
    ],
)
def test_the_usual_forms_of_a_database_address_are_understood(given: str, used: str) -> None:
    settings = Settings(_env_file=None, database_url=given)
    assert settings.resolved_database_url == used
    assert settings.is_sqlite is used.startswith("sqlite")


@pytest.mark.parametrize(
    ("given", "reason"),
    [
        ("sq:hush-hush@db.example.test/quant", "not the address"),
        ("postgresql://sq:hush-hush@db.example.test:port/quant", "not the address"),
        ("mysql://sq:hush-hush@db.example.test/quant", "only SQLite and PostgreSQL"),
        ("postgresql://sq:hush-hush@db.example.test/quant", "--extra postgres"),
        ("postgresql://sq:hush-hush@db.example.test/quant?channel_binding=require", "channel_binding"),
        ("postgresql://sq:not@hush-hush@db.example.test/quant", "an @ in the password as %40"),
        ("postgresql://sq:not@db/hush-hush@db.example.test/quant", "an @ in the password as %40"),
    ],
)
async def test_start_up_says_what_is_wrong_with_the_database_address_but_not_the_password(
    data_dir: Path, given: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.db.session.find_spec", lambda name: None)  # without the driver
    application = create_app(production_settings(data_dir, database_url=given))
    with pytest.raises(ConfigurationError, match=reason) as raised:
        async with application.router.lifespan_context(application):
            pytest.fail("the application started")
    assert "SQ_DATABASE_URL" in str(raised.value) and "hush" not in str(raised.value)


async def test_start_up_refuses_an_unsafe_configuration_and_names_every_problem(data_dir: Path) -> None:
    secret = "not-a-real-key"
    settings = production_settings(data_dir, public_url=..., registration_mode=..., admin_password=secret)
    application = create_app(settings)
    with pytest.raises(ConfigurationError) as raised:
        async with application.router.lifespan_context(application):
            pytest.fail("the application started")
    message = str(raised.value)
    assert "SQ_PUBLIC_URL" in message and "SQ_REGISTRATION_MODE" in message
    assert secret not in message
    assert not (data_dir / "slothquant.db").exists(), "nothing may be created before the checks pass"


@pytest.mark.parametrize("given", ["hush-hush", "{key},hush-hush", "hush-hush,{key}", "hüsh-hush", ","])
async def test_start_up_refuses_what_is_not_a_key_and_does_not_quote_it(data_dir: Path, given: str) -> None:
    settings = production_settings(data_dir, secret_key=given.format(key=Fernet.generate_key().decode("ascii")))
    application = create_app(settings)
    with pytest.raises(ConfigurationError, match=r"^SQ_SECRET_KEY holds something that is not a key") as raised:
        async with application.router.lifespan_context(application):
            pytest.fail("the application started")
    assert "hush" not in str(raised.value)
    assert not (data_dir / "slothquant.db").exists(), "nothing may be created before the checks pass"


@pytest.mark.parametrize("content", [b"", b"half of a k", b"\xff\xfe"])
async def test_start_up_names_a_key_file_that_was_damaged_and_leaves_it_alone(data_dir: Path, content: bytes) -> None:
    path = data_dir / "secret.key"
    path.write_bytes(content)
    application = create_app(Settings(_env_file=None, env="test", data_dir=data_dir, market_data_mode="synthetic"))
    with pytest.raises(ConfigurationError, match=r"secret\.key does not hold a key"):
        async with application.router.lifespan_context(application):
            pytest.fail("the application started")
    assert path.read_bytes() == content


async def test_start_up_refuses_more_than_one_worker(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    application = create_app(production_settings(data_dir))
    with pytest.raises(ConfigurationError, match="WEB_CONCURRENCY=3"):
        async with application.router.lifespan_context(application):
            pytest.fail("the application started")


async def test_second_server_process_on_the_same_data_directory_is_refused(data_dir: Path) -> None:
    first = create_app(production_settings(data_dir))
    second = create_app(production_settings(data_dir))
    async with first.router.lifespan_context(first):
        assert first.state.context is not None
        with pytest.raises(ConfigurationError, match="exactly one process"):
            async with second.router.lifespan_context(second):
                pytest.fail("a second server started on the same data directory")
    # The lock goes away with the first server.
    async with second.router.lifespan_context(second):
        assert second.state.context is not None


async def test_production_application_serves_with_secure_cookies(data_dir: Path) -> None:
    settings = production_settings(
        data_dir, registration_mode="open", admin_username="root", admin_password=ADMIN_PASSWORD
    )
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url="https://quant.example.test") as client:
            health = await client.get("/api/v1/health")
            assert health.status_code == 200
            assert "max-age" in health.headers["strict-transport-security"]
            login = await client.post(
                "/api/v1/auth/login",
                json={"username": "root", "password": ADMIN_PASSWORD},
                headers={"Origin": "https://quant.example.test"},
            )
            assert login.status_code == 200, login.text
            cookie = login.headers["set-cookie"].lower()
            assert "secure" in cookie and "httponly" in cookie


@pytest.mark.parametrize(
    ("env", "configured", "served"),
    [("prod", None, False), ("prod", True, True), ("dev", None, True), ("dev", False, False)],
)
async def test_the_documentation_page_is_served_in_production_only_on_request(
    data_dir: Path, env: str, configured: bool | None, served: bool
) -> None:
    """The page runs a script from a public CDN on the application's origin, with the visitor's session."""
    settings = Settings(_env_file=None, env=env, data_dir=data_dir, docs_enabled=configured)
    transport = httpx2.ASGITransport(app=create_app(settings))
    async with httpx2.AsyncClient(transport=transport, base_url="https://quant.example.test") as http:
        page = await http.get("/api/v1/docs")
        assert (page.status_code == 200) is served
        assert ("cdn.jsdelivr.net" in page.headers["content-security-policy"]) is served
        assert (await http.get("/api/v1/openapi.json")).status_code == 200
