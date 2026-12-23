"""A live bot whose data sources do not answer: it waits, whatever old bars are stored."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.core.clock import day_start
from app.engine.types import OrderRequest, Side
from app.sim.automation import AutomationContext
from app.workbench.bots import DeploymentCreate
from tests.integration.sim.support import open_account
from tests.unit.workbench.test_workbench_bots import Bench, bench, live_bot, wait_for_runs
from tests.unit.workbench.workbench_support import started_long_ago

__all__ = ["bench"]


@pytest.mark.parametrize("stored", ["nothing", "bars of last month"])
async def test_a_bot_waits_for_a_source_that_does_not_answer(bench: Bench, stored: str) -> None:
    """After ten days off the stored bars are old because nobody could be asked for newer ones, not because the
    instrument has stopped trading; at the first use nothing is stored at all."""
    h = bench.h
    bot, days = await live_bot(bench)
    bars = h.market._bars["AAA"]
    limit = days[-1] - timedelta(days=9)
    h.market._bars["AAA"] = {} if stored == "nothing" else {day: bar for day, bar in bars.items() if day < limit}
    h.market.sources_answer = False
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    runs, _ = await bench.bots.runs(h.alice, bot.id)
    assert runs == []

    h.market._bars["AAA"] = {**bars, days[-1]: (101.0, 101.0, 101.0, 101.0, 1e6)}
    h.market.sources_answer = True
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert (run.status, run.world_ts, len(run.order_ids)) == ("done", day_start(days[-1]), 1)


@pytest.mark.parametrize("stored", ["nothing", "bars of last month"])
@pytest.mark.parametrize("asked", [True, False])
async def test_a_quote_newer_than_the_bars_shows_that_they_are_late(bench: Bench, stored: str, asked: bool) -> None:
    """The source of quotes answers, the one of histories does not. Nobody else may have asked for a quote of a
    symbol that the account does not hold."""
    h = bench.h
    bot, days = await live_bot(bench)
    bars = h.market._bars["AAA"]
    limit = days[-1] - timedelta(days=9)
    h.market._bars["AAA"] = {} if stored == "nothing" else {day: bar for day, bar in bars.items() if day < limit}
    if asked:
        await h.market.quotes(["AAA"])
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    assert (await bench.bots.runs(h.alice, bot.id))[0] == []
    h.market._bars["AAA"] = {**bars, date(2024, 11, 29): (101.0, 101.0, 101.0, 101.0, 1e6)}
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert run.status == "done"


async def test_a_symbol_with_a_price_but_no_bars_is_waited_for(bench: Bench) -> None:
    """The source of quotes answers, the history of one symbol of the rotation could not be read at all."""
    h = bench.h
    for symbol in ("AAA", "BBB"):
        await h.market.add_instrument(symbol)
        days = h.market.set_bars(symbol, date(2024, 11, 1), [100.0] * 20)
        h.market.set_quote(symbol, 100.0)
    account_id = (await open_account(h, h.alice, 1)).account.id
    for symbol, qty in (("AAA", 48), ("BBB", 48)):
        await h.sim.orders.submit(h.alice, account_id, OrderRequest(symbol, Side.BUY, qty=Decimal(qty)))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 2
    saved = await bench.strategies.create(
        h.alice,
        {
            "schema_version": 1,
            "name": "Halves",
            "mode": "rebalance",
            "universe": ["AAA", "BBB"],
            "rebalance": {"schedule": "daily", "drift_threshold": 0.1},
        },
    )
    bot = await bench.bots.create(
        h.alice, DeploymentCreate(name="Halves", strategy_id=saved.strategy.id, account_id=account_id)
    )
    await started_long_ago(h.db, bot.id)
    bars, h.market._bars["BBB"] = h.market._bars["BBB"], {}
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (account_id,)))
    assert (await bench.bots.runs(h.alice, bot.id))[0] == []
    by_hand = await bench.bots.run_now(h.alice, bot.id)
    assert (by_hand.status, by_hand.order_ids) == ("skipped", []) and "BBB" in by_hand.log

    h.market._bars["BBB"] = bars
    run = (await wait_for_runs(bench, bot.id, 2))[0]
    assert (run.status, run.order_ids) == ("done", [])
