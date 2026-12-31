"""The bar of the last session is not the final one yet when it is stored: its close is corrected later, or is still that
of the day before. Neither hides a split that nobody tells of, nor is a big move taken for one."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

import pytest

from app.db.session import Database
from app.engine.types import Side
from app.marketdata.providers.base import PRIORITY_INTERACTIVE
from app.marketdata.types import BarData, InstrumentRef, date_to_epoch
from tests.integration.sim import test_split_day
from tests.integration.sim.test_split_day import FRIDAY, OPENING
from tests.integration.sim.test_split_night import CLOSED, SATURDAY, Server, serve  # noqa: F401
from tests.unit.marketdata import fakes
from tests.unit.sim.fakes import make_user

THURSDAY = FRIDAY - timedelta(days=1)
NOBODY = OPENING + timedelta(days=30)
MINUTES = (0, 1, 6, 12, 15, 16, 17, 60, 391, 411, 416)


def not_final_until(server: Server, moment: datetime, wrong: Callable[[float], float]) -> None:
    """Up to ``moment`` the source shows a bar of Friday whose prices are ``wrong``."""
    ask = server.vendor.daily_bars

    async def daily_bars(
        instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        bars = await ask(instrument, start, end, priority=priority)
        if server.clock.now < moment:
            last = bars.ts == date_to_epoch(FRIDAY.date())
            for column in (bars.open, bars.high, bars.low, bars.close):
                column[last] = [wrong(price) for price in column[last]]
        return bars

    server.vendor.daily_bars = daily_bars  # type: ignore[method-assign]


async def holder(server: Server, db: Database) -> tuple[int, float]:
    """An account with 40 shares from Friday, whose bars have been read in the evening, and its value then."""
    server.calendar.listed_from = NOBODY
    server.user = await make_user(db, "alice")
    await server.start()
    account = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(account, Side.BUY, 40)
    for moment in (FRIDAY + timedelta(seconds=16), *(FRIDAY + timedelta(minutes=minutes) for minutes in (61, 81))):
        await server.tick(moment)
    await server.tick(CLOSED)
    await server.market.bars("AAPL")
    return account, (await server.worth(account))[1]


@pytest.mark.parametrize(
    ("ratio", "off", "final"),
    [
        (10.0, 0.004, SATURDAY),
        (0.1, -0.05, SATURDAY),  # so far off that nothing but the corrected bar explains the price
        (1.5, 0.08, SATURDAY),
        (2.5, 0.01, SATURDAY),  # not one of the usual ratios, which may be a little off
        (2.0, 0.002, NOBODY),  # bars and quotes of two sources that never agree
        (0.1, -0.009, NOBODY),
        (1.5, 0.007, NOBODY),
    ],
)
async def test_a_corrected_close_does_not_hide_a_split(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    ratio: float,
    off: float,
    final: datetime,
) -> None:
    server = serve(ratio)
    not_final_until(server, final, lambda price: price * (1 + off))
    account, worth = await holder(server, db)
    for minutes in MINUTES:
        await server.tick(OPENING + timedelta(minutes=minutes))
        assert (await server.worth(account))[1] == pytest.approx(worth, rel=0.06), minutes
    assert (await server.worth(account))[0] == pytest.approx(40 * ratio)


@pytest.mark.parametrize(("ratio", "off"), [(10.0, 0.004), (0.1, -0.05)])
async def test_a_corrected_close_does_not_hide_a_split_of_a_day_without_the_server(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    ratio: float,
    off: float,
) -> None:
    """The source has rewritten its history meanwhile. All stored closes tell the ratio but the last one."""
    server = serve(ratio)
    not_final_until(server, SATURDAY, lambda price: price * (1 + off))
    server.vendor.rewrites_history(OPENING + timedelta(hours=10))
    account, worth = await holder(server, db)
    await server.stop()
    server.clock.now = began = OPENING + timedelta(days=1, hours=2)
    await server.start()
    for seconds in (0, 15, 30, 60, 400, 915, 930, 2000):
        await server.tick(began + timedelta(seconds=seconds))
        assert (await server.worth(account))[1] == pytest.approx(worth, rel=0.06), seconds
    assert (await server.worth(account))[0] == pytest.approx(40 * ratio)


@pytest.mark.parametrize("final", [SATURDAY, OPENING + timedelta(hours=9)], ids=["on saturday", "on monday evening"])
@pytest.mark.parametrize("move", [0.5, 2.0, 1.5])
async def test_a_move_is_no_split_although_the_bar_still_shows_the_close_before(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    move: float,
    final: datetime,
) -> None:
    """The share halves or doubles on an ordinary Friday, and the server follows it all the time."""
    real = fakes.price_on
    before = real(THURSDAY.date())

    def path(day: date, base: float = 100.0) -> float:
        return real(day, base) if day < FRIDAY.date() else round(before * move + (day - FRIDAY.date()).days * 0.1, 2)

    monkeypatch.setattr(fakes, "price_on", path)
    monkeypatch.setattr(test_split_day, "price_on", path)
    server = serve(1.0)
    server.vendor.traded_splits = []
    server.clock.now = THURSDAY
    not_final_until(server, final, lambda price: before)
    account, _ = await holder(server, db)
    evening = await server.worth(account)
    for minutes in MINUTES:
        await server.tick(OPENING + timedelta(minutes=minutes))
        assert await server.worth(account) == (evening[0], pytest.approx(evening[1], rel=0.01)), minutes
    assert await server.market.actions("AAPL", kinds=("split",)) == []
