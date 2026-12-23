"""Which valuations of an account the daily clean-up deletes, and which stay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, CompetitionMember, EquitySnapshot
from app.db.session import Database
from app.main import ensure_live_world
from app.sim import standings
from tests.unit.sim.fakes import make_user

NOW = datetime(2026, 12, 23, 21, 0, tzinfo=UTC)
CASH = Decimal("10000.00")


def points(account_id: int) -> list[EquitySnapshot]:
    return [
        EquitySnapshot(
            account_id=account_id, ts=NOW - timedelta(days=days, minutes=number), kind=kind, equity=1.0, cash=1.0
        )
        for number, kind in enumerate(("intraday", "eod", "flow"))
        for days in (1, 29, 31, 32, 400)
    ]


async def left(db: Database, account_id: int, kind: str) -> list[int]:
    async with db.read_session() as session:
        times = await session.scalars(
            select(EquitySnapshot.ts)
            .where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind == kind)
            .order_by(EquitySnapshot.ts.desc())
        )
        return [(NOW - ts).days for ts in times]


@pytest.mark.parametrize("batch", [1, 2, 500])
async def test_only_old_valuations_within_the_day_that_nothing_shows_are_deleted(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, batch: int
) -> None:
    monkeypatch.setattr(standings, "_BATCH", batch)
    await ensure_live_world(db, settings)
    user_id = await make_user(db, "alice")
    async with db.write_session() as session:
        accounts = [
            Account(
                user_id=user_id, world_id=LIVE_WORLD_ID, name=name, starting_cash=CASH, cash=CASH, net_deposits=CASH
            )
            for name in ("alone", "in a short competition", "in a long one", "stands still")
        ]
        session.add_all(accounts)
        await session.flush()
        alone, short, long, still = (account.id for account in accounts)
        for account_id, days in ((short, 14), (long, 60)):
            start = NOW - timedelta(days=400)
            cup = Competition(name="Cup", world_id=LIVE_WORLD_ID, starting_cash=CASH, start_at=start)
            cup.end_at = start + timedelta(days=days)
            session.add(cup)
            await session.flush()
            session.add(CompetitionMember(competition_id=cup.id, user_id=user_id, account_id=account_id))
        for account_id in (alone, short, long):
            session.add_all(points(account_id))
        for days, kind in ((41, "eod"), (40, "intraday"), (39, "intraday")):
            ts = NOW - timedelta(days=days)
            session.add(EquitySnapshot(account_id=still, ts=ts, kind=kind, equity=1.0, cash=1.0))
    everything = [1, 29, 31, 32, 400]
    assert await standings.delete_old_valuations(db, NOW) == 7
    assert await left(db, alone, "intraday") == await left(db, long, "intraday") == [1, 29]
    assert await left(db, short, "intraday") == everything
    assert await left(db, still, "intraday") == [39]  # when it was last valued
    for account_id in (alone, short, long):
        assert await left(db, account_id, "eod") == await left(db, account_id, "flow") == everything
    assert await standings.delete_old_valuations(db, NOW) == 0
