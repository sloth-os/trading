"""Test vectors for fills: one order against one bar or quote (docs/research/03, section 6.1).

Each expected price is read off the rules of docs/design/03-simulator.md section 3 by hand.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.engine.matching import Match, match_bar, match_quote
from app.engine.types import Bar, Order, OrderStatus, OrderType, Quote, Side, TimeInForce

D = Decimal
T0 = datetime(2024, 1, 2, tzinfo=UTC)
GAP_DOWN, GAP_UP, QUIET = (94, 97, 92, 96), (106, 108, 103, 104), (100, 104, 96, 101)


def order(side: str, kind: str, tif: str = "day", **prices: str) -> Order:
    fields: dict[str, Any] = dict.fromkeys(
        ("limit_price", "stop_price", "trail_amount", "trail_percent", "trail_ref_price")
    )
    fields.update({name: D(value) for name, value in prices.items()})
    return Order(
        id=1,
        symbol="AAA",
        side=Side(side),
        type=OrderType(kind),
        qty=D(10),
        notional=None,
        tif=TimeInForce(tif),
        status=OrderStatus.NEW,
        submitted_ts=T0,
        **fields,
    )


def on_bar(what: Order, prices: tuple[float, float, float, float], bps: str = "0", **options: Any) -> Match:
    return match_bar(what, Bar(T0, *prices, 1e6), slippage_bps=D(bps), **options)


# (number, side, type, prices, bar, slippage in basis points, expected price or None)
BAR_VECTORS: list[tuple[str, str, str, dict[str, str], tuple[int, int, int, int], str, str | None]] = [
    ("F1", "buy", "market", {}, QUIET, "0", "100"),
    ("F2", "buy", "market", {}, QUIET, "5", "100.05"),
    ("F3", "sell", "market", {}, QUIET, "5", "99.95"),
    ("F4", "buy", "limit", {"limit_price": "98"}, QUIET, "5", "98"),
    ("F5", "buy", "limit", {"limit_price": "98"}, GAP_DOWN, "5", "94"),
    ("F6", "buy", "limit", {"limit_price": "95"}, QUIET, "0", None),
    ("F7", "sell", "limit", {"limit_price": "103"}, QUIET, "0", "103"),
    ("F8", "sell", "limit", {"limit_price": "103"}, GAP_UP, "0", "106"),
    ("F9", "sell", "stop", {"stop_price": "97"}, QUIET, "0", "97"),
    ("F10", "sell", "stop", {"stop_price": "97"}, GAP_DOWN, "0", "94"),
    ("F11", "sell", "stop", {"stop_price": "97"}, QUIET, "10", "96.903"),
    ("F12", "buy", "stop", {"stop_price": "103"}, QUIET, "0", "103"),
    ("F13", "buy", "stop", {"stop_price": "103"}, GAP_UP, "0", "106"),
    ("F14", "buy", "stop", {"stop_price": "105"}, QUIET, "0", None),
    ("F15", "sell", "stop_limit", {"stop_price": "97", "limit_price": "96.5"}, QUIET, "0", "97"),
    ("F16", "sell", "stop_limit", {"stop_price": "97", "limit_price": "96.95"}, QUIET, "10", "96.95"),
    ("F17", "sell", "stop_limit", {"stop_price": "97", "limit_price": "96"}, GAP_DOWN, "0", "96"),
    ("F18", "sell", "stop_limit", {"stop_price": "97", "limit_price": "98"}, GAP_DOWN, "0", None),
    ("F19", "sell", "trailing_stop", {"trail_amount": "3", "trail_ref_price": "100"}, QUIET, "0", "97"),
    ("F20", "sell", "trailing_stop", {"trail_percent": "0.05", "trail_ref_price": "100"}, GAP_DOWN, "0", "94"),
    ("F21", "buy", "trailing_stop", {"trail_amount": "3", "trail_ref_price": "100"}, QUIET, "0", "103"),
]


@pytest.mark.parametrize(
    ("side", "kind", "prices", "bar", "bps", "expected"),
    [row[1:] for row in BAR_VECTORS],
    ids=[row[0] for row in BAR_VECTORS],
)
def test_one_order_on_one_bar(
    side: str, kind: str, prices: dict[str, str], bar: tuple[int, int, int, int], bps: str, expected: str | None
) -> None:
    assert on_bar(order(side, kind, **prices), bar, bps).fill_price == (None if expected is None else D(expected))


def test_f22_the_strict_limit_needs_a_trade_beyond_it() -> None:
    at_the_low = order("buy", "limit", limit_price="96")
    assert on_bar(at_the_low, QUIET).fill_price == 96
    assert on_bar(at_the_low, QUIET, limit_fill="through").fill_price is None


def test_f23_a_limit_that_must_fill_at_once_is_cancelled() -> None:
    assert on_bar(order("buy", "limit", "ioc", limit_price="98"), QUIET).cancel


def test_f24_a_trailing_stop_is_tested_before_it_is_moved() -> None:
    """The bar runs up to 110 and closes at 102, below the moved stop at 105. The stop surely triggered inside the
    bar, but the platform only moves it and sells at the open of the next bar."""
    trailing = order("sell", "trailing_stop", trail_amount="5", trail_ref_price="100")
    first = on_bar(trailing, (100, 110, 100, 102))
    assert (first.fill_price, first.new_trail_ref) == (None, D(110))
    trailing.trail_ref_price = first.new_trail_ref
    assert on_bar(trailing, (101, 103, 99, 102)).fill_price == 101


@pytest.mark.parametrize(
    ("side", "kind", "prices", "expected"),
    [
        ("buy", "market", {}, "100.02"),
        ("sell", "market", {}, "99.98"),
        ("buy", "limit", {"limit_price": "100.05"}, "100.02"),
        ("buy", "limit", {"limit_price": "100"}, None),
        ("sell", "stop", {"stop_price": "100"}, "99.98"),
        ("sell", "stop", {"stop_price": "99.99"}, None),
    ],
    ids=["Q1", "Q2", "Q3", "Q4", "Q5", "Q6"],
)
def test_one_order_on_one_quote(side: str, kind: str, prices: dict[str, str], expected: str | None) -> None:
    """Last 100.00, bid 99.98, ask 100.02: stops are triggered by the last price and filled on the other side."""
    quote = Quote(T0, T0, price=100.0, bid=99.98, ask=100.02)
    match = match_quote(order(side, kind, **prices), quote, slippage_bps=D(0), spread_bps=D(0))
    assert match.fill_price == (None if expected is None else D(expected))
