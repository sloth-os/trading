"""A live bot whose data sources do not answer: it waits, whatever old bars are stored."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.core.clock import day_start
from app.sim.automation import AutomationContext
from tests.unit.workbench.test_workbench_bots import Bench, bench, live_bot, wait_for_runs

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


async def test_a_quote_newer_than_the_bars_shows_that_they_are_late(bench: Bench) -> None:
    """The source of quotes answers, the one of histories does not."""
    h = bench.h
    bot, days = await live_bot(bench)
    bars = h.market._bars["AAA"]
    h.market._bars["AAA"] = {day: bar for day, bar in bars.items() if day < days[-1] - timedelta(days=9)}
    await h.market.quotes(["AAA"])
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    assert (await bench.bots.runs(h.alice, bot.id))[0] == []
    h.market._bars["AAA"] = {**bars, date(2024, 11, 29): (101.0, 101.0, 101.0, 101.0, 1e6)}
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert run.status == "done"
