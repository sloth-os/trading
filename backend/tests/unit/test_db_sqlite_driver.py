"""The SQLite driver that runs each statement in one trip to the worker thread behaves like the one it replaces."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.db import sqlite
from app.db.session import Database


@pytest.fixture
async def shelf(tmp_path: Path) -> Any:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'shelf.db'}")
    async with database.write_session() as session:
        await session.execute(text("CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT UNIQUE, pages INTEGER)"))
        await session.execute(
            text("INSERT INTO books (title, pages) VALUES (:title, :pages)"),
            [{"title": f"Book {index}", "pages": index} for index in range(200)],
        )
    yield database
    await database.dispose()


async def test_rows_counts_and_new_ids_arrive(shelf: Database) -> None:
    async with shelf.write_session() as session:
        inserted: Any = await session.execute(text("INSERT INTO books (title) VALUES ('New')"))
        assert (inserted.lastrowid, inserted.rowcount) == (201, 1)
        updated: Any = await session.execute(text("UPDATE books SET pages = 1 WHERE pages > 197"))
        assert updated.rowcount == 2
        returned = await session.execute(text("DELETE FROM books WHERE id = 201 RETURNING title, pages"))
        assert returned.all() == [("New", None)]
    async with shelf.read_session() as session:
        rows = await session.execute(text("SELECT id, title FROM books ORDER BY id"))
        assert rows.fetchone() == (1, "Book 0")
        assert rows.fetchmany(2) == [(2, "Book 1"), (3, "Book 2")]
        assert len(rows.all()) == 197
        empty = await session.execute(text("SELECT id FROM books WHERE id = 0"))
        assert (list(empty.keys()), empty.first()) == (["id"], None)


async def test_a_reader_keeps_its_snapshot_while_another_writes(shelf: Database) -> None:
    count = text("SELECT count(*) FROM books")
    async with shelf.read_session() as reader:
        assert await reader.scalar(count) == 200
        async with shelf.write_session() as writer:
            await writer.execute(text("DELETE FROM books WHERE id <= 50"))
        assert await reader.scalar(count) == 200  # the transaction began with the first statement
    async with shelf.read_session() as reader:
        assert await reader.scalar(count) == 150


async def test_a_failed_statement_undoes_the_transaction_and_leaves_the_connection_usable(shelf: Database) -> None:
    with pytest.raises(IntegrityError):
        async with shelf.write_session() as session:
            await session.execute(text("DELETE FROM books WHERE id = 1"))
            await session.execute(text("INSERT INTO books (title) VALUES ('Book 5')"))
    for _ in range(20):  # more often than the pool has connections
        with pytest.raises(OperationalError):
            async with shelf.read_session() as session:
                await session.execute(text("SELECT nothing FROM nowhere"))
    async with shelf.read_session() as session:
        assert await session.scalar(text("SELECT title FROM books WHERE id = 1")) == "Book 0"


async def test_many_readers_and_writers_at_once_lose_nothing(shelf: Database) -> None:
    async def turn(index: int) -> None:
        async with shelf.write_session() as session:
            pages = await session.scalar(text("SELECT pages FROM books WHERE id = 1"))
            await session.execute(text("UPDATE books SET pages = :pages WHERE id = 1"), {"pages": pages + 1})
        async with shelf.read_session() as session:
            row = (await session.execute(text("SELECT title FROM books WHERE id = :id"), {"id": index + 1})).one()
            assert row == (f"Book {index}",)

    await asyncio.gather(*(turn(index) for index in range(60)))
    async with shelf.read_session() as session:
        assert await session.scalar(text("SELECT pages FROM books WHERE id = 1")) == 60


async def test_a_cancelled_reader_does_not_disturb_the_next_one(shelf: Database) -> None:
    slow = text("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 300000) SELECT max(i) FROM n")

    async def read() -> None:
        async with shelf.read_session() as session:
            await session.execute(slow)

    tasks = [asyncio.create_task(read()) for _ in range(6)]
    await asyncio.sleep(0.01)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for _ in range(20):
        async with shelf.read_session() as session:
            assert await session.scalar(text("SELECT count(*) FROM books")) == 200


async def test_a_request_that_is_cancelled_twice_leaves_no_task_that_waits_forever(shelf: Database) -> None:
    """Such a task would keep the process from ending: the event loop waits for all of them."""
    started, finish = threading.Event(), threading.Event()

    def slow() -> int:
        started.set()
        finish.wait(10)
        return 1

    async with shelf.read_session() as session:  # the only connection of the pool, so the next session gets it
        raw = await (await session.connection()).get_raw_connection()
        assert raw.driver_connection is not None
        await raw.driver_connection.create_function("slow", 0, slow)

    async def read() -> None:
        async with shelf.read_session() as session:
            await session.execute(text("SELECT slow()"))

    before = asyncio.all_tasks()
    reader = asyncio.create_task(read())
    assert await asyncio.to_thread(started.wait, 10)
    while not reader.done():
        reader.cancel()
        await asyncio.sleep(0)
    finish.set()
    left = asyncio.all_tasks() - before
    assert left  # the connection is being closed
    _done, waiting = await asyncio.wait(left, timeout=10)
    assert not waiting


async def test_a_statement_needs_one_trip_to_the_thread(shelf: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    async with shelf.read_session() as session:  # opens the connection
        await session.scalar(text("SELECT 1"))
    trips: list[Any] = []
    execute: Any = sqlite._Connection._execute

    async def noted(self: Any, function: Any, *args: Any, **options: Any) -> Any:
        trips.append(function)
        return await execute(self, function, *args, **options)

    monkeypatch.setattr(sqlite._Connection, "_execute", noted)
    async with shelf.read_session() as session:
        for _ in range(3):
            assert len((await session.execute(text("SELECT * FROM books"))).all()) == 200
    assert len(trips) == 4  # three statements and the end of the transaction
    async with shelf.read_session():
        pass
    async with shelf.write_session():  # nothing to begin, nothing to commit
        pass
    assert len(trips) == 4
    async with shelf.write_session() as session:
        await session.execute(text("UPDATE books SET pages = 0"))
        await session.execute(text("DELETE FROM books WHERE id = 1"))
    assert len(trips) == 7  # two statements and the commit


async def test_a_transaction_that_may_write_holds_the_lock_from_its_first_statement_on(
    shelf: Database, tmp_path: Path
) -> None:
    other = sqlite3.connect(tmp_path / "shelf.db", timeout=0, isolation_level=None)
    try:
        async with shelf.write_session() as session:
            assert await session.scalar(text("SELECT count(*) FROM books")) == 200  # only read so far
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")
            await session.execute(text("DELETE FROM books WHERE id = 1"))
        other.execute("BEGIN IMMEDIATE")  # free again, and the change is there
        assert other.execute("SELECT count(*) FROM books").fetchone() == (199,)
        other.execute("ROLLBACK")
    finally:
        other.close()


@pytest.mark.parametrize("nested", [False, True])
async def test_after_a_begin_that_was_locked_out_the_session_goes_on_in_a_transaction(
    shelf: Database, tmp_path: Path, nested: bool
) -> None:
    async with shelf.write_session() as session:
        await session.execute(text("PRAGMA busy_timeout=10"))
    other = sqlite3.connect(tmp_path / "shelf.db", isolation_level=None)
    remove = text("DELETE FROM books WHERE id = 1")
    try:
        other.execute("BEGIN IMMEDIATE")  # the command line tool, for example
        with pytest.raises(RuntimeError, match="changed my mind"):
            async with shelf.write_session() as session:
                with pytest.raises(OperationalError, match="locked"):
                    async with session.begin_nested() if nested else contextlib.nullcontext():
                        await session.execute(remove)
                other.execute("ROLLBACK")
                await session.execute(remove)
                raise RuntimeError("changed my mind")
        assert other.execute("SELECT count(*) FROM books").fetchone() == (200,)
    finally:
        other.close()
