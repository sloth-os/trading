"""How much of an equity change is money that was moved in or out (``flows_since``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.config import Settings
from app.db.models import EquitySnapshot
from app.db.session import Database
from app.sim.accounts import AccountCreate
from app.sim.snapshots import flows_since
from tests.unit.sim.fakes import make_harness

START = datetime(2024, 12, 2, 15, 0, tzinfo=UTC)


async def _account(db: Database, settings: Settings) -> int:
    """An account opened at START with 1,000 and no snapshots but the first."""
    harness = await make_harness(db, settings, START)
    detail = await harness.sim.accounts.create(harness.alice, AccountCreate(name="A", starting_cash=Decimal(1000)))
    await harness.sim.stop()
    return detail.account.id


async def _snapshots(db: Database, account_id: int, *rows: tuple[int, str, float, float]) -> None:
    """``(hours after START, kind, equity, net_flow)``."""
    async with db.write_session() as session:
        for hours, kind, equity, flow in rows:
            stamp = START + timedelta(hours=hours)
            session.add(
                EquitySnapshot(account_id=account_id, ts=stamp, kind=kind, equity=equity, cash=equity, net_flow=flow)
            )


async def test_a_movement_counts_once_although_the_end_of_day_repeats_it(db: Database, settings: Settings) -> None:
    account_id = await _account(db, settings)
    await _snapshots(
        db,
        account_id,
        (1, "flow", 1500, 500),  # 1,000 became 1,500
        (6, "eod", 1650, 500),
        (20, "flow", 825, -825),  # half of it withdrawn
        (30, "eod", 1100, -625),  # and 200 more came in after that row's day was closed
    )
    async with db.read_session() as session:

        async def since(hours: int) -> tuple[float, timedelta]:
            flows = await flows_since(session, account_id, START + timedelta(hours=hours))
            assert flows is not None
            return flows.scale, flows.until - START

        assert await since(0) == (pytest.approx(1.5 * 0.5 * 1100 / 900), timedelta(hours=30))
        assert await since(3) == (pytest.approx(0.5 * 1100 / 900), timedelta(hours=30))
        assert await since(20) == (pytest.approx(1100 / 900), timedelta(hours=30))
        assert await since(40) == (1.0, timedelta(hours=40))


async def test_nothing_is_comparable_across_a_reset_or_an_empty_account(db: Database, settings: Settings) -> None:
    account_id = await _account(db, settings)
    await _snapshots(db, account_id, (1, "flow", 0, -1000), (2, "flow", 700, 700))
    async with db.read_session() as session:
        assert await flows_since(session, account_id, START - timedelta(hours=1)) is None
        assert await flows_since(session, account_id, START) is None
        assert await flows_since(session, account_id, START + timedelta(hours=1)) is None
        assert await flows_since(session, account_id, START + timedelta(hours=2)) is not None
