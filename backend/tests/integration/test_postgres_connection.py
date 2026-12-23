"""What becomes of the application when its PostgreSQL server restarts, falls silent, refuses it or is taken by another
process. Needs a server in ``TEST_POSTGRES_URL`` (see ``conftest``); the connections go through a link that can be cut."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from app.api.migrations import upgrade_database
from app.core.config import ConfigurationError, Settings
from app.db import postgres
from app.db.models import AuditLog
from app.db.postgres import SERVER_LOCK, DatabaseUnavailable
from app.db.session import Database
from app.main import create_app
from tests.conftest import POSTGRES_URL, _on_postgres, _postgres_database

pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="needs a PostgreSQL server in TEST_POSTGRES_URL")

#: Long enough for a busy machine; nothing waits for it to pass.
LIMIT = 30.0


class Link:
    """A TCP connection to the server that the test can cut, or let fall silent."""

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._pairs: list[tuple[asyncio.StreamWriter, asyncio.StreamWriter]] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._flows = asyncio.Event()
        self._flows.set()
        self.port = 0
        self.opened = 0

    async def open(self) -> None:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def cut(self) -> None:
        """The server is gone: open connections end, new ones are refused."""
        assert self._server is not None
        self._server.close()
        for pair in self._pairs:
            for writer in pair:
                writer.transport.abort()
        self._pairs.clear()

    def fall_silent(self) -> None:
        self._flows.clear()

    def speak(self) -> None:
        self._flows.set()

    async def close(self) -> None:
        self.speak()
        await self.cut()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.opened += 1
        upstream_reader, upstream_writer = await asyncio.open_connection(*self._target)
        self._pairs.append((writer, upstream_writer))
        for source, target in ((reader, upstream_writer), (upstream_reader, writer)):
            task = asyncio.create_task(self._pump(source, target))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _pump(self, source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await source.read(65536):
                await self._flows.wait()
                target.write(data)
                await target.drain()
        target.close()


@pytest.fixture
async def link(database_url: str) -> AsyncIterator[Link]:
    address = make_url(database_url)
    opened = Link(address.host or "127.0.0.1", address.port or 5432)
    await opened.open()
    yield opened
    await opened.close()


def through(link: Link, database_url: str) -> str:
    return make_url(database_url).set(host="127.0.0.1", port=link.port).render_as_string(hide_password=False)


@pytest.fixture
async def linked(link: Link, database_url: str) -> AsyncIterator[Database]:
    database = Database(through(link, database_url))
    yield database
    link.speak()
    await database.dispose()


async def record(database: Database, action: str) -> None:
    async with database.write_session() as session:
        session.add(AuditLog(action=action))


async def recorded(database: Database) -> list[str]:
    async with database.read_session() as session:
        return list(await session.scalars(select(AuditLog.action).order_by(AuditLog.id)))


# --- the server is away ---------------------------------------------------------------------------------------


async def test_a_short_absence_is_bridged(linked: Database, link: Link, caplog: pytest.LogCaptureFixture) -> None:
    await record(linked, "before")
    await asyncio.gather(*(recorded(linked) for _ in range(5)))  # connections of both pools are open and idle
    for number in range(3):
        await link.cut()
        waiting = [asyncio.create_task(record(linked, f"during {number}")), asyncio.create_task(recorded(linked))]
        await asyncio.sleep(0.3)
        assert not any(task.done() for task in waiting)
        await link.open()
        await asyncio.wait_for(asyncio.gather(*waiting), LIMIT)
    assert await recorded(linked) == ["before", "during 0", "during 1", "during 2"]
    messages = [entry.getMessage() for entry in caplog.records if entry.name == "app.db.postgres"]
    assert "cannot be used" in messages[0] and "is back after" in messages[-1]


async def test_a_long_absence_is_said_at_once_and_ends_by_itself(
    linked: Database, link: Link, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres, "PATIENCE_SECONDS", 0.5)
    await record(linked, "before")
    assert await linked.answers(LIMIT)
    await link.cut()
    with pytest.raises(DatabaseUnavailable, match="cannot be used"):
        await record(linked, "during")
    # Whoever comes later does not wait again: the patience belongs to the absence.
    started = asyncio.get_running_loop().time()
    for _ in range(5):
        with pytest.raises(DatabaseUnavailable):
            await record(linked, "during")
    assert asyncio.get_running_loop().time() - started < 0.5
    assert not await linked.answers(LIMIT)
    await link.open()
    await record(linked, "after")
    assert await recorded(linked) == ["before", "after"] and await linked.answers(LIMIT)


async def test_a_transaction_in_flight_ends_with_the_connection(linked: Database, link: Link) -> None:
    for sessions in (linked.write_session, linked.read_session):
        with pytest.raises(DatabaseUnavailable, match="lost"):
            async with sessions() as session:
                await session.execute(text("SELECT 1"))
                await link.cut()
                await link.open()
                await session.execute(text("SELECT 1"))
        await record(linked, "goes on")
    assert await recorded(linked) == ["goes on", "goes on"]


async def test_a_server_that_ends_its_connections_is_not_an_internal_error(linked: Database, database_url: str) -> None:
    """The announcement of the end reaches the driver at any moment, also in the middle of its own work."""
    name = make_url(database_url).database
    await record(linked, "first")
    await recorded(linked)
    end = asyncio.Event()

    async def ends() -> None:
        while not end.is_set():
            await _on_postgres(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{name}'")
            await asyncio.sleep(0.01)

    async def works(number: int) -> None:
        for _ in range(25):
            with contextlib.suppress(DatabaseUnavailable):  # any other error fails the test
                await (record(linked, "x") if number % 2 else recorded(linked))

    ending = asyncio.create_task(ends())
    try:
        await asyncio.wait_for(asyncio.gather(*(works(number) for number in range(6))), LIMIT)
    finally:
        end.set()
        await ending
    await record(linked, "last")
    assert (await recorded(linked))[-1] == "last"


async def test_a_server_that_falls_silent_holds_nobody_for_ever(
    linked: Database, link: Link, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("PATIENCE_SECONDS", "_CONNECT_SECONDS", "_CHECK_SECONDS", "STATEMENT_SECONDS"):
        monkeypatch.setattr(postgres, name, 0.5)
    await record(linked, "before")
    async with linked.read_session() as session:
        await session.execute(text("SELECT 1"))
        link.fall_silent()
        assert not await linked.answers(0.2)
        with pytest.raises(DatabaseUnavailable, match="no answer in time"):  # in the middle of a unit of work
            await asyncio.wait_for(session.execute(text("SELECT 1")), LIMIT)
    with pytest.raises(DatabaseUnavailable):  # with a connection that was idle
        await asyncio.wait_for(record(linked, "during"), LIMIT)
    link.speak()
    await record(linked, "after")
    assert await recorded(linked) == ["before", "after"]


async def test_a_statement_that_takes_too_long_is_given_up(
    linked: Database, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres, "STATEMENT_SECONDS", 0.3)
    with pytest.raises(DatabaseUnavailable, match="no answer in time"):
        async with linked.write_session() as session:
            session.add(AuditLog(action="undone"))
            await session.execute(text("SELECT pg_sleep(20)"))
    await record(linked, "after")
    assert await recorded(linked) == ["after"]
    assert await states(database_url) == {"idle"}


# --- cancelled requests ---------------------------------------------------------------------------------------


async def states(database_url: str) -> set[str]:
    """The states of the connections to the database, once nothing works in them any more."""
    observer = Database(database_url)
    others = text(
        "SELECT DISTINCT state FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
    )
    try:
        async with asyncio.timeout(LIMIT):
            while True:
                async with observer.read_session() as session:
                    found = set(await session.scalars(others))
                if found <= {"idle"}:
                    return found
                await asyncio.sleep(0.05)
    finally:
        await observer.dispose()


async def test_cancelled_requests_leave_whole_transactions_and_usable_connections(
    linked: Database, database_url: str
) -> None:
    dice = random.Random(7)

    async def pair(number: int) -> None:
        async with linked.write_session() as session:
            session.add(AuditLog(action=f"{number}"))
            await session.flush()
            session.add(AuditLog(action=f"{number}"))

    async def cancelled(number: int) -> None:
        task = asyncio.create_task(pair(number) if number % 3 else recorded(linked))
        await asyncio.sleep(dice.random() * 0.03)
        for _ in range(1 + number % 2):  # a browser that goes away, and a time limit on top of it
            task.cancel()
            await asyncio.sleep(0)
        with contextlib.suppress(asyncio.CancelledError):
            await task

    for _ in range(12):
        await asyncio.wait_for(asyncio.gather(*(cancelled(number) for number in range(10))), LIMIT)
        await asyncio.wait_for(record(linked, "usable"), LIMIT)
    assert await states(database_url) <= {"idle"}
    async with linked.read_session() as session:
        torn = select(AuditLog.action).where(AuditLog.action != "usable").group_by(AuditLog.action)
        assert list(await session.scalars(torn.having(func.count() % 2 == 1))) == []


# --- the lock of the server -----------------------------------------------------------------------------------


async def end_writer(database: Database) -> None:
    """The connection that holds the lock is lost, as the server sees it."""
    async with database.read_session() as session:
        await session.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype = 'advisory' AND granted AND database = "
                "(SELECT oid FROM pg_database WHERE datname = current_database())"  # not those of other tests
            )
        )


async def test_a_lost_lock_is_taken_again_or_nothing_is_written(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres, "LOCK_PATIENCE_SECONDS", 0.3)
    first, second = Database(database_url, exclusive=True), Database(database_url, exclusive=True)
    try:
        await first.claim()
        with pytest.raises(DatabaseUnavailable, match="another server process already works on the database"):
            await second.claim()

        await end_writer(first)
        await record(first, "first")  # took it again
        with pytest.raises(DatabaseUnavailable, match="another server process"):
            await second.claim()

        await end_writer(first)
        await second.claim()  # was faster
        with pytest.raises(DatabaseUnavailable, match="another server process"):
            await record(first, "nobody may write beside the second")
        assert not await first.answers(LIMIT) and await second.answers(LIMIT)
        await record(second, "second")

        await second.dispose()
        await record(first, "first again")
        assert await first.answers(LIMIT)
        assert await recorded(first) == ["first", "second", "first again"]
    finally:
        await first.dispose()
        await second.dispose()


async def test_the_server_learns_soon_that_the_machine_of_the_lock_has_gone(database_url: str) -> None:
    """Otherwise the lock of a machine without power keeps its successor out for two hours."""
    database = Database(database_url, exclusive=True)
    async with database.write_session() as session:
        idle = int(str(await session.scalar(text("SHOW tcp_keepalives_idle"))).removesuffix("s"))
        interval = int(str(await session.scalar(text("SHOW tcp_keepalives_interval"))).removesuffix("s"))
        count = int(str(await session.scalar(text("SHOW tcp_keepalives_count"))))
        assert await session.scalar(text(f"SELECT objid FROM pg_locks WHERE objid = {SERVER_LOCK % 2**32}"))
    assert 0 < idle + interval * count <= 60
    await database.dispose()


# --- a database that cannot be used ---------------------------------------------------------------------------


def production(tmp_path: Path, url: str) -> Settings:
    return Settings(
        _env_file=None,
        env="prod",
        data_dir=tmp_path / "data",
        database_url=url,
        secret_key=Fernet.generate_key().decode("ascii"),
        public_url="https://quant.example.test",
        registration_mode="closed",
        market_data_mode="synthetic",
        market_poller_enabled=False,
        scheduler_enabled=False,
    )


async def refusal(settings: Settings) -> str:
    application = create_app(settings)
    with pytest.raises(ConfigurationError) as refused:
        async with application.router.lifespan_context(application):
            pytest.fail("the server started")
    return str(refused.value)


async def test_a_refused_start_says_why_and_keeps_the_password_to_itself(
    tmp_path: Path, database_url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncpg

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(postgres, "PATIENCE_SECONDS", 0.3)
    secret = "s3cret-Pa55"
    address = make_url(database_url).set(password=secret)

    def written(**parts: Any) -> str:
        return address.set(**parts).render_as_string(hide_password=False)

    messages = [
        await refusal(production(tmp_path, written(database="missing_database"))),
        await refusal(production(tmp_path, written(host="127.0.0.1", port=1))),
        await refusal(production(tmp_path, written(host="no-such-host.invalid"))),
        await refusal(production(tmp_path, written(query={"sslmode": "verify-full", "sslrootcert": "/no/ca.pem"}))),
    ]
    wanted = ['"missing_database" does not exist', "Connect", "no-such-host.invalid", "sslrootcert"]
    for message, part in zip(messages, wanted, strict=True):
        assert part.lower() in message.lower() and "cannot be used" in message

    async def refuses(*_args: Any, **_options: Any) -> None:
        raise asyncpg.InvalidPasswordError('password authentication failed for user "sloth"')

    with monkeypatch.context() as patch:  # undone before the database of this test is dropped
        patch.setattr(asyncpg, "connect", refuses)
        patch.setattr(postgres, "PATIENCE_SECONDS", 3600)  # waiting does not make a password right
        messages.append(await refusal(production(tmp_path, written())))
    assert 'password authentication failed for user "sloth"' in messages[-1]
    assert secret not in "".join(messages) + caplog.text


async def test_a_database_with_another_encoding_is_refused(tmp_path: Path, database_url: str) -> None:
    name = f"{make_url(database_url).database}_latin"
    await _on_postgres(f"CREATE DATABASE {name} ENCODING 'LATIN1' LOCALE_PROVIDER libc LOCALE 'C' TEMPLATE template0")
    try:
        assert "encoding LATIN1" in await refusal(production(tmp_path, _postgres_database(name)))
    finally:
        await _on_postgres(f"DROP DATABASE {name} WITH (FORCE)")


async def test_a_user_who_may_not_create_tables_is_named(tmp_path: Path, database_url: str) -> None:
    name = f"{make_url(database_url).database}_poor"
    await _on_postgres(f"CREATE DATABASE {name}")
    await _on_postgres(f"CREATE ROLE {name} LOGIN PASSWORD 'poor'")
    try:
        url = make_url(_postgres_database(name)).set(username=name, password="poor")
        message = await refusal(production(tmp_path, url.render_as_string(hide_password=False)))
        assert "may not create tables" in message and "owner of the database" in message
    finally:
        await _on_postgres(f"DROP DATABASE {name} WITH (FORCE)")
        await _on_postgres(f"DROP ROLE {name}")


async def test_a_migration_may_take_longer_than_a_statement(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time limit is for requests; a large table takes the time it needs."""
    database = Database(database_url)
    await upgrade_database(database, "head")
    monkeypatch.setattr("app.api.migrations.command.upgrade", lambda config, _revision: slow(config))

    def slow(config: Any) -> None:
        config.attributes["connection"].execute(text("SELECT pg_sleep(1)"))

    monkeypatch.setattr(postgres, "STATEMENT_SECONDS", 0.3)
    monkeypatch.setattr("app.api.migrations.head_revision", lambda: "another")
    assert await upgrade_database(database, "head")
    await database.dispose()
