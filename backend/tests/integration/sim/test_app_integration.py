"""The simulator inside the running application, on the real market data service in synthetic mode."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.api.state import AppContext
from app.engine.types import OrderRequest, Side
from app.marketdata.types import epoch_to_date
from app.sim.accounts import AccountCreate
from app.sim.service import Simulator
from app.sim.worlds import WorldCreate
from tests.conftest import ApiClient

D = Decimal


async def test_simulator_is_registered_and_trades_generated_instruments(
    context: AppContext, user_client: ApiClient
) -> None:
    simulator = context.simulator
    assert isinstance(simulator, Simulator) and context.market_data is simulator.market_data
    assert context.features["simulator"] and simulator.live.accepts_event in context.broadcast_filters
    user_id = int(user_client.user["id"])

    world = await simulator.worlds.create(
        user_id, WorldCreate(start=date(2023, 3, 1), end=date(2023, 3, 10), data_mode="synthetic")
    )
    market = simulator.market(world)
    assert (await market.bars("SYN-ALFA")).last_date == date(2023, 3, 1)
    reference = await market.reference_price("SYN-ALFA")
    assert reference is not None and reference > 0

    account = await simulator.accounts.create(
        user_id, AccountCreate(name="Synthetic", world_id=world.id, starting_cash=D("1000000"))
    )
    order = await simulator.orders.submit(user_id, account.account.id, OrderRequest("syn-alfa", Side.BUY, qty=D(10)))
    assert order.order.symbol == "SYN-ALFA" and order.order.ref_price == reference

    result = await simulator.replay.step(user_id, world.id, 3)
    assert result.steps == 3 and result.world.last_session == date(2023, 3, 6)
    detail = await simulator.accounts.detail(user_id, account.account.id)
    assert [position.qty for position in detail.positions] == [D(10)]
    filled = await simulator.orders.detail(user_id, account.account.id, order.order.id)
    assert filled.order.status == "filled" and filled.fills[0].market_ts is not None
    assert filled.fills[0].market_ts.date() == date(2023, 3, 2)  # the bar after the order's acceptance

    visible = await simulator.market(result.world).bars("SYN-ALFA", end=date(2023, 3, 31))
    assert all(epoch_to_date(int(ts)) <= date(2023, 3, 6) for ts in visible.ts)
    report = await simulator.accounts.performance(user_id, account.account.id)
    assert report.metrics.periods == 3 and report.benchmark is not None and report.benchmark.symbol == "SYN-MKTX"

    # A margin-call notice reaches the owner through the identity service's notifications.
    await simulator._deps.notify(user_id, "margin_call", "Margin call", "test", account.account.id)  # type: ignore[misc]
    notifications, _ = await context.identity.list_notifications(user_id, limit=5)
    assert [(item.kind, item.ref_type, item.ref_id) for item in notifications] == [
        ("margin_call", "account", str(account.account.id))
    ]
