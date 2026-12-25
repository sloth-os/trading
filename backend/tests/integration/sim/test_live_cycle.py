"""The live cycle with a controllable clock and scripted quotes."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import Event
from app.db.models.sim import EquitySnapshot, Fill, World
from app.db.postgres import DatabaseUnavailable
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import ActionData
from app.sim import live as live_module
from app.sim.automation import AutomationContext
from app.sim.service import Simulator
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.unit.sim.fakes import Harness, received

D = Decimal
LIVE = 1
TODAY = date(2024, 12, 2)  # the harness clock stands at 15:00 UTC, 30 minutes into the session
OPEN = datetime(2024, 12, 2, 14, 30, tzinfo=UTC)
CLOSE = datetime(2024, 12, 2, 21, 0, tzinfo=UTC)


async def listed(h: Harness, symbol: str = "AAA", price: float = 100.0) -> None:
    await h.market.add_instrument(symbol)
    h.market.set_bars(symbol, date(2024, 11, 25), [price] * 4)
    h.market.set_quote(symbol, price, bid=price - 0.1, ask=price + 0.1, open=price - 1)


def market_buy(qty: int, symbol: str = "AAA") -> OrderRequest:
    return OrderRequest(symbol, Side.BUY, qty=D(qty))


async def bought(h: Harness, account_id: int, qty: int, symbol: str = "AAA") -> None:
    """Submit a market order and let the next tick fill it."""
    await h.sim.orders.submit(h.alice, account_id, market_buy(qty, symbol))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 1


async def test_an_order_is_not_forgotten_by_a_tick_that_the_database_interrupted(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    h.sim.live.watch(["AAA"], user_id=h.alice)
    await h.sim.live.tick()
    h.clock.advance(5)
    await h.sim.orders.submit(h.alice, account_id, market_buy(10))
    h.market.frozen = True
    assert (await h.sim.live.tick()).fills == 0  # knows the order, but no quote that is newer
    h.market.frozen = False
    h.clock.advance(5)

    async def interrupted(*_args: Any) -> None:
        raise DatabaseUnavailable("away")

    with monkeypatch.context() as patch:
        patch.setattr(h.sim.live, "_marks", interrupted)  # the new quote is already known by then
        with pytest.raises(DatabaseUnavailable):
            await h.sim.live.tick()
    h.market.frozen = True  # no newer quote comes
    assert (await h.sim.live.tick()).fills == 1


async def test_an_order_is_only_filled_by_a_quote_observed_after_its_acceptance(h: Harness) -> None:
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    alice, bob = h.subscribe(h.alice), h.subscribe(h.bob)
    h.sim.live.watch(["AAA"], user_id=h.bob)

    first = await h.sim.live.tick()
    assert (first.symbols, first.quotes, first.fills) == (1, 1, 0)
    observed = h.market.cached_quote("AAA")
    assert observed is not None and observed.observed_at == h.clock()

    h.clock.advance(5)
    order = (await h.sim.orders.submit(h.alice, account_id, market_buy(10))).order
    assert order.status == "new" and order.ref_price == D("100") and order.submitted_ts == h.clock()
    assert order.expires_ts == CLOSE  # a day order lapses at today's close

    h.market.frozen = True  # the source is unreachable: only the earlier quote is known
    stale = await h.sim.live.tick()
    assert (stale.quotes, stale.accounts_matched, stale.fills) == (0, 0, 0)
    assert (await h.sim.orders.detail(h.alice, account_id, order.id)).order.status == "new"

    h.market.frozen = False
    h.clock.advance(5)
    fresh = await h.sim.live.tick()
    assert (fresh.quotes, fresh.accounts_matched, fresh.fills) == (1, 1, 1)
    assert h.market.quote_calls[-1] == (("AAA",), 0.0)  # a fresh observation was asked for
    detail = await h.sim.orders.detail(h.alice, account_id, order.id)
    assert detail.order.status == "filled" and detail.order.avg_fill_price == D("100.1")  # the ask
    assert detail.fills[0].ts == h.clock() and detail.fills[0].market_ts == h.clock()
    assert await assert_books_reconcile(h, account_id) == D("8999.00")
    assert h.market.watched == {"AAA": "hot"}

    again = await h.sim.live.tick()  # the same quote again: nothing happens twice
    assert (again.quotes, again.fills) == (0, 0)
    mine, theirs = received(alice), received(bob)
    assert {"order", "fill", "account"} <= {event.kind for event in mine}
    assert {event.kind for event in theirs} == {"quote"}
    quote = next(event for event in theirs if event.kind == "quote")
    assert quote.user_id is None and quote.data["symbol"] == "AAA" and quote.data["world_id"] == LIVE
    assert h.sim.live.interested_users("AAA") == {h.alice, h.bob}
    assert h.sim.live.accepts_event(h.alice, quote) and h.sim.live.accepts_event(h.bob, quote)
    assert not h.sim.live.accepts_event(999, quote)
    assert h.sim.live.accepts_event(999, Event("notification", {}))


async def test_limit_order_waits_for_a_marketable_quote(h: Harness) -> None:
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    order = (
        await h.sim.orders.submit(
            h.alice, account_id, OrderRequest("AAA", Side.BUY, OrderType.LIMIT, qty=D(10), limit_price=D(95))
        )
    ).order
    for _ in range(3):
        h.clock.advance(20)
        assert (await h.sim.live.tick()).fills == 0
    h.market.set_quote("AAA", 94.0, bid=93.9, ask=94.1, open=99.0)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    filled = (await h.sim.orders.detail(h.alice, account_id, order.id)).order
    assert filled.status == "filled" and filled.avg_fill_price == D("94.1")  # price improvement, never above the limit
    assert await assert_books_reconcile(h, account_id) == D("9059.00")


async def test_market_order_queued_before_the_open_fills_at_the_official_open(h: Harness) -> None:
    await listed(h)
    h.clock.set(datetime(2024, 12, 2, 13, 0, tzinfo=UTC))  # pre-market
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    preview = await h.sim.orders.preview(h.alice, account_id, market_buy(10))
    assert preview.accepted and preview.executes == "next_session_open" and preview.warnings
    order = (await h.sim.orders.submit(h.alice, account_id, market_buy(10))).order
    assert order.status == "new" and order.expires_ts == CLOSE
    h.clock.advance(60)
    assert (await h.sim.live.tick()).fills == 0  # quotes outside the regular session fill nothing

    h.clock.set(datetime(2024, 12, 2, 14, 31, tzinfo=UTC))
    h.market.set_quote("AAA", 102.0, bid=101.9, ask=102.1, open=101.0)
    assert (await h.sim.live.tick()).fills == 1
    detail = await h.sim.orders.detail(h.alice, account_id, order.id)
    assert detail.order.avg_fill_price == D("101") and detail.fills[0].market_ts == OPEN
    assert await assert_books_reconcile(h, account_id) == D("8990.00")


async def test_session_close_maintenance_runs_once(h: Harness) -> None:
    await listed(h)
    h.market.add_action("AAA", date(2024, 12, 3), "dividend", 0.5)
    cash_account = (await open_account(h, h.alice, LIVE, name="cash")).account.id
    margin_account = (await open_account(h, h.alice, LIVE, name="margin", kind="margin")).account.id

    calls: list[AutomationContext] = []

    class Runner:
        mode: Literal["sync", "async"] = "sync"

        async def on_bar(self, ctx: AutomationContext) -> None:
            calls.append(ctx)

    h.sim.automation.register("bot", Runner())
    await h.sim.automation.claim(cash_account, "bot", 1)

    assert (await h.sim.live.tick()).session_closed is None  # the first tick only notes where it starts
    await bought(h, cash_account, 10)
    await bought(h, margin_account, 150)  # 15015 on 10000 of cash: a loan of 5015
    resting = await h.sim.orders.submit(
        h.alice, cash_account, OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(5), limit_price=D(150))
    )
    kept = await h.sim.orders.submit(
        h.alice,
        cash_account,
        OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(5), limit_price=D(160), tif=TimeInForce.GTC),
    )

    h.clock.set(datetime(2024, 12, 2, 21, 5, tzinfo=UTC))
    closing = await h.sim.live.tick()
    assert closing.session_closed == TODAY and closing.fills == 0
    await h.sim.live.wait_background()
    assert (await h.sim.orders.detail(h.alice, cash_account, resting.order.id)).order.status == "expired"
    assert (await h.sim.orders.detail(h.alice, cash_account, kept.order.id)).order.status == "new"
    dividends, _ = await h.sim.orders.ledger(h.alice, cash_account, kind="dividend")
    assert [row.amount for row in dividends] == [D("5.00")]  # tomorrow's ex-dividend, paid to today's holder
    interest, _ = await h.sim.orders.ledger(h.alice, margin_account, kind="interest")
    assert [row.amount for row in interest] == [D("-1.10")]  # (5015 - 75 dividend) x 8 % / 360 for one day
    for account_id in (cash_account, margin_account):
        await assert_books_reconcile(h, account_id)
        async with h.db.read_session() as session:
            rows = (
                await session.scalars(
                    select(EquitySnapshot).where(EquitySnapshot.account_id == account_id, EquitySnapshot.kind == "eod")
                )
            ).all()
        assert [row.ts for row in rows][-1] == CLOSE
        assert (await h.sim.accounts.get(h.alice, account_id)).last_bar_ts == datetime(2024, 12, 2, tzinfo=UTC)
    assert [(ctx.world.kind, ctx.bar_ts.date(), ctx.account_ids) for ctx in calls] == [("live", TODAY, (cash_account,))]
    async with h.db.read_session() as session:
        world = await session.get(World, LIVE)
    assert world is not None and world.settings["maintained_session"] == "2024-12-02"

    h.clock.advance(60)
    assert (await h.sim.live.tick()).session_closed is None
    await h.sim.live.wait_background()
    assert len((await h.sim.orders.ledger(h.alice, cash_account, kind="dividend"))[0]) == 1
    assert len((await h.sim.orders.ledger(h.alice, margin_account, kind="interest"))[0]) == 1
    assert len(calls) == 1


async def test_intraday_snapshots_margin_call_and_liquidation(h: Harness) -> None:
    await listed(h)
    account_id = (await open_account(h, h.alice, LIVE, kind="margin")).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(150))
    h.clock.advance(1)
    first = await h.sim.live.tick()
    assert (first.fills, first.snapshots) == (1, 0)  # the snapshot round of this tick ran before the fill

    h.clock.advance(10)
    assert (await h.sim.live.tick()).snapshots == 0  # at most one round every five minutes
    h.clock.advance(300)
    assert (await h.sim.live.tick()).snapshots == 1
    async with h.db.read_session() as session:
        intraday = (await session.scalars(select(EquitySnapshot).where(EquitySnapshot.kind == "intraday"))).all()
    assert [(row.ts, row.equity) for row in intraday] == [(datetime(2024, 12, 2, 15, 5, tzinfo=UTC), 9985.0)]

    h.market.set_quote("AAA", 40.0, bid=39.9, ask=40.1, open=99.0)  # equity 985 < maintenance 1500
    h.clock.advance(300)
    await h.sim.live.tick()
    assert (await h.sim.accounts.detail(h.alice, account_id)).in_margin_call
    account_name = (await h.sim.accounts.detail(h.alice, account_id)).account.name
    assert [(kind, title) for _, kind, title, _ in h.notices] == [("margin_call", f"Margin call: {account_name}")]

    h.clock.advance(1800)
    await h.sim.live.tick()  # within the hour of grace nothing is sold
    assert (await h.sim.orders.list(h.alice, account_id, status="open"))[0] == []
    h.clock.advance(1800)
    await h.sim.live.tick()
    forced, _ = await h.sim.orders.list(h.alice, account_id, status="open")
    assert [(row.source, row.side, row.reduce_only) for row in forced] == [("system", "sell", True)]
    h.clock.advance(15)
    assert (await h.sim.live.tick()).fills == 1
    after = await h.sim.accounts.detail(h.alice, account_id)
    assert after.positions[0].qty < D(150)
    await assert_books_reconcile(h, account_id)


async def test_splits_adjust_positions_and_orders_once(h: Harness) -> None:
    await listed(h)
    await listed(h, "BBB", 50.0)
    account_id = (await open_account(h, h.alice, LIVE, cash="100000")).account.id
    await bought(h, account_id, 10)
    await bought(h, account_id, 7, "BBB")
    resting = await h.sim.orders.submit(
        h.alice,
        account_id,
        OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(10), limit_price=D(120), tif=TimeInForce.GTC),
    )
    cash = await assert_books_reconcile(h, account_id)

    ahead = ActionData("AAA", date(2024, 12, 3), "split", 2.0)  # announced before its ex-date
    await h.market.announce_split(ahead)
    assert (await h.sim.live.tick()).splits == 0  # today's prices are still on the old basis
    h.clock.set(datetime(2024, 12, 3, 9, 1, tzinfo=UTC))  # pre-market trading on the ex-date has begun
    assert (await h.sim.live.tick()).splits == 1
    detail = await h.sim.accounts.detail(h.alice, account_id)
    position = next(item for item in detail.positions if item.symbol == "AAA")
    assert (position.qty, position.cost_basis) == (D(20), D("1001.00"))
    order = (await h.sim.orders.detail(h.alice, account_id, resting.order.id)).order
    assert (order.qty, order.limit_price, order.status) == (D(20), D(60), "new")
    marker, _ = await h.sim.orders.ledger(h.alice, account_id, kind="adjustment")
    assert [(row.amount, row.ref_type, row.ref_id) for row in marker] == [(D("0.00"), "split", "AAA:2024-12-03")]
    assert await assert_books_reconcile_except_split(h, account_id) == cash

    await h.market.announce_split(ahead)
    assert (await h.sim.live.tick()).splits == 0  # applied once
    assert await h.sim.live.apply_split(ahead) == 0
    # A split whose ex-date opened before the position was bought does not touch it.
    await h.market.announce_split(ActionData("BBB", TODAY, "split", 3.0))
    assert (await h.sim.live.tick()).splits == 0
    unchanged = next(
        item for item in (await h.sim.accounts.detail(h.alice, account_id)).positions if item.symbol == "BBB"
    )
    assert unchanged.qty == D(7)


async def assert_books_reconcile_except_split(h: Harness, account_id: int) -> Decimal:
    """After a split the fills no longer add up to the position; the ledger still must."""
    async with h.db.read_session() as session:
        fills = (await session.scalars(select(Fill).where(Fill.account_id == account_id))).all()
    assert fills
    ledger, _ = await h.sim.orders.ledger(h.alice, account_id, limit=500)
    balance = Decimal(0)
    for row in reversed(ledger):
        balance += row.amount
        assert row.balance_after == balance
    assert (await h.sim.accounts.get(h.alice, account_id)).cash == balance
    return balance


async def test_a_failing_account_does_not_stop_the_tick_for_the_others(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await listed(h)
    broken = (await open_account(h, h.alice, LIVE, name="broken")).account.id
    healthy = (await open_account(h, h.bob, LIVE, name="healthy")).account.id
    await h.sim.orders.submit(h.alice, broken, market_buy(1))
    await h.sim.orders.submit(h.bob, healthy, market_buy(1))

    original = live_module.load_state

    async def failing_load(session: AsyncSession, account_id: int, **kwargs: Any) -> Any:
        if account_id == broken:
            raise RuntimeError("corrupt books")
        return await original(session, account_id, **kwargs)

    monkeypatch.setattr(live_module, "load_state", failing_load)
    h.clock.advance(1)
    with caplog.at_level(logging.ERROR, logger="app.sim.live"):
        report = await h.sim.live.tick()
    assert (report.accounts_matched, report.fills) == (1, 1)
    assert "matching failed for account" in caplog.text
    monkeypatch.undo()
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 1  # the other account catches up once it works again


@pytest.mark.parametrize("restarted", [False, True])
async def test_a_session_close_that_failed_for_one_account_is_made_up(
    h: Harness, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    await listed(h)
    failing_id = (await open_account(h, h.alice, LIVE, name="fails")).account.id
    other_id = (await open_account(h, h.alice, LIVE, name="other")).account.id
    await h.sim.live.tick()
    write = live_module.snapshots.write_snapshot

    async def failing_write(session: AsyncSession, account: Any, *args: Any, **kwargs: Any) -> EquitySnapshot:
        if account.id == failing_id:
            raise RuntimeError("database is locked")
        return await write(session, account, *args, **kwargs)

    async def closing_snapshots(account_id: int) -> int:
        async with h.db.read_session() as session:
            query = select(EquitySnapshot).where(EquitySnapshot.account_id == account_id, EquitySnapshot.ts == CLOSE)
            return len((await session.scalars(query)).all())

    h.clock.set(datetime(2024, 12, 2, 21, 5, tzinfo=UTC))
    with monkeypatch.context() as patch:
        patch.setattr(live_module.snapshots, "write_snapshot", failing_write)
        assert (await h.sim.live.tick()).session_closed == TODAY
    assert [await closing_snapshots(item) for item in (failing_id, other_id)] == [0, 1]
    if restarted:
        h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
        await h.sim.start(live_loop=False)
    h.clock.advance(20)
    assert (await h.sim.live.tick()).session_closed is None  # the world's close itself does not run twice
    assert [await closing_snapshots(item) for item in (failing_id, other_id)] == [1, 1]
