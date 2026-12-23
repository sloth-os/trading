"""A live bot in the night before a split: the bars are on the new basis, the books still on the old one."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.core.clock import day_start
from app.engine.types import OrderRequest, Side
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


async def balanced_bot(bench: Bench) -> Any:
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
    saved = await bench.strategies.create(h.alice, HALVES)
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
    h.market.announce_split(h.market._actions["AAA"][0])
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
    h.market.announce_split(h.market.add_action("AAA", EX_DATE, "split", 2.0))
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
