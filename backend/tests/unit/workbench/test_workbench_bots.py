"""The bot runner on a simulator with scripted market data: late bars in the live world, rebalances."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.core.clock import day_start
from app.core.config import Settings
from app.core.errors import Conflict
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.quant import Decision
from app.sim.automation import AutomationContext
from app.workbench.bots import AUTOMATION_KIND, BotService, DeploymentCreate, DeploymentUpdate, _next_state
from app.workbench.strategies import StrategyService
from tests.integration.sim.support import D0, WALL_NOW, open_account, replay_world
from tests.unit.sim.fakes import Harness, make_harness
from tests.unit.workbench.workbench_support import ALWAYS_LONG, started_long_ago


@dataclass
class Bench:
    h: Harness
    strategies: StrategyService
    bots: BotService
    notices: list[tuple[int, str, str, int]] = field(default_factory=list)


@pytest.fixture
async def bench(db: Database, settings: Settings) -> AsyncIterator[Bench]:
    harness = await make_harness(db, settings, WALL_NOW)
    strategies = StrategyService(db, harness.market, lambda: settings)  # type: ignore[arg-type]
    notices: list[tuple[int, str, str, int]] = []

    async def notify(user_id: int, kind: str, title: str, body: str, deployment_id: int) -> None:
        notices.append((user_id, kind, title, deployment_id))

    bots = BotService(
        db, harness.sim, strategies, lambda: settings, notify, live_retry_seconds=0.01, live_retry_window_seconds=0.2
    )
    harness.sim.automation.register(AUTOMATION_KIND, bots)
    yield Bench(harness, strategies, bots, notices)
    await bots.stop()
    await harness.sim.stop()


async def wait_for_runs(bench: Bench, deployment_id: int, count: int) -> list[Any]:
    for _ in range(400):
        runs, _next = await bench.bots.runs(bench.h.alice, deployment_id)
        if len(runs) >= count:
            return runs
        await asyncio.sleep(0.01)
    raise AssertionError(f"expected {count} runs")


async def live_bot(bench: Bench) -> tuple[Any, list[date]]:
    """An always-long bot on a live account; the bar of the last completed session is still missing."""
    h = bench.h
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", date(2024, 11, 1), [100.0] * 20)
    assert days[-1] == date(2024, 11, 29)  # the session before the wall clock's Monday
    del h.market._bars["AAA"][days[-1]]
    h.market.set_quote("AAA", 100.0)
    account = await open_account(h, h.alice, 1)
    saved = await bench.strategies.create(h.alice, ALWAYS_LONG)
    bot = await bench.bots.create(
        h.alice, DeploymentCreate(name="Live bot", strategy_id=saved.strategy.id, account_id=account.account.id)
    )
    await started_long_ago(h.db, bot.id)
    return bot, days


async def test_live_bot_waits_for_the_final_daily_bar(bench: Bench) -> None:
    h = bench.h
    bot, days = await live_bot(bench)
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    runs, _ = await bench.bots.runs(h.alice, bot.id)
    assert runs == []  # nothing is decided on yesterday's bar

    h.market.set_bar("AAA", days[-1], 101.0)
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert run.status == "done" and run.world_ts == day_start(days[-1]) and len(run.order_ids) == 1
    orders, _ = await h.sim.orders.list(h.alice, bot.account_id)
    assert [(row.source, row.source_ref, row.symbol) for row in orders if row.parent_order_id is None] == [
        ("bot", f"deployment:{bot.id}", "AAA")
    ]
    # The same bar is not evaluated twice when the hook fires again.
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    assert len((await bench.bots.runs(h.alice, bot.id))[0]) == 1


async def test_live_bot_gives_up_when_the_bar_never_arrives(bench: Bench) -> None:
    h = bench.h
    bot, days = await live_bot(bench)
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert run.status == "skipped" and "AAA" in run.log and run.order_ids == []
    current = await bench.bots.get(h.alice, bot.id)
    assert current.status == "active" and current.consecutive_failures == 0

    manual = await bench.bots.run_now(h.alice, bot.id)
    assert manual.status == "skipped" and manual.signals == {"manual": True}


async def test_pausing_cancels_a_pending_retry_and_frees_the_account(bench: Bench) -> None:
    h = bench.h
    bot, days = await live_bot(bench)
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    paused = await bench.bots.update(h.alice, bot.id, DeploymentUpdate(status="paused"))
    assert paused.status == "paused" and await h.sim.automation.holder(bot.account_id) is None
    h.market.set_bar("AAA", days[-1], 101.0)
    await asyncio.sleep(0.05)
    assert (await bench.bots.runs(h.alice, bot.id))[0] == []
    with pytest.raises(Conflict):
        await bench.bots.run_now(h.alice, bot.id)

    await h.sim.automation.claim(bot.account_id, "agent", 5)
    with pytest.raises(Conflict) as taken:
        await bench.bots.update(h.alice, bot.id, DeploymentUpdate(status="active"))
    assert taken.value.code == "automation_active"
    assert (await bench.bots.get(h.alice, bot.id)).status == "paused"


async def test_a_bot_rests_while_its_account_stands_still(bench: Bench) -> None:
    """Also one that was already waiting for its bar when the prices changed their kind."""
    h = bench.h
    bot, days = await live_bot(bench)
    await h.sim.orders.submit(h.alice, bot.account_id, OrderRequest("AAA", Side.BUY, qty=Decimal(1)))
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    h.market.mode = "synthetic"
    h.market.set_bar("AAA", days[-1], 7.0)
    await asyncio.sleep(0.05)
    with pytest.raises(Conflict) as refused:
        await bench.bots.run_now(h.alice, bot.id)
    assert refused.value.code == "price_kind_mismatch"
    assert (await bench.bots.runs(h.alice, bot.id))[0] == []
    current = await bench.bots.get(h.alice, bot.id)
    assert (current.status, current.consecutive_failures) == ("active", 0)

    h.market.mode = "live"
    h.market.set_bar("AAA", days[-1], 101.0)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    (run,) = await wait_for_runs(bench, bot.id, 1)
    assert run.status == "done" and run.world_ts == day_start(days[-1])


ROTATION: dict[str, Any] = {
    "schema_version": 1,
    "name": "Rotation",
    "mode": "rebalance",
    "universe": ["AAA", "BBB"],
    "rebalance": {"schedule": "every_n_bars", "every_n_bars": 5, "rank_by": "roc(close, 3)", "top_n": 1},
}


async def test_a_rotation_on_a_cash_account_sells_and_buys_at_the_same_open(bench: Bench) -> None:
    """Like the backtest: the sales of a decision pay for its purchases, both fill on the next bar."""
    h = bench.h
    for symbol in ("AAA", "BBB"):
        await h.market.add_instrument(symbol)
    # AAA leads for nine sessions and then falls; BBB is flat and then rises.
    aaa = [100.0 * 1.01**n for n in range(9)] + [100.0 * 1.01**8 * 0.98**n for n in range(1, 12)]
    bbb = [50.0] * 9 + [50.0 * 1.02**n for n in range(1, 12)]
    days = h.market.set_bars("AAA", D0, aaa)
    h.market.set_bars("BBB", D0, bbb)
    world = await replay_world(h, h.alice, start=days[4])
    account = await open_account(h, h.alice, world.id, cash="100000")
    saved = await bench.strategies.create(h.alice, ROTATION)
    bot = await bench.bots.create(
        h.alice, DeploymentCreate(name="Rotation", strategy_id=saved.strategy.id, account_id=account.account.id)
    )

    await h.sim.replay.step(h.alice, world.id, 2)
    assert [p.symbol for p in await h.sim.accounts.positions(h.alice, bot.account_id)] == ["AAA"]

    await h.sim.replay.step(h.alice, world.id, 4)  # the bar of the second rebalance: sell AAA, buy BBB
    rotation = (await bench.bots.runs(h.alice, bot.id))[0][0]
    assert rotation.world_ts == day_start(days[10])
    assert rotation.signals["fired"] == {"AAA": ["rebalance"], "BBB": ["rebalance"]}
    assert rotation.signals["rejections"] == [] and len(rotation.order_ids) == 2

    await h.sim.replay.step(h.alice, world.id, 1)
    positions = await h.sim.accounts.positions(h.alice, bot.account_id)
    assert [p.symbol for p in positions] == ["BBB"]
    detail = await h.sim.accounts.detail(h.alice, bot.account_id)
    assert float(positions[0].market_value) > 0.9 * float(detail.valuation.equity)
    assert detail.valuation.cash >= 0
    fills, _ = await h.sim.orders.fills(h.alice, bot.account_id)
    assert len({fill.market_ts for fill in fills[:2]}) == 1  # the sale and the purchase


async def test_a_live_rotation_on_a_cash_account_waits_for_its_sales(bench: Bench) -> None:
    """Live quotes arrive symbol by symbol, so a purchase cannot count on a sale that has not filled."""
    h = bench.h
    for symbol, prices in (("AAA", [100.0] * 20), ("BBB", [50.0 + n for n in range(20)])):
        await h.market.add_instrument(symbol)
        days = h.market.set_bars(symbol, date(2024, 11, 1), prices)
        h.market.set_quote(symbol, prices[-1])
    account = await open_account(h, h.alice, 1, cash="10000")
    await h.sim.orders.submit(h.alice, account.account.id, OrderRequest("AAA", Side.BUY, qty=Decimal(95)))
    h.clock.advance(1)
    assert (await h.sim.live.tick()).fills == 1
    saved = await bench.strategies.create(h.alice, ROTATION)
    bot = await bench.bots.create(
        h.alice, DeploymentCreate(name="Live rotation", strategy_id=saved.strategy.id, account_id=account.account.id)
    )
    await started_long_ago(h.db, bot.id)
    view = await h.sim.worlds.view(None, 1)
    await bench.bots.on_bar(AutomationContext(view, day_start(days[-1]), (bot.account_id,)))
    (run,) = (await bench.bots.runs(h.alice, bot.id))[0]
    assert [(item["symbol"], item["reason"]) for item in run.signals["rejections"]] == [
        ("BBB", "insufficient_buying_power")
    ]
    assert len(run.order_ids) == 1 and "repeated on the next bar" in run.log
    assert run.signals["rejections"][0]["message"] == "The buying power does not cover this order."
    assert "buy BBB (rebalance): refused. The buying power does not cover this order." in run.log
    assert (await bench.bots.get(h.alice, bot.id)).state["last_rebalance_ts"] is None


def test_only_a_starved_rebalance_is_repeated() -> None:
    decision = Decision(intents=[], state={"halted": False, "last_rebalance_ts": 200}, fired={}, notes=[])
    previous = {"halted": False, "last_rebalance_ts": 100}
    starved = [{"symbol": "BBB", "side": "buy", "tag": "rebalance", "reason": "insufficient_buying_power"}]
    assert _next_state(decision, previous, starved, accepted_sell=True)["last_rebalance_ts"] == 100
    assert _next_state(decision, previous, starved, accepted_sell=False)["last_rebalance_ts"] == 200
    assert _next_state(decision, previous, [], accepted_sell=True)["last_rebalance_ts"] == 200
    other = [{"symbol": "BBB", "side": "buy", "tag": "entry_long", "reason": "insufficient_buying_power"}]
    assert _next_state(decision, previous, other, accepted_sell=True)["last_rebalance_ts"] == 200
    assert decision.state["last_rebalance_ts"] == 200
