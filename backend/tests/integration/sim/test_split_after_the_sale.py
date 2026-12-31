"""A reverse split is told hours after the opening, and its new price has been taken for a move of the market meanwhile.
Until then everybody could trade the old number of shares at the new price."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest

from app.db.session import Database
from app.engine.types import Side
from app.marketdata.types import ActionData
from tests.integration.sim.test_split_day import EX_DATE, FRIDAY, OPENING
from tests.integration.sim.test_split_night import CLOSED, Server, serve  # noqa: F401
from tests.integration.sim.test_split_restated import NOBODY, noted_from
from tests.unit.sim.fakes import make_user

#: Not a simple ratio, so that nothing but the history of the source can tell of the split.
RATIO = 0.13


@pytest.mark.parametrize(("side", "closed"), [("long", 20), ("long", 19), ("long", 21), ("short", 20), ("short", 19)])
async def test_nobody_wins_or_loses_by_the_shares_that_were_none(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    side: str,
    closed: int,
) -> None:
    server = serve(RATIO)
    server.calendar.listed_from = NOBODY
    server.user = await make_user(db, "alice")
    await server.start()
    account = await server.account(kind="margin")
    await server.tick(FRIDAY + timedelta(seconds=1))
    enter, leave = (Side.BUY, Side.SELL) if side == "long" else (Side.SELL, Side.BUY)
    await server.order(account, enter, 20)
    for moment in (FRIDAY + timedelta(seconds=16), *(FRIDAY + timedelta(minutes=minutes) for minutes in (61, 81))):
        await server.tick(moment)
    await server.tick(CLOSED)
    await server.market.bars("AAPL")
    _, worth = await server.worth(account)
    noted_from(server, OPENING + timedelta(hours=2), RATIO)
    for minutes in (0, 1, 6, 12, 15, 16, 17, 20):
        await server.tick(OPENING + timedelta(minutes=minutes))
    held, mistaken = await server.worth(account)
    assert abs(held) == 20 and abs(mistaken - worth) > 1_000
    order = await server.order(account, leave, closed)
    for minutes in (21, 60, 119, 121, 130, 140, 391, 411, 416, 430):
        await server.tick(OPENING + timedelta(minutes=minutes))
    for minutes in (0, 1, 16, 60, 391, 411, 412, 416, 430):  # nobody holds the share: the evening asks for it
        await server.tick(OPENING + timedelta(days=1, minutes=minutes))
    assert (await server.orders(account))[order][0] == "filled"
    splits = await server.market.actions("AAPL", kinds=("split",))
    assert splits == [ActionData("AAPL", EX_DATE, "split", RATIO, "vendor")]
    left, equity = await server.worth(account)
    sign = 1 if side == "long" else -1
    assert left == pytest.approx(sign * (20 * RATIO - 21) if closed == 21 else 0)
    assert equity == pytest.approx(worth, rel=0.01 if closed <= 20 else 0.02)  # a short position of 18 shares for a day
    trips = await server.sim.orders.trades(server.user, account)
    assert [trip.is_open for trip in trips if trip.direction == side] == [False]
    assert len(trips) == (2 if closed == 21 else 1)
    if closed == 20:
        assert abs(float(trips[0].realized_pnl)) < 100 and float(trips[0].qty) == pytest.approx(20 * RATIO)
        ledger, _ = await server.sim.orders.ledger(server.user, account)
        written_off = [float(row.amount) for row in ledger if "written off" in row.memo]
        assert sum(written_off) == 0 and len(written_off) == (0 if side == "long" else 2)
