"""Live bots decide on the daily bars of the backtester, whatever calendars their symbols follow."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from sqlalchemy import update

from app.core.clock import day_start
from app.core.config import Settings
from app.db.models.identity import User
from app.db.session import Database
from app.marketdata.calendar import get_calendar
from app.marketdata.types import BarData, epoch_to_date
from app.quant import run_backtest
from app.quant.spec import BacktestConfig, StrategySpec
from app.sim.service import Simulator
from app.workbench.bots import AUTOMATION_KIND, BotService, DeploymentCreate, DeploymentUpdate
from app.workbench.strategies import StrategyService
from tests.integration.sim.support import NO_COSTS, open_account
from tests.unit.sim.fakes import OHLCV, Harness, make_harness

XNYS = get_calendar("XNYS")
#: A Friday; Thanksgiving (28 November) and a shortened session follow in the next week.
FIRST = date(2024, 11, 22)
LAST = date(2024, 12, 6)
HISTORY = date(2024, 9, 2)
CRYPTO = ("BTC-USD", "ETH-USD")
STOCKS = ("AAA", "BBB")
SECOND = timedelta(seconds=1)


def generated(symbol: str, seed: int) -> dict[date, OHLCV]:
    """A random walk with a bar on every session of the symbol's market."""
    rng = np.random.default_rng(seed)
    bars: dict[date, OHLCV] = {}
    price = 100.0
    day = HISTORY
    while day <= LAST:
        if symbol in CRYPTO or XNYS.is_session(day):
            opened = round(price * float(np.exp(rng.normal(0, 0.01))), 2)
            closed = round(opened * float(np.exp(rng.normal(0, 0.02))), 2)
            bars[day] = (opened, max(opened, closed) * 1.01, min(opened, closed) * 0.99, closed, 1e6)
            price = closed
        day += timedelta(days=1)
    return bars


class LiveMarket:
    """The live world on generated bars, driven tick by tick with a controlled clock."""

    def __init__(self, h: Harness, db: Database, settings: Settings) -> None:
        self.h, self._db, self._settings = h, db, settings
        self.strategies = StrategyService(db, h.market, lambda: settings)  # type: ignore[arg-type]
        self.bars = {symbol: generated(symbol, seed) for seed, symbol in enumerate((*CRYPTO, *STOCKS), start=5)}
        self.bots = self._service()

    async def list_symbols(self) -> None:
        for symbol, bars in self.bars.items():
            crypto = symbol in CRYPTO
            await self.h.market.add_instrument(
                symbol, asset_class="crypto" if crypto else "equity", calendar="24x7" if crypto else "XNYS"
            )
            for day, bar in bars.items():
                self.h.market.set_bar(symbol, day, bar)

    def _service(self) -> BotService:
        async def notify(*_args: Any) -> None:
            return None

        bots = BotService(
            self._db, self.h.sim, self.strategies, lambda: self._settings, notify, live_retry_seconds=0.01
        )
        self.h.sim.automation.register(AUTOMATION_KIND, bots)
        return bots

    async def stop(self) -> None:
        await self.bots.stop()
        await self.h.sim.stop()

    async def restart(self) -> None:
        """A new process on the same database."""
        await self.stop()
        self.h.sim = Simulator(self.h.settings, self.h.db, self.h.market, self.h.bus, clock=self.h.clock)  # type: ignore[arg-type]
        await self.h.sim.start(live_loop=False)
        self.bots = self._service()
        await self.bots.resume_live()

    async def bot(self, spec: Mapping[str, Any], name: str = "Bot") -> Any:
        account = await open_account(self.h, self.h.alice, 1, cash="100000", name=name)
        saved = await self.strategies.create(self.h.alice, spec)
        return await self.bots.create(
            self.h.alice, DeploymentCreate(name=name, strategy_id=saved.strategy.id, account_id=account.account.id)
        )

    async def tick(self, at: datetime, prices: Mapping[str, float], **fields: float) -> None:
        self.h.clock.set(at)
        for symbol, price in prices.items():
            self.h.market.set_quote(symbol, price, **fields)
        await self.h.sim.live.tick()
        await self.h.sim.live.wait_background()

    async def midnight(self, day: date) -> None:
        """The UTC day before ``day`` has just ended; a little later the first trades of ``day`` are made."""
        start = day_start(day)
        await self.tick(start + 5 * SECOND, {s: self.bars[s][day - timedelta(days=1)][3] for s in CRYPTO})
        await self.tick(start + 60 * SECOND, {s: self.bars[s][day][0] for s in CRYPTO})

    async def session(self, day: date) -> None:
        """The session of ``day``: its open, then its close."""
        hours = XNYS.session(day)
        assert hours is not None
        for symbol in STOCKS:
            opened = self.bars[symbol][day][0]
            self.h.market.set_quote(symbol, opened, open=opened)
        await self.tick(hours.open + 20 * SECOND, {})
        await self.tick(hours.close + 30 * SECOND, {symbol: self.bars[symbol][day][3] for symbol in STOCKS})

    async def run(self, first: date, last: date) -> None:
        """From the open of ``first`` to the first minute after ``last``."""
        day = first
        while day <= last:
            if XNYS.is_session(day):
                await self.session(day)
            day += timedelta(days=1)
            if day <= LAST:
                await self.midnight(day)

    async def runs(self, bot: Any) -> list[Any]:
        rows, _ = await self.bots.runs(self.h.alice, bot.id, limit=100)
        return rows[::-1]

    async def settled(self) -> None:
        """Wait for the evaluations and retries that run in the background."""
        for _ in range(400):
            if not self.bots._live_runs and not self.bots._retries:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the bots are still waiting")

    async def decided_days(self, bot: Any) -> list[date]:
        return [run.world_ts.date() for run in await self.runs(bot)]


@pytest.fixture
async def live(db: Database, settings: Settings) -> AsyncIterator[LiveMarket]:
    harness = await make_harness(db, settings, datetime(2024, 11, 22, 13, 0, tzinfo=UTC))
    market = LiveMarket(harness, db, settings)
    await market.list_symbols()
    await market.tick(harness.clock(), {symbol: bars[FIRST][0] for symbol, bars in market.bars.items()})
    yield market
    await market.stop()


def signals(*universe: str, **indicators: Any) -> dict[str, Any]:
    """Frequent entries and exits; the time stop counts bars of the symbol, not calendar days."""
    entry = "close > sma(close, 3)"
    return {
        "schema_version": 1,
        "name": "Crossings",
        "universe": list(universe),
        "indicators": indicators,
        "signals": {"long_entry": " and ".join([entry, *indicators]), "long_exit": "close < sma(close, 3)"},
        "sizing": {"method": "percent_equity", "value": 0.2, "max_positions": 4},
        "risk": {"max_holding_bars": 4},
    }


REBALANCE: dict[str, Any] = {
    "schema_version": 1,
    "name": "Half invested",
    "mode": "rebalance",
    "universe": ["BTC-USD", "AAA"],
    "rebalance": {"schedule": "every_n_bars", "every_n_bars": 2, "weighting": "equal", "cash_buffer": 0.5},
}

SPECS = {
    "crypto only": signals(*CRYPTO),
    "stocks only": signals(*STOCKS),
    "mixed": signals("BTC-USD", "AAA", "BBB"),
    "crypto with a stock as filter": signals("BTC-USD", calm={"symbol": "AAA", "expr": "close > sma(close, 10) * 0.9"}),
    "stocks with crypto as filter": signals(*STOCKS, calm={"symbol": "BTC-USD", "expr": "close > sma(close, 2)"}),
    "mixed rebalance": REBALANCE,
}


@pytest.mark.parametrize("name", SPECS)
async def test_a_live_bot_decides_like_the_backtest_of_the_same_period(live: LiveMarket, name: str) -> None:
    spec = SPECS[name]
    bot = await live.bot(spec)
    await live.run(FIRST, LAST - timedelta(days=1))

    bars = {
        symbol: BarData.from_rows(symbol, [(int(day_start(day).timestamp()), *bar) for day, bar in series.items()])
        for symbol, series in live.bars.items()
    }
    config = BacktestConfig(start=FIRST, end=LAST, benchmark=None, settings=dict(NO_COSTS))
    result = run_backtest(StrategySpec.model_validate(spec), config, bars)
    # The last bar of a backtest values the account; nothing is decided on it.
    decision_bars = [epoch_to_date(int(ts)) for ts in result.equity.ts[:-1]]
    runs = await live.runs(bot)
    assert [run.world_ts.date() for run in runs] == decision_bars
    assert {run.status for run in runs} == {"done"}

    expected = [
        (epoch_to_date(order.ts), order.symbol, order.side, order.tag, order.qty or order.notional)
        for order in result.orders
        if order.parent_id is None
    ]
    decided = [
        (run.world_ts.date(), intent["symbol"], intent["side"], intent["tag"], intent.get("qty") or intent["notional"])
        for run in runs
        for intent in run.signals["intents"]
    ]
    assert len(expected) >= 4 and all(not run.signals["rejections"] for run in runs)
    assert [item[:4] for item in decided] == [item[:4] for item in expected]
    if name != "mixed rebalance":
        # A tested rebalance holds back its purchases until its sale can be made at the next open of the exchange;
        # live, an affordable purchase of a round-the-clock instrument is made at once. The amounts drift apart.
        assert [item[4] for item in decided] == pytest.approx([item[4] for item in expected], rel=1e-6)


async def test_the_day_that_ended_while_the_server_was_off_is_made_up(live: LiveMarket) -> None:
    """Off from Saturday evening until Sunday, two hours after the boundary; twice, to show that nothing is repeated."""
    crypto, stocks = await live.bot(SPECS["crypto only"], "Crypto"), await live.bot(SPECS["stocks only"], "Stocks")
    await live.session(FIRST)
    saturday, sunday = FIRST + timedelta(days=1), FIRST + timedelta(days=2)
    await live.midnight(saturday)
    for minute in (0, 1):
        live.h.clock.set(day_start(sunday) + timedelta(hours=2, minutes=minute))
        await live.restart()
        await live.tick(live.h.clock(), {})
    await live.settled()
    assert await live.decided_days(crypto) == [FIRST, saturday]
    assert await live.decided_days(stocks) == [FIRST]


async def test_a_late_bar_of_the_day_is_waited_for(live: LiveMarket) -> None:
    bot = await live.bot(SPECS["crypto only"])
    late = live.h.market._bars["BTC-USD"].pop(FIRST)
    await live.midnight(FIRST + timedelta(days=1))
    assert await live.decided_days(bot) == []
    live.h.market.set_bar("BTC-USD", FIRST, late)
    await live.settled()
    assert await live.decided_days(bot) == [FIRST]


async def test_bots_of_disabled_users_and_paused_bots_rest_at_midnight(live: LiveMarket) -> None:
    paused, resting = await live.bot(SPECS["crypto only"], "Paused"), await live.bot(SPECS["crypto only"], "Resting")
    await live.bots.update(live.h.alice, paused.id, DeploymentUpdate(status="paused"))
    await live.midnight(FIRST + timedelta(days=1))
    async with live.h.db.write_session() as session:
        await session.execute(update(User).where(User.id == live.h.alice).values(status="disabled"))
    await live.midnight(FIRST + timedelta(days=2))
    assert await live.decided_days(paused) == []
    assert await live.decided_days(resting) == [FIRST]


async def test_run_now_takes_the_latest_bar_of_the_bots_own_market(live: LiveMarket) -> None:
    crypto, stocks = await live.bot(SPECS["crypto only"], "Crypto"), await live.bot(SPECS["stocks only"], "Stocks")
    filtered = await live.bot(SPECS["stocks with crypto as filter"], "Filtered")
    await live.session(FIRST)
    before_midnight = {bot.id: await live.bots.run_now(live.h.alice, bot.id) for bot in (crypto, stocks, filtered)}
    # On Friday evening the bar of Bitcoin still lacks its last hours.
    assert [run.world_ts.date() for run in before_midnight.values()] == [
        FIRST - timedelta(days=1),
        FIRST,
        FIRST - timedelta(days=1),
    ]
    live.h.clock.set(datetime(2024, 11, 24, 12, 0, tzinfo=UTC))  # Sunday
    on_sunday = [await live.bots.run_now(live.h.alice, bot.id) for bot in (crypto, stocks, filtered)]
    assert [run.world_ts.date() for run in on_sunday] == [FIRST + timedelta(days=1), FIRST, FIRST]
    assert {run.status for run in on_sunday} == {"done"}
