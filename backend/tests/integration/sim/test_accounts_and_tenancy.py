"""Accounts (settings, cash, reset, close, performance), quotas and tenant isolation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.core.errors import AppError, Conflict, NotFound, ValidationFailed
from app.engine.types import OrderRequest, Side
from app.sim.accounts import AccountCreate, AccountUpdate
from app.sim.orders import OrderReplace
from app.sim.worlds import WorldCreate, WorldUpdate
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.unit.sim.fakes import Harness

D = Decimal


async def test_account_settings_are_validated_through_the_engine_rules(h: Harness) -> None:
    accounts = h.sim.accounts
    created = await accounts.create(
        h.alice,
        AccountCreate(name="  Margin  one ", kind="margin", settings={"allow_short": True, "initial_margin": "0.4"}),
    )
    assert created.account.name == "Margin one" and created.account.world_id == 1
    assert created.settings.allow_short and created.settings.initial_margin == D("0.4")
    assert created.valuation.equity == D("100000.00") and created.valuation.buying_power == D("250000.00")
    assert created.account.starting_cash == D("100000.00")  # the configured default

    for bad, field in (
        ({"allow_short": True}, "settings.allow_short"),  # on a cash account
        ({"slippage_bps": "abc"}, "settings"),
        ({"slippage_bps": "-1"}, "settings.slippage_bps"),
        ({"commission": {"kind": "weird"}}, "settings.commission.kind"),
        ({"limit_fill": "maybe"}, "settings.limit_fill"),
        ({"max_open_orders": 100000}, "settings.max_open_orders"),
        ({"automation": {"kind": "bot"}}, "settings.automation"),
        ({"leverage": 10}, "settings.leverage"),
    ):
        with pytest.raises(ValidationFailed) as invalid:
            await accounts.create(h.alice, AccountCreate(name="x", settings=bad))
        assert invalid.value.code == "invalid_settings"
        assert invalid.value.details["fields"][0]["field"] == field
    for data in (AccountCreate(name=""), AccountCreate(name="x", kind="ira")):
        with pytest.raises(ValidationFailed):
            await accounts.create(h.alice, data)
    with pytest.raises(ValidationFailed) as too_much:
        await accounts.create(h.alice, AccountCreate(name="x", starting_cash=D("0.001")))
    assert too_much.value.code == "invalid_amount"

    updated = await accounts.update(
        h.alice, created.account.id, AccountUpdate(name="Renamed", settings={"slippage_bps": "3"}, is_public=True)
    )
    assert updated.account.name == "Renamed" and updated.account.is_public
    assert updated.settings.slippage_bps == D(3) and updated.settings.initial_margin == D("0.4")
    assert updated.settings.liquidity_guard  # public accounts always trade under the liquidity guard
    assert [detail.account.id for detail in await accounts.list(h.alice)] == [created.account.id]


async def test_deposits_and_withdrawals_are_ledger_rows_and_neutral_for_performance(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    await h.market.add_instrument("SPY")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 110.0, 110.0, 121.0])
    h.market.set_bars("SPY", D0, [400.0, 400.0, 404.0, 404.0, 408.04])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    accounts = h.sim.accounts
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(50)))
    await h.sim.replay.step(h.alice, world.id, 2)  # bought at 100, marked at 110: equity 10500

    funded = await accounts.deposit(h.alice, account_id, D("5000"), "top up")
    assert funded.account.net_deposits == D("15000.00") and funded.valuation.cash == D("10000.00")
    with pytest.raises(ValidationFailed) as too_much:
        await accounts.withdraw(h.alice, account_id, D("10000.01"))
    assert too_much.value.code == "insufficient_funds" and too_much.value.details == {"available": "10000.00"}
    with pytest.raises(ValidationFailed):
        await accounts.deposit(h.alice, account_id, D("-1"))
    after = await accounts.withdraw(h.alice, account_id, D("1000"))
    assert after.valuation.cash == D("9000.00") and after.net_pnl == D("500.00")
    ledger, _ = await h.sim.orders.ledger(h.alice, account_id)
    assert [(row.kind, row.amount) for row in ledger[:2]] == [("withdrawal", D("-1000.00")), ("deposit", D("5000.00"))]
    assert await assert_books_reconcile(h, account_id) == D("9000.00")

    await h.sim.replay.step(h.alice, world.id, 2)  # flat day, then 110 -> 121
    report = await accounts.performance(h.alice, account_id)
    # Equity: 10000, 10000, 10500, 14500 (4000 of it paid in), 15050. The flows do not count as return.
    assert report.metrics.periods == 4 and report.net_flow == pytest.approx(4000.0)
    assert report.curve == pytest.approx([1.0, 1.0, 1.05, 1.05, 1.05 * 15050 / 14500])
    assert report.metrics.total_return == pytest.approx(1.05 * 15050 / 14500 - 1)
    assert report.metrics.max_drawdown == 0.0
    assert report.metrics.volatility is None, "four returns are too few for a ratio"
    assert report.benchmark is not None and report.benchmark.symbol == "SPY"
    assert report.benchmark.metrics.total_return == pytest.approx(0.0201)
    assert report.benchmark.curve[0] == 1.0 and len(report.benchmark.curve) == 5
    assert report.trades.open == 1 and report.trades.closed == 0
    month = await accounts.equity(h.alice, account_id, range_="1m")
    assert [round(row.net_flow, 2) for row in month] == [0.0, 0.0, 0.0, 4000.0, 0.0]
    with pytest.raises(ValidationFailed):
        await accounts.equity(h.alice, account_id, range_="5y")


async def test_reset_starts_over_and_close_freezes_the_account(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(10)))
    await h.sim.replay.step(h.alice, world.id)
    resting = await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))

    fresh = await h.sim.accounts.reset(h.alice, account_id, starting_cash=D("2500"))
    assert fresh.account.reset_count == 1 and fresh.valuation.equity == D("2500.00") and fresh.positions == []
    assert (await h.sim.orders.list(h.alice, account_id))[0] == []
    ledger, _ = await h.sim.orders.ledger(h.alice, account_id)
    assert [(row.kind, row.amount) for row in ledger] == [("reset", D("2500.00"))]
    assert len(await h.sim.accounts.equity(h.alice, account_id)) == 1
    with pytest.raises(NotFound):
        await h.sim.orders.detail(h.alice, account_id, resting.order.id)

    order = await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    closed = await h.sim.accounts.close(h.alice, account_id)
    assert closed.account.status == "closed" and closed.open_orders == 0
    assert (await h.sim.orders.detail(h.alice, account_id, order.order.id)).order.status == "canceled"
    with pytest.raises(AppError) as refused:
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    assert refused.value.code == "account_closed"
    with pytest.raises(Conflict):
        await h.sim.accounts.deposit(h.alice, account_id, D(1))
    assert await h.sim.accounts.list(h.alice) == []
    assert len(await h.sim.accounts.list(h.alice, include_closed=True)) == 1
    await h.sim.replay.step(h.alice, world.id)  # a closed account no longer takes part in steps
    assert len(await h.sim.accounts.equity(h.alice, account_id)) == 1


@pytest.mark.settings(max_worlds_per_user=0)
async def test_a_server_without_replay_worlds_says_that_replay_is_turned_off(h: Harness) -> None:
    with pytest.raises(Conflict) as refused:
        await replay_world(h, h.alice)
    assert refused.value.code == "world_limit_reached"
    assert refused.value.message == "Historical replay is turned off on this server."


@pytest.mark.settings(max_worlds_per_user=2, max_accounts_per_user=2)
async def test_quotas(h: Harness) -> None:
    first = await replay_world(h, h.alice)
    await replay_world(h, h.alice)
    with pytest.raises(Conflict) as worlds_full:
        await replay_world(h, h.alice)
    assert worlds_full.value.code == "world_limit_reached"
    await replay_world(h, h.bob)  # quotas are per user

    kept = await open_account(h, h.alice, first.id)
    spare = await open_account(h, h.alice, 1)
    with pytest.raises(Conflict) as accounts_full:
        await open_account(h, h.alice, 1)
    assert accounts_full.value.code == "account_limit_reached"
    await h.sim.accounts.close(h.alice, spare.account.id)
    await open_account(h, h.alice, 1)  # a closed account frees its slot
    await h.sim.worlds.delete(h.alice, first.id)  # deleting a world takes its accounts along
    with pytest.raises(NotFound):
        await h.sim.accounts.get(h.alice, kept.account.id)
    await replay_world(h, h.alice)


async def test_every_service_hides_another_users_resources(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0, 100.0, 100.0])
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    order_id = (await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))).order.id
    sim, bob = h.sim, h.bob
    request = OrderRequest("AAA", Side.BUY, qty=D(1))

    attempts: dict[str, Callable[[], Awaitable[Any]]] = {
        "accounts.detail": lambda: sim.accounts.detail(bob, account_id),
        "accounts.get": lambda: sim.accounts.get(bob, account_id),
        "accounts.positions": lambda: sim.accounts.positions(bob, account_id),
        "accounts.update": lambda: sim.accounts.update(bob, account_id, AccountUpdate(name="mine")),
        "accounts.deposit": lambda: sim.accounts.deposit(bob, account_id, D(1)),
        "accounts.withdraw": lambda: sim.accounts.withdraw(bob, account_id, D(1)),
        "accounts.reset": lambda: sim.accounts.reset(bob, account_id),
        "accounts.close": lambda: sim.accounts.close(bob, account_id),
        "accounts.equity": lambda: sim.accounts.equity(bob, account_id),
        "accounts.performance": lambda: sim.accounts.performance(bob, account_id),
        "accounts.create": lambda: sim.accounts.create(bob, AccountCreate(name="x", world_id=world.id)),
        "orders.preview": lambda: sim.orders.preview(bob, account_id, request),
        "orders.submit": lambda: sim.orders.submit(bob, account_id, request),
        "orders.replace": lambda: sim.orders.replace(bob, account_id, order_id, OrderReplace(qty=D(2))),
        "orders.cancel": lambda: sim.orders.cancel(bob, account_id, order_id),
        "orders.cancel_all": lambda: sim.orders.cancel_all(bob, account_id),
        "orders.close_position": lambda: sim.orders.close_position(bob, account_id, "AAA"),
        "orders.list": lambda: sim.orders.list(bob, account_id),
        "orders.detail": lambda: sim.orders.detail(bob, account_id, order_id),
        "orders.fills": lambda: sim.orders.fills(bob, account_id),
        "orders.ledger": lambda: sim.orders.ledger(bob, account_id),
        "orders.trades": lambda: sim.orders.trades(bob, account_id),
        "worlds.view": lambda: sim.worlds.view(bob, world.id),
        "worlds.get": lambda: sim.worlds.get(bob, world.id),
        "worlds.update": lambda: sim.worlds.update(bob, world.id, WorldUpdate(name="mine")),
        "worlds.delete": lambda: sim.worlds.delete(bob, world.id),
        "replay.step": lambda: sim.replay.step(bob, world.id),
        "replay.play": lambda: sim.replay.play(bob, world.id),
        "replay.pause": lambda: sim.replay.pause(bob, world.id),
        "replay.run_to": lambda: sim.replay.run_to(bob, world.id, date(2024, 6, 5)),
        "market_for": lambda: sim.market_for(bob, world.id),
        "automation.claim": lambda: sim.automation.claim(account_id, "bot", 1, user_id=bob),
        "automation.holder": lambda: sim.automation.holder(account_id, user_id=bob),
        "automation.cancel": lambda: sim.automation.cancel_automation_orders(account_id, user_id=bob),
    }
    for name, attempt in attempts.items():
        with pytest.raises(NotFound) as hidden:
            await attempt()
        assert hidden.value.status_code == 404, name

    # An order of alice's other account is not reachable through one of her accounts either.
    other = (await open_account(h, h.alice, world.id, name="other")).account.id
    with pytest.raises(NotFound):
        await sim.orders.detail(h.alice, other, order_id)
    with pytest.raises(NotFound):
        await sim.orders.cancel(h.alice, other, order_id)

    # Nothing changed, and nothing of alice's shows up in bob's lists.
    untouched = await sim.accounts.detail(h.alice, account_id)
    assert untouched.account.name == "Test" and untouched.open_orders == 1
    assert (await sim.worlds.view(h.alice, world.id)).last_session == D0
    assert await sim.accounts.list(bob) == [] and len(await sim.worlds.list(bob)) == 1
    await sim.worlds.create(bob, WorldCreate(start=D0))
    assert world.id not in [view.id for view in await sim.worlds.list(bob)]
