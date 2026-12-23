"""Operational scripts: the generated ``.env.example``, online backup / restore, the password reset, the change of the
master key."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import re
import sqlite3
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, update

from app.ai.key_change import KeyChange, reencrypt_secrets
from app.ai.providers import open_key, seal_key
from app.api.migrations import upgrade_database
from app.core.config import Settings, production_config_errors
from app.core.security import SecretBox
from app.db.base import Base
from app.db.models import LLMProvider
from app.db.session import make_database
from app.main import create_app
from app.quant.expr import CATALOG

BACKEND_DIR = Path(__file__).resolve().parents[3]
REPOSITORY_DIR = BACKEND_DIR.parent
BASE_URL = "https://llm.example.org/v1"


def load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"ops_script_{name}", BACKEND_DIR / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def env_example() -> ModuleType:
    return load_script("env_example")


@pytest.fixture(scope="module")
def backup() -> ModuleType:
    return load_script("backup")


# --- .env.example -------------------------------------------------------------------------------------


def test_committed_env_example_is_up_to_date(env_example: ModuleType) -> None:
    committed = (REPOSITORY_DIR / ".env.example").read_text(encoding="utf-8")
    assert committed == env_example.render(), "run `uv run python scripts/env_example.py`"
    assert env_example.main(["--check"]) == 0


def test_env_example_names_every_setting_exactly_once(env_example: ModuleType) -> None:
    names = re.findall(r"^(?:# )?(SQ_[A-Z0-9_]+)=", env_example.render(), flags=re.MULTILINE)
    assert sorted(names) == sorted(f"SQ_{field.upper()}" for field in Settings.model_fields)


def test_a_new_setting_without_description_is_an_error(
    env_example: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    trimmed = tuple((title, entries[1:]) for title, entries in env_example.GROUPS)
    monkeypatch.setattr(env_example, "GROUPS", trimmed)
    with pytest.raises(ValueError, match=r"not described: .*env"):
        env_example.render()


def test_env_example_holds_no_secret_and_passes_as_configuration(env_example: ModuleType, tmp_path: Path) -> None:
    text = env_example.render()
    for line in text.splitlines():
        if re.match(r"^(# )?SQ_\w*(KEY|PASSWORD)=", line):
            assert line.endswith("="), line
    # Every default is written the way the settings parser reads it back.
    uncommented = re.sub(r"^# (SQ_[A-Z0-9_]+=.+)$", r"\1", text, flags=re.MULTILINE)
    env_file = tmp_path / ".env"
    env_file.write_text(uncommented, encoding="utf-8")
    loaded = Settings(_env_file=env_file)
    defaults = Settings(_env_file=None)
    differing = {
        name
        for name in Settings.model_fields
        if getattr(loaded, name) != getattr(defaults, name) and name not in {"env", "registration_mode", "secret_key"}
    }
    assert differing == set()
    assert loaded.env == "prod" and loaded.registration_mode == "invite"
    assert loaded.secret_key is not None and loaded.secret_key.get_secret_value() == ""
    assert [error.split(" ")[0] for error in production_config_errors(loaded, {})] == ["SQ_SECRET_KEY", "SQ_PUBLIC_URL"]


#: Settings of earlier versions that never had an effect and are gone.
FORMER_SETTINGS = ("HTTP_CONTACT", "ALPHAVANTAGE_API_KEY", "FINNHUB_API_KEY", "TIINGO_API_KEY", "TWELVEDATA_API_KEY",
                   "FRED_API_KEY")  # fmt: skip


@pytest.mark.parametrize("place", ["environment", "file"])
async def test_a_deployment_that_still_has_the_former_settings_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    current = {
        "SQ_ENV": "production",
        "SQ_SECRET_KEY": Fernet.generate_key().decode("ascii"),
        "SQ_PUBLIC_URL": "https://quant.example.test",
        "SQ_REGISTRATION_MODE": "closed",
        "SQ_DATA_DIR": str(tmp_path / "data"),
        "SQ_MARKET_DATA_MODE": "synthetic",
        "SQ_MARKET_POLLER_ENABLED": "false",
        "SQ_SCHEDULER_ENABLED": "false",
    }
    former = {f"SQ_{name}": f"former-value-{number}" for number, name in enumerate(FORMER_SETTINGS)}
    monkeypatch.chdir(tmp_path)
    if place == "environment":
        for name, value in {**current, **former}.items():
            monkeypatch.setenv(name, value)
    else:
        lines = [f"{name}={value}" for name, value in {**current, **former}.items()]
        (tmp_path / ".env").write_text("\n".join(lines), encoding="utf-8")

    settings = Settings()
    assert settings.registration_mode == "closed" and "former-value" not in repr(settings)
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url="https://quant.example.test") as client:
            assert (await client.get("/api/v1/health")).status_code == 200


# --- function catalogue of the guide ------------------------------------------------------------------


@pytest.fixture(scope="module")
def strategy_reference() -> ModuleType:
    return load_script("strategy_reference")


def test_committed_function_catalogue_is_up_to_date(strategy_reference: ModuleType) -> None:
    assert strategy_reference.main(["--check"]) == 0, "run `uv run python scripts/strategy_reference.py`"
    text = strategy_reference.render()
    documented = re.findall(r"^\| `(\w+)\(", text, flags=re.MULTILINE)
    assert sorted(documented) == sorted(CATALOG)
    assert "| `rsi(x, n)` | series | `n` bars |" in text
    assert "`default` may be left out (default 0)." in text
    # A bar in a description must not end the cell.
    assert all(len(re.findall(r"(?<!\\)\|", line)) == 5 for line in text.splitlines() if line.startswith("|"))


def test_function_catalogue_replaces_only_what_is_between_the_markers(
    strategy_reference: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    begin, end = strategy_reference.BEGIN, strategy_reference.END
    guide = tmp_path / "guide.md"
    guide.write_text(f"# Before\n\n{begin}\n| old |\n{end}\n\nAfter\n", encoding="utf-8")
    assert strategy_reference.main(["--check", str(guide)]) == 1
    assert "is out of date: run scripts/strategy_reference.py" in capsys.readouterr().err
    assert "| old |" in guide.read_text(encoding="utf-8")

    assert strategy_reference.main([str(guide)]) == 0
    written = guide.read_text(encoding="utf-8")
    assert written == f"# Before\n\n{begin}\n\n{strategy_reference.render()}\n{end}\n\nAfter\n"
    assert strategy_reference.main(["--check", str(guide)]) == 0

    for broken in ("no markers", f"{end}\n{begin}", f"{begin}\n{begin}\n{end}"):
        guide.write_text(broken, encoding="utf-8")
        assert strategy_reference.main([str(guide)]) == 1
        assert guide.read_text(encoding="utf-8") == broken
    assert strategy_reference.main([str(tmp_path / "missing.md")]) == 1


# --- backup and restore -------------------------------------------------------------------------------


def app_settings(data_dir: Path, **changes: Any) -> Settings:
    fields: dict[str, Any] = {
        "env": "test",
        "data_dir": data_dir,
        "market_data_mode": "synthetic",
        "market_poller_enabled": False,
        "scheduler_enabled": False,
        "worker_processes": 1,
    }
    fields.update(changes)
    return Settings(_env_file=None, **fields)


async def register(application: Any, username: str) -> None:
    transport = httpx2.ASGITransport(app=application)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/api/v1/auth/register",
            json={"username": username, "password": "a-long-password-1"},
            headers={"Origin": "http://testserver"},
        )
        assert response.status_code in (200, 201), response.text


def usernames(database: Path) -> set[str]:
    with sqlite3.connect(database) as connection:
        return {row[0] for row in connection.execute("SELECT username FROM users")}


async def test_backup_of_a_running_server_restores_into_a_fresh_directory(backup: ModuleType, tmp_path: Path) -> None:
    live_dir, fresh_dir = tmp_path / "live", tmp_path / "fresh"
    settings = app_settings(live_dir)
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        await register(application, "alice")
        written = backup.create_backup(settings, tmp_path / "backups")
        await register(application, "bob")  # after the backup: must not be in it

    assert usernames(written / "slothquant.db") == {"alice"}
    key_copy = written / "secret.key"
    assert key_copy.read_text() == (live_dir / "secret.key").read_text()
    assert key_copy.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in written.iterdir()) == ["secret.key", "slothquant.db"]

    restored_settings = app_settings(fresh_dir)
    backup.restore_backup(restored_settings, written)
    restored = create_app(restored_settings)
    async with restored.router.lifespan_context(restored):
        transport = httpx2.ASGITransport(app=restored)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/api/v1/health")).status_code == 200
            login = await client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": "a-long-password-1"},
                headers={"Origin": "http://testserver"},
            )
            assert login.status_code == 200, login.text
    assert usernames(fresh_dir / "slothquant.db") == {"alice"}


async def test_backup_files_are_readable_by_their_owner_only_from_the_start(
    backup: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = app_settings(tmp_path / "live")
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        pass

    modes: dict[str, set[int]] = {}

    def watch(directory: Path) -> None:
        for path in directory.rglob("*"):
            if path.is_file():
                modes.setdefault(path.name, set()).add(path.stat().st_mode & 0o777)

    def traced(function: Any, directory: Path) -> Any:
        """Looks at the files before and after each step that writes them."""

        def call(*args: Any, **kwargs: Any) -> Any:
            watch(directory)
            result = function(*args, **kwargs)
            watch(directory)
            return result

        return call

    monkeypatch.setattr(backup.sqlite3, "connect", traced(sqlite3.connect, tmp_path / "backups"))
    copy = backup.shutil.copyfileobj
    monkeypatch.setattr(backup.shutil, "copyfileobj", traced(copy, tmp_path / "backups"))
    previous = os.umask(0)  # nothing but the script itself restricts the files
    try:
        written = backup.create_backup(settings, tmp_path / "backups")
        watch(written)
        assert modes == {"slothquant.db": {0o600}, "secret.key": {0o600}}
        assert written.stat().st_mode & 0o777 == 0o700

        modes.clear()
        monkeypatch.setattr(backup.shutil, "copyfileobj", traced(copy, tmp_path / "fresh"))
        backup.restore_backup(app_settings(tmp_path / "fresh"), written)
        watch(tmp_path / "fresh")
        assert modes == {"slothquant.db": {0o600}, "secret.key": {0o600}}
    finally:
        os.umask(previous)


async def test_restore_never_overwrites_existing_data(backup: ModuleType, tmp_path: Path) -> None:
    settings = app_settings(tmp_path / "live")
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        written = backup.create_backup(settings, tmp_path / "backups")
    with pytest.raises(backup.BackupError, match="exists"):
        backup.restore_backup(settings, written)


def test_backup_reports_what_it_cannot_do(
    backup: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(backup.BackupError, match="no database"):
        backup.create_backup(app_settings(tmp_path / "empty"), tmp_path / "backups")
    with pytest.raises(backup.BackupError, match="its own tools"):
        backup.create_backup(
            app_settings(tmp_path, database_url="postgresql+asyncpg://db.example.test/sq"), tmp_path / "backups"
        )
    with pytest.raises(backup.BackupError, match=r"holds no slothquant\.db"):
        backup.restore_backup(app_settings(tmp_path / "fresh"), tmp_path / "nothing")
    assert backup.main(["create", str(tmp_path / "backups"), "--data-dir", str(tmp_path / "empty")]) == 1
    assert "error: no database" in capsys.readouterr().err

    monkeypatch.setenv("SQ_DATABASE_URL", "mysql://sq:hush-hush@db.example.test/quant")
    assert backup.main(["create", str(tmp_path / "backups")]) == 1
    message = capsys.readouterr().err
    assert message.startswith("error: SQ_DATABASE_URL: only SQLite and PostgreSQL") and "hush" not in message


async def test_restore_refuses_while_a_production_server_holds_the_data_directory(
    backup: ModuleType, tmp_path: Path
) -> None:
    source = app_settings(tmp_path / "source")
    application = create_app(source)
    async with application.router.lifespan_context(application):
        written = backup.create_backup(source, tmp_path / "backups")

    target = app_settings(
        tmp_path / "target",
        env="prod",
        secret_key=Fernet.generate_key().decode("ascii"),
        public_url="https://quant.example.test",
        registration_mode="closed",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'elsewhere' / 'slothquant.db').as_posix()}",
    )
    (tmp_path / "elsewhere").mkdir()
    running = create_app(target)
    async with running.router.lifespan_context(running):
        (tmp_path / "elsewhere" / "slothquant.db").rename(tmp_path / "elsewhere" / "moved.db")
        with pytest.raises(backup.BackupError, match="stop it first"):
            backup.restore_backup(target, written)


# --- password reset -----------------------------------------------------------------------------------


async def run_script(name: str, *arguments: str, data_dir: Path, **environment: str) -> tuple[int, str, str]:
    """A script as an operator runs it: another process than the server."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        f"scripts/{name}.py",
        *arguments,
        cwd=BACKEND_DIR,
        env={"PATH": os.environ["PATH"], "SQ_ENV": "test", "SQ_DATA_DIR": str(data_dir), **environment},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await process.communicate()
    return process.returncode or 0, output.decode(), errors.decode()


async def test_the_backup_command_creates_directories_for_their_owner_only(tmp_path: Path) -> None:
    live = tmp_path / "live"
    live.mkdir()
    with contextlib.closing(sqlite3.connect(live / "slothquant.db")) as database:
        database.execute("CREATE TABLE anything (id)")
    previous = os.umask(0)  # as `docker compose exec` starts a program
    try:
        status, output, errors = await run_script("backup", "create", str(tmp_path / "new" / "backups"), data_dir=live)
        assert status == 0, errors
        written = next((tmp_path / "new" / "backups").iterdir())
        assert str(written) in output
        fresh = tmp_path / "fresh" / "data"
        status, output, errors = await run_script("backup", "restore", str(written), data_dir=fresh)
        assert status == 0, errors
    finally:
        os.umask(previous)
    for path in (written.parent.parent, written.parent, written, fresh.parent, fresh):
        assert path.stat().st_mode & 0o777 == 0o700, path
    for path in (written / "slothquant.db", fresh / "slothquant.db"):
        assert path.stat().st_mode & 0o777 == 0o600, path


async def test_password_reset_from_the_command_line_reaches_the_running_server(tmp_path: Path) -> None:
    application = create_app(app_settings(tmp_path))
    async with application.router.lifespan_context(application):
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:

            async def sign_in(password: str) -> httpx2.Response:
                return await client.post("/api/v1/auth/login", json={"username": "root", "password": password})

            await register(application, "root")
            assert (await sign_in("a-long-password-1")).status_code == 200
            assert (await client.get("/api/v1/accounts")).status_code == 200

            status, output, errors = await run_script("reset_password", "Root", data_dir=tmp_path)
            assert status == 0, errors
            password = output.removesuffix("\n")
            assert re.fullmatch(r"[a-z2-9]{5}(-[a-z2-9]{5}){3}", password)  # nothing else on standard output
            assert password not in errors and "ended 2 sessions and 0 API tokens" in errors

            assert (await client.get("/api/v1/accounts")).status_code == 401
            assert (await sign_in("a-long-password-1")).status_code == 401
            assert (await sign_in(password)).json()["user"]["must_change_password"] is True

            status, output, errors = await run_script("reset_password", "nobody", data_dir=tmp_path)
            assert (status, output) == (1, "") and errors == "error: there is no user named 'nobody'\n"


async def test_password_reset_needs_the_servers_database(tmp_path: Path) -> None:
    status, output, errors = await run_script("reset_password", "root", data_dir=tmp_path)
    assert (status, output) == (1, "") and "no database at" in errors
    assert os.listdir(tmp_path) == []

    with sqlite3.connect(tmp_path / "slothquant.db") as connection:
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32))")
        connection.execute("INSERT INTO alembic_version VALUES ('0002')")
    status, output, errors = await run_script("reset_password", "root", data_dir=tmp_path)
    assert (status, output) == (1, "") and "belongs to another version" in errors


# --- change of the master key -------------------------------------------------------------------------


async def reencrypt(data_dir: Path, *keys: str) -> tuple[int, str, str]:
    return await run_script("reencrypt_secrets", data_dir=data_dir, SQ_SECRET_KEY=",".join(keys))


async def test_stored_secrets_move_to_the_new_master_key_beside_the_running_server(tmp_path: Path) -> None:
    old, new, lost = (Fernet.generate_key().decode("ascii") for _ in range(3))
    model_keys = [f"key-of-a-model-provider-{number}" for number in range(3)]

    def sealed(key: str, number: int) -> str:
        return seal_key(SecretBox([key]), model_keys[number], user_id=1, provider_id=number + 1, base_url=BASE_URL)

    def opened(key: str) -> list[str]:
        with sqlite3.connect(tmp_path / "slothquant.db") as connection:
            rows = connection.execute("SELECT id, api_key_enc FROM llm_providers WHERE api_key_enc != '' ORDER BY id")
            box = SecretBox([key])
            return [open_key(box, text, user_id=1, provider_id=id_, base_url=BASE_URL) for id_, text in rows]

    application = create_app(app_settings(tmp_path, secret_key=f"{new},{old}"))
    async with application.router.lifespan_context(application):
        await register(application, "alice")
        async with application.state.context.db.write_session() as session:
            for number in range(3):
                secret = sealed(new if number == 1 else old, number)  # one was stored after the change
                session.add(LLMProvider(user_id=1, name=str(number), protocol="openai", base_url=BASE_URL))
                await session.flush()
                await session.execute(
                    update(LLMProvider).where(LLMProvider.id == number + 1).values(api_key_enc=secret)
                )
            session.add(LLMProvider(user_id=1, name="no key", protocol="openai", base_url=BASE_URL))

        assert await reencrypt(tmp_path, new, old) == (0, "encrypted again: 2, already under the newest key: 1\n", "")
        assert opened(new) == model_keys
        assert await reencrypt(tmp_path, new, old) == (0, "encrypted again: 0, already under the newest key: 3\n", "")

        # Without the key a secret was encrypted with, everything stays as it is and the status says so.
        status, output, errors = await reencrypt(tmp_path, lost)
        assert (status, output) == (1, "encrypted again: 0, already under the newest key: 0\n")
        assert errors.startswith("error: 3 stored secrets cannot be opened with any of the 1 configured keys")
        assert opened(new) == model_keys


async def test_the_change_of_the_master_key_goes_on_after_an_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = (Fernet.generate_key().decode("ascii") for _ in range(2))
    settings = app_settings(tmp_path)
    database = make_database(settings)
    try:
        await upgrade_database(database)
        async with database.write_session() as session:
            session.add_all(
                LLMProvider(
                    name=str(n), protocol="openai", base_url=BASE_URL, api_key_enc=SecretBox([old]).encrypt(str(n))
                )
                for n in range(5)
            )
        box = SecretBox([new, old])
        original, calls = box.reencrypt, 0

        def stops(ciphertext: str) -> str | None:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise KeyboardInterrupt
            return original(ciphertext)

        monkeypatch.setattr(box, "reencrypt", stops)
        with pytest.raises(KeyboardInterrupt):
            await reencrypt_secrets(database, box)
        monkeypatch.undo()
        assert await reencrypt_secrets(database, box) == KeyChange(changed=3, unchanged=2, unreadable=0)
        async with database.read_session() as session:
            stored = (await session.scalars(select(LLMProvider.api_key_enc).order_by(LLMProvider.id))).all()
        assert [SecretBox([new]).decrypt(text) for text in stored] == ["0", "1", "2", "3", "4"]
    finally:
        await database.dispose()


async def test_the_change_of_the_master_key_never_quotes_what_was_configured(tmp_path: Path) -> None:
    database = make_database(app_settings(tmp_path))
    await upgrade_database(database)
    await database.dispose()
    for configured in ("not-a-key-but-a-password", ""):
        status, output, errors = await reencrypt(tmp_path, configured)
        assert (status, output) == (1, "")
        assert errors == "error: SQ_SECRET_KEY is missing or holds something that is not a key\n"
    assert not (tmp_path / "secret.key").exists()
    status, output, errors = await reencrypt(tmp_path / "elsewhere", Fernet.generate_key().decode("ascii"))
    assert (status, output) == (1, "") and "no database at" in errors


def test_the_change_of_the_master_key_covers_every_encrypted_column() -> None:
    encrypted = {
        f"{t.name}.{c.name}" for t in Base.metadata.sorted_tables for c in t.columns if c.name.endswith("_enc")
    }
    assert encrypted == {"llm_providers.api_key_enc"}  # reencrypt_secrets has to know each of them


def test_the_image_holds_the_scripts_the_guides_name() -> None:
    dockerfile = (REPOSITORY_DIR / "Dockerfile").read_text(encoding="utf-8")
    ignored = (REPOSITORY_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for path in (*(f"backend/scripts/{n}.py" for n in ("backup", "reset_password", "reencrypt_secrets")),
                 "THIRD_PARTY_NOTICES.md"):  # fmt: skip
        assert path in dockerfile and f"!{path}" in ignored and (REPOSITORY_DIR / path).is_file()
