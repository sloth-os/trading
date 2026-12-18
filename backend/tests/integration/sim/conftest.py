"""Fixtures of the simulator's integration tests: a simulator on scripted market data."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.sim import Account, CashTransaction, Fill, Position
from app.db.session import Database
from app.sim.accounts import AccountCreate, AccountDetail
from app.sim.worlds import WorldCreate, WorldView
from tests.unit.sim.fakes import Harness, make_harness

#: Wall time of the replay tests: long after the scripted history, on a trading day.
WALL_NOW = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)
#: First session of the scripted history (a Monday).
D0 = date(2024, 6, 3)
NO_COSTS = {"slippage_bps": "0", "crypto_slippage_bps": "0"}


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, WALL_NOW)
    yield harness
    await harness.sim.stop()


async def replay_world(h: Harness, user_id: int, *, start: date = D0, **fields: Any) -> WorldView:
    return await h.sim.worlds.create(user_id, WorldCreate(start=start, **fields))


async def open_account(
    h: Harness,
    user_id: int,
    world_id: int,
    *,
    cash: str = "10000",
    kind: str = "cash",
    settings: dict[str, Any] | None = None,
    name: str = "Test",
) -> AccountDetail:
    return await h.sim.accounts.create(
        user_id,
        AccountCreate(
            name=name,
            world_id=world_id,
            kind=kind,
            starting_cash=Decimal(cash),
            settings={**NO_COSTS, **(settings or {})},
        ),
    )


async def assert_books_reconcile(h: Harness, account_id: int) -> Decimal:
    """The ledger adds up row by row to the account's cash, and fills add up to the positions."""
    async with h.db.read_session() as session:
        account = await session.get(Account, account_id)
        assert account is not None
        ledger = (
            await session.scalars(
                select(CashTransaction).where(CashTransaction.account_id == account_id).order_by(CashTransaction.id)
            )
        ).all()
        fills = (await session.scalars(select(Fill).where(Fill.account_id == account_id))).all()
        positions = (await session.scalars(select(Position).where(Position.account_id == account_id))).all()
    balance = Decimal("0")
    for row in ledger:
        balance += row.amount
        assert row.balance_after == balance, f"ledger row {row.id} ({row.kind}) breaks the running balance"
    assert account.cash == balance
    held: dict[str, Decimal] = {}
    for fill in fills:
        held[fill.symbol] = held.get(fill.symbol, Decimal(0)) + (fill.qty if fill.side == "buy" else -fill.qty)
    assert {symbol: qty for symbol, qty in held.items() if qty != 0} == {row.symbol: row.qty for row in positions}
    return balance
