"""Property test of the simulation engine: random orders over random bars never break the books."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from app.core.money import CTX, money, mul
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
    Side,
    TimeInForce,
    TrailSpec,
)

D = Decimal
T0 = datetime(2024, 1, 2, tzinfo=UTC)
SYMBOLS = ("AAA", "BBB", "BTC-USD")
INSTRUMENTS = {
    "AAA": InstrumentInfo("AAA"),
    "BBB": InstrumentInfo("BBB", shortable=False),
    "BTC-USD": InstrumentInfo("BTC-USD", asset_class="crypto"),
}
START_CASH = D("10000.00")

prices = st.integers(1, 40_000).map(lambda cents: cents / 100)
decimals = prices.map(lambda value: D(repr(value)))
fractions = st.sampled_from([D("0.02"), D("0.1"), D("0.5")])


@st.composite
def bars(draw: st.DrawFn) -> tuple[float, float, float, float, float] | None:
    if draw(st.integers(0, 7)) == 0:
        return None  # halted
    values = sorted(draw(st.tuples(prices, prices, prices, prices)))
    first, last = draw(st.permutations(values[1:3]))
    return first, values[3], values[0], last, float(draw(st.integers(0, 500)))


@st.composite
def requests(draw: st.DrawFn) -> OrderRequest:
    kind = draw(st.sampled_from(OrderType))
    tif = draw(st.sampled_from(TimeInForce))
    by_amount = kind is OrderType.MARKET and draw(st.booleans())
    fields: dict[str, Any] = {}
    if kind in (OrderType.LIMIT, OrderType.STOP_LIMIT):
        fields["limit_price"] = draw(decimals)
    if kind in (OrderType.STOP, OrderType.STOP_LIMIT):
        fields["stop_price"] = draw(decimals)
    if kind is OrderType.TRAILING_STOP:
        fields["trail_percent"] = draw(fractions)
    elif draw(st.booleans()):
        if draw(st.booleans()):
            fields["stop_loss"] = BracketLeg(pct=draw(fractions))
        else:
            fields["trailing_stop"] = TrailSpec(percent=draw(fractions))
        if draw(st.booleans()):
            fields["take_profit"] = BracketLeg(pct=draw(fractions))
    return OrderRequest(
        draw(st.sampled_from(SYMBOLS)),
        draw(st.sampled_from(Side)),
        kind,
        qty=None if by_amount else D(draw(st.integers(1, 200))),
        notional=draw(decimals) * 20 if by_amount else None,
        tif=tif if kind in (OrderType.MARKET, OrderType.LIMIT) else TimeInForce.GTC,
        reduce_only="stop_loss" not in fields and "trailing_stop" not in fields and draw(st.booleans()),
        **fields,
    )


@dataclass(frozen=True, slots=True)
class Session:
    orders: list[OrderRequest]
    bars: tuple[tuple[float, float, float, float, float] | None, ...]
    dividend: Decimal | None
    split: Decimal | None


sessions = st.builds(
    Session,
    st.lists(requests(), max_size=4),
    st.tuples(*(bars() for _ in SYMBOLS)),
    st.none() | decimals,
    st.sampled_from([None, None, None, D(2), D("0.1"), D("1.5")]),
)
rules = st.builds(
    AccountSettings,
    commission=st.sampled_from(
        [
            CommissionModel(),
            CommissionModel("flat", D(5)),
            CommissionModel("percent", D("0.001"), D(1)),
            CommissionModel("per_share", D("0.005"), D(1), D("0.01")),
        ]
    ),
    slippage_bps=st.sampled_from([D(0), D(1), D(50)]),
    allow_fractional=st.booleans(),
    allow_short=st.booleans(),
    limit_fill=st.sampled_from(["touch", "through"]),
    max_participation=st.none() | st.just(D("0.1")),
)


def assert_books(state: AccountState, ledger: Decimal, written_off: Decimal, marks: dict[str, Decimal]) -> None:
    val = book.valuation(state, marks)
    assert state.cash == ledger and state.cash.as_tuple().exponent == -2
    value = sum((money(mul(abs(p.qty), marks[p.symbol])).copy_sign(p.qty) for p in state.positions.values()), D(0))
    assert val.equity == state.cash + value
    # Every cent of equity is explained: what was paid in plus each component of the result.
    earned = state.realized_pnl + val.unrealized_pnl - state.fees_paid + state.dividends + state.financing
    assert val.equity == START_CASH + earned + written_off
    for position in state.positions.values():
        assert position.qty != 0 and position.cost_basis >= 0
        assert INSTRUMENTS[position.symbol].shortable or position.qty > 0
        assert position.qty > 0 or (state.kind == "margin" and state.settings.allow_short)
    assert state.kind == "margin" or state.cash >= 0


@settings(max_examples=250, deadline=None)
@given(kind=st.sampled_from(["cash", "margin"]), config=rules, run=st.lists(sessions, min_size=1, max_size=8))
def test_random_trading_never_breaks_the_books(kind: str, config: AccountSettings, run: list[Session]) -> None:
    state = AccountState(kind=kind, cash=START_CASH, settings=config, net_deposits=START_CASH)
    marks = dict.fromkeys(SYMBOLS, D(100))
    orders: dict[int, Order] = {}
    ledger, written_off = START_CASH, D(0)
    for number, session in enumerate(run, start=1):
        effects = Effects()
        accepted_at, open_ts = T0 + timedelta(days=number - 1, hours=21), T0 + timedelta(days=number, hours=14)
        close_ts = T0 + timedelta(days=number, hours=21)
        for request in session.orders:
            instrument = INSTRUMENTS[request.symbol]
            book.submit_order(state, request, instrument, marks[request.symbol], marks, accepted_at, effects)
        if session.dividend is not None:
            book.apply_dividend(state, "AAA", session.dividend, open_ts, effects)
        if session.split is not None:
            marks["AAA"] = max(D("0.01"), (marks["AAA"] / session.split).quantize(D("0.0001")))
            book.apply_split(state, INSTRUMENTS["AAA"], session.split, open_ts, effects, marks["AAA"])
        day = {
            symbol: Bar(T0 + timedelta(days=number), *values)
            for symbol, values in zip(SYMBOLS, session.bars, strict=True)
            if values is not None
        }
        book.process_bar(state, INSTRUMENTS, day, marks, open_ts, close_ts, effects)
        marks |= book.marks_from_bars(day)
        book.accrue_financing(state, marks, 3, close_ts, effects)
        book.evaluate_margin(state, INSTRUMENTS, marks, close_ts, effects, liquidate=True)
        book.end_of_bar(state, close_ts, effects)

        orders |= state.orders
        slip = 1 + config.slippage_bps / 10_000 + D("0.0005")
        for fill in effects.fills:
            order, traded = orders[fill.order_id], day[fill.symbol]
            tick = D("0.0001")
            low, high = D(repr(traded.low)), D(repr(traded.high))
            bps = INSTRUMENTS[fill.symbol].slippage_bps(config)
            slip = max(slip, 1 + bps / 10_000 + D("0.0005"))
            assert low * (2 - slip) - tick <= fill.price <= high * slip + tick
            assert order.submitted_ts < close_ts or order.parent_order_id is not None
            loss = (fill.notional - CTX.multiply(fill.qty, fill.price)) * (1 if fill.side is Side.BUY else -1)
            assert 0 <= loss < D("0.01") and fill.commission >= 0  # rounding never favours the trader
        for order in orders.values():
            if order.qty is not None and order.status is not OrderStatus.HELD:
                assert 0 <= order.filled_qty <= order.qty
            if order.limit_price is not None and order.avg_fill_price is not None and session.split is None:
                worse = (
                    order.avg_fill_price - order.limit_price
                    if order.side is Side.BUY
                    else (order.limit_price - order.avg_fill_price)
                )
                assert worse <= D("0.001")
        for entry in effects.cash:
            ledger += entry.amount
            assert entry.balance_after == ledger
            if entry.memo == "negative balance written off":
                written_off += entry.amount
        assert_books(state, ledger, written_off, marks)
