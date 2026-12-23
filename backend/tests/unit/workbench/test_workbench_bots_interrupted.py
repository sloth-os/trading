"""Bots under interruption: cancelled and timed-out runs, restarts, late filters, pausing mid-run."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import update

import app.workbench.bots as bots_module
from app.core.clock import day_start
from app.core.config import Settings
from app.core.errors import AppError
from app.db.models.identity import User
from app.db.session import Database
from app.quant import StrategyRunner
from app.sim.automation import AutomationContext
from app.workbench.bots import AUTOMATION_KIND, BotService, DeploymentCreate, DeploymentUpdate
from app.workbench.strategies import StrategyService
from tests.integration.sim.support import WALL_NOW, open_account, replay_world
from tests.unit.sim.fakes import Harness, make_harness
from tests.unit.workbench.workbench_support import started_long_ago

#: The session before the wall clock's Monday.
LAST = date(2024, 11, 29)
SYMBOLS = ("AAA", "BBB", "CCC")
BASKET: dict[str, Any] = {
    "schema_version": 1,
    "name": "Basket",
    "universe": list(SYMBOLS),
    "signals": {"long_entry": "close > 1", "long_exit": "close < 1"},
    "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 3},
}


class Bench:
    def __init__(self, h: Harness, db: Database, settings: Settings) -> None:
        self.h = h
        self.strategies = StrategyService(db, h.market, lambda: settings)  # type: ignore[arg-type]
        self._db, self._settings = db, settings
        self.notices: list[str] = []
        self.bots = self.service()
        self.bots.attach()

    def reattach(self) -> None:
        """Register the bots again, after a change of the simulator's limits."""
        del self.h.sim.automation._runners[AUTOMATION_KIND]
        self.bots.attach()

    def service(self) -> BotService:
        async def notify(user_id: int, kind: str, title: str, body: str, deployment_id: int) -> None:
            self.notices.append(kind)

        return BotService(
            self._db,
            self.h.sim,
            self.strategies,
            lambda: self._settings,
            notify,
            live_retry_seconds=0.01,
            live_retry_window_seconds=6 * 3600.0,
        )

    async def bot(self, spec: dict[str, Any], name: str = "Bot", *, world_id: int = 1) -> Any:
        account = await open_account(self.h, self.h.alice, world_id, name=name)
        saved = await self.strategies.create(self.h.alice, spec)
        bot = await self.bots.create(
            self.h.alice, DeploymentCreate(name=name, strategy_id=saved.strategy.id, account_id=account.account.id)
        )
        await started_long_ago(self.h.db, bot.id)
        return bot

    async def context(self, day: date, *bots: Any) -> AutomationContext:
        view = await self.h.sim.worlds.view(None, 1)
        return AutomationContext(view, day_start(day), tuple(bot.account_id for bot in bots))

    async def runs(self, bot: Any) -> list[Any]:
        return (await self.bots.runs(self.h.alice, bot.id))[0]

    async def orders(self, bot: Any) -> list[Any]:
        return (await self.h.sim.orders.list(self.h.alice, bot.account_id))[0]

    async def wait_for_run(self, bot: Any) -> Any:
        for _ in range(400):
            if runs := await self.runs(bot):
                return runs[0]
            await asyncio.sleep(0.01)
        raise AssertionError("the bot was not evaluated")


@pytest.fixture
async def bench(db: Database, settings: Settings) -> AsyncIterator[Bench]:
    harness = await make_harness(db, settings, WALL_NOW)
    for symbol in SYMBOLS:
        await harness.market.add_instrument(symbol)
        days = harness.market.set_bars(symbol, date(2024, 11, 1), [100.0] * 20)
        harness.market.set_quote(symbol, 100.0)
    assert days[-1] == LAST
    bench = Bench(harness, db, settings)
    yield bench
    await bench.bots.stop()
    await harness.sim.stop()


class Gate:
    """Lets the first ``free`` order submissions pass and holds the next one until released."""

    def __init__(self, bench: Bench, monkeypatch: pytest.MonkeyPatch, free: int) -> None:
        self.reached, self.release = asyncio.Event(), asyncio.Event()
        submit = bench.h.sim.orders.submit
        count = 0

        async def gated(*args: Any, **kwargs: Any) -> Any:
            nonlocal count
            count += 1
            if count > free and not self.release.is_set():
                self.reached.set()
                await self.release.wait()
            return await submit(*args, **kwargs)

        monkeypatch.setattr(bench.h.sim.orders, "submit", gated)


async def test_a_repeated_run_places_the_orders_the_interrupted_one_did_not(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = await bench.bot(BASKET)
    gate = Gate(bench, monkeypatch, free=1)
    run = asyncio.create_task(bench.bots.run_now(bench.h.alice, bot.id))
    context = await bench.context(LAST, bot)
    await gate.reached.wait()
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    gate.release.set()
    # The scheduled run is interrupted after its first order as well, then repeated.
    second = Gate(bench, monkeypatch, free=1)
    interrupted = asyncio.create_task(bench.bots._run(bot.id, context.world, context.bar_ts, manual=False))
    await second.reached.wait()
    interrupted.cancel()
    await asyncio.gather(interrupted, return_exceptions=True)
    second.release.set()

    await bench.bots.on_bar(context)
    assert sorted(order.symbol for order in await bench.orders(bot)) == list(SYMBOLS)
    assert (await bench.runs(bot))[0].status == "done"


ROTATION: dict[str, Any] = {
    "schema_version": 1,
    "name": "Thirds",
    "mode": "rebalance",
    "universe": list(SYMBOLS),
    "rebalance": {"schedule": "monthly", "weighting": "equal"},
}


async def test_a_repeated_rebalance_buys_the_amounts_of_the_original_decision(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orders placed before the interruption reserve buying power; the rest is not scaled down for it."""
    undisturbed, bot = await bench.bot(ROTATION, "Undisturbed"), await bench.bot(ROTATION)
    await bench.bots.on_bar(await bench.context(LAST, undisturbed))
    context = await bench.context(LAST, bot)
    gate = Gate(bench, monkeypatch, free=2)
    interrupted = asyncio.create_task(bench.bots._run(bot.id, context.world, context.bar_ts, manual=False))
    await gate.reached.wait()
    interrupted.cancel()
    await asyncio.gather(interrupted, return_exceptions=True)
    gate.release.set()

    await bench.bots.on_bar(context)
    wanted = {order.symbol: order.notional for order in await bench.orders(undisturbed)}
    assert len(wanted) == 3
    assert {order.symbol: order.notional for order in await bench.orders(bot)} == wanted


async def test_orders_of_a_manual_run_count_for_the_scheduled_run_on_the_same_bar(bench: Bench) -> None:
    bot = await bench.bot(BASKET)
    await bench.bots.run_now(bench.h.alice, bot.id)
    await bench.bots.on_bar(await bench.context(LAST, bot))
    assert sorted(order.symbol for order in await bench.orders(bot)) == list(SYMBOLS)


async def test_a_slow_bot_does_not_cost_the_others_their_session(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The simulator bounds the call of the hook; in the live world that is one call for all users' bots."""
    slow, quick = await bench.bot(BASKET, "Slow"), await bench.bot(BASKET, "Quick")
    gate = Gate(bench, monkeypatch, free=1)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(bench.bots.on_bar(await bench.context(LAST, slow, quick)), timeout=0.2)
    gate.release.set()
    for bot in (slow, quick):
        assert (await bench.wait_for_run(bot)).status == "done"
        assert sorted(order.symbol for order in await bench.orders(bot)) == list(SYMBOLS)


async def test_nothing_is_ordered_after_a_pause_was_confirmed(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bot = await bench.bot(BASKET)
    gate = Gate(bench, monkeypatch, free=1)
    run = asyncio.create_task(bench.bots.on_bar(await bench.context(LAST, bot)))
    await gate.reached.wait()
    pause = asyncio.create_task(
        bench.bots.update(bench.h.alice, bot.id, DeploymentUpdate(status="paused", cancel_orders=True))
    )
    await asyncio.sleep(0.05)
    gate.release.set()
    paused = await pause
    await run
    assert paused.status == "paused"
    orders = await bench.orders(bot)
    assert orders and {order.status for order in orders} == {"canceled"}


async def test_one_refused_order_does_not_stop_the_others(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bot = await bench.bot(BASKET)
    submit = bench.h.sim.orders.submit

    async def flaky(user_id: int, account_id: int, request: Any, **kwargs: Any) -> Any:
        if request.symbol == "BBB":
            raise AppError("The price source is not reachable.", code="provider_unavailable")
        return await submit(user_id, account_id, request, **kwargs)

    monkeypatch.setattr(bench.h.sim.orders, "submit", flaky)
    await bench.bots.on_bar(await bench.context(LAST, bot))
    (run,) = await bench.runs(bot)
    orders = await bench.orders(bot)
    assert sorted(order.symbol for order in orders) == ["AAA", "CCC"]
    assert sorted(run.order_ids) == sorted(order.id for order in orders)
    assert [item["reason"] for item in run.signals["rejections"]] == ["provider_unavailable"]


FILTERED: dict[str, Any] = {
    **BASKET,
    "universe": ["AAA"],
    "indicators": {"market_up": {"symbol": "BBB", "expr": "close > 100"}},
    "signals": {"long_entry": "market_up", "long_exit": "not market_up"},
}


async def test_a_live_bot_waits_for_the_bar_of_its_filter_symbol(bench: Bench) -> None:
    bot = await bench.bot(FILTERED)
    del bench.h.market._bars["BBB"][LAST]
    await bench.bots.on_bar(await bench.context(LAST, bot))
    assert await bench.runs(bot) == []  # not decided on the day before's filter value
    bench.h.market.set_bar("BBB", LAST, 101.0)
    run = await bench.wait_for_run(bot)
    assert run.status == "done" and len(run.order_ids) == 1


async def test_a_symbol_without_data_for_weeks_does_not_hold_up_the_rest(bench: Bench) -> None:
    bot = await bench.bot(BASKET | {"signals": {"long_entry": "close > sma(close, 15) / 2", "long_exit": "close < 1"}})
    for day in [day for day in bench.h.market._bars["BBB"] if day > date(2024, 11, 12)]:
        del bench.h.market._bars["BBB"][day]
    bench.h.market.set_quote("BBB", 100.0, ts=datetime(2024, 11, 12, 21, 0, tzinfo=UTC))  # its last trade
    await bench.bots.on_bar(await bench.context(LAST, bot))
    (run,) = await bench.runs(bot)
    assert run.status == "done"
    assert sorted(order.symbol for order in await bench.orders(bot)) == ["AAA", "CCC"]


async def test_a_session_missed_through_a_restart_is_made_up(bench: Bench) -> None:
    bot = await bench.bot(BASKET)
    context = await bench.context(LAST, bot)
    del bench.h.market._bars["AAA"][LAST]
    await bench.bots.on_bar(context)  # waits for the bar of AAA
    await bench.bots.stop()  # the process ends
    bench.h.market.set_bar("AAA", LAST, 100.0)

    bench.h.clock.set(day_start(LAST).replace(hour=20))
    bench.bots = bench.service()
    await bench.bots.resume_live()
    assert (await bench.wait_for_run(bot)).status == "done"
    assert len(await bench.orders(bot)) == 3

    await bench.bots.stop()
    bench.bots = bench.service()
    await bench.bots.resume_live()
    await bench.bots.on_bar(context)
    assert len(await bench.runs(bot)) == 1  # nothing is evaluated twice


async def test_nothing_runs_for_a_disabled_user_after_a_restart_or_a_retry(bench: Bench) -> None:
    waiting, missed = await bench.bot(BASKET, "Waiting"), await bench.bot(BASKET, "Missed")
    del bench.h.market._bars["AAA"][LAST]
    await bench.bots.on_bar(await bench.context(LAST, waiting))  # retried until the bar of AAA is there
    async with bench.h.db.write_session() as session:
        await session.execute(update(User).where(User.id == bench.h.alice).values(status="disabled"))
    bench.h.market.set_bar("AAA", LAST, 100.0)
    bench.h.clock.set(day_start(LAST).replace(hour=20))
    await bench.bots.resume_live()
    await asyncio.sleep(0.3)
    for bot in (waiting, missed):
        assert await bench.runs(bot) == [] and await bench.orders(bot) == []


async def test_a_bot_whose_owner_is_disabled_during_the_evaluation_orders_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, prepare = await bench.bot(BASKET, "Basket"), bots_module._prepare

    async def disable_meanwhile(*args: Any) -> Any:
        async with bench.h.db.write_session() as session:
            await session.execute(update(User).where(User.id == bench.h.alice).values(status="disabled"))
        return await prepare(*args)

    monkeypatch.setattr(bots_module, "_prepare", disable_meanwhile)
    await bench.bots.on_bar(await bench.context(LAST, bot))
    assert [run.status for run in await bench.runs(bot)] == ["skipped"] and await bench.orders(bot) == []


async def test_slow_bots_of_a_replay_world_leave_the_others_their_bar(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The evaluation of each bot is bounded; the call of the simulator has to leave time for all of them."""
    world = await replay_world(bench.h, bench.h.alice, start=date(2024, 11, 27))
    bench.h.sim.automation._sync_timeout = 0.3
    bench.reattach()
    names = ["Slow 1", "Slow 2", "Slow 3", "Quick"]
    bots = [await bench.bot(BASKET, name, world_id=world.id) for name in names]
    evaluate = bench.bots._evaluate

    async def paced(row: Any, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.15 if row.name.startswith("Slow") else 0)
        return await evaluate(row, *args, **kwargs)

    monkeypatch.setattr(bench.bots, "_evaluate", paced)
    await bench.h.sim.replay.step(bench.h.alice, world.id)
    assert [len(await bench.runs(bot)) for bot in bots] == [1, 1, 1, 1]


async def test_rules_are_evaluated_outside_the_event_loop(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[int] = []
    prepare = StrategyRunner.prepare

    def recorded(self: StrategyRunner, *args: Any, **kwargs: Any) -> Any:
        threads.append(threading.get_ident())
        return prepare(self, *args, **kwargs)

    monkeypatch.setattr(StrategyRunner, "prepare", recorded)
    bot = await bench.bot(BASKET)
    threads.clear()
    await bench.bots.on_bar(await bench.context(LAST, bot))
    assert threads and threading.get_ident() not in threads


async def test_a_bot_reactivated_right_after_its_error_keeps_the_account(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = await bench.bot(BASKET)
    view = await bench.h.sim.worlds.view(None, 1)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(bench.bots, "_evaluate", broken)
    for _ in range(2):
        await bench.bots._run(bot.id, view, day_start(LAST), manual=False)
    record = bench.bots._record
    reactivation: list[asyncio.Task[Any]] = []

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        result = await record(*args, **kwargs)
        reactivation.append(
            asyncio.create_task(bench.bots.update(bench.h.alice, bot.id, DeploymentUpdate(status="active")))
        )
        await asyncio.sleep(0.1)  # the owner reacts at once
        return result

    monkeypatch.setattr(bench.bots, "_record", recorded)
    await bench.bots._run(bot.id, view, day_start(LAST), manual=False)
    assert (await reactivation[0]).status == "active"
    assert await bench.h.sim.automation.holder(bot.account_id) is not None
