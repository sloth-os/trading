"""Hard risk limits count what is already on its way: working orders and the price a fill can really have."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from sqlalchemy import select

from app.ai.context import RiskLimits, ToolContext, TradePermission, build_tool_context
from app.ai.tools import ToolExecutor, tools_for
from app.core.config import Settings
from app.db.models import Order
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.llm.types import ToolCallPart
from app.sim.accounts import AccountCreate
from tests.unit.sim.fakes import Harness, make_harness

#: A Sunday: orders are accepted and wait for the next session, exactly like after the close.
CLOSED = datetime(2024, 12, 1, 15, 0, tzinfo=UTC)
PRICE = 100.0


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, CLOSED)
    for symbol in ("AAA", "BBB", "CCC"):
        await harness.market.add_instrument(symbol)
        harness.market.set_bars(symbol, date(2024, 10, 1), [PRICE] * 42)
        harness.market.set_quote(symbol, PRICE)
    yield harness
    await harness.sim.stop()


async def _account(h: Harness, *, margin: bool = False) -> int:
    options: dict[str, Any] = {"slippage_bps": "0"}
    if margin:
        options["allow_short"] = True
    detail = await h.sim.accounts.create(
        h.alice,
        AccountCreate(
            name="Test",
            kind="margin" if margin else "cash",
            starting_cash=Decimal(10_000),
            settings=options,
        ),
    )
    return detail.account.id


async def _context(h: Harness, account: int, risk: RiskLimits | None = None) -> ToolContext:
    return await build_tool_context(
        h.sim, h.db, h.alice, account_id=account, permission=TradePermission.EXECUTE, source="agent", risk=risk
    )


async def _call(ctx: ToolContext, name: str, **fields: Any) -> tuple[dict[str, Any], bool]:
    args: dict[str, Any] = {"account_id": None, "symbol": "AAA", "rationale": "Test order."}
    if name == "place_order":
        optional = ("quantity", "notional", "order_type", "limit_price", "stop_price", "trail_percent", "time_in_force")
        args.update(dict.fromkeys(optional), side="buy")
    args.update(fields)
    outcome = await ToolExecutor(ctx, tools_for("agent", permission=TradePermission.EXECUTE))(
        ToolCallPart(id="c1", name=name, args=args)
    )
    return json.loads(outcome.content), outcome.is_error


async def _limit(ctx: ToolContext, **fields: Any) -> str | None:
    """The limit that refused the order, ``None`` when it was submitted."""
    body, is_error = await _call(ctx, "place_order", **fields)
    if not is_error:
        return None
    assert body["error"]["code"] == "risk_limit", body
    return str(body["error"]["details"]["limit"])


async def _hold(h: Harness, account: int, qty: str, symbol: str = "AAA") -> None:
    """Give the account a position through a filled order of its owner."""
    h.clock.now = datetime(2024, 11, 27, 15, 0, tzinfo=UTC)
    await h.sim.orders.submit(h.alice, account, OrderRequest(symbol=symbol, side=Side.BUY, qty=Decimal(qty)))
    detail = await h.sim.accounts.detail(h.alice, account)
    if not detail.positions:
        await h.sim.live.tick()
        detail = await h.sim.accounts.detail(h.alice, account)
    assert [position.qty for position in detail.positions] == [Decimal(qty)]
    h.clock.now = CLOSED


async def test_waiting_buys_count_towards_the_position_limit(h: Harness) -> None:
    ctx = await _context(h, await _account(h))
    assert [await _limit(ctx, quantity=9) for _ in range(3)] == [None, None, "max_position_pct"]
    # Another symbol is a different position.
    assert await _limit(ctx, symbol="BBB", quantity=9) is None


async def test_waiting_orders_count_towards_the_leverage_limit(h: Harness) -> None:
    risk = RiskLimits(max_order_pct=0.6, max_position_pct=0.6, max_gross_leverage=1.0)
    ctx = await _context(h, await _account(h, margin=True), risk)
    assert await _limit(ctx, symbol="AAA", quantity=50) is None
    assert await _limit(ctx, symbol="BBB", notional=4000.0) is None
    assert await _limit(ctx, symbol="CCC", quantity=20) == "max_gross_leverage"


async def test_a_holding_cannot_be_sold_twice_while_the_first_sale_waits(h: Harness) -> None:
    account = await _account(h, margin=True)
    await _hold(h, account, "8")
    ctx = await _context(h, account)
    assert await _limit(ctx, side="sell", quantity=8) is None
    assert await _limit(ctx, side="sell", quantity=8) == "allow_short"
    # Flattening stays possible: a reduce-only order can never open a short position.
    body, is_error = await _call(ctx, "close_position")
    assert not is_error, body


async def test_a_sale_behind_a_waiting_close_would_open_a_short(h: Harness) -> None:
    account = await _account(h, margin=True)
    await _hold(h, account, "8")
    ctx = await _context(h, account)
    body, is_error = await _call(ctx, "close_position")
    assert not is_error, body
    assert await _limit(ctx, side="sell", quantity=8) == "allow_short"


async def test_order_size_uses_the_price_a_fill_can_have(h: Harness) -> None:
    risk = RiskLimits(allow_short=True, allowed_order_types=("market", "limit", "stop", "stop_limit"))
    ctx = await _context(h, await _account(h, margin=True), risk)
    # A sell limit far below the market fills at the market, so do a buy stop that is already triggered.
    assert await _limit(ctx, side="sell", quantity=50, order_type="limit", limit_price=1.0) == "max_order_pct"
    assert await _limit(ctx, quantity=50, order_type="stop", stop_price=1.0) == "max_order_pct"
    # A buy limit caps the price paid: its own price counts.
    assert await _limit(ctx, quantity=19, order_type="limit", limit_price=50.0) is None


async def test_an_existing_position_is_valued_at_the_market(h: Harness) -> None:
    account = await _account(h)
    await _hold(h, account, "20")
    ctx = await _context(h, account)
    assert await _limit(ctx, quantity=100, order_type="limit", limit_price=5.0) is None
    assert await _limit(ctx, quantity=100, order_type="limit", limit_price=5.0) == "max_position_pct"


async def _trading_day_later(h: Harness, account: int, price: float) -> None:
    """The next trading day: yesterday's close is in the equity curve and AAA trades at ``price``."""
    h.clock.now = datetime(2024, 11, 27, 21, 30, tzinfo=UTC)
    await h.sim.live.tick()
    h.clock.now = datetime(2024, 11, 29, 15, 0, tzinfo=UTC)
    h.market.set_quote("AAA", price)


async def test_the_daily_loss_limit_measures_losses_not_withdrawals(h: Harness) -> None:
    account = await _account(h)
    await _hold(h, account, "20")
    await _trading_day_later(h, account, 100.0)
    await h.sim.accounts.withdraw(h.alice, account, Decimal(2000))
    ctx = await _context(h, account)
    assert await _limit(ctx, symbol="BBB", quantity=1) is None


async def test_a_deposit_does_not_hide_a_loss_from_the_daily_limit(h: Harness) -> None:
    account = await _account(h)
    await _hold(h, account, "50")
    await _trading_day_later(h, account, 80.0)  # 1,000 of 10,000 lost
    ctx = await _context(h, account)
    assert await _limit(ctx, symbol="BBB", quantity=1) == "daily_loss_limit_pct"
    await h.sim.accounts.deposit(h.alice, account, Decimal(2000))
    ctx = await _context(h, account)
    assert await _limit(ctx, symbol="BBB", quantity=1) == "daily_loss_limit_pct"


async def test_an_order_whose_answer_was_lost_uses_the_order_budget(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model that repeats a call which seemed to time out must not get around the limit per run."""
    ctx = await _context(h, await _account(h), RiskLimits(max_orders_per_run=1))
    submit = h.sim.orders.submit

    async def slow_submit(*args: Any, **options: Any) -> Any:
        await submit(*args, **options)
        await asyncio.sleep(30)

    monkeypatch.setattr(h.sim.orders, "submit", slow_submit)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await _call(ctx, "place_order", quantity=1)
    monkeypatch.undo()
    assert await _limit(ctx, quantity=1) == "max_orders_per_run"


@hypothesis_settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    orders=st.lists(
        st.tuples(
            st.sampled_from(["AAA", "BBB", "CCC"]),
            st.sampled_from(["buy", "sell"]),
            st.integers(min_value=1, max_value=14),
            st.sampled_from([None, 60.0, 100.0, 140.0]),
        ),
        max_size=9,
    )
)
async def test_accepted_orders_never_break_the_limits_even_if_all_fill(
    h: Harness, orders: list[tuple[str, str, int, float | None]]
) -> None:
    risk = RiskLimits(allow_short=True, max_position_pct=0.2, max_gross_leverage=0.4)
    account = await _account(h, margin=True)
    ctx = await _context(h, account, risk)
    for symbol, side, quantity, price in orders:
        kind = {} if price is None else {"order_type": "limit", "limit_price": price}
        await _limit(ctx, symbol=symbol, side=side, quantity=quantity, **kind)
    async with h.db.read_session() as session:
        rows = (await session.scalars(select(Order).where(Order.account_id == account))).all()
    worst: dict[str, Decimal] = {}
    for symbol in ("AAA", "BBB", "CCC"):
        sides = {"buy": Decimal(0), "sell": Decimal(0)}
        for row in rows:
            if row.symbol == symbol and row.qty is not None:
                paid = row.limit_price if row.side == "buy" and row.limit_price else Decimal(100)
                sides[row.side] += row.qty * max(paid, row.limit_price or paid)
        worst[symbol] = max(sides.values())
        assert worst[symbol] <= 2000
    assert sum(worst.values()) <= 4000
    await h.sim.accounts.close(h.alice, account)
