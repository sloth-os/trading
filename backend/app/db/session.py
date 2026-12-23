"""Engine and session management.

SQLite (default)
    Two engines over the same file. The *write* engine has a single pooled connection and starts every
    transaction with ``BEGIN IMMEDIATE``: write transactions are serialized inside the process, so they
    never fail with "database is locked", and a transaction that reads before writing can never be
    invalidated by another writer. The *read* engine uses ordinary deferred transactions on WAL
    snapshots and never blocks behind the writer.

PostgreSQL
    One engine; ``write_session`` and ``read_session`` are the same thing.

Rule for callers: a write transaction must be short and must not await network or LLM calls.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.db import sqlite


def _configure_sqlite(engine: AsyncEngine, *, immediate: bool) -> None:
    begin_sql = "BEGIN IMMEDIATE" if immediate else "BEGIN"

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        # Take transaction control away from the driver (see SQLAlchemy "sqlite_transactions").
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Any) -> None:
        conn.exec_driver_sql(begin_sql)


def _reject_unrepresentable_numbers(engine: AsyncEngine) -> None:
    """A number beyond 64 bits (an id or a cursor from a request) is the caller's mistake: answer 422, not 500."""

    @event.listens_for(engine.sync_engine, "handle_error")
    def _on_error(context: ExceptionContext) -> None:
        cause: BaseException | None = context.original_exception
        while cause is not None:  # asyncpg wraps the overflow in an error of its own
            if isinstance(cause, OverflowError):
                raise ValidationFailed("A number in the request is out of range.", code="number_out_of_range")
            cause = cause.__cause__


def _json_document(value: Any) -> str:
    """The text of a JSON column. Model output may contain half a surrogate pair, which no response could carry
    afterwards: it becomes U+FFFD, and halves that arrived separately but in order become their character."""
    text = json.dumps(value)
    if "\\ud" not in text:
        return text
    raw = json.dumps(value, ensure_ascii=False)
    return raw.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


class Database:
    """Owns the engines and hands out sessions."""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        self.url = url
        self.is_sqlite = make_url(url).get_backend_name() == "sqlite"
        # Errors are logged with their message: without this it quotes the row, e.g. hashes and private texts.
        options: dict[str, Any] = {"echo": echo, "hide_parameters": True, "json_serializer": _json_document}
        if self.is_sqlite:
            database = make_url(url).database
            if database in (None, "", ":memory:"):
                raise ValueError("SQLite needs a file path (in-memory databases are not supported)")
            options["connect_args"] = {"async_creator_fn": sqlite.connect}
            self.write_engine = create_async_engine(url, **options, pool_size=1, max_overflow=0, pool_timeout=60)
            self.read_engine = create_async_engine(url, **options, pool_size=16, max_overflow=0, pool_timeout=60)
            _configure_sqlite(self.write_engine, immediate=True)
            _configure_sqlite(self.read_engine, immediate=False)
        else:
            self.write_engine = create_async_engine(url, **options, pool_size=10, max_overflow=20, pool_pre_ping=True)
            self.read_engine = self.write_engine
        for engine in {self.write_engine, self.read_engine}:
            _reject_unrepresentable_numbers(engine)
        self._write_factory = async_sessionmaker(self.write_engine, expire_on_commit=False, autoflush=False)
        self._read_factory = async_sessionmaker(self.read_engine, expire_on_commit=False, autoflush=False)

    @contextlib.asynccontextmanager
    async def write_session(self) -> AsyncIterator[AsyncSession]:
        """A transaction that commits on normal exit and rolls back on error."""
        async with self._write_factory() as session, session.begin():
            yield session

    @contextlib.asynccontextmanager
    async def read_session(self) -> AsyncIterator[AsyncSession]:
        """A read-only unit of work (changes are never committed).

        Rows loaded here stay usable after the block: they are detached before the rollback, which
        would otherwise expire them.
        """
        async with self._read_factory() as session:
            try:
                yield session
            finally:
                session.expunge_all()
                await session.rollback()

    async def dispose(self) -> None:
        await self.write_engine.dispose()
        if self.read_engine is not self.write_engine:
            await self.read_engine.dispose()


def _create_private_file(path: Path) -> None:
    """An empty file only its owner can read, which SQLite takes for a new database; its journal files copy the
    mode. SQLite alone would let the umask decide, usually "readable by everyone on the machine"."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileExistsError):
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def make_database(settings: Settings) -> Database:
    url = settings.resolved_database_url
    if settings.is_sqlite:
        path = make_url(url).database
        if path and path != ":memory:" and not path.startswith("file:"):
            _create_private_file(Path(path))
    return Database(url)
