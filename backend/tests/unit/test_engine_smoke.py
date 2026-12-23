"""First-pass checks of the simulation engine (a fuller suite lives in test_engine_*.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.engine import book
from app.engine.types import (
    AccountSettings,
    AccountState,
    Bar,
    BracketLeg,
    CommissionModel,
    Effects,
    InstrumentInfo,
    OrderRequest,
    OrderStatus,
    OrderType,
    Quote,
    Side,
    TimeInForce,
)

D = Decimal
T0 = datetime(2024, 1, 2, tzinfo=UTC)
AAPL = InstrumentInfo("AAPL")
INSTR = {"AAPL": AAPL, "MSFT": InstrumentInfo("MSFT")}
ZERO_COST = AccountSettings(slippage_bps=D(0))


def day(n: int) -> datetime:
    return T0 + timedelta(days=n)


def bar(n: int, o: float, h: float, low: float, c: float, v: float = 1e6) -> Bar:
    return Bar(day(n), o, h, low, c, v)


def acct(cash: str = "10000.00", kind: str = "cash", settings: AccountSettings = ZERO_COST) -> AccountState:
    return AccountState(kind=kind, cash=D(cash), settings=settings, net_deposits=D(cash))


def submit(state, req, ref="100", n=0, marks=None):
    eff = Effects()
    order = book.submit_order(state, req, INSTR[req.symbol], D(ref), marks or {}, day(n), eff)
    return order, eff


def step(state, n, bars, marks=None):
    eff = Effects()
    book.process_bar(state, INSTR, bars, marks or {}, day(n), day(n), eff)
    book.end_of_bar(state, day(n), eff)
    return eff


def check_ledger(state, effects_list, start_cash):
    total = D(start_cash)
    for eff in effects_list:
        for entry in eff.cash:
            total += entry.amount
            assert entry.balance_after == total
    assert total == state.cash


def test_market_buy_then_sell_reconciles():
    state = acct()
    o1, e1 = submit(state, OrderRequest("AAPL", Side.BUY, qty=D(10)))
    assert o1.status is OrderStatus.NEW
    e2 = step(state, 1, {"AAPL": bar(1, 101, 105, 99, 104)})
    assert o1.status is OrderStatus.FILLED and o1.avg_fill_price == D("101")
    assert state.cash == D("8990.00")
    pos = state.positions["AAPL"]
    assert pos.qty == 10 and pos.cost_basis == D("1010.00")
    o2, e3 = submit(state, OrderRequest("AAPL", Side.SELL, qty=D(4)), ref="104", n=1)
    e4 = step(state, 2, {"AAPL": bar(2, 110, 111, 108, 109)})
    assert e4.fills[0].realized_pnl == D("36.00")  # 4 * (110 - 101)
    assert state.positions["AAPL"].cost_basis == D("606.00")
    o3, e5 = submit(state, OrderRequest("AAPL", Side.SELL, qty=D(6)), ref="109", n=2)
    e6 = step(state, 3, {"AAPL": bar(3, 90, 95, 89, 94)})
    assert "AAPL" not in state.positions
    assert state.realized_pnl == D("36.00") + D("-66.00")
    assert state.cash == D("10000.00") + state.realized_pnl
    check_ledger(state, [e1, e2, e3, e4, e5, e6], "10000.00")


def test_cost_basis_removed_pro_rata_exactly():
    state = acct("100000.00")
    for n, (qty, price) in enumerate([(3, 10.01), (3, 10.02), (1, 10.03)]):
        submit(state, OrderRequest("AAPL", Side.BUY, qty=D(qty)), ref=str(price), n=n)
        step(state, n + 1, {"AAPL": bar(n + 1, price, price, price, price)})
    pos = state.positions["AAPL"]
    assert pos.qty == 7 and pos.cost_basis == D("70.12")
    realized = D(0)
    for n in range(3, 10):
        submit(state, OrderRequest("AAPL", Side.SELL, qty=D(1)), ref="11", n=n)
        eff = step(state, n + 1, {"AAPL": bar(n + 1, 11, 11, 11, 11)})
        realized += eff.fills[0].realized_pnl
    assert "AAPL" not in state.positions
    assert realized == D("77.00") - D("70.12") == state.realized_pnl


def test_limit_gap_and_touch():
    state = acct()
    o, _ = submit(
        state, OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D("95"), tif=TimeInForce.GTC)
    )
    step(state, 1, {"AAPL": bar(1, 100, 101, 96, 97)})
    assert o.status is OrderStatus.NEW
    step(state, 2, {"AAPL": bar(2, 97, 98, 95, 96)})
    assert o.status is OrderStatus.FILLED and o.avg_fill_price == D("95")
    o2, _ = submit(
        state,
        OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D("95"), tif=TimeInForce.GTC),
        ref="96",
        n=2,
    )
    step(state, 3, {"AAPL": bar(3, 90, 93, 89, 92)})
    assert o2.avg_fill_price == D("90")  # gap: price improvement at the open


def test_day_order_expires_after_one_bar():
    state = acct()
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D("50")))
    step(state, 1, {"AAPL": bar(1, 100, 101, 96, 97)})
    assert o.status is OrderStatus.EXPIRED


def test_stop_gap_fills_at_open_with_slippage():
    state = acct(settings=AccountSettings(slippage_bps=D(10)))
    submit(state, OrderRequest("AAPL", Side.BUY, qty=D(10)))
    step(state, 1, {"AAPL": bar(1, 100, 100, 100, 100)})
    stop, _ = submit(
        state, OrderRequest("AAPL", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D("95"), tif=TimeInForce.GTC), n=1
    )
    step(state, 2, {"AAPL": bar(2, 90, 91, 88, 89)})
    assert stop.status is OrderStatus.FILLED
    assert stop.avg_fill_price == D("89.91")  # 90 less 10 bps


def test_bracket_stop_loss_wins_on_entry_bar():
    state = acct()
    req = OrderRequest(
        "AAPL", Side.BUY, qty=D(10), stop_loss=BracketLeg(pct=D("0.05")), take_profit=BracketLeg(pct=D("0.05"))
    )
    parent, eff0 = submit(state, req)
    assert [o.status for o in eff0.new_orders] == [OrderStatus.NEW, OrderStatus.HELD, OrderStatus.HELD]
    eff = step(state, 1, {"AAPL": bar(1, 100, 106, 94, 100)})
    assert parent.status is OrderStatus.FILLED
    sl, tp = eff0.new_orders[1], eff0.new_orders[2]
    assert sl.status is OrderStatus.FILLED and sl.avg_fill_price == D("95")
    assert tp.status is OrderStatus.CANCELED
    assert "AAPL" not in state.positions and state.realized_pnl == D("-50.00")
    assert len(eff.fills) == 2


def test_bracket_take_profit_on_later_bar():
    state = acct()
    req = OrderRequest(
        "AAPL", Side.BUY, qty=D(10), stop_loss=BracketLeg(pct=D("0.05")), take_profit=BracketLeg(pct=D("0.05"))
    )
    parent, eff0 = submit(state, req)
    step(state, 1, {"AAPL": bar(1, 100, 101, 99, 100)})
    sl, tp = eff0.new_orders[1], eff0.new_orders[2]
    assert sl.status is OrderStatus.NEW and tp.status is OrderStatus.NEW and tp.limit_price == D("105")
    step(state, 2, {"AAPL": bar(2, 101, 107, 100, 106)})
    assert tp.status is OrderStatus.FILLED and sl.status is OrderStatus.CANCELED
    assert state.realized_pnl == D("50.00")


def test_cash_account_buy_is_clipped_when_price_gaps_up():
    state = acct("1000.00", settings=AccountSettings(slippage_bps=D(0), allow_fractional=False))
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, qty=D(9)))  # 9 * 100 * 1.02 = 918 <= 1000
    assert o.status is OrderStatus.NEW
    step(state, 1, {"AAPL": bar(1, 150, 151, 149, 150)})
    assert o.filled_qty == 6 and o.status is OrderStatus.CANCELED and o.reject_reason == "insufficient_funds"
    assert state.cash == D("100.00")


def test_buying_power_rejection_and_reservation():
    state = acct("1000.00")
    a, _ = submit(
        state, OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(6), limit_price=D("100"), tif=TimeInForce.GTC)
    )
    assert a.status is OrderStatus.NEW
    b, eff = submit(
        state, OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(5), limit_price=D("100"), tif=TimeInForce.GTC)
    )
    assert b.status is OrderStatus.REJECTED and b.reject_reason == "insufficient_buying_power"
    assert b.id not in state.orders


def test_cash_account_cannot_short():
    state = acct()
    o, _ = submit(state, OrderRequest("AAPL", Side.SELL, qty=D(1)))
    assert o.status is OrderStatus.REJECTED and o.reject_reason == "insufficient_position"


def test_margin_short_and_cover():
    settings = AccountSettings(slippage_bps=D(0), allow_short=True)
    state = acct("10000.00", kind="margin", settings=settings)
    o, _ = submit(state, OrderRequest("AAPL", Side.SELL, qty=D(50)))
    assert o.status is OrderStatus.NEW
    step(state, 1, {"AAPL": bar(1, 100, 101, 99, 100)})
    pos = state.positions["AAPL"]
    assert pos.qty == -50 and pos.cost_basis == D("5000.00") and state.cash == D("15000.00")
    val = book.valuation(state, {"AAPL": D("100")})
    assert val.equity == D("10000.00") and val.short_value == D("5000.00")
    assert val.buying_power == D("15000.00")  # (10000 - 0.5*5000) / 0.5
    c, _ = submit(state, OrderRequest("AAPL", Side.BUY, qty=D(50)), n=1)
    step(state, 2, {"AAPL": bar(2, 90, 91, 89, 90)})
    assert state.realized_pnl == D("500.00") and "AAPL" not in state.positions


def test_margin_call_then_liquidation():
    settings = AccountSettings(slippage_bps=D(0))
    state = acct("10000.00", kind="margin", settings=settings)
    submit(state, OrderRequest("AAPL", Side.BUY, qty=D(195)))  # ~2x leverage
    step(state, 1, {"AAPL": bar(1, 100, 100, 100, 100)})
    assert state.cash == D("-9500.00")
    eff = Effects()
    val = book.evaluate_margin(state, INSTR, {"AAPL": D("60")}, day(2), eff, liquidate=False)
    assert val.margin_call and state.margin_call_since_ts == day(2)
    eff = Effects()
    book.evaluate_margin(state, INSTR, {"AAPL": D("60")}, day(3), eff, liquidate=True)
    assert len(eff.new_orders) == 1 and eff.new_orders[0].reduce_only
    liq = eff.new_orders[0]
    step(state, 4, {"AAPL": bar(4, 60, 60, 60, 60)}, marks={"AAPL": D("60")})
    assert liq.status is OrderStatus.FILLED
    val = book.valuation(state, {"AAPL": D("60")})
    assert not val.margin_call


def test_notional_order_and_commission():
    settings = AccountSettings(slippage_bps=D(0), commission=CommissionModel("percent", D("0.001"), D("1.00")))
    state = acct("10000.00", settings=settings)
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, notional=D("1000")))
    step(state, 1, {"AAPL": bar(1, 33.33, 34, 33, 33.5)})
    assert o.status is OrderStatus.FILLED
    assert o.filled_qty == D("30.003000")
    assert state.fees_paid == D("1.00")
    assert state.cash == D("10000.00") - o.filled_notional - D("1.00")


def test_dividend_and_split():
    state = acct()
    submit(state, OrderRequest("AAPL", Side.BUY, qty=D(10)))
    step(state, 1, {"AAPL": bar(1, 100, 100, 100, 100)})
    eff = Effects()
    assert book.apply_dividend(state, "AAPL", D("0.24"), day(2), eff) == D("2.40")
    assert state.dividends == D("2.40")
    stop, _ = submit(
        state, OrderRequest("AAPL", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D("80"), tif=TimeInForce.GTC), n=2
    )
    book.apply_split(state, AAPL, D(4), day(3), Effects())
    assert state.positions["AAPL"].qty == 40 and state.positions["AAPL"].cost_basis == D("1000.00")
    assert stop.qty == 40 and stop.stop_price == D("20")


def test_quote_matching_respects_observation_time_and_open_gap():
    state = acct()
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, qty=D(10)))
    stale = Quote(ts=day(0) - timedelta(minutes=1), observed_at=day(0) - timedelta(seconds=1), price=100.0)
    eff = Effects()
    book.process_quote(state, AAPL, stale, {}, day(0), eff)
    assert o.status is OrderStatus.NEW  # the quote predates the order
    session_start = day(1) + timedelta(hours=14, minutes=30)
    q = Quote(
        ts=session_start + timedelta(minutes=5),
        observed_at=session_start + timedelta(minutes=5),
        price=103.0,
        session_open=101.5,
        session_start=session_start,
    )
    book.process_quote(state, AAPL, q, {}, q.observed_at, eff)
    assert o.status is OrderStatus.FILLED and o.avg_fill_price == D("101.5")  # official open, not the later quote


def test_ioc_limit_cancels_when_not_marketable():
    state = acct()
    o, _ = submit(
        state, OrderRequest("AAPL", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D("90"), tif=TimeInForce.IOC)
    )
    step(state, 1, {"AAPL": bar(1, 100, 101, 80, 85)})
    assert o.status is OrderStatus.CANCELED


def test_remap_order_ids():
    state = acct()
    state.next_order_id = -1000
    req = OrderRequest("AAPL", Side.BUY, qty=D(10), stop_loss=BracketLeg(pct=D("0.05")))
    eff = Effects()
    parent = book.submit_order(state, req, AAPL, D("100"), {}, day(0), eff)
    child = eff.new_orders[1]
    book.remap_order_ids(state, eff, {parent.id: 7, child.id: 8})
    assert parent.id == 7 and child.id == 8 and child.parent_order_id == 7 and child.oco_group == "oco-7"
    assert set(state.orders) == {7, 8} and {e.order_id for e in eff.events} == {7, 8}
    assert [e.data for e in eff.events if e.order_id == 8] == [{"leg": "stop_loss", "parent": 7}]


def test_fractional_clip_spends_cash_exactly():
    state = acct("1000.00")
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, qty=D(9)))
    step(state, 1, {"AAPL": bar(1, 150, 151, 149, 150)})
    assert o.status is OrderStatus.CANCELED and o.reject_reason == "insufficient_funds"
    assert D("6.666") < o.filled_qty < D("6.667") and D("0.00") <= state.cash < D("0.02")


def test_whole_share_account_rejects_fractions():
    state = acct(settings=AccountSettings(slippage_bps=D(0), allow_fractional=False))
    o, _ = submit(state, OrderRequest("AAPL", Side.BUY, qty=D("1.5")))
    assert o.status is OrderStatus.REJECTED and o.reject_reason == "fractional_not_allowed"
