"""The benchmark of an account's report earns its dividends, as the account does."""

from __future__ import annotations

from datetime import date

import pytest

from tests.integration.sim.support import D0, open_account, replay_world
from tests.integration.sim.test_live_cycle import market_buy
from tests.unit.sim.fakes import Harness


async def test_an_account_that_holds_the_benchmark_does_not_beat_it(h: Harness) -> None:
    await h.market.add_instrument("SPY")
    days: list[date] = h.market.set_bars("SPY", D0, [100.0, 100.0, 98.0, 98.0])
    h.market.add_action("SPY", days[2], "dividend", 2.0)
    world = await replay_world(h, h.alice)
    account_id = (await open_account(h, h.alice, world.id, cash="10001")).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(98, "SPY"))
    await h.sim.replay.step(h.alice, world.id, 3)
    report = await h.sim.accounts.performance(h.alice, account_id)
    assert report.benchmark is not None and report.benchmark.symbol == "SPY"
    assert report.metrics.total_return == pytest.approx(0.0, abs=2e-4)
    assert report.benchmark.metrics.total_return == pytest.approx(0.0, abs=1e-12)
    assert report.benchmark.excess_return == pytest.approx(0.0, abs=2e-4)
