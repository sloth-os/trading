"""Remarks and habits on real books: orders filled in a replay world, a live split, and a long history."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.errors import NotFound
from app.db.models.sim import Fill, Order
from app.engine.types import OrderRequest, Side
from app.sim import remarks
from app.sim.habits import load_executions
from app.sim.remarks import Concentration, LosingPosition, ManyRoundTrips, WinnerSold
from tests.integration.sim.support import D0, open_account, replay_world
from tests.unit.sim.fakes import Harness

D = Decimal
LIVE = 1


def order(side: Side, qty: int, symbol: str = "AAA") -> OrderRequest:
    return OrderRequest(symbol, side, qty=D(qty))


async def test_a_replay_shows_the_remarks_of_its_own_present(h: Harness) -> None:
    """BBB is bought first and falls, AAA is bought later and rises; the world stands 41 days after the start."""
    await h.market.add_instrument("AAA")
    await h.market.add_instrument("BBB")
    h.market.set_bars("AAA", D0, [100.0] * 25 + [110.0] * 5 + [50.0] * 30)
    h.market.set_bars("BBB", D0, [100.0] * 2 + [80.0] * 28 + [500.0] * 30)
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id

    async def shown(request: OrderRequest) -> list[remarks.Remark]:
        preview = await h.sim.orders.preview(h.alice, account_id, request, with_remarks=True)
        assert preview.accepted, preview.reject_reason
        return preview.remarks

    assert await shown(order(Side.BUY, 10, "BBB")) == []
    await h.sim.orders.submit(h.alice, account_id, order(Side.BUY, 10, "BBB"))
    await h.sim.replay.step(h.alice, world.id, 22)
    await h.sim.orders.submit(h.alice, account_id, order(Side.BUY, 10))
    await h.sim.replay.step(h.alice, world.id, 5)
    # Later prices, 50 for AAA and 500 for BBB, would turn both remarks around.
    assert await shown(order(Side.BUY, 1, "BBB")) == [LosingPosition("BBB", 0.2, D(100), D(80))]
    [sold] = await shown(order(Side.SELL, 10))
    assert isinstance(sold, WinnerSold)
    # Filled at the open of 8 July and of 4 June; now is the close of 12 July.
    assert (sold.symbol, sold.loser_symbol, sold.held_days, sold.loser_held_days) == ("AAA", "BBB", 4, 38)
    assert (round(sold.gain, 9), round(sold.loser_loss, 9)) == (0.1, 0.2)
    # 10 held and 20 more at 110 are 3,300 of 9,900.
    [large] = await shown(order(Side.BUY, 20))
    assert isinstance(large, Concentration) and round(large.share, 9) == round(3300 / 9900, 9)
    # Nobody but the page of the ticket asks for remarks, and an order that is refused gets none.
    assert (await h.sim.orders.preview(h.alice, account_id, order(Side.BUY, 20))).remarks == []
    refused = await h.sim.orders.preview(h.alice, account_id, order(Side.BUY, 9999), with_remarks=True)
    assert (refused.accepted, refused.remarks) == (False, [])


async def _executions(h: Harness, account_id: int, executions: list[tuple[str, str, datetime]]) -> None:
    """One share of each (symbol, side, time) at 100 with a commission of 1."""
    async with h.db.write_session() as session:
        for symbol, side, ts in executions:
            instrument = await h.market.resolve(symbol)
            row = Order(
                account_id=account_id,
                user_id=h.alice,
                instrument_id=instrument.id,
                symbol=symbol,
                side=side,
                type="market",
                qty=D(1),
                status="filled",
                filled_qty=D(1),
                submitted_ts=ts,
            )
            session.add(row)
            await session.flush()
            session.add(
                Fill(
                    order_id=row.id,
                    account_id=account_id,
                    instrument_id=instrument.id,
                    symbol=symbol,
                    side=side,
                    qty=D(1),
                    price=D(100),
                    notional=D(100),
                    commission=D(1),
                    realized_pnl=D(0),
                    ts=ts,
                )
            )


def _trips(moments: list[datetime]) -> list[tuple[str, str, datetime]]:
    """A round trip in AAA at each moment."""
    return [
        ("AAA", side, moment + timedelta(minutes=number))
        for moment in moments
        for number, side in enumerate(("buy", "sell"))
    ]


async def _history(h: Harness, account_id: int, moments: list[datetime]) -> None:
    await _executions(h, account_id, _trips(moments))


async def test_round_trips_of_the_last_twenty_sessions(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock stands on Monday 2 December 2024 during the session: with Thanksgiving, the twentieth session
    counted back from it is 4 November."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", date(2024, 10, 1), [100.0] * 43)
    h.market.set_quote("AAA", 100.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    before, first = datetime(2024, 11, 1, 15, 0, tzinfo=UTC), datetime(2024, 11, 4, 15, 0, tzinfo=UTC)

    async def shown() -> list[remarks.Remark]:
        return (await h.sim.orders.preview(h.alice, account_id, order(Side.BUY, 1), with_remarks=True)).remarks

    await _history(h, account_id, [before] * 5 + [first + timedelta(hours=number) for number in range(9)])
    assert await shown() == []
    await _history(h, account_id, [datetime(2024, 11, 29, 15, 0, tzinfo=UTC)])
    assert await shown() == [ManyRoundTrips(20, 10, False, D("20.00"), 0.002)]
    monkeypatch.setattr(remarks, "_MAX_EXECUTIONS", 20)
    assert await shown() == [ManyRoundTrips(20, 10, True, D("20.00"), 0.002)]
    async with h.db.read_session() as session:
        newest = await load_executions(session, account_id, 7)
        everything = await load_executions(session, account_id, 30)
    assert (len(newest.fills), newest.complete) == (7, False)
    assert newest.fills == everything.fills[-7:]
    assert (len(everything.fills), everything.complete) == (30, True)


async def test_habits_over_a_split_and_for_the_owner_only(h: Harness) -> None:
    """10 bought at 100 before a split of 2 for 1; 20 are held at 60 afterwards: 1,200 of 10,200."""
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", date(2024, 11, 25), [100.0] * 4)
    h.market.set_quote("AAA", 100.0, open=100.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    nothing = await h.sim.accounts.habits(h.alice, account_id)
    assert (nothing.since, nothing.closed, nothing.largest, nothing.traded_value) == (None, 0, None, D(0))
    await h.sim.orders.submit(h.alice, account_id, order(Side.BUY, 10))
    h.clock.advance(20)
    await h.sim.live.tick()
    h.clock.set(datetime(2024, 12, 3, 16, 0, tzinfo=UTC))
    h.market.set_bar("AAA", date(2024, 12, 2), 50.0)
    h.market.add_action("AAA", date(2024, 12, 3), "split", 2.0)
    h.market.set_quote("AAA", 60.0, open=50.0)
    await h.sim.live.tick()
    now = await h.sim.accounts.habits(h.alice, account_id)
    assert now.largest is not None and (now.largest.symbol, now.largest.value) == ("AAA", D("1200.00"))
    assert (now.open_winners, now.open_losers, now.closed, now.executions) == (1, 0, 0, 1)
    await h.sim.orders.close_position(h.alice, account_id, "AAA")
    h.clock.advance(20)
    await h.sim.live.tick()
    then = await h.sim.accounts.habits(h.alice, account_id)
    assert (then.closed, then.winners, then.open_winners, then.largest) == (1, 1, 0, None)
    assert then.traded_value == D(2200) and then.turnover is None
    with pytest.raises(NotFound):
        await h.sim.accounts.habits(h.bob, account_id)


async def test_a_round_trip_whose_beginning_is_not_read_makes_the_count_a_lower_bound(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eleven round trips ended in the last twenty sessions. The purchase of one of them is older than the executions
    that are read, although these reach back beyond the twenty sessions."""
    for symbol in ("AAA", "BBB"):
        await h.market.add_instrument(symbol)
        h.market.set_bars(symbol, date(2024, 10, 1), [100.0] * 43)
        h.market.set_quote(symbol, 100.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    old, first = datetime(2024, 10, 31, 15, 0, tzinfo=UTC), datetime(2024, 11, 4, 15, 0, tzinfo=UTC)
    aaa = _trips([old + timedelta(hours=1), *(first + timedelta(hours=number) for number in range(10))])
    sold = ("BBB", "sell", first + timedelta(days=1))
    await _executions(h, account_id, [("BBB", "buy", old), *aaa, sold])
    for limit, trips, at_least in ((24, 11, False), (23, 10, True)):
        monkeypatch.setattr(remarks, "_MAX_EXECUTIONS", limit)
        preview = await h.sim.orders.preview(h.alice, account_id, order(Side.BUY, 1), with_remarks=True)
        [remark] = preview.remarks
        assert isinstance(remark, ManyRoundTrips)
        assert (remark.round_trips, remark.at_least) == (trips, at_least)
