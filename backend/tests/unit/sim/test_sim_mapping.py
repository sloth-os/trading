"""The ORM <-> engine conversion: what the engine changes is what gets stored, exactly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core.config import Settings
from app.db.models.sim import Account, CashTransaction, Fill, OrderEvent, Position
from app.db.models.sim import Order as OrderRow
from app.db.session import Database
from app.engine import book
from app.engine.types import Bar, BracketLeg, Effects, OrderRequest, OrderStatus, OrderType, Side, TimeInForce
from app.main import ensure_live_world
from app.sim.mapping import (
    AutomationClaim,
    account_settings,
    automation_claim,
    effects_empty,
    instrument_info,
    load_state,
    persist,
)
from tests.unit.sim.fakes import FakeClock, FakeMarketData, make_user

D = Decimal
T0 = datetime(2024, 6, 3, 20, 0, tzinfo=UTC)


async def seeded(db: Database, settings: Settings) -> tuple[int, FakeMarketData]:
    await ensure_live_world(db, settings)
    user_id = await make_user(db, "alice")
    market = FakeMarketData(db, FakeClock(T0))
    async with db.write_session() as session:
        account = Account(
            user_id=user_id,
            world_id=1,
            name="Books",
            kind="margin",
            starting_cash=D("10000.00"),
            cash=D("10000.00"),
            net_deposits=D("10000.00"),
            settings={
                "slippage_bps": "0",
                "allow_short": True,
                "commission": {"kind": "per_share", "rate": "0.005", "minimum": "1.00"},
                "automation": {"kind": "bot", "ref_id": "7"},
            },
        )
        session.add(account)
        await session.flush()
        return account.id, market


async def test_state_round_trips_through_the_database(db: Database, settings: Settings) -> None:
    account_id, market = await seeded(db, settings)
    ref = await market.add_instrument("AAA")

    async with db.write_session() as session:
        loaded = await load_state(session, account_id)
        assert loaded.state.settings.commission.minimum == D("1.00") and loaded.state.settings.allow_short
        info = loaded.add_instrument(ref)
        effects = Effects()
        entry = book.submit_order(
            loaded.state,
            OrderRequest(
                "AAA",
                Side.BUY,
                qty=D("12.5"),
                client_order_id="c-1",
                note="why",
                stop_loss=BracketLeg(pct=D("0.05")),
                take_profit=BracketLeg(price=D("120.1234")),
            ),
            info,
            D("100.1234"),
            {},
            T0,
            effects,
        )
        assert entry.id < 0  # a placeholder until the row exists
        persisted = await persist(session, loaded, effects)
        parent, stop, target = persisted.new_orders
        assert entry.id == parent.id > 0
        assert (stop.parent_order_id, target.parent_order_id) == (parent.id, parent.id)
        assert stop.oco_group == target.oco_group == f"oco-{parent.id}"
        assert set(loaded.state.orders) == {parent.id, stop.id, target.id}

    # A second unit of work sees exactly what the engine left behind and can go on from there.
    open_ts, close_ts = T0 + timedelta(hours=17, minutes=30), T0 + timedelta(days=1)
    async with db.write_session() as session:
        loaded = await load_state(session, account_id)
        order = loaded.state.orders[parent.id]
        assert (order.qty, order.ref_price, order.client_order_id, order.note) == (
            D("12.5"),
            D("100.1234"),
            "c-1",
            "why",
        )
        assert order.submitted_ts == T0 and order.status is OrderStatus.NEW and order.type is OrderType.MARKET
        held = loaded.state.orders[stop.id]
        assert held.status is OrderStatus.HELD and held.meta == {"leg": "stop_loss", "pct": "0.05"}
        assert held.tif is TimeInForce.GTC and held.reduce_only and held.parent_order_id == parent.id
        assert loaded.instruments["AAA"] == instrument_info(ref)

        effects = Effects()
        bar = Bar(open_ts, 101.5, 103.0, 100.0, 102.0, 1e6)
        book.process_bar(loaded.state, loaded.instruments, {"AAA": bar}, {}, open_ts, close_ts, effects)
        persisted = await persist(session, loaded, effects)
        assert not persisted.new_orders and {row.id for row in persisted.orders} == {parent.id, stop.id, target.id}
        assert [fill.id > 0 for fill in persisted.fills] == [True] and persisted.account_changed

    async with db.read_session() as session:
        loaded = await load_state(session, account_id)
        state, account = loaded.state, loaded.account
        position = state.positions["AAA"]
        assert (position.qty, position.cost_basis, position.opened_ts) == (D("12.5"), D("1268.75"), open_ts)
        assert state.cash == account.cash == D("10000.00") - D("1268.75") - D("1.00")
        assert state.fees_paid == account.fees_paid == D("1.00") and account.version == 2
        assert set(state.orders) == {stop.id, target.id}  # only open orders are loaded
        assert state.orders[stop.id].stop_price == D("96.425") and state.orders[stop.id].status is OrderStatus.NEW
        assert automation_claim(account.settings) == AutomationClaim("bot", "7")
        assert account_settings(account.settings) == state.settings

        fill = (await session.scalars(select(Fill))).one()
        assert (fill.order_id, fill.qty, fill.price, fill.notional, fill.commission) == (
            parent.id,
            D("12.5"),
            D("101.5"),
            D("1268.75"),
            D("1.00"),
        )
        assert fill.ts == open_ts and fill.market_ts == open_ts
        ledger = (await session.scalars(select(CashTransaction).order_by(CashTransaction.id))).all()
        assert [(row.kind, row.amount, row.balance_after, row.ref_id) for row in ledger] == [
            ("trade", D("-1268.75"), D("8731.25"), str(parent.id)),
            ("commission", D("-1.00"), D("8730.25"), str(parent.id)),
        ]
        events = (await session.scalars(select(OrderEvent).order_by(OrderEvent.id))).all()
        assert [(event.order_id, event.kind) for event in events] == [
            (parent.id, "accepted"),
            (stop.id, "accepted"),
            (target.id, "accepted"),
            (parent.id, "fill"),
            (stop.id, "activated"),
            (target.id, "activated"),
        ]
        stored = await session.get(OrderRow, parent.id)
        assert stored is not None and stored.status == "filled" and stored.avg_fill_price == D("101.5")
        assert isinstance(stored.filled_notional, Decimal) and stored.closed_ts == open_ts


async def test_position_rows_follow_the_engine_through_zero(db: Database, settings: Settings) -> None:
    account_id, market = await seeded(db, settings)
    ref = await market.add_instrument("AAA")

    async def trade(side: Side, qty: int, price: str, when: datetime) -> None:
        async with db.write_session() as session:
            loaded = await load_state(session, account_id)
            info = loaded.add_instrument(ref)
            effects = Effects()
            order = book.submit_order(
                loaded.state, OrderRequest("AAA", side, qty=D(qty)), info, D(price), {}, when, effects
            )
            assert order.status is OrderStatus.NEW
            book.apply_fill(loaded.state, order, D(qty), D(price), when, when, effects)
            order.status = OrderStatus.FILLED
            await persist(session, loaded, effects)

    await trade(Side.BUY, 10, "100", T0)
    await trade(Side.SELL, 25, "110", T0 + timedelta(days=1))  # through zero: closes 10, opens a short of 15
    async with db.read_session() as session:
        row = (await session.scalars(select(Position))).one()
        assert (row.qty, row.cost_basis, row.opened_ts) == (D(-15), D("1650.00"), T0 + timedelta(days=1))
    await trade(Side.BUY, 15, "100", T0 + timedelta(days=2))
    async with db.read_session() as session:
        assert (await session.scalars(select(Position))).all() == []  # deleted when flat
        account = await session.get(Account, account_id)
        assert account is not None and account.realized_pnl == D("100.00") + D("150.00")


def test_effects_empty() -> None:
    effects = Effects()
    assert effects_empty(effects)
    effects.account_changed = True
    assert not effects_empty(effects)
