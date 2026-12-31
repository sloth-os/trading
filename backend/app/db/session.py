"""Engine and session management.

SQLite (default)
    Two engines over the same file. The *write* engine has a single pooled connection and starts every
    transaction with ``BEGIN IMMEDIATE``: write transactions are serialized inside the process, so they
    never fail with "database is locked", and a transaction that reads before writing can never be
    invalidated by another writer. The *read* engine uses ordinary deferred transactions on WAL
    snapshots and never blocks behind the writer.

PostgreSQL
    The same two engines. One connection writes, so write transactions cannot overlap here either: nothing in
    the application has to prepare for it. A unit of work that reads sees one state of the data from its first
    statement to its last (``REPEATABLE READ``), like the snapshot of SQLite. The server may be away for a while
    (``app.db.postgres``): a unit of work then ends in a :class:`DatabaseUnavailable`.

Rule for callers: a write transaction must be short and must not await network or LLM calls, nor a lock: whoever
holds that may be waiting to write.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import event, text
from sqlalchemy.engine import ExceptionContext, make_url
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import ConfigurationError, Settings
from app.core.errors import ValidationFailed
from app.db import sqlite
from app.db.postgres import SERVER_LOCK, Connector, DatabaseUnavailable, watch_connections


def _lower(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else value


def _configure_sqlite(engine: AsyncEngine, *, immediate: bool) -> None:
    begin_sql = "BEGIN IMMEDIATE" if immediate else "BEGIN"

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        # Take transaction control away from the driver (see SQLAlchemy "sqlite_transactions").
        dbapi_connection.isolation_level = None
        # The built-in lower() knows the letters A to Z only: a search for "özil" would not find "Özil".
        dbapi_connection.create_function("lower", 1, _lower, deterministic=True)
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


def _translate_errors(engine: AsyncEngine) -> None:
    """A number beyond 64 bits (an id or a cursor from a request) is the caller's mistake: answer 422, not 500.
    The errors of PostgreSQL quote the row in their detail: it is dropped, because errors are logged."""

    @event.listens_for(engine.sync_engine, "handle_error")
    def _on_error(context: ExceptionContext) -> None:
        cause: BaseException | None = context.original_exception
        while cause is not None:  # asyncpg wraps the overflow in an error of its own
            if getattr(cause, "detail", None):
                cause.detail = None  # type: ignore[attr-defined]
            if isinstance(cause, OverflowError):
                raise ValidationFailed("A number in the request is out of range.", code="number_out_of_range")
            cause = cause.__cause__


#: The null character as ``json.dumps`` writes it; a backslash of the text itself is written as two.
_JSON_NULL = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")


def _json_document(value: Any) -> str:
    """The text of a JSON column. Model output may contain half a surrogate pair, which no response could carry
    afterwards: it becomes U+FFFD, and halves that arrived separately but in order become their character. So does
    the null character, which PostgreSQL does not store."""
    text = json.dumps(value)
    if "\\u0000" in text:
        text = _JSON_NULL.sub(r"\1\\ufffd", text)
    if "\\ud" in text:
        raw = json.dumps(json.loads(text), ensure_ascii=False)
        text = raw.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def _replace_null_characters(engine: AsyncEngine) -> None:
    """PostgreSQL does not store the null character, which a model or a news source may send: it becomes U+FFFD."""

    def clean(row: Sequence[Any]) -> tuple[Any, ...]:
        return tuple(value.replace("\0", "\ufffd") if isinstance(value, str) else value for value in row)

    @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
    def _on_execute(
        _conn: Any, _cursor: Any, statement: str, parameters: Any, _context: Any, _executemany: bool
    ) -> tuple[str, Any]:
        # A list holds one row per execution; many rows in one INSERT arrive as one long row.
        return statement, [clean(row) for row in parameters] if isinstance(parameters, list) else clean(parameters)


def make_engine(url: str, *, connector: Connector | None = None, **options: Any) -> AsyncEngine:
    """The PostgreSQL driver reads the parameters of the address itself: it knows those that hosting services give
    out (``sslmode``, ``sslrootcert``, ``application_name``), which SQLAlchemy cannot pass on."""
    address = make_url(url)
    if address.get_backend_name() == "postgresql":
        if find_spec("asyncpg") is None:
            raise ConfigurationError(
                "SQ_DATABASE_URL names a PostgreSQL database, whose driver is an optional part: `uv sync --extra postgres`"
            )
        arguments: dict[str, Any] = {} if connector is None else {"async_creator_fn": connector}
        if address.query:
            arguments["dsn"] = f"postgresql://?{urlencode(address.query, doseq=True)}"
            address = address.set(query={})
        options["connect_args"] = arguments
    return create_async_engine(address, **options)


#: The pause before something that has to be stored is tried again.
_REPEAT_SECONDS = 1.0


@contextlib.contextmanager
def _waiting_has_an_end() -> Iterator[None]:
    try:
        yield
    except PoolTimeout as exc:
        raise DatabaseUnavailable("the database is too slow: no connection became free in time") from exc


class Database:
    """Owns the engines and hands out sessions. ``exclusive``: on PostgreSQL the connection that writes holds the lock
    of the server, so no second one can work on the same database (:meth:`claim`)."""

    def __init__(self, url: str, *, echo: bool = False, exclusive: bool = False) -> None:
        self.url = url
        self.is_sqlite = make_url(url).get_backend_name() == "sqlite"
        # Errors are logged with their message: without this it quotes the row, e.g. hashes and private texts.
        options: dict[str, Any] = {"echo": echo, "hide_parameters": True, "json_serializer": _json_document}
        self._writer, self._reader = Connector(lock=SERVER_LOCK if exclusive else None), Connector()
        if self.is_sqlite:
            database = make_url(url).database
            if database in (None, "", ":memory:"):
                raise ValueError("SQLite needs a file path (in-memory databases are not supported)")
            options["connect_args"] = {"async_creator_fn": sqlite.connect}
            snapshot = {}
        else:
            snapshot = {"isolation_level": "REPEATABLE READ"}
        options |= {"max_overflow": 0, "pool_timeout": 60}
        self.write_engine = make_engine(url, connector=self._writer, **options, pool_size=1)
        self.read_engine = make_engine(url, connector=self._reader, **options, **snapshot, pool_size=16)
        if self.is_sqlite:
            _configure_sqlite(self.write_engine, immediate=True)
            _configure_sqlite(self.read_engine, immediate=False)
        for engine in (self.write_engine, self.read_engine):
            _translate_errors(engine)
            if not self.is_sqlite:
                watch_connections(engine)
                _replace_null_characters(engine)
        self._write_factory = async_sessionmaker(self.write_engine, expire_on_commit=False, autoflush=False)
        self._read_factory = async_sessionmaker(self.read_engine, expire_on_commit=False, autoflush=False)

    @contextlib.asynccontextmanager
    async def write_session(self) -> AsyncIterator[AsyncSession]:
        """A transaction that commits on normal exit and rolls back on error. It has begun when the block does: nobody
        else writes until its end, so what the block reads from memory or from a clock is later than all that is stored."""
        with _waiting_has_an_end():
            async with self._write_factory() as session, session.begin():
                await session.connection()
                yield session

    @contextlib.asynccontextmanager
    async def read_session(self) -> AsyncIterator[AsyncSession]:
        """A read-only unit of work (changes are never committed).

        Rows loaded here stay usable after the block: they are detached before the rollback, which
        would otherwise expire them.
        """
        with _waiting_has_an_end():
            async with self._read_factory() as session:
                try:
                    yield session
                finally:
                    session.expunge_all()
                    await session.rollback()

    async def persistently[T](self, work: Callable[[], Awaitable[T]]) -> T:
        """Repeat ``work`` until the database has taken it, however long it is away. For what must not be left undone,
        such as the end of a run; repeating it must do no harm, because a lost connection leaves open whether the
        transaction was carried out."""
        while True:
            try:
                return await work()
            except DatabaseUnavailable:
                task = asyncio.current_task()
                if self._writer.closing or (task is not None and task.cancelling()):
                    raise
                await asyncio.sleep(_REPEAT_SECONDS)

    async def claim(self) -> None:
        """Take the lock of the server, or raise :class:`DatabaseUnavailable`: another process has it."""
        async with self.write_engine.connect():
            pass

    async def answers(self, seconds: float) -> bool:
        """Whether the database answers within ``seconds`` and no other server has taken its lock."""

        async def ask() -> None:
            async with self.read_session() as session:
                await session.execute(text("SELECT 1"))

        asked = asyncio.create_task(ask())
        asked.add_done_callback(lambda task: task.cancelled() or task.exception())
        try:
            # The task is left alone afterwards: giving up a statement takes time as well.
            await asyncio.wait({asked}, timeout=seconds)
        finally:
            asked.cancel()
        return asked.done() and not asked.cancelled() and asked.exception() is None and not self._writer.displaced

    def stop_waiting(self) -> None:
        """The application ends: whoever waits for a database that is away gives up."""
        self._writer.closing = self._reader.closing = True

    async def dispose(self) -> None:
        await self.write_engine.dispose()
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
    return Database(url, exclusive=settings.env == "prod")
