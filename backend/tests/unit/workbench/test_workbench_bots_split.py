"""A live bot around an ex-date. In the night before a split the bars are on the new basis, the books still on the old one,
and the price of a share that nobody has traded since it went ex contains a dividend that the account has got."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.clock import day_start
from app.engine.types import OrderRequest, Side
from app.marketdata.types import CALENDAR_24X7, ActionData
from app.sim import corporate
from app.sim.automation import AutomationContext
from app.workbench.bots import DeploymentCreate
from tests.integration.sim.support import open_account
from tests.unit.workbench.test_workbench_bots import Bench, bench, wait_for_runs

__all__ = ["bench"]

DAY = date(2024, 12, 2)
EX_DATE = date(2024, 12, 3)
NIGHT = datetime(2024, 12, 3, 5, 30, tzinfo=UTC)  # half past midnight in New York
PRE_MARKET = datetime(2024, 12, 3, 9, 1, tzinfo=UTC)
HALVES: dict[str, Any] = {
    "schema_version": 1,
    "name": "Halves",
    "mode": "rebalance",
    "universe": ["AAA", "BBB"],
    "rebalance": {"schedule": "daily", "drift_threshold": 0.1},
}


async def balanced_bot(bench: Bench, **spec: Any) -> Any:
    """A bot whose account holds what its rule asks for: half in each symbol."""
    h = bench.h
    for symbol in ("AAA", "BBB"):
        await h.market.add_instrument(symbol)
        assert h.market.set_bars(symbol, date(2024, 11, 1), [100.0] * 21)[-1] == DAY
        h.market.set_quote(symbol, 100.0)
    account_id = (await open_account(h, h.alice, 1)).account.id
    for symbol in ("AAA", "BBB"):
        await h.sim.orders.submit(h.alice, account_id, OrderRequest(symbol, Side.BUY, qty=Decimal(48)))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 2
    saved = await bench.strategies.create(h.alice, HALVES | spec)
    bench.bots._retry_window = 30.0
    return await bench.bots.create(
        h.alice, DeploymentCreate(name="Halves", strategy_id=saved.strategy.id, account_id=account_id)
    )


async def test_a_bot_waits_until_the_books_carry_the_split(bench: Bench) -> None:
    h = bench.h
    bot = await balanced_bot(bench)
    h.market.add_action("AAA", EX_DATE, "split", 2.0)
    h.market.set_bars("AAA", date(2024, 11, 1), [50.0] * 21)
    h.clock.set(NIGHT)
    by_hand = await bench.bots.run_now(h.alice, bot.id)
    assert (by_hand.status, by_hand.order_ids) == ("skipped", []) and "split of AAA" in by_hand.log
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(DAY), (bot.account_id,)))
    assert len((await bench.bots.runs(h.alice, bot.id))[0]) == 1

    h.clock.set(PRE_MARKET)
    await h.market.announce_split(h.market._actions["AAA"][0])
    h.market.set_quote("AAA", 50.0)
    assert (await h.sim.live.tick()).splits == 1
    run = (await wait_for_runs(bench, bot.id, 2))[0]
    assert (run.status, run.order_ids) == ("done", [])


async def test_a_bot_waits_while_a_split_cannot_be_booked_on_its_account(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = bench.h
    bot = await balanced_bot(bench)
    h.market.set_bars("AAA", date(2024, 11, 1), [50.0] * 21)
    await h.market.announce_split(h.market.add_action("AAA", EX_DATE, "split", 2.0))
    h.clock.set(PRE_MARKET)
    h.market.set_quote("AAA", 50.0)
    assert (await bench.bots.run_now(h.alice, bot.id)).status == "skipped"  # before the first look at the market

    async def failing(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(corporate, "apply_split", failing)
        assert (await h.sim.live.tick()).splits == 0
        assert (await bench.bots.run_now(h.alice, bot.id)).status == "skipped"
    assert (await h.sim.live.tick()).splits == 1
    run = await bench.bots.run_now(h.alice, bot.id)
    assert (run.status, run.order_ids) == ("done", [])


@pytest.mark.parametrize(("ratio", "held", "price"), [(0.1, 505, 10.0), (1.5, 51, 100.0)])
async def test_what_a_bot_takes_its_account_for_while_the_split_of_another_holding_waits(
    bench: Bench, ratio: float, held: int, price: float
) -> None:
    """The bot trades a coin around the clock and puts 40 percent of the account into it. The account also holds a share
    that no source has told a price of since the evening before its split. Its fraction cannot be paid out, so the books
    keep the old shares, and every page says that the account is worth 10,000."""
    h, coin = bench.h, "CCC-USD"
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", date(2024, 11, 1), [price] * 20)
    await h.market.add_instrument(coin, asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars(coin, date(2024, 11, 1), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 33, calendar=CALENDAR_24X7)
    h.market.set_quote("AAA", price, open=price)
    h.market.set_quote(coin, 50.0, open=50.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    account = (await open_account(h, h.alice, 1, cash="10000", settings={"allow_fractional": False})).account.id
    await h.market.announce_split(ActionData("AAA", EX_DATE, "split", ratio))
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", Side.BUY, qty=Decimal(held)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    h.market.silent = {"AAA"}
    for moment in (datetime(2024, 12, 2, 21, 5, tzinfo=UTC), PRE_MARKET):
        h.clock.set(moment)
        assert (await h.sim.live.tick()).splits == 0
    spec = {
        "schema_version": 1,
        "name": "Coins",
        "mode": "rebalance",
        "universe": [coin],
        "rebalance": {"schedule": "daily", "weighting": "fixed", "weights": {coin: 0.4}, "drift_threshold": 0.01},
    }
    saved = await bench.strategies.create(h.alice, spec)
    created = DeploymentCreate(name="Coins", strategy_id=saved.strategy.id, account_id=account)
    bot = await bench.bots.create(h.alice, created)
    h.clock.set(datetime(2024, 12, 4, 0, 1, tzinfo=UTC))
    await h.sim.live.tick()
    assert round((await h.sim.accounts.detail(h.alice, account)).valuation.equity, 1) == Decimal(10_000)
    run = (await wait_for_runs(bench, bot.id, 1))[0]
    [intent] = run.signals["intents"]
    assert intent["notional"] == pytest.approx(0.98 * 4_000, abs=1)


async def test_what_a_bot_takes_its_account_for_while_nobody_trades_a_holding_that_went_ex(bench: Bench) -> None:
    """The bot trades a coin. The account also holds a share that pays 10 dollars on Tuesday and is halted on that day."""
    h, coin = bench.h, "CCC-USD"
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", date(2024, 11, 1), [100.0] * 21)
    h.market.add_action("AAA", EX_DATE, "dividend", 10.0)
    await h.market.add_instrument(coin, asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars(coin, date(2024, 11, 1), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 33, calendar=CALENDAR_24X7)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.set_quote(coin, 50.0, open=50.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    account = (await open_account(h, h.alice, 1, cash="10000")).account.id
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", Side.BUY, qty=Decimal(50)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    h.market.set_quote("AAA", 100.0, open=100.0, ts=datetime(2024, 12, 2, 21, 0, tzinfo=UTC))
    for moment in (datetime(2024, 12, 2, 21, 21, tzinfo=UTC), datetime(2024, 12, 3, 22, 1, tzinfo=UTC)):
        h.clock.set(moment)
        await h.sim.live.tick()
    spec = {
        "schema_version": 1,
        "name": "Coins",
        "mode": "rebalance",
        "universe": [coin],
        "rebalance": {"schedule": "daily", "weighting": "fixed", "weights": {coin: 0.4}, "drift_threshold": 0.01},
    }
    saved = await bench.strategies.create(h.alice, spec)
    created = DeploymentCreate(name="Coins", strategy_id=saved.strategy.id, account_id=account)
    bot = await bench.bots.create(h.alice, created)
    h.clock.set(datetime(2024, 12, 4, 0, 1, tzinfo=UTC))
    await h.sim.live.tick()
    detail = await h.sim.accounts.detail(h.alice, account)
    assert (detail.valuation.cash, detail.valuation.equity) == (Decimal(5_500), Decimal(10_000))
    run = (await wait_for_runs(bench, bot.id, 1))[0]
    [intent] = run.signals["intents"]
    assert intent["notional"] == pytest.approx(0.98 * 4_000, abs=1)


@pytest.mark.parametrize("held", ["traded by the bot", "beside the bot"])
async def test_a_split_is_booked_while_a_bot_reads_its_bars(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """Bars per old share and books per new one, or the other way round, are never put together."""
    h = bench.h
    beside = held == "beside the bot"
    # A bot that trades BBB alone is content with the shares it has.
    alone = {"universe": ["BBB"], "rebalance": {"schedule": "daily", "max_weight": 0.48, "drift_threshold": 0.1}}
    bot = await balanced_bot(bench, **(alone if beside else {}))
    h.clock.set(datetime(2024, 12, 3, 14, 31, tzinfo=UTC))
    read, booked = h.market.bars, []

    async def bars(symbol: str, *args: Any, **kwargs: Any) -> Any:
        if not booked and symbol == ("AAA" if beside else "BBB"):  # the last one that is read
            booked.append(symbol)
            h.market.set_bars("AAA", date(2024, 11, 1), [50.0] * 21)
            await h.market.announce_split(h.market.add_action("AAA", EX_DATE, "split", 2.0))
            h.market.set_quote("AAA", 50.0)
            assert (await h.sim.live.tick()).splits == 1
        return await read(symbol, *args, **kwargs)

    monkeypatch.setattr(h.market, "bars", bars)
    run = await bench.bots.run_now(h.alice, bot.id)
    assert booked and (run.status, run.order_ids) == ("done", []), run.log
    assert "equity 10000.00" in run.log
