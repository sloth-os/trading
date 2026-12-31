"""Corner cases of the simulation engine: bracket legs on the entry bar, margin, splits, costs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.engine import book
from app.engine.types import (
    AccountSettings,
    AccountState,
    Bar,
    BracketLeg,
    CommissionModel,
    Effects,
    InstrumentInfo,
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Position,
    Side,
    TimeInForce,
)

D = Decimal
T0 = datetime(2024, 1, 2, tzinfo=UTC)
AAA, BBB = InstrumentInfo("AAA"), InstrumentInfo("BBB")
INSTRUMENTS = {"AAA": AAA, "BBB": BBB}


def day(n: int) -> datetime:
    return T0 + timedelta(days=n)


def bar(n: int, o: float, h: float, low: float, c: float, volume: float = 1e6) -> Bar:
    return Bar(day(n), o, h, low, c, volume)


def account(cash: str = "10000.00", kind: str = "cash", **settings: Any) -> AccountState:
    rules = AccountSettings(**{"slippage_bps": D(0), **settings})
    return AccountState(kind=kind, cash=D(cash), settings=rules, net_deposits=D(cash))


def hold(state: AccountState, symbol: str, qty: str, cost: str) -> None:
    state.positions[symbol] = Position(symbol, D(qty), D(cost), D("0.00"), day(-9))


def submit(state: AccountState, request: OrderRequest, ref: str = "100", n: int = 0, **marks: str) -> Order:
    prices = {symbol: D(price) for symbol, price in marks.items()}
    return book.submit_order(state, request, INSTRUMENTS[request.symbol], D(ref), prices, day(n), Effects())


def step(state: AccountState, n: int, *, marks: dict[str, Decimal] | None = None, **bars: Bar) -> Effects:
    effects = Effects()
    book.process_bar(state, INSTRUMENTS, bars, marks or {}, day(n), day(n), effects)
    return effects


def test_a_leg_never_fills_outside_the_bar_that_completes_its_parent() -> None:
    """With a participation cap the entry spreads over several bars; its average price may lie far above
    the bar on which it completes, and is no price a take-profit could have traded at on that bar."""
    state = account(max_participation=D("0.5"))
    submit(
        state,
        OrderRequest("AAA", Side.BUY, qty=D(10), tif=TimeInForce.GTC, take_profit=BracketLeg(price=D(105))),
    )
    step(state, 1, AAA=bar(1, 140, 141, 139, 140, volume=10))
    second = step(state, 2, AAA=bar(2, 80, 82, 79, 81, volume=100))
    assert [(fill.side, fill.price) for fill in second.fills] == [(Side.BUY, D(80))]
    assert state.positions["AAA"].qty == D(10)


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        ((125, 130, 85, 88), 125),  # the open is beyond the target already: that came first
        ((85, 130, 80, 88), 85),  # the open is beyond the stop
        ((100, 130, 85, 88), 90),  # both inside the bar: the stop
        ((100, 130, 95, 99), 120),
    ],
)
@pytest.mark.parametrize("target_first", [False, True])
@pytest.mark.parametrize("trailing", [False, True])
def test_two_exits_that_one_bar_reaches(
    prices: tuple[float, float, float, float], expected: int, target_first: bool, trailing: bool
) -> None:
    """Also when they are not the legs of one bracket, whichever was given first."""
    state = account()
    hold(state, "AAA", "10", "1000.00")
    exits = [
        OrderRequest("AAA", Side.SELL, OrderType.TRAILING_STOP, qty=D(10), trail_amount=D(10))
        if trailing
        else OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(10), stop_price=D(90)),
        OrderRequest("AAA", Side.SELL, OrderType.LIMIT, qty=D(10), limit_price=D(120)),
    ]
    for request in reversed(exits) if target_first else exits:
        request.reduce_only, request.tif = True, TimeInForce.GTC
        assert submit(state, request).status is OrderStatus.NEW
    effects = step(state, 1, AAA=bar(1, *prices))
    assert [fill.price for fill in effects.fills] == [expected] and state.positions == {}
    assert not state.working_orders()


@pytest.mark.parametrize(
    ("side", "stop", "target", "prices", "expected"),
    [
        (Side.BUY, 90, 110, (115, 116, 85, 86), [115, 115]),  # the entry fills beyond the target: sold at once
        (Side.BUY, 90, 110, (105, 116, 85, 86), [105, 90]),
        (Side.SELL, 110, 90, (85, 116, 84, 115), [85, 85]),
        (Side.SELL, 110, 90, (95, 116, 84, 115), [95, 110]),
    ],
)
def test_the_legs_of_an_entry_that_one_bar_reaches(
    side: Side, stop: int, target: int, prices: tuple[float, float, float, float], expected: list[int]
) -> None:
    state = account(kind="margin", allow_short=True)
    legs = {"stop_loss": BracketLeg(price=D(stop)), "take_profit": BracketLeg(price=D(target))}
    assert submit(state, OrderRequest("AAA", side, qty=D(10), **legs)).status is OrderStatus.NEW
    effects = step(state, 1, AAA=bar(1, *prices))
    assert [fill.price for fill in effects.fills] == expected and state.positions == {}


def test_a_target_may_lie_more_than_100_percent_above_a_purchase() -> None:
    state = account()
    legs = {"stop_loss": BracketLeg(pct=D("0.5")), "take_profit": BracketLeg(pct=D(2))}
    entry = submit(state, OrderRequest("AAA", Side.BUY, qty=D(10), **legs))
    step(state, 1, AAA=bar(1, 110, 112, 108, 110))  # measured from the price it was bought at
    assert [(order.stop_price, order.limit_price) for order in state.working_orders()] == [
        (D(55), None),
        (None, D(330)),
    ]
    assert step(state, 2, AAA=bar(2, 300, 340, 290, 335)).fills[0].price == D(330)

    for name, side, pct, accepted in (
        ("take_profit", Side.BUY, "10", True),
        ("take_profit", Side.BUY, "10.01", False),
        ("take_profit", Side.SELL, "1", False),  # no price falls below zero
        ("stop_loss", Side.BUY, "1", False),
        ("stop_loss", Side.SELL, "1", False),
    ):
        fresh = account(kind="margin", allow_short=True)
        order = submit(fresh, OrderRequest("AAA", side, qty=D(1), **{name: BracketLeg(pct=D(pct))}))
        assert (order.status is OrderStatus.NEW) is accepted, (name, side, pct, order.reject_reason)
    assert entry.status is OrderStatus.FILLED


def test_a_stop_loss_guards_an_entry_that_was_cut_to_the_affordable_quantity() -> None:
    state = account("1000.00", allow_fractional=False)
    order = submit(state, OrderRequest("AAA", Side.BUY, qty=D(9), stop_loss=BracketLeg(price=D(95))))
    effects = step(state, 1, AAA=bar(1, 125, 126, 90, 92))  # 8 shares are affordable at 125, then it crashes
    assert (order.status, order.filled_qty, order.reject_reason) == (OrderStatus.CANCELED, D(8), "insufficient_funds")
    assert [(fill.side, fill.qty, fill.price) for fill in effects.fills] == [
        (Side.BUY, D(8), D(125)),
        (Side.SELL, D(8), D(95)),
    ]


def test_covers_are_booked_before_new_purchases() -> None:
    """Closing a short frees margin for the purchase of the same bar, whatever order they were given in."""
    state = account("15000.00", kind="margin", allow_short=True)
    hold(state, "AAA", "-100", "10000.00")  # equity 5,000 carries 10,000 of exposure at most
    marks = {"AAA": D(100)}
    purchase = OrderRequest("BBB", Side.BUY, qty=D(90))
    order = book.submit_order(state, purchase, BBB, D(100), marks, day(0), Effects(), extra_buying_power=D(10000))
    submit(state, OrderRequest("AAA", Side.BUY, qty=D(100), reduce_only=True), AAA="100")
    step(state, 1, marks=marks, AAA=bar(1, 100, 100, 100, 100), BBB=bar(1, 100, 100, 100, 100))
    assert (order.status, order.filled_qty) == (OrderStatus.FILLED, D(90))


def test_a_margin_call_accepts_no_sale_beyond_the_position() -> None:
    state = account("0.00", kind="margin", allow_short=True)
    hold(state, "AAA", "10", "1000.00")
    state.margin_call_since_ts = day(-1)
    assert submit(state, OrderRequest("AAA", Side.SELL, qty=D(10)), AAA="100").status is OrderStatus.NEW
    second = submit(state, OrderRequest("AAA", Side.SELL, qty=D(10)), AAA="100")
    assert (second.status, second.reject_reason) == (OrderStatus.REJECTED, "margin_call_reduce_only")

    short = account("2000.00", kind="margin", allow_short=True)
    hold(short, "AAA", "-10", "1000.00")
    short.margin_call_since_ts = day(-1)
    assert submit(short, OrderRequest("AAA", Side.BUY, qty=D(6)), AAA="100").status is OrderStatus.NEW
    assert submit(short, OrderRequest("AAA", Side.BUY, qty=D(6)), AAA="100").status is OrderStatus.REJECTED


def test_an_unfillable_liquidation_order_does_not_block_the_others() -> None:
    """A halted instrument keeps its liquidation order waiting; what still trades is sold regardless."""
    state = account("-14000.00", kind="margin")
    hold(state, "AAA", "100", "10000.00")
    hold(state, "BBB", "100", "10000.00")
    marks = {"AAA": D(80), "BBB": D(80)}
    for n in (1, 2):
        book.evaluate_margin(state, INSTRUMENTS, marks, day(n), Effects(), liquidate=True)
    assert sorted(order.symbol for order in state.working_orders()) == ["AAA", "BBB"]
    step(state, 3, marks=marks, BBB=bar(3, 60, 60, 60, 60))  # AAA is halted
    left = state.positions["BBB"].qty
    marks["BBB"] = D(60)
    assert book.valuation(state, marks).margin_call
    effects = Effects()
    book.evaluate_margin(state, INSTRUMENTS, marks, day(3), effects, liquidate=True)
    assert [(order.symbol, order.qty) for order in effects.new_orders] == [("BBB", left)]


def test_an_amount_order_cut_short_says_so() -> None:
    """The account can only pay for half of the amount: the order must not read as completely filled."""
    state = account("1000.00")
    order = submit(state, OrderRequest("AAA", Side.BUY, notional=D(1000)))
    state.cash = D("500.00")
    step(state, 1, AAA=bar(1, 100, 100, 100, 100))
    assert (order.status, order.reject_reason) == (OrderStatus.CANCELED, "insufficient_funds")
    assert (state.cash, round(order.filled_qty, 2)) == (D("0.00"), D(5))


def test_a_split_scales_what_an_order_has_already_filled() -> None:
    state = account(max_participation=D("0.5"))
    order = submit(state, OrderRequest("AAA", Side.BUY, qty=D(10), tif=TimeInForce.GTC))
    step(state, 1, AAA=bar(1, 100, 100, 100, 100, volume=8))
    assert (order.filled_qty, state.positions["AAA"].qty) == (D(4), D(4))
    book.apply_split(state, AAA, D(2), day(2), Effects())
    step(state, 3, AAA=bar(3, 50, 50, 50, 50))
    assert order.status is OrderStatus.FILLED
    assert state.positions["AAA"].qty == D(20)


def test_a_reverse_split_leaves_no_order_without_quantity() -> None:
    state = account(allow_fractional=False)
    order = submit(
        state, OrderRequest("AAA", Side.BUY, OrderType.LIMIT, qty=D(5), limit_price=D(90), tif=TimeInForce.GTC)
    )
    book.apply_split(state, AAA, D("0.1"), day(1), Effects())
    assert (order.status, order.reject_reason) == (OrderStatus.CANCELED, "split")


def test_an_order_whose_time_was_over_before_the_session_does_not_fill() -> None:
    """The days of an order usually end between two sessions: it waited for the last one before."""
    state = account("20000.00")
    ends = {"over": day(5) - timedelta(hours=9), "last": day(5) + timedelta(hours=9)}
    orders = {
        name: submit(state, OrderRequest("AAA", Side.BUY, qty=D(1), tif=TimeInForce.GTC, expires_ts=until))
        for name, until in ends.items()
    }
    effects = step(state, 5, AAA=bar(5, 100, 100, 100, 100))
    assert {name: order.status for name, order in orders.items()} == {
        "over": OrderStatus.EXPIRED,
        "last": OrderStatus.FILLED,
    }
    assert state.positions["AAA"].qty == 1 and len(effects.fills) == 1


def test_a_cash_account_never_owes_a_commission() -> None:
    """The fee of a sale is taken from its proceeds and the cash at hand; it cannot create a debt."""
    state = account("0.00", commission=CommissionModel(kind="flat", rate=D(10)))
    hold(state, "AAA", "10", "50.00")
    order = submit(state, OrderRequest("AAA", Side.SELL, qty=D(1)), ref="5", AAA="5")
    step(state, 1, AAA=bar(1, 5, 5, 5, 5))
    assert state.cash >= 0
    assert order.status in (OrderStatus.CANCELED, OrderStatus.FILLED)


def test_the_average_price_of_a_small_fill_is_the_price_it_traded_at() -> None:
    state = account("100.00", crypto_slippage_bps=D(0))
    coin = InstrumentInfo("BTC-USD", asset_class="crypto")
    request = OrderRequest("BTC-USD", Side.BUY, qty=D("0.00000010"), stop_loss=BracketLeg(pct=D("0.1")))
    order = book.submit_order(state, request, coin, D(60000), {}, day(0), Effects())
    book.process_bar(
        state, {"BTC-USD": coin}, {"BTC-USD": bar(1, 60000, 60000, 60000, 60000)}, {}, day(1), day(1), Effects()
    )
    assert order.avg_fill_price == D(60000)
    assert [leg.stop_price for leg in state.working_orders()] == [D(54000)]


def test_rounding_to_cents_never_favours_the_trader() -> None:
    """Each of these purchases is worth less than half a cent: rounded to the nearest cent it was free, and
    a hundred of them raised an account of one dollar by half."""
    state = account("1.00", commission=CommissionModel("none"))
    for _ in range(100):
        submit(state, OrderRequest("AAA", Side.BUY, qty=D("0.000049")))
    step(state, 1, AAA=bar(1, 100, 100, 100, 100))
    assert state.cash == 0 and state.positions["AAA"].qty == D("0.004900")
    submit(state, OrderRequest("AAA", Side.SELL, qty=D("0.000099")), n=1)  # 0.0099 pays nothing
    step(state, 2, AAA=bar(2, 100, 100, 100, 100))
    assert state.cash == 0


@pytest.mark.parametrize(
    ("held", "traded"), [(10, -4), (10, -10), (10, -15), (10, -30), (-10, 10), (-10, 15), (-10, -5)]
)
def test_a_split_noticed_after_trades_gives_every_old_share_its_new_ones(held: int, traded: int) -> None:
    """The account ends up as if the split had been booked before the trades of the ex-date at 50."""
    marks = {"AAA": D(50)}
    accounts = []
    for late in (False, True):
        state = account("20000.00", kind="margin", allow_short=True)
        hold(state, "AAA", str(held), "1000.00")
        if not late:
            book.apply_split(state, AAA, D(2), day(1), Effects())
        side = Side.BUY if traded > 0 else Side.SELL
        submit(state, OrderRequest("AAA", side, qty=D(abs(traded))), ref="50", AAA="50")
        step(state, 2, marks=marks, AAA=bar(2, 50, 50, 50, 50))
        if late:
            book.apply_split(state, AAA, D(2), day(3), Effects(), D(50), effective=day(1), settled_qty=D(traded))
        accounts.append(state)
    booked, noticed = accounts
    quantities = [state.positions["AAA"].qty if state.positions else 0 for state in accounts]
    assert quantities == [2 * held + traded] * 2
    values = [book.valuation(state, marks) for state in accounts]
    assert values[0].equity == values[1].equity
    result = [state.realized_pnl + value.unrealized_pnl for state, value in zip(accounts, values, strict=True)]
    assert result[0] == result[1] and booked.cash == noticed.cash


def test_an_order_that_was_given_for_new_shares_is_not_split_again() -> None:
    state = account("20000.00")
    hold(state, "AAA", "10", "1000.00")
    stop = OrderRequest("AAA", Side.SELL, OrderType.STOP, qty=D(5), stop_price=D(80), tif=TimeInForce.GTC)
    before, after = submit(state, stop, n=1), submit(state, stop, n=3)
    assert before.is_open and after.is_open
    book.apply_split(state, AAA, D(2), day(4), Effects(), effective=day(1), ordered_before=day(3))
    assert [(order.qty, order.stop_price) for order in (before, after)] == [(D(10), D(40)), (D(5), D(80))]


@pytest.mark.parametrize(("held", "traded"), [(10, -10), (10, -9), (10, -4), (10, -12), (-10, 10), (-10, 9), (-10, 12)])
def test_nobody_gains_by_a_reverse_split_that_is_noticed_late(held: int, traded: int) -> None:
    """Ten shares of 50 became one of 500, and until somebody tells of it they seem to be worth 5,000. What was closed
    beyond the one new share is taken back at the price of these trades."""
    marks = {"AAA": D(500)}
    state = account("50000.00", kind="margin", allow_short=True)
    hold(state, "AAA", str(held), str(abs(held) * 50))
    submit(state, OrderRequest("AAA", Side.BUY if traded > 0 else Side.SELL, qty=D(abs(traded))), ref="500", AAA="500")
    step(state, 2, marks=marks, AAA=bar(2, 500, 500, 500, 500))
    quantities = {"effective": day(1), "settled_qty": D(traded)}
    book.apply_split(state, AAA, D("0.1"), day(3), Effects(), D(500), closed_at=D(500), **quantities)
    left = state.positions["AAA"].qty if state.positions else 0
    assert left == (D(held) / 10 + traded if held * (held + traded) < 0 else 0)  # nobody is left with a short sale
    value = book.valuation(state, marks)
    assert value.equity == 50000 + held * 50
    assert state.realized_pnl + value.unrealized_pnl == 0


def test_a_debt_that_a_late_reverse_split_has_caused_is_not_forgiven_twice() -> None:
    """A short sale of 1,000 was bought back for 10,000, which ruined the account."""
    marks = {"AAA": D(1000)}
    state = account("5000.00", kind="margin", allow_short=True)
    submit(state, OrderRequest("AAA", Side.SELL, qty=D(10)), AAA="100")
    step(state, 1, marks={"AAA": D(100)}, AAA=bar(1, 100, 100, 100, 100))
    submit(state, OrderRequest("AAA", Side.BUY, qty=D(10)), ref="1000", n=1, AAA="1000")
    effects = step(state, 2, marks=marks, AAA=bar(2, 1000, 1000, 1000, 1000))
    debt = next(entry.amount for entry in effects.cash if entry.memo == book.WRITTEN_OFF)
    assert (debt, state.cash) == (4000, 0)
    late = {"effective": day(1), "settled_qty": D(10), "closed_at": D(1000)}
    book.apply_split(state, AAA, D("0.1"), day(3), Effects(), D(1000), written_off=debt, **late)
    assert state.cash == 5000 and not state.positions


# ---------------------------------------------------------------------- the liquidity guard


def guarded(
    state: AccountState,
    side: Side,
    qty: int,
    *,
    price: str = "100",
    volume: float | None = 1000.0,
    kind: str = "equity",
) -> str:
    """Submit an order in an instrument of which ``volume`` are traded a day; the detail of the rejection, if any."""
    traded, effects = InstrumentInfo("AAA", asset_class=kind, avg_daily_volume=volume), Effects()
    book.submit_order(state, OrderRequest("AAA", side, qty=D(qty)), traded, D(price), {}, day(0), effects)
    return "".join(str(event.data["detail"]) for event in effects.events if event.kind == "rejected")


def test_the_liquidity_guard_judges_the_whole_position() -> None:
    """At most 10% of the usual volume: neither many small orders nor a position that is there already get around it."""
    state = account("100000", kind="margin", allow_short=True, liquidity_guard=True)
    too_much = "position above 10% of the average daily volume"
    hold(state, "AAA", "40", "100")
    assert guarded(state, Side.BUY, 50) == ""
    assert guarded(state, Side.BUY, 11) == too_much  # 40 are held and 50 on order
    assert guarded(state, Side.BUY, 10) == ""
    assert guarded(state, Side.SELL, 141) == too_much  # 101 would be sold short
    assert guarded(state, Side.SELL, 140) == ""
    assert guarded(state, Side.SELL, 1) == too_much
    assert guarded(account("1000000", liquidity_guard=True), Side.BUY, 5000, volume=None) == ""  # nothing is known


def test_the_liquidity_guard_never_stops_a_way_out() -> None:
    """The volume has dried up and the price has fallen below a dollar since the shares were bought."""
    state = account("10000", kind="margin", allow_short=True, liquidity_guard=True)
    hold(state, "AAA", "400", "2")
    assert guarded(state, Side.SELL, 150, price="0.5") == guarded(state, Side.SELL, 250, price="0.5") == ""
    assert guarded(state, Side.SELL, 1, price="0.5") == guarded(state, Side.BUY, 1, price="0.5") == "price below 1.00"


def test_the_liquidity_guard_knows_that_coins_are_divided_differently() -> None:
    """A coin at five cents can be one of the most traded ones: its volume counts, not the price of one."""
    state = account("10000", liquidity_guard=True)
    assert guarded(state, Side.BUY, 1000, price="0.05", volume=1e9, kind="crypto") == ""
    assert guarded(state, Side.BUY, 1000, price="0.05", volume=9000, kind="crypto").startswith("position above 10%")
    assert guarded(state, Side.BUY, 1000, price="0.05", volume=1e9) == "price below 1.00"
