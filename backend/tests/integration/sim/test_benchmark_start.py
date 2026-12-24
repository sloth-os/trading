"""The comparison of an account with the benchmark begins at the moment of its opening or reset."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.db.models.sim import Account
from app.engine.types import OrderRequest, Side
from app.sim import accounts as accounts_module
from app.sim.mapping import BENCHMARK_START_KEY
from tests.integration.sim.support import D0, open_account, replay_world
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed
from tests.unit.sim.fakes import Harness

D = Decimal
SETTLED = timedelta(minutes=20)
MONDAY = date(2024, 12, 2)


@pytest.fixture(autouse=True)
async def benchmark(h: Harness) -> None:
    """SPY closed at 100 on Friday and stands at 102 on Monday."""
    await listed(h, "SPY")
    h.market.set_quote("SPY", 102.0, open=101.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


async def bought(h: Harness, account: int, qty: str) -> None:
    await h.sim.orders.submit(h.alice, account, OrderRequest("SPY", Side.BUY, qty=D(qty)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1


async def closing(h: Harness, *prices: float) -> None:
    """Monday and the days after it close at these prices of the benchmark."""
    for number, price in enumerate(prices):
        h.market.set_quote("SPY", price, open=price)
        h.clock.set(CLOSE + timedelta(days=number) + SETTLED + timedelta(seconds=5))
        await h.sim.live.tick()
        h.market.set_bar("SPY", MONDAY + timedelta(days=number), price)


async def curves(h: Harness, account: int) -> tuple[list[float], list[float]]:
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.benchmark is not None
    return report.curve, report.benchmark.curve


async def note(h: Harness, account: int, change: dict[str, Any] | None) -> dict[str, Any]:
    """The note about the start as it was; ``change`` is written over it, ``None`` takes it away."""
    async with h.db.write_session() as session:
        row = await session.get(Account, account)
        assert row is not None
        stored = dict(row.settings.get(BENCHMARK_START_KEY, {}))
        others = {key: value for key, value in row.settings.items() if key != BENCHMARK_START_KEY}
        row.settings = others if change is None else {**others, BENCHMARK_START_KEY: {**stored, **change}}
        return stored


@pytest.mark.parametrize("again", [False, True], ids=["opened", "reset"])
async def test_who_holds_the_benchmark_from_the_first_minute_on_does_not_beat_it(h: Harness, again: bool) -> None:
    """What it did before the first minute of the account is no part of either. A tenth of the money stays in cash."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    if again:
        h.market.set_quote("SPY", 80.0, open=101.0)
        h.clock.advance(3600)
        await h.sim.live.tick()
        await bought(h, account, "1")
        h.market.set_quote("SPY", 102.0, open=101.0)
        h.clock.advance(120)
        await h.sim.accounts.reset(h.alice, account)
    await bought(h, account, str(D(9_000) / 102)[:9])
    await closing(h, 104.04, 96.0)
    own, benchmark = await curves(h, account)
    assert benchmark == [1.0, pytest.approx(1.02), pytest.approx(96 / 102)]
    assert own == [pytest.approx(0.1 + 0.9 * level, abs=1e-6) for level in benchmark]


async def test_an_account_that_is_opened_at_night_starts_at_the_last_close(h: Harness) -> None:
    await closing(h, 104.0)
    account = (await open_account(h, h.alice, LIVE)).account.id
    h.clock.set(datetime(2024, 12, 3, 21, 20, 5, tzinfo=UTC))
    h.market.set_quote("SPY", 96.0, open=100.0)
    await h.sim.live.tick()
    h.market.set_bar("SPY", date(2024, 12, 3), 96.0)
    assert (await curves(h, account))[1] == [1.0, pytest.approx(96 / 104)]


@pytest.mark.parametrize("paid_at", [CLOSE + timedelta(minutes=10), datetime(2024, 12, 3, 0, 30, tzinfo=UTC)])
async def test_each_day_is_compared_with_the_same_day(h: Harness, paid_at: datetime) -> None:
    """A payment while the sources are silent all evening moves the value of Monday to a later time, once even to
    Tuesday's date."""
    account = (await open_account(h, h.alice, LIVE, cash="1020")).account.id
    await bought(h, account, "9")
    h.market.frozen, h.market.sources_answer = True, False
    for moment in (CLOSE + timedelta(seconds=5), paid_at):
        h.clock.set(moment)
        await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account, D(100))
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_quote("SPY", 104.0, open=100.0)
    h.market.set_bar("SPY", MONDAY, 104.0)
    h.clock.set(paid_at + timedelta(minutes=10))
    await h.sim.live.tick()
    for number, price in ((1, 96.0), (2, 102.0)):
        h.market.set_quote("SPY", price, open=price)
        h.clock.set(CLOSE + timedelta(days=number) + SETTLED + timedelta(seconds=5))
        await h.sim.live.tick()
        h.market.set_bar("SPY", MONDAY + timedelta(days=number), price)
    levels = [102.0, 104.0, 96.0, 102.0]
    assert (await curves(h, account))[1] == [pytest.approx(level / 102.0) for level in levels]


@pytest.mark.parametrize("change", [None, {"mode": "synthetic"}], ids=["no note", "a note at other prices"])
async def test_without_a_note_of_its_prices_the_last_close_before_the_opening_counts(
    h: Harness, change: dict[str, Any] | None
) -> None:
    """Accounts from before the notes, and those that were opened while the server had generated prices."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    assert (await note(h, account, change))["factor"] == pytest.approx(1.02)
    await closing(h, 104.0)
    assert (await curves(h, account))[1] == [1.0, pytest.approx(1.04)]


async def test_a_source_that_does_not_answer_keeps_nobody_from_opening_an_account(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def silent(*_: Any, **__: Any) -> None:
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(accounts_module, "_BENCHMARK_PATIENCE", 0.05)
        patch.setattr(accounts_module, "mark_at", silent)
        account = (await open_account(h, h.alice, LIVE)).account.id
    assert await note(h, account, None) == {}
    await closing(h, 104.0)
    assert (await curves(h, account))[1] == [1.0, pytest.approx(1.04)]


async def test_a_replay_begins_at_the_close_of_its_first_day(h: Harness) -> None:
    h.market.set_bars("SPY", D0, [100.0, 102.0, 104.0])
    await listed(h, "AAA")
    h.market.set_bars("AAA", D0, [10.0, 10.0, 10.0])
    world = await replay_world(h, h.alice)
    account = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.replay.step(h.alice, world.id, 2)
    assert (await curves(h, account))[1] == [1.0, pytest.approx(1.02), pytest.approx(1.04)]
    assert await note(h, account, None) == {}
