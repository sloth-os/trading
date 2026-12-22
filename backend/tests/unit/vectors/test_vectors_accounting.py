"""Test vectors for margin, financing and corporate actions (docs/research/03, section 6.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.engine import book
from app.engine.costs import commission_for
from app.engine.types import (
    AccountSettings,
    AccountState,
    CommissionModel,
    Effects,
    InstrumentInfo,
    Position,
)

D = Decimal
T0 = datetime(2024, 1, 2, tzinfo=UTC)
AAA = InstrumentInfo("AAA")


def margin(cash: str, qty: str = "0", cost: str = "0", **settings: Any) -> AccountState:
    state = AccountState(kind="margin", cash=D(cash), settings=AccountSettings(**settings))
    if D(qty) != 0:
        state.positions["AAA"] = Position("AAA", D(qty), D(cost), D("0.00"), T0)
    return state


def at(state: AccountState, price: str) -> book.Valuation:
    return book.valuation(state, {"AAA": D(price)})


def test_a1_initial_margin_of_half() -> None:
    """Regulation T: 50 % of a purchase, 150 % of a short sale including its proceeds."""
    assert at(margin("10000"), "100").buying_power == 20_000
    short = at(margin("20000", "-100", "10000"), "100")  # 10,000 of equity and 10,000 of proceeds
    assert (short.equity, short.initial_requirement, short.buying_power) == (10_000, 5_000, 10_000)
    assert at(margin("15000", "-100", "10000"), "100").buying_power == 0  # 150 % is just enough


def test_a2_maintenance_of_a_long_position() -> None:
    """100 shares, 5,000 borrowed: equity falls below 25 % under 5,000 / (100 * 0.75) = 66.67."""
    state = margin("-5000", "100", "10000")
    assert not at(state, "66.67").margin_call
    assert at(state, "66.66").margin_call


def test_a3_maintenance_of_a_short_position() -> None:
    """100 shares short, 15,000 in cash: equity falls below 30 % above 15,000 / (100 * 1.3) = 115.38."""
    state = margin("15000", "-100", "10000")
    assert not at(state, "115.38").margin_call
    assert at(state, "115.39").margin_call


def test_a4_cheap_shorts_have_no_floor() -> None:
    """1,000 shares short at 2 dollars: 30 % is 600, where FINRA Rule 4210 asks for 2,500 (2.50 dollars a share)."""
    assert at(margin("4000", "-1000", "2000"), "2").maintenance_requirement == 600


def test_a5_margin_interest_on_a_year_of_360_days() -> None:
    """A broker's printed example: 10,000 at 8.74 % for 30 days cost 72.83."""
    state = margin("-10000", margin_rate_apr=D("0.0874"))
    book.accrue_financing(state, {}, 30, T0, Effects())
    assert state.financing == D("-72.83")


@pytest.mark.parametrize(
    ("qty", "price", "rate", "fee"), [("-1000", "13.00", "0.06", "2.17"), ("-300", "184.10", "0.0101", "1.55")]
)
def test_a6_borrow_fee_on_the_market_value(qty: str, price: str, rate: str, fee: str) -> None:
    """Two brokers print 2.33 and 1.58 for these: they charge on 102 % of the price, rounded up to a whole dollar."""
    state = margin("1000000", qty, "1", borrow_rate_apr=D(rate))
    book.accrue_financing(state, {"AAA": D(price)}, 1, T0, Effects())
    assert state.financing == -D(fee)


def test_a7_dividends_of_long_and_short_positions() -> None:
    assert book.apply_dividend(margin("0", "100", "1"), "AAA", D("0.25"), T0, Effects()) == D("25.00")
    assert book.apply_dividend(margin("0", "-100", "1"), "AAA", D("0.25"), T0, Effects()) == D("-25.00")


def test_a8_split_with_cash_in_lieu() -> None:
    """3 for 2 on 101 whole shares that cost 10,100: 151.5 become 151, the half share is paid at 100 / 1.5."""
    state = margin("0", "101", "10100", allow_fractional=False)
    book.apply_split(state, AAA, D("1.5"), T0, Effects(), cash_in_lieu_price=D(100) / D("1.5"))
    position = state.positions["AAA"]
    assert (position.qty, position.cost_basis, state.cash) == (151, D("10066.67"), D("33.33"))


@pytest.mark.parametrize(
    ("qty", "price", "fee"), [("100", "50", "1.00"), ("1000", "50", "5.00"), ("100", "0.5", "0.50")]
)
def test_a9_commission_per_share(qty: str, price: str, fee: str) -> None:
    """0.005 a share, at least 1.00 and at most 1 % of the trade."""
    model = CommissionModel("per_share", rate=D("0.005"), minimum=D(1), max_pct=D("0.01"))
    assert commission_for(model, D(qty), D(price), D(qty) * D(price)) == D(fee)
