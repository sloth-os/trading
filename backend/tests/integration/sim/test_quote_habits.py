"""What sources do with their rows around the bell and next to a split, on the books: the change counts from the close of
the day itself after the bell, the row of the day before is still shown, or prices of a Sunday night come per new share.
Nobody is worth more or less by it."""

# ruff: noqa: F811 - the fixtures come from the other module
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from app.engine.types import Side
from app.marketdata.providers.base import PRIORITY_INTERACTIVE, PRIORITY_POLLING
from app.marketdata.types import BarData, InstrumentRef, QuoteData, date_to_epoch
from tests.integration.sim.test_split_day import FRIDAY, OPENING, Vendor
from tests.integration.sim.test_split_night import CLOSED, EARLY, SOON, Server, serve  # noqa: F401
from tests.unit.marketdata.fakes import price_on
from tests.unit.sim.fakes import make_user

BELL = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
#: Sunday, nine in the evening in New York.
NIGHT = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
CLOSE, THURSDAY = price_on(FRIDAY.date()), price_on(date(2026, 12, 17))


class Moving(Vendor):
    """The price moves to ``factor`` times itself on Friday, and goes on after the bell, when its change counts from the
    close of the day."""

    factor = 1.0

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        bars = await super().daily_bars(instrument, start, end, priority=priority)
        for column in (bars.open, bars.high, bars.low, bars.close):
            column[bars.ts >= date_to_epoch(FRIDAY.date())] *= self.factor
        return bars

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        found, now = await super().quotes(instruments, priority=priority), self.clock()
        if now < BELL:
            return {name: replace(quote, price=quote.price * self.factor) for name, quote in found.items()}
        previous = CLOSE * self.factor
        if now >= OPENING:
            return {
                name: replace(quote, price=quote.price * self.factor, prev_close=previous)
                for name, quote in found.items()
            }
        return {
            name: replace(quote, price=round(previous * 1.002, 2), prev_close=previous, ts=min(now, BELL + 4 * HOUR))
            for name, quote in found.items()
        }


class Stuck(Vendor):
    """Nobody trades the share before noon of the ex-date: until then the row of Friday, as if it were of now."""

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        found, now = await super().quotes(instruments, priority=priority), self.clock()
        if now < OPENING or now >= OPENING + 2 * HOUR:
            return found
        return {name: replace(quote, price=CLOSE, prev_close=THURSDAY, ts=now) for name, quote in found.items()}


class Overnight(Vendor):
    """On Sunday, at nine in the evening in New York, the trading day of Monday begins, per new share."""

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        found, now = await super().quotes(instruments, priority=priority), self.clock()
        if not NIGHT <= now < OPENING:
            return found
        close = CLOSE / self.traded_splits[0][1]
        return {name: replace(quote, price=close * 1.002, prev_close=close, ts=now) for name, quote in found.items()}


async def started(server: Server, vendor: type[Vendor], ratio: float) -> None:
    splits = server.vendor.traded_splits
    server.vendor = vendor("vendor", tuple(server.vendor.capabilities), clock=server.clock)
    server.vendor.traded_splits = splits if ratio != 1 else []
    server.user = await make_user(server.db, "alice")
    await server.start()


@pytest.mark.parametrize("factor", [0.5, 1.2, 2.0])
async def test_an_evening_without_any_split(serve: Callable[[float], Server], factor: float) -> None:
    server = serve(1.0)
    server.calendar.listed_from = OPENING + timedelta(days=9)
    await started(server, Moving, 1.0)
    assert isinstance(server.vendor, Moving)
    server.vendor.factor = factor
    holder, short = await server.account(), await server.account(kind="margin")
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(holder, Side.BUY, 30)
    await server.order(short, Side.SELL, 20)
    await server.tick(FRIDAY + timedelta(seconds=16))
    before = await server.worth(holder), await server.worth(short)
    minutes = [59, *range(60, 90, 3), *range(100, 300, 20)]
    for moment in [*(FRIDAY + timedelta(minutes=i) for i in minutes), EARLY + SOON, OPENING + SOON, OPENING + HOUR]:
        await server.tick(moment)
        for account, (qty, equity) in zip((holder, short), before, strict=True):
            now = await server.worth(account)
            assert (now[0], abs(now[1] / equity - 1) < 0.03) == (qty, True), (moment, now, equity)
        assert server.market.awaits_split("AAPL") is None
    assert await server.market.actions("AAPL", kinds=("split",)) == []


@pytest.mark.parametrize("ratio", [2.0, 0.1])
async def test_a_row_per_old_share_on_the_ex_date(serve: Callable[[float], Server], ratio: float) -> None:
    """The books follow the announced split in the morning. Nobody buys or sells at the price of an old share."""
    server = serve(ratio)
    server.calendar.listed_from = FRIDAY - timedelta(days=3)
    await started(server, Stuck, ratio)
    holder, buyer = await server.account(), await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(holder, Side.BUY, 80)
    await server.tick(FRIDAY + timedelta(seconds=16))
    _, worth = await server.worth(holder)
    for moment in (
        BELL + SOON,
        CLOSED,
        EARLY + SOON,
        *(OPENING + timedelta(minutes=i) for i in (0, 1, 10, 16, 17, 40)),
    ):
        await server.tick(moment)
        assert (await server.worth(holder))[1] == pytest.approx(worth, rel=0.02), moment
    await server.order(holder, Side.SELL, int(80 * ratio))
    await server.order(buyer, Side.BUY, 1 if ratio < 1 else 80)
    for moment in (*(OPENING + timedelta(minutes=i) for i in (41, 42)), OPENING + 2 * HOUR, OPENING + 2 * HOUR + SOON):
        await server.tick(moment)
        for account in (holder, buyer):
            assert (await server.worth(account))[1] == pytest.approx(10_000, rel=0.02), moment


@pytest.mark.parametrize("off", [True, False], ids=["off since friday", "running"])
@pytest.mark.parametrize("ratio", [2.0, 0.1])
async def test_the_night_to_an_ex_date(serve: Callable[[float], Server], ratio: float, off: bool) -> None:
    server = serve(ratio)
    server.calendar.listed_from = FRIDAY - timedelta(days=3)
    await started(server, Overnight, ratio)
    holder = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(holder, Side.BUY, 80)
    await server.tick(FRIDAY + timedelta(seconds=16))
    _, worth = await server.worth(holder)
    if off:
        await server.stop()
        server.clock.now = NIGHT + timedelta(minutes=30)
        await server.start()
        await server.market._read_stored()  # as when the whole application starts
    moments = [NIGHT + timedelta(minutes=i) for i in (31, 32, 40, 180)]
    for moment in (*moments, EARLY + SOON, EARLY + HOUR, OPENING + SOON, OPENING + HOUR):
        await server.tick(moment)
        qty, equity = await server.worth(holder)
        assert equity == pytest.approx(worth, rel=0.02), (moment, qty)
    assert qty == 80 * ratio
