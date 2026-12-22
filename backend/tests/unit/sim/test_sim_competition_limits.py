"""The largest position and the lowest price of a competition, computed by hand and checked as an invariant."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.engine import book
from app.engine.types import (
    AccountSettings,
    AccountState,
    Effects,
    InstrumentInfo,
    OrderRequest,
    OrderType,
    Position,
    RejectReason,
    Side,
    TrailSpec,
)
from app.sim.competition_rules import CompetitionRules, OrderLimit, order_limit

D = Decimal
NOW = datetime(2024, 6, 3, 20, 0, tzinfo=UTC)
AAA = InstrumentInfo("AAA")
QUARTER = CompetitionRules(settings={}, max_position_pct=D("0.25"))
SHORTS = AccountSettings(slippage_bps=D(0), allow_short=True)


def account(cash: str = "10000", held: str = "0", *, kind: str = "margin", cost: str = "100") -> AccountState:
    state = AccountState(kind=kind, cash=D(cash), settings=SHORTS if kind == "margin" else AccountSettings())
    if D(held):
        state.positions["AAA"] = Position("AAA", D(held), abs(D(held)) * D(cost), D(0), NOW)
    return state


def order(side: Side, qty: str | None = None, **fields: Any) -> OrderRequest:
    return OrderRequest(
        "AAA", side, fields.pop("type", OrderType.MARKET), qty=None if qty is None else D(qty), **fields
    )


def judge(
    state: AccountState, request: OrderRequest, rules: CompetitionRules = QUARTER, *, price: str = "100", **info: Any
) -> OrderLimit | None:
    instrument = InstrumentInfo("AAA", **info) if info else AAA
    return order_limit(rules, state, request, instrument, D(price), {})


def place(state: AccountState, request: OrderRequest, price: str = "100") -> None:
    """Book the order as the order service does."""
    limit = judge(state, request, price=price)
    assert limit is None or limit.refusal is None
    placed = book.submit_order(state, request, AAA, D(price), {"AAA": D(price)}, NOW, Effects())
    assert placed.is_working, placed.reject_reason
    if limit is not None and limit.reduce_only:
        placed.reduce_only = True


BUY_KINDS: list[tuple[dict[str, Any], str]] = [
    # (order, largest quantity for 2,500 at the highest price the order can fill at)
    ({}, "25"),
    ({"type": OrderType.LIMIT, "limit_price": D(80)}, "31.25"),
    ({"type": OrderType.LIMIT, "limit_price": D(125)}, "20"),
    ({"type": OrderType.STOP, "stop_price": D(125)}, "20"),
    ({"type": OrderType.STOP_LIMIT, "stop_price": D(110), "limit_price": D(125)}, "20"),
    ({"type": OrderType.TRAILING_STOP, "trail_amount": D(25)}, "20"),
    ({"type": OrderType.TRAILING_STOP, "trail_percent": D("0.25")}, "20"),
]


@pytest.mark.parametrize(("fields", "largest"), BUY_KINDS)
def test_every_order_type_is_judged_at_the_highest_price_it_can_fill_at(fields: dict[str, Any], largest: str) -> None:
    state = account()
    fits, over = (judge(state, order(Side.BUY, qty, **fields)) for qty in (largest, str(D(largest) + D("0.01"))))
    assert fits is not None and (fits.refusal, fits.max_qty, fits.max_value) == (None, D(largest), D(2500))
    assert over is not None and over.refusal is RejectReason.COMPETITION_POSITION
    assert D(over.details["max_qty"]) == D(largest)


def test_an_amount_counts_as_it_is() -> None:
    fits, over = (judge(account(), order(Side.BUY, notional=D(value))) for value in ("2500", "2500.01"))
    assert fits is not None and fits.refusal is None
    assert over is not None and over.refusal is RejectReason.COMPETITION_POSITION
    assert over.details["position_value"] == "2500.01"


@pytest.mark.parametrize("fields", [fields for fields, _ in BUY_KINDS])
def test_working_orders_count_as_filled(fields: dict[str, Any]) -> None:
    """2,500 are allowed: 1,000 are held, a working order can add 10 shares at up to 125."""
    state = account("9000", "10")
    place(state, order(Side.BUY, "10", **fields))
    [working] = state.working_orders()
    worst = {OrderType.MARKET: D(1000), OrderType.LIMIT: 10 * (working.limit_price or D(0))}.get(working.type, D(1250))
    limit = judge(state, order(Side.BUY, "1"))
    assert limit is not None and limit.max_qty == (D(1500) - worst) / 100


def test_a_partial_fill_is_counted_once() -> None:
    state = account("9000", "10")
    place(state, order(Side.BUY, "15", type=OrderType.LIMIT, limit_price=D(100)))
    [working] = state.working_orders()
    working.filled_qty = D(5)
    state.positions["AAA"].qty, state.cash = D(15), D(8500)
    limit = judge(state, order(Side.BUY, "0.01"))
    assert limit is not None and limit.max_qty == 0 and limit.refusal is RejectReason.COMPETITION_POSITION


def test_a_position_that_grew_through_its_price_can_shrink_but_not_grow() -> None:
    """20 shares at 200 are 4,000 of 12,000: a third."""
    state = account("8000", "20")
    more = judge(state, order(Side.BUY, "0.01"), price="200")
    assert more is not None and more.refusal is not None and more.max_qty == 0
    for qty in ("1", "20"):
        less = judge(state, order(Side.SELL, qty), price="200")
        assert less is not None and less.refusal is None


def test_a_short_position_is_limited_by_its_absolute_value() -> None:
    state = account()
    fits, over = judge(state, order(Side.SELL, "25")), judge(state, order(Side.SELL, "25.01"))
    assert fits is not None and fits.refusal is None
    assert over is not None and over.refusal is RejectReason.COMPETITION_POSITION
    # A sale limited above the market fills at its limit or higher.
    dear = judge(state, order(Side.SELL, "25", type=OrderType.LIMIT, limit_price=D(125)))
    assert dear is not None and (dear.max_qty, dear.refusal) == (D(20), RejectReason.COMPETITION_POSITION)
    covering = judge(account("12500", "-25"), order(Side.BUY, "50"))
    assert covering is not None and (covering.refusal, covering.max_qty) == (None, D(50))
    through = judge(account("12500", "-25"), order(Side.BUY, "50.01"))
    assert through is not None and through.refusal is RejectReason.COMPETITION_POSITION


def test_a_stop_and_a_second_sale_cannot_add_up_to_a_short_beyond_the_limit() -> None:
    """25 shares are held behind a stop. A sale of 50 would leave 50 sold short if the stop came first."""
    state = account("7500", "25")
    place(state, order(Side.SELL, "25", type=OrderType.STOP, stop_price=D(90), reduce_only=True))
    limit = judge(state, order(Side.SELL, "50"))
    assert limit is not None and (limit.refusal, limit.max_qty) == (RejectReason.COMPETITION_POSITION, D(25))
    # The other way round: the sale waits already, the stop does not only reduce any more.
    state = account("7500", "25")
    place(state, order(Side.SELL, "50"))
    stop = judge(state, order(Side.SELL, "25", type=OrderType.STOP, stop_price=D(90), reduce_only=True))
    assert stop is not None and stop.refusal is RejectReason.COMPETITION_POSITION


def test_an_order_that_only_reduces_is_accepted_next_to_a_stop_and_cannot_go_short() -> None:
    """The position has grown to 4,000 of 12,000. Without reduce-only the pair could end 4,000 short."""
    state = account("8000", "20")
    place(state, order(Side.SELL, "20", type=OrderType.STOP, stop_price=D(150), reduce_only=True), "200")
    limit = judge(state, order(Side.SELL, "20"), price="200")
    assert limit is not None and (limit.refusal, limit.reduce_only) == (None, True)
    # A sale that could not break the rule stays as it was sent.
    small = judge(account("7500", "25"), order(Side.SELL, "25"))
    assert small is not None and (small.refusal, small.reduce_only) == (None, False)


def test_brackets_that_cancel_each_other_count_once() -> None:
    state = account()
    place(state, order(Side.BUY, "20", trailing_stop=TrailSpec(percent=D("0.1"))))
    [parent] = state.working_orders()
    state.positions["AAA"], state.cash = Position("AAA", D(20), D(2000), D(0), NOW), D(8000)
    del state.orders[parent.id]
    leg = next(iter(state.orders.values()))
    for number in (1, 2):
        twin = book.Order(**{name: getattr(leg, name) for name in leg.__slots__})
        twin.id, twin.status, twin.oco_group = leg.id + number, book.OrderStatus.NEW, "oco"
        twin.qty = D(20)
        state.orders[twin.id] = twin
    # The pair takes 20 off, so a sale of 25 more would end 25 short, exactly the limit.
    limit = judge(state, order(Side.SELL, "25"))
    assert limit is not None and (limit.refusal, limit.max_qty) == (None, D(25))


def test_a_cash_account_can_always_sell() -> None:
    assert judge(account("8000", "20", kind="cash"), order(Side.SELL, "20"), price="500") is None


def test_the_lowest_price_bars_what_opens_a_position() -> None:
    rules = CompetitionRules(settings={}, min_price=D(5))
    assert judge(account(), order(Side.BUY, "1"), rules, price="5") is None
    bought = judge(account(), order(Side.BUY, "1"), rules, price="4.99")
    assert bought is not None and bought.refusal is RejectReason.COMPETITION_PRICE
    assert bought.details == {"max_qty": "0", "ref_price": "4.99", "min_price": "5"}
    short = judge(account(), order(Side.SELL, "1"), rules, price="4.99")
    assert short is not None and short.refusal is RejectReason.COMPETITION_PRICE
    held = account("9900", "20")
    out, beyond = (judge(held, order(Side.SELL, qty), rules, price="4.99") for qty in ("20", "21"))
    assert out is not None and out.refusal is None
    assert beyond is not None and beyond.refusal is RejectReason.COMPETITION_PRICE
    # A coin of 40 cents is not a penny stock.
    assert judge(account(), order(Side.BUY, "1"), rules, price="0.40", asset_class="crypto") is None


def test_an_order_that_can_only_fill_below_the_lowest_price_is_refused_while_the_market_is_above_it() -> None:
    rules = CompetitionRules(settings={}, min_price=D(5))
    refused: list[tuple[Side, dict[str, Any]]] = [
        (Side.BUY, {"type": OrderType.LIMIT, "limit_price": D("4.99")}),
        (Side.BUY, {"type": OrderType.STOP_LIMIT, "stop_price": D(6), "limit_price": D("4.99")}),
        (Side.SELL, {"type": OrderType.STOP, "stop_price": D("4.99")}),
        (Side.SELL, {"type": OrderType.STOP_LIMIT, "stop_price": D("4.99"), "limit_price": D(4)}),
    ]
    for side, fields in refused:
        limit = judge(account(), order(side, "1", **fields), rules, price="5.50")
        assert limit is not None and limit.refusal is RejectReason.COMPETITION_PRICE, fields
    for side, fields in (
        (Side.BUY, {"type": OrderType.LIMIT, "limit_price": D(5)}),
        (Side.SELL, {"type": OrderType.LIMIT, "limit_price": D(6)}),
        (Side.SELL, {"type": OrderType.STOP, "stop_price": D(5)}),
    ):
        assert judge(account(), order(side, "1", **fields), rules, price="5.50") is None, fields
    # A stop below the lowest price still protects a position.
    protective = order(Side.SELL, "20", type=OrderType.STOP, stop_price=D(4))
    limit = judge(account("9900", "20"), protective, rules, price="5.50")
    assert limit is not None and limit.refusal is None and limit.reduce_only


def test_an_account_without_equity_can_open_nothing() -> None:
    limit = judge(account("-100"), order(Side.BUY, "0.01"))
    assert limit is not None and limit.refusal is RejectReason.COMPETITION_POSITION and limit.max_value == 0


@given(
    held=st.integers(-25, 25),
    orders=st.lists(st.tuples(st.sampled_from(list(Side)), st.integers(1, 60), st.booleans()), max_size=8),
    fills=st.permutations(range(8)),
)
def test_no_order_of_fills_ends_beyond_the_limit(
    held: int, orders: list[tuple[Side, int, bool]], fills: list[int]
) -> None:
    """Whatever the rules accept at one price and in whatever order it fills: never more than 25 shares."""
    state = account(str(100_000 - held * 100), str(held))
    rules = CompetitionRules(settings={}, max_position_pct=D("0.025"))
    accepted: list[tuple[Side, int, bool]] = []
    for side, qty, reduce_only in orders:
        request = order(side, str(qty), reduce_only=reduce_only)
        limit = order_limit(rules, state, request, AAA, D(100), {})
        assert limit is not None
        if limit.refusal is not None:
            continue
        placed = book.submit_order(state, request, AAA, D(100), {"AAA": D(100)}, NOW, Effects())
        if placed.is_working:
            placed.reduce_only = placed.reduce_only or limit.reduce_only
            accepted.append((side, qty, placed.reduce_only))
    position = held
    for index in fills:
        if index >= len(accepted):
            continue
        side, qty, reduce_only = accepted[index]
        sign = 1 if side is Side.BUY else -1
        if reduce_only:
            qty = min(qty, max(0, -sign * position))
        position += sign * qty
        assert abs(position) <= 25
