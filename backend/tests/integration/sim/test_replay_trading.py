"""Trading in a replay world: orders wait for the next bar and the books reconcile exactly."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.errors import Conflict, NotFound
from app.db.models.sim import Account, CashTransaction, EquitySnapshot, Fill
from app.db.models.sim import Order as OrderRow
from app.engine.types import BracketLeg, OrderRequest, OrderType, Side, TimeInForce
from app.sim.orders import OrderRejected, OrderReplace
from app.sim.replay import ReplayService
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.unit.sim.fakes import Harness, received

D = Decimal


def buy(qty: int | str, **fields: object) -> OrderRequest:
    return OrderRequest("AAA", Side.BUY, qty=D(qty), **fields)  # type: ignore[arg-type]


def sell(qty: int | str, **fields: object) -> OrderRequest:
    return OrderRequest("AAA", Side.SELL, qty=D(qty), **fields)  # type: ignore[arg-type]


async def scripted(h: Harness, bars: list[object]) -> list[object]:
    await h.market.add_instrument("AAA")
    return h.market.set_bars("AAA", D0, bars)  # type: ignore[arg-type]


async def test_submit_fill_replace_cancel_with_exact_ledger(h: Harness) -> None:
    await scripted(h, [100.0, (101, 105, 99, 104, 1e6), (104, 106, 100, 101, 1e6), 101.0, 101.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    orders = h.sim.orders
    inbox = h.subscribe(h.alice)

    bought = await orders.submit(h.alice, account_id, buy(10))
    assert bought.order.status == "new" and bought.order.ref_price == D("100")
    assert bought.order.submitted_ts == world.now
    assert await assert_books_reconcile(h, account_id) == D("10000.00")  # nothing fills at submission

    await h.sim.replay.step(h.alice, world.id)
    detail = await orders.detail(h.alice, account_id, bought.order.id)
    assert detail.order.status == "filled" and detail.order.avg_fill_price == D("101")
    assert [event.kind for event in detail.events] == ["accepted", "fill"]
    assert [(fill.qty, fill.price) for fill in detail.fills] == [(D(10), D("101"))]
    assert await assert_books_reconcile(h, account_id) == D("8990.00")
    valued = await h.sim.accounts.detail(h.alice, account_id)
    assert valued.valuation.equity == D("10030.00") and valued.positions[0].unrealized_pnl == D("30.00")
    kinds = {event.kind for event in received(inbox)}
    assert {"order", "fill", "account", "world"} <= kinds

    resting = await orders.submit(
        h.alice, account_id, sell(10, type=OrderType.LIMIT, limit_price=D(120), tif=TimeInForce.GTC)
    )
    replaced = await orders.replace(h.alice, account_id, resting.order.id, OrderReplace(limit_price=D("105.5")))
    assert replaced.id == resting.order.id and replaced.limit_price == D("105.5") and replaced.status == "new"
    await h.sim.replay.step(h.alice, world.id)
    detail = await orders.detail(h.alice, account_id, resting.order.id)
    assert detail.order.status == "filled" and detail.order.avg_fill_price == D("105.5")
    assert [event.kind for event in detail.events] == ["accepted", "replaced", "fill"]
    assert await assert_books_reconcile(h, account_id) == D("10045.00")
    account = await h.sim.accounts.get(h.alice, account_id)
    assert account.realized_pnl == D("45.00")

    idle = await orders.submit(h.alice, account_id, buy(5, type=OrderType.LIMIT, limit_price=D(50)))
    canceled = await orders.cancel(h.alice, account_id, idle.order.id)
    assert canceled.status == "canceled"
    with pytest.raises(Conflict) as not_open:
        await orders.cancel(h.alice, account_id, idle.order.id)
    assert not_open.value.code == "order_not_open"
    with pytest.raises(NotFound):
        await orders.cancel(h.alice, account_id, 999_999)
    assert await assert_books_reconcile(h, account_id) == D("10045.00")

    trips = await orders.trades(h.alice, account_id)
    assert len(trips) == 1 and trips[0].realized_pnl == D("45.00") and not trips[0].is_open
    page, cursor = await orders.list(h.alice, account_id, limit=2)
    assert [row.id for row in page] == [idle.order.id, resting.order.id] and cursor == resting.order.id
    rest, end = await orders.list(h.alice, account_id, limit=2, before_id=cursor)
    assert [row.id for row in rest] == [bought.order.id] and end is None
    open_rows, _ = await orders.list(h.alice, account_id, status="open")
    assert open_rows == []


async def test_day_order_expires_and_snapshots_are_written_per_bar(h: Harness) -> None:
    days = await scripted(h, [100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    far = await h.sim.orders.submit(h.alice, account_id, buy(1, type=OrderType.LIMIT, limit_price=D(50)))
    result = await h.sim.replay.step(h.alice, world.id, 2)
    assert result.steps == 2 and result.world.last_session == days[2]
    assert (await h.sim.orders.detail(h.alice, account_id, far.order.id)).order.status == "expired"
    curve = await h.sim.accounts.equity(h.alice, account_id)
    assert [row.kind for row in curve] == ["eod", "eod", "eod"] and curve[-1].ts == result.world.now


async def test_client_order_id_is_idempotent(h: Harness) -> None:
    await scripted(h, [100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    first = await h.sim.orders.submit(h.alice, account_id, buy(1, client_order_id="bot-1"))
    again = await h.sim.orders.submit(h.alice, account_id, buy(1, client_order_id="bot-1"))
    assert again.order.id == first.order.id and again.duplicate and not first.duplicate
    for _ in range(2):  # a rejected attempt is not retried either: the same rejection comes back
        with pytest.raises(OrderRejected) as rejected:
            await h.sim.orders.submit(h.alice, account_id, buy(1000, client_order_id="bot-2"))
        assert rejected.value.code == "insufficient_buying_power"
    async with h.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 2


async def test_rejected_order_is_stored_with_its_reason(h: Harness) -> None:
    await scripted(h, [100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    with pytest.raises(OrderRejected) as rejected:
        await h.sim.orders.submit(h.alice, account_id, buy(1000))
    error = rejected.value
    assert error.status_code == 422 and error.code == "insufficient_buying_power"
    assert error.details["order_id"] == error.order_id and "required" in error.details
    stored = await h.sim.orders.detail(h.alice, account_id, error.order_id or 0)
    assert stored.order.status == "rejected" and stored.order.reject_reason == "insufficient_buying_power"
    assert [event.kind for event in stored.events] == ["rejected"]
    closed, _ = await h.sim.orders.list(h.alice, account_id, status="closed")
    assert [row.id for row in closed] == [error.order_id]

    with pytest.raises(OrderRejected) as short:
        await h.sim.orders.submit(h.alice, account_id, sell(1))
    assert short.value.code == "insufficient_position"
    with pytest.raises(NotFound) as unknown:
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("NOPE", Side.BUY, qty=D(1)))
    assert unknown.value.code == "unknown_symbol"
    async with h.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 2
    assert await assert_books_reconcile(h, account_id) == D("10000.00")


async def test_preview_estimates_without_writing(h: Harness) -> None:
    await scripted(h, [100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (
        await open_account(h, h.alice, world.id, settings={"commission": {"kind": "flat", "rate": "1.50"}})
    ).account.id
    preview = await h.sim.orders.preview(h.alice, account_id, buy(10, type=OrderType.LIMIT, limit_price=D(99)))
    assert preview.accepted and preview.executes == "next_bar"
    assert (preview.est_price, preview.est_notional, preview.est_commission) == (D(99), D("990.00"), D("1.50"))
    assert preview.est_cash_effect == D("-991.50")
    assert preview.buying_power_before == D("10000.00") and preview.buying_power_after == D("9010.00")
    too_big = await h.sim.orders.preview(h.alice, account_id, buy(5000))
    assert not too_big.accepted and too_big.reject_reason == "insufficient_buying_power"
    async with h.db.read_session() as session:
        assert await session.scalar(select(func.count()).select_from(OrderRow)) == 0


STOP_REACHED = "The stop is already reached: the order executes at the next price."
LIMIT_FROM_NOW_ON = "The stop is already reached: the order works as a limit order from the next price on."


@pytest.mark.parametrize(
    ("order", "price", "remarks"),
    [
        (buy(10, type=OrderType.STOP, stop_price=D(110)), "110", []),
        (buy(10, type=OrderType.STOP, stop_price=D("12.50")), "100", [STOP_REACHED]),
        (buy(10, type=OrderType.STOP, stop_price=D(100)), "100", [STOP_REACHED]),
        (sell(10, type=OrderType.STOP, stop_price=D(90)), "90", []),
        (sell(10, type=OrderType.STOP, stop_price=D(150)), "100", [STOP_REACHED]),
        # The limit stays the worst price that these accept.
        (buy(10, type=OrderType.STOP_LIMIT, stop_price=D(110), limit_price=D(111)), "111", []),
        (buy(10, type=OrderType.STOP_LIMIT, stop_price=D(50), limit_price=D(101)), "101", [LIMIT_FROM_NOW_ON]),
        (sell(10, type=OrderType.STOP_LIMIT, stop_price=D(150), limit_price=D(99)), "99", [LIMIT_FROM_NOW_ON]),
        # A trailing stop counts at the level that it has now.
        (sell(10, type=OrderType.TRAILING_STOP, trail_percent=D("0.05")), "95", []),
        (buy(10, type=OrderType.TRAILING_STOP, trail_amount=D(3)), "103", []),
    ],
)
async def test_the_preview_of_a_stop_order_shows_the_price_it_can_execute_at(
    h: Harness, order: OrderRequest, price: str, remarks: list[str]
) -> None:
    """A stop that the market has passed is no price: such an order executes at once, wherever the market is."""
    await scripted(h, [100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin", settings={"allow_short": True})).account.id
    preview = await h.sim.orders.preview(h.alice, account_id, order)
    assert preview.accepted and preview.warnings == remarks
    assert preview.est_price == D(price) and preview.est_notional == D(price) * 10

    submitted = (await h.sim.orders.submit(h.alice, account_id, order)).order.id
    await h.sim.replay.step(h.alice, world.id)
    after = (await h.sim.orders.detail(h.alice, account_id, submitted)).order
    assert (after.status, after.avg_fill_price) == (("filled", D(100)) if remarks else ("expired", None))


async def test_bracket_order_across_steps(h: Harness) -> None:
    await scripted(h, [100.0, (101, 105, 99, 104, 1e6), (104, 111, 103, 110, 1e6), 110.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    entry = await h.sim.orders.submit(
        h.alice,
        account_id,
        buy(10, stop_loss=BracketLeg(pct=D("0.05")), take_profit=BracketLeg(price=D(110))),
    )
    assert [(leg.type, leg.status, leg.parent_order_id) for leg in entry.legs] == [
        ("stop", "held", entry.order.id),
        ("limit", "held", entry.order.id),
    ]
    assert {leg.oco_group for leg in entry.legs} == {f"oco-{entry.order.id}"}

    await h.sim.replay.step(h.alice, world.id)
    detail = await h.sim.orders.detail(h.alice, account_id, entry.order.id)
    stop, target = detail.legs
    assert detail.order.status == "filled"
    assert (stop.status, stop.stop_price, stop.qty) == ("new", D("95.95"), D(10))
    assert (target.status, target.limit_price) == ("new", D(110))

    await h.sim.replay.step(h.alice, world.id)
    detail = await h.sim.orders.detail(h.alice, account_id, entry.order.id)
    stop, target = detail.legs
    assert (target.status, target.avg_fill_price) == ("filled", D(110))
    assert (stop.status, stop.reject_reason) == ("canceled", "oco")
    assert (await h.sim.accounts.detail(h.alice, account_id)).positions == []
    assert await assert_books_reconcile(h, account_id) == D("10090.00")


async def test_margin_short_margin_call_and_liquidation(h: Harness) -> None:
    await scripted(h, [100.0, 100.0, 140.0, 140.0, 140.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, kind="margin", settings={"allow_short": True})).account.id
    await h.sim.orders.submit(h.alice, account_id, sell(150))
    await h.sim.replay.step(h.alice, world.id)
    shorted = await h.sim.accounts.detail(h.alice, account_id)
    assert shorted.positions[0].qty == D(-150) and shorted.valuation.short_value == D("15000.00")
    assert not shorted.in_margin_call

    await h.sim.replay.step(h.alice, world.id)  # the price jumps to 140: equity falls below maintenance
    called = await h.sim.accounts.detail(h.alice, account_id)
    assert called.in_margin_call and called.valuation.margin_call
    assert [(user, kind) for user, kind, _, _ in h.notices] == [(h.alice, "margin_call")]
    with pytest.raises(OrderRejected) as blocked:
        await h.sim.orders.submit(h.alice, account_id, sell(1))
    assert blocked.value.code == "margin_call_reduce_only"

    await h.sim.replay.step(h.alice, world.id)  # the call persists: liquidation orders are queued
    working, _ = await h.sim.orders.list(h.alice, account_id, status="open")
    assert [(row.source, row.side, row.type, row.reduce_only) for row in working] == [("system", "buy", "market", True)]
    assert "liquidation" in [kind for _, kind, _, _ in h.notices]

    await h.sim.replay.step(h.alice, world.id)  # and fill at the next open
    after = await h.sim.accounts.detail(h.alice, account_id)
    covered = working[0].qty
    assert covered is not None and D(0) < covered < D(150)
    assert after.positions[0].qty == D(-150) + covered
    assert not after.in_margin_call
    assert after.valuation.equity >= after.valuation.maintenance_requirement * D("1.1") - D("140")
    await assert_books_reconcile(h, account_id)
    ledger, _ = await h.sim.orders.ledger(h.alice, account_id, kind="borrow_fee")
    assert len(ledger) == 4 and all(row.amount < 0 for row in ledger)
    assert after.account.financing == sum((row.amount for row in ledger), D(0))


async def test_dividend_is_paid_on_its_ex_date(h: Harness) -> None:
    days = await scripted(h, [100.0, 100.0, 100.0, 100.0])
    h.market.add_action("AAA", days[2], "dividend", 0.5)
    world = await replay_world(h, h.alice)
    holder = (await open_account(h, h.alice, world.id, name="holder")).account.id
    late = (await open_account(h, h.alice, world.id, name="late")).account.id
    await h.sim.orders.submit(h.alice, holder, buy(10))
    await h.sim.replay.step(h.alice, world.id)  # bought at the open of day 1
    assert (await h.sim.orders.ledger(h.alice, holder, kind="dividend"))[0] == []

    await h.sim.orders.submit(h.alice, late, buy(10))  # will be bought on the ex-date itself
    await h.sim.replay.step(h.alice, world.id)
    paid, _ = await h.sim.orders.ledger(h.alice, holder, kind="dividend")
    assert [(row.amount, row.ref_id) for row in paid] == [(D("5.00"), "AAA")]
    assert (await h.sim.accounts.get(h.alice, holder)).dividends == D("5.00")
    assert (await h.sim.orders.ledger(h.alice, late, kind="dividend"))[0] == []
    await h.sim.replay.step(h.alice, world.id)
    assert len((await h.sim.orders.ledger(h.alice, holder, kind="dividend"))[0]) == 1  # paid once
    assert await assert_books_reconcile(h, holder) == D("9005.00")
    await assert_books_reconcile(h, late)


async def test_interrupted_step_restarts_without_repeating_accounts(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    days = await scripted(h, [100.0, 101.0, 102.0])
    world = await replay_world(h, h.alice)
    first = (await open_account(h, h.alice, world.id, name="first")).account.id
    second = (await open_account(h, h.alice, world.id, name="second")).account.id
    for account_id in (first, second):
        await h.sim.orders.submit(h.alice, account_id, buy(10))

    original = ReplayService._process_account
    calls: list[int] = []

    async def crash_on_second(self: ReplayService, account_id: int, plan: object, market: object) -> object:
        calls.append(account_id)
        if account_id == second and calls.count(second) == 1:
            raise RuntimeError("simulated crash between accounts")
        return await original(self, account_id, plan, market)  # type: ignore[arg-type]

    monkeypatch.setattr(ReplayService, "_process_account", crash_on_second)
    with pytest.raises(RuntimeError):
        await h.sim.replay.step(h.alice, world.id)
    interrupted = await h.sim.worlds.view(h.alice, world.id)
    assert interrupted.last_session == days[0] and interrupted.phase == "idle"  # the cursor moves last
    assert await assert_books_reconcile(h, first) == D("8990.00")
    assert await assert_books_reconcile(h, second) == D("10000.00")

    result = await h.sim.replay.step(h.alice, world.id)
    assert result.steps == 1 and result.world.last_session == days[1]
    assert calls == [first, second, second]  # the first account was not processed again
    for account_id in (first, second):
        assert await assert_books_reconcile(h, account_id) == D("8990.00")
        async with h.db.read_session() as session:
            assert (
                await session.scalar(select(func.count()).select_from(Fill).where(Fill.account_id == account_id)) == 1
            )
            snapshots = await session.scalar(
                select(func.count()).select_from(EquitySnapshot).where(EquitySnapshot.account_id == account_id)
            )
            assert snapshots == 2  # the base snapshot and one end-of-day snapshot


async def test_parallel_submissions_never_corrupt_cash(h: Harness) -> None:
    await scripted(h, [100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id

    async def attempt(index: int) -> str:
        try:
            await h.sim.orders.submit(h.alice, account_id, buy(10, client_order_id=f"c{index}"))
        except OrderRejected as rejected:
            return rejected.code
        return "accepted"

    cash_moves = [h.sim.accounts.deposit(h.alice, account_id, D("10")) for _ in range(5)]
    outcomes, _ = await asyncio.gather(
        asyncio.gather(*(attempt(index) for index in range(20))), asyncio.gather(*cash_moves)
    )
    # Each order reserves 10 x 100 x 1.02 = 1020; the deposits interleave, so nine or ten fit.
    accepted = outcomes.count("accepted")
    assert accepted in (9, 10) and outcomes.count("insufficient_buying_power") == 20 - accepted
    assert await assert_books_reconcile(h, account_id) == D("10050.00")

    await h.sim.replay.step(h.alice, world.id)
    assert await assert_books_reconcile(h, account_id) == D("10050.00") - accepted * D("1000.00")
    async with h.db.read_session() as session:
        account = await session.get(Account, account_id)
        ledger_rows = await session.scalar(
            select(func.count()).select_from(CashTransaction).where(CashTransaction.account_id == account_id)
        )
    assert account is not None and account.cash >= 0
    assert ledger_rows == 1 + 5 + accepted


async def test_replace_is_validated_like_a_new_order(h: Harness) -> None:
    await scripted(h, [100.0, (100, 100, 100, 100, 1e6), 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    order = (
        await h.sim.orders.submit(
            h.alice, account_id, buy(50, type=OrderType.LIMIT, limit_price=D(90), tif=TimeInForce.GTC)
        )
    ).order
    with pytest.raises(OrderRejected) as too_big:
        await h.sim.orders.replace(h.alice, account_id, order.id, OrderReplace(qty=D(500)))
    assert too_big.value.code == "insufficient_buying_power"
    with pytest.raises(OrderRejected) as wrong_field:
        await h.sim.orders.replace(h.alice, account_id, order.id, OrderReplace(stop_price=D(80)))
    assert wrong_field.value.code == "invalid_price"
    unchanged = (await h.sim.orders.detail(h.alice, account_id, order.id)).order
    assert (unchanged.qty, unchanged.limit_price, unchanged.status) == (D(50), D(90), "new")

    grown = await h.sim.orders.replace(h.alice, account_id, order.id, OrderReplace(qty=D(100), limit_price=D(100)))
    assert (grown.qty, grown.limit_price) == (D(100), D(100))
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.orders.detail(h.alice, account_id, order.id)).order.status == "filled"
    assert await assert_books_reconcile(h, account_id) == D("0.00")


async def test_close_position_flattens_and_cancels_resting_orders(h: Harness) -> None:
    await scripted(h, [100.0, 100.0, 103.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, buy(10))
    await h.sim.replay.step(h.alice, world.id)
    resting = await h.sim.orders.submit(
        h.alice, account_id, sell(10, type=OrderType.LIMIT, limit_price=D(150), tif=TimeInForce.GTC)
    )
    closing = await h.sim.orders.close_position(h.alice, account_id, "aaa")
    assert (closing.order.side, closing.order.qty, closing.order.reduce_only) == ("sell", D(10), True)
    assert (await h.sim.orders.detail(h.alice, account_id, resting.order.id)).order.status == "canceled"
    await h.sim.replay.step(h.alice, world.id)
    assert (await h.sim.accounts.detail(h.alice, account_id)).positions == []
    assert await assert_books_reconcile(h, account_id) == D("10030.00")
    with pytest.raises(NotFound) as flat:
        await h.sim.orders.close_position(h.alice, account_id, "AAA")
    assert flat.value.code == "position_not_found"


async def test_gtc_orders_carry_an_expiry(h: Harness) -> None:
    await scripted(h, [100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    order = (
        await h.sim.orders.submit(
            h.alice, account_id, buy(1, type=OrderType.LIMIT, limit_price=D(50), tif=TimeInForce.GTC)
        )
    ).order
    assert order.expires_ts == world.now + timedelta(days=90)
