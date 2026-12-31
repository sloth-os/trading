"""What callers may rely on in a unit of work, on either database."""

from __future__ import annotations

import asyncio

from app.db.session import Database


async def test_a_write_transaction_begins_with_its_block(db: Database) -> None:
    """Whoever looks at memory or at the clock in the block, before the first statement, sees what the writer before has
    left: its transaction is over."""
    order: list[str] = []
    writing, go_on = asyncio.Event(), asyncio.Event()

    async def first() -> None:
        async with db.write_session():
            writing.set()
            await go_on.wait()
            order.append("first ends")

    async def second() -> None:
        await writing.wait()
        async with db.write_session():
            order.append("second begins")

    tasks = asyncio.gather(first(), second())
    await writing.wait()
    async with db.read_session():
        pass  # reading waits for nobody
    await asyncio.sleep(0.05)
    assert order == []
    go_on.set()
    await tasks
    assert order == ["first ends", "second begins"]
