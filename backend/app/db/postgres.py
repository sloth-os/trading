"""Connections to a PostgreSQL server, which may restart, move or fall silent while the application runs.

:class:`Connector` opens the connections of one pool. It bridges a short absence of the server: a connection that is
asked for meanwhile waits until the server is back, at most :data:`PATIENCE_SECONDS` from the beginning of the absence.
Whatever goes wrong with a connection ends in a :class:`DatabaseUnavailable`, never in an answer that takes for ever.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.exc import InvalidatePoolError
from sqlalchemy.ext.asyncio import AsyncEngine

if TYPE_CHECKING:
    from asyncpg import Connection

__all__ = ["SERVER_LOCK", "Connector", "DatabaseUnavailable", "watch_connections"]

log = logging.getLogger(__name__)

#: How long the server may be away before those who need it are told so.
PATIENCE_SECONDS: Final = 30.0
#: How long the server that ran before may take to give the database free.
LOCK_PATIENCE_SECONDS: Final = 10.0
_PAUSE_SECONDS: Final = 0.25
#: How long opening a connection may take, and the check of one that has been idle.
_CONNECT_SECONDS: Final = 10.0
_CHECK_SECONDS: Final = 5.0
#: No statement of the application takes this long on a server that works.
STATEMENT_SECONDS: Final = 60.0
#: The key of the advisory lock that a server in production holds: any number of our own.
SERVER_LOCK: Final = 7_301_522_640
#: The server learns within a minute that a machine has gone, and with it the holder of the lock. The packets also keep
#: an idle connection alive in the networks of hosting services.
_KEEPALIVE: Final = {"tcp_keepalives_idle": "30", "tcp_keepalives_interval": "10", "tcp_keepalives_count": "3"}


class DatabaseUnavailable(Exception):
    """The database cannot be used at the moment, or the connection was lost before it confirmed what was done.

    Not an ``AppError``: those are refusals, which must not be mistaken for this. The message is for the operator.
    """


def _reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "no answer in time"
    if isinstance(exc, FileNotFoundError):  # the driver does not say which
        return "a file that the address names does not exist (sslrootcert, sslcert or sslkey)"
    return str(exc) or type(exc).__name__


def _passes(exc: Exception) -> bool:
    """Whether waiting may help: not when the server refuses the user, the password or the name of the database."""
    from asyncpg import InterfaceError, InvalidPasswordError, PostgresError

    if isinstance(exc, PostgresError):
        # 53: too many connections; 57P: shutting down, starting, crashed; 08: connection lost while opening it
        return not isinstance(exc, InvalidPasswordError) and (exc.sqlstate or "")[:2] in ("53", "57", "08")
    return isinstance(exc, OSError) and not isinstance(exc, InterfaceError | FileNotFoundError)


class Connector:
    """The ``async_creator_fn`` of an engine. With ``lock`` its connections hold the lock of the server: of all
    processes that work on the database only the one with the lock can write, also after a connection was lost."""

    def __init__(self, *, lock: int | None = None) -> None:
        self._lock = lock
        self._away_since: float | None = None
        #: Another server process holds the lock.
        self.displaced = False
        #: Set when the application ends: nobody waits for the server any more.
        self.closing = False

    async def __call__(self, *args: Any, **options: Any) -> Connection:
        place = f"the database {options.get('database', '')!r} on {options.get('host') or 'this machine'}"
        if options.get("port"):
            place += f":{options['port']}"
        while True:
            try:
                connection = await self._open(*args, **options)
            except DatabaseUnavailable:
                raise
            except Exception as exc:
                reason = f"{place} cannot be used: {_reason(exc)}"
                if self._away_since is None:
                    self._away_since = time.monotonic()
                    log.warning("%s", reason)
                waited = time.monotonic() - self._away_since
                if self.closing or not _passes(exc) or waited >= PATIENCE_SECONDS:
                    raise DatabaseUnavailable(reason) from None
                await asyncio.sleep(_PAUSE_SECONDS)
            else:
                if self._away_since is not None:
                    log.warning("%s is back after %.0f seconds", place, time.monotonic() - self._away_since)
                    self._away_since = None
                return connection

    async def _open(self, *args: Any, **options: Any) -> Connection:
        import asyncpg

        connection: Connection = await asyncpg.connect(
            *args, **options, timeout=_CONNECT_SECONDS, command_timeout=STATEMENT_SECONDS, server_settings=_KEEPALIVE
        )
        try:
            encoding = connection.get_settings().server_encoding
            if encoding != "UTF8":
                raise DatabaseUnavailable(
                    f"the database {options.get('database', '')!r} has the encoding {encoding}, which cannot store every "
                    "text: create it with ENCODING 'UTF8'"
                )
            if self._lock is not None:
                await self._take(self._lock, connection)
        except BaseException:
            connection.terminate()
            raise
        return connection

    async def _take(self, lock: int, connection: Connection) -> None:
        """The process that held the lock before may be this one, whose lost connection the server still has to notice."""
        until = time.monotonic() + LOCK_PATIENCE_SECONDS
        while not await connection.fetchval("SELECT pg_try_advisory_lock($1)", lock):
            if self.closing or time.monotonic() >= until:
                self.displaced = True
                raise DatabaseUnavailable(
                    "another server process already works on the database: run exactly one process (one worker, one "
                    "replica) per database"
                )
            await asyncio.sleep(_PAUSE_SECONDS)
        self.displaced = False


def _lost(context: ExceptionContext) -> bool:
    from asyncpg import InternalClientError  # the driver was told of the end in the middle of its own work

    if isinstance(context.original_exception, asyncio.CancelledError):
        return False
    if context.is_disconnect:
        return True
    cause: BaseException | None = context.original_exception
    while cause is not None:
        if isinstance(cause, OSError | InternalClientError) or str(getattr(cause, "sqlstate", None) or "").startswith(
            ("57P", "08")
        ):
            return True
        cause = cause.__cause__
    return False


def _telling_loss(prepare: Callable[[Any], Awaitable[None]]) -> Callable[[Any], Awaitable[None]]:
    async def call(connection: Any) -> None:
        try:
            await prepare(connection)
        except Exception as exc:
            raise DatabaseUnavailable(f"the connection to the database was lost: {_reason(exc)}") from None

    return call


def watch_connections(engine: AsyncEngine) -> None:
    """Replace a connection that was lost while it was idle, and tell the loss of one in use from other errors."""
    # What SQLAlchemy does with a new connection is outside its own handling of errors.
    dialect: Any = engine.sync_engine.dialect
    for name in ("setup_asyncpg_json_codec", "setup_asyncpg_jsonb_codec"):
        setattr(dialect, name, _telling_loss(getattr(dialect, name)))

    @event.listens_for(engine.sync_engine, "checkout")
    def _on_checkout(dbapi_connection: Any, record: Any, _proxy: Any) -> None:
        if "used" not in record.info:  # just opened: the pool clears this with every new connection
            record.info["used"] = True
            return
        try:
            dbapi_connection.run_async(lambda connection: connection.fetchrow(";", timeout=_CHECK_SECONDS))
        except Exception as exc:  # whatever is wrong with it, a new one is the answer
            raise InvalidatePoolError() from exc

    @event.listens_for(engine.sync_engine, "handle_error")
    def _on_error(context: ExceptionContext) -> None:
        if _lost(context):
            context.is_disconnect = True  # the connection is given up, also after a statement that took too long
            raise DatabaseUnavailable(
                f"the connection to the database was lost: {_reason(context.original_exception)}"
            ) from None
