"""The SQLite driver with one trip to the worker thread per statement.

``aiosqlite`` runs every call on the thread of its connection: for one ``SELECT`` that is to open a cursor, to
execute, to fetch and to close, four changes of thread that cost more processor time than the small queries of this
application themselves. :func:`connect` returns a connection whose cursors do all four at once.

``BEGIN`` and ``BEGIN IMMEDIATE`` travel with the first statement of the transaction. Nothing happens in between: the
first does nothing in SQLite until then, and the write lock that the second takes protects what is read after it.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Final

import aiosqlite

__all__ = ["connect"]

_BEGINNINGS: Final = ("BEGIN", "BEGIN IMMEDIATE")


class _Result:
    """What is left of a cursor after its statement."""

    __slots__ = ("description", "lastrowid", "rowcount", "rows")

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self.rows: deque[Any] = deque(cursor.fetchall() if cursor.description else ())
        self.description = cursor.description
        self.rowcount = cursor.rowcount
        self.lastrowid = cursor.lastrowid


class _Cursor:
    """The part of ``aiosqlite.Cursor`` that SQLAlchemy uses. The rows are here once a statement has run, and nothing
    of it stays open in the database."""

    def __init__(self, connection: _Connection) -> None:
        self._connection = connection
        self._result: _Result | None = None
        self.arraysize = 1

    async def __aenter__(self) -> _Cursor:
        return self

    async def execute(self, sql: str, parameters: Sequence[Any] = ()) -> _Cursor:
        if sql in _BEGINNINGS:
            self._connection.begin_with_next(sql)
            return self
        self._result = await self._connection.run(lambda cursor: cursor.execute(sql, parameters))
        return self

    async def executemany(self, sql: str, parameters: Iterable[Sequence[Any]]) -> _Cursor:
        self._result = await self._connection.run(lambda cursor: cursor.executemany(sql, parameters))
        return self

    @property
    def description(self) -> Any:
        return None if self._result is None else self._result.description

    @property
    def rowcount(self) -> int:
        return -1 if self._result is None else self._result.rowcount

    @property
    def lastrowid(self) -> int | None:
        return None if self._result is None else self._result.lastrowid

    async def fetchone(self) -> Any:
        return self._result.rows.popleft() if self._result is not None and self._result.rows else None

    async def fetchmany(self, size: int | None = None) -> list[Any]:
        rows = deque() if self._result is None else self._result.rows
        return [rows.popleft() for _ in range(min(len(rows), size or self.arraysize))]

    async def fetchall(self) -> Sequence[Any]:
        if self._result is None:
            return []
        rows, self._result.rows = self._result.rows, deque()
        return rows

    async def close(self) -> None:
        """Nothing to do: the statement was closed on the worker thread."""


class _Connection(aiosqlite.Connection):
    #: The beginning of a transaction that has not been sent yet.
    _begin_due: str | None = None

    def cursor(self) -> _Cursor:  # type: ignore[override]  # a cursor that needs no call to open
        return _Cursor(self)

    def begin_with_next(self, sql: str) -> None:
        self._begin_due = sql

    async def run(self, statement: Callable[[sqlite3.Cursor], object]) -> _Result:
        """Run ``statement`` on a cursor of its own on the worker thread and bring back the outcome."""
        begin, self._begin_due = self._begin_due, None
        begun = begin is None

        def work() -> _Result:
            nonlocal begun
            cursor = self._conn.cursor()
            try:
                if begin is not None:
                    cursor.execute(begin)
                    begun = True
                statement(cursor)
                return _Result(cursor)
            finally:
                cursor.close()

        try:
            result: _Result = await self._execute(work)  # type: ignore[no-untyped-call]
        except sqlite3.Error:
            if not begun:  # locked by another process: whoever goes on must not do so outside a transaction
                self._begin_due = begin
            raise
        return result

    def stop(self) -> asyncio.Future[Any] | None:
        """End the thread. It answers the first call only: whoever waited for the answer to a second one, as ``close``
        does after a request that was cancelled twice, would do so forever and keep the process from ending."""
        return super().stop() if self._running else None

    async def commit(self) -> None:
        self._begin_due = None
        if self.in_transaction:
            await super().commit()

    async def rollback(self) -> None:
        self._begin_due = None
        if self.in_transaction:  # the pool asks once more after the session did
            await super().rollback()


def connect(database: str, **options: Any) -> _Connection:
    """Like ``aiosqlite.connect``; for ``async_creator_fn`` of SQLAlchemy."""
    connection = _Connection(lambda: sqlite3.connect(database, **options), iter_chunk_size=64)
    connection._thread.daemon = True  # as SQLAlchemy does with a connection of its own
    return connection
