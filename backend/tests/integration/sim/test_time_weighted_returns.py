"""Deposits and withdrawals must not show up in the performance of an account, whenever they are made."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models.sim import Account, EquitySnapshot
from app.engine.types import OrderRequest, Side
from app.sim.leaderboard import Leaderboard
from tests.integration.sim.support import D0, open_account, replay_world
from tests.integration.sim.test_live_cycle import LIVE
from tests.unit.sim.fakes import Harness

D = Decimal


async def one_live_day(h: Harness, account_id: int, *, withdraw_again: bool) -> None:
    """A deposit of a million into an account of a thousand dollars earns 0.9 % on the day."""
    await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account_id, D(1_000_000))
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(9000)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    h.market.set_quote("AAA", 101.0)
    await h.sim.orders.close_position(h.alice, account_id, "AAA")
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    if withdraw_again:
        await h.sim.accounts.withdraw(h.alice, account_id, D(1_000_000))
    h.clock.set(datetime(2024, 12, 2, 21, 5, tzinfo=UTC))
    assert (await h.sim.live.tick()).session_closed is not None


@pytest.mark.parametrize("withdraw_again", [False, True])
async def test_a_deposit_does_not_multiply_the_return_of_its_day(h: Harness, withdraw_again: bool) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_quote("AAA", 100.0)
    h.market.set_bars("AAA", date(2024, 11, 25), [(100.0, 100.0, 100.0, 100.0, 1e9)] * 4)
    account_id = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await one_live_day(h, account_id, withdraw_again=withdraw_again)

    report = await h.sim.accounts.performance(h.alice, account_id)
    assert report.metrics.total_return == pytest.approx(0.009, abs=1e-5)
    assert report.metrics.periods == 1 and len(report.curve) == len(report.timestamps) == 2
    curve = await h.sim.accounts.equity(h.alice, account_id, range_="1w")
    assert {point.kind for point in curve} <= {"eod", "intraday"}

    async with h.db.write_session() as session:  # an account of the leaderboard from before it refused payments
        account = await session.get(Account, account_id)
        assert account is not None
        account.is_public = True
        last = await session.scalar(
            select(EquitySnapshot).where(EquitySnapshot.kind == "eod").order_by(EquitySnapshot.ts.desc()).limit(1)
        )
        assert last is not None
        for number in range(1, 5):
            session.add(
                EquitySnapshot(
                    account_id=account_id, ts=last.ts + timedelta(days=number), equity=last.equity, cash=last.cash
                )
            )
    standings = await Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock).standings("all")
    assert [round(entry.standing.return_pct, 4) for entry in standings.entries] == [0.009]
    assert standings.entries[0].standing.age_sessions == 5


async def test_a_deposit_after_the_close_belongs_to_the_next_day(h: Harness) -> None:
    """It arrives between the close and the maintenance that writes the closing snapshot."""
    await h.market.add_instrument("AAA")
    h.market.set_quote("AAA", 100.0)
    account_id = (await open_account(h, h.alice, LIVE, cash="1000")).account.id
    await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account_id, D(500))
    h.clock.set(datetime(2024, 12, 2, 21, 0, 5, tzinfo=UTC))
    await h.sim.accounts.deposit(h.alice, account_id, D(1000))
    h.clock.advance(10)
    assert (await h.sim.live.tick()).session_closed is not None
    h.clock.set(datetime(2024, 12, 3, 21, 5, tzinfo=UTC))
    assert (await h.sim.live.tick()).session_closed is not None
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert (report.metrics.total_return, report.metrics.max_drawdown, report.metrics.periods) == (0.0, 0.0, 2)
    assert (report.end_equity, report.net_flow) == (2500.0, 1500.0)


async def test_a_deposit_in_a_replay_world_counts_from_its_moment(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, (100.0, 110.0, 100.0, 110.0, 1e6), 110.0, 110.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, cash="100")).account.id
    await h.sim.replay.step(h.alice, world.id)
    await h.sim.accounts.deposit(h.alice, account_id, D(99_900))
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(900)))
    await h.sim.replay.step(h.alice, world.id, 2)
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert report.metrics.total_return == pytest.approx(0.09)  # 9,000 on 100,000
    assert report.end_equity == 109_000.0
