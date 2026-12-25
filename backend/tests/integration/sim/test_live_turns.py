"""The accounts need the prices of more symbols than one round of the live market asks for."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from tests.integration.sim.support import open_account
from tests.integration.sim.test_live_cycle import LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness, make_user

pytestmark = pytest.mark.settings(market_max_hot_symbols=4)
D = Decimal


async def priced(h: Harness, symbols: list[str]) -> list[str]:
    for symbol in symbols:
        await listed(h, symbol)
        h.market.set_quote(symbol, 100.0, open=100.0)
    return symbols


async def crowd(h: Harness, user_id: int, count: int, prefix: str = "AB") -> list[str]:
    """An account with one order each on ``count`` symbols, too far from the market to fill."""
    account = (await open_account(h, user_id, LIVE)).account.id
    symbols = await priced(h, [f"{prefix}{number:02d}" for number in range(count)])
    for symbol in symbols:
        order = OrderRequest(symbol, Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D(2), tif=TimeInForce.GTC)
        await h.sim.orders.submit(user_id, account, order)
    return symbols


async def rounds(h: Harness, count: int) -> list[set[str]]:
    """The symbols that each of the next rounds has asked for."""
    asked = []
    for _ in range(count):
        h.clock.advance(20)
        h.market.quote_calls.clear()
        await h.sim.live.tick()
        asked.append({symbol for symbols, _ in h.market.quote_calls for symbol in symbols})
    return asked


async def test_orders_on_many_symbols_hold_up_nobody_else(h: Harness) -> None:
    others = await crowd(h, h.bob, 30)
    await priced(h, ["ZZZ"])
    account = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.orders.submit(h.alice, account, market_buy(10, "ZZZ"))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    # Her holding is valued in every round, and each of his symbols has its turn.
    asked = await rounds(h, 10)
    assert all("ZZZ" in symbols and len(symbols) == 4 for symbols in asked)
    assert set().union(*asked) == {*others, "ZZZ"}


async def test_more_users_than_symbols_in_a_round_take_turns(h: Harness) -> None:
    symbols = await priced(h, [f"ZZ{number}" for number in range(10)])
    accounts = {}
    await crowd(h, h.bob, 10)
    for symbol in symbols:
        user_id = await make_user(h.db, f"user-{symbol.lower()}")
        accounts[user_id] = (await open_account(h, user_id, LIVE)).account.id
        await h.sim.orders.submit(user_id, accounts[user_id], market_buy(1, symbol))
    fills = 0
    for _ in range(3):
        h.clock.advance(20)
        fills += (await h.sim.live.tick()).fills
    assert fills == 10


async def test_nobody_loses_a_turn_to_others_who_trade_the_same_symbols(h: Harness) -> None:
    """Eight users with one symbol each, two of whom order in every round. Alice has the symbols of these two and one of
    her own."""
    symbols = await priced(h, [*(f"ZZ{number}" for number in range(8)), "RARE"])

    async def patient(user_id: int, account: int, symbol: str) -> None:
        order = OrderRequest(symbol, Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D(2), tif=TimeInForce.GTC)
        await h.sim.orders.submit(user_id, account, order)

    accounts = {}
    for symbol in symbols[:8]:
        user_id = await make_user(h.db, f"user-{symbol.lower()}")
        accounts[symbol] = (user_id, (await open_account(h, user_id, LIVE)).account.id)
        await patient(*accounts[symbol], symbol)
    alice = (await open_account(h, h.alice, LIVE)).account.id
    for symbol in ("ZZ6", "ZZ7", "RARE"):
        await patient(h.alice, alice, symbol)
    asked = []
    for _ in range(12):
        for symbol in ("ZZ6", "ZZ7"):
            await patient(*accounts[symbol], symbol)
        asked += await rounds(h, 1)
    counts = {symbol: sum(symbol in round_ for round_ in asked) for symbol in symbols}
    assert min(counts.values()) >= 4, counts


async def test_a_quote_that_the_poller_has_fetched_counts(h: Harness) -> None:
    symbols = await priced(h, [f"ZZ{number}" for number in range(9)])
    account = (await open_account(h, h.alice, LIVE)).account.id
    for symbol in symbols:
        await h.sim.orders.submit(h.alice, account, market_buy(1, symbol))
    assert set(h.market.watched) == set()
    h.clock.advance(20)
    await h.market.quotes(symbols)
    assert (await h.sim.live.tick()).fills == 9
    assert h.market.watched == dict.fromkeys(symbols, "hot")


async def test_a_new_order_comes_before_the_others_of_its_owner(h: Harness) -> None:
    symbols = await crowd(h, h.bob, 12)
    [first, second, _] = await rounds(h, 3)
    assert first.isdisjoint(second)
    account = (await open_account(h, h.bob, LIVE)).account.id
    [latest] = sorted((await rounds(h, 1))[0])[:1]
    h.clock.advance(1)  # the price of that round is older than the order
    await h.sim.orders.submit(h.bob, account, market_buy(1, latest))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    assert latest in symbols
