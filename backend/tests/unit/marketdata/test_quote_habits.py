"""What sources do with their rows on days without any split, or next to one: they count the change from another close
after the bell, err once, still show the row of the day before, or have prices of a Sunday night. None of it may be taken
for a split, hold a price back for long, or give one out on another basis than the books."""

# ruff: noqa: F811 - the fixtures come from the other module
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.marketdata.providers.base import PRIORITY_INTERACTIVE
from app.marketdata.service import MarketDataService
from app.marketdata.types import ActionData, BarData, InstrumentRef, QuoteData, date_to_epoch

from .fakes import FakeClock, TradedProvider, price_on, wait_until
from .test_split_day import (  # noqa: F401
    CLOSE,
    EX_DATE,
    FRIDAY,
    OPENING,
    SOURCE,
    THURSDAY,
    Desk,
    clock,
    desk,
    last_close,
    shown,
)

#: The bell of Friday, 18 December 2026, and Sunday, 9:30 in the evening in New York.
BELL = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
SUNDAY_NIGHT = datetime(2026, 12, 21, 2, 30, tzinfo=UTC)


class Moved(TradedProvider):
    """The share closes at ``factor`` times its price ``since`` that day."""

    factor, since = 1.0, FRIDAY

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        bars = await super().daily_bars(instrument, start, end, priority=priority)
        for column in (bars.open, bars.high, bars.low, bars.close):
            column[bars.ts >= date_to_epoch(self.since)] *= self.factor
        return bars


def closes_at(desk: Desk, day: date, close: float) -> None:
    source = desk.source = Moved("vendor", SOURCE, clock=desk.clock)
    source.factor, source.since = close / price_on(day), day


async def told(
    desk: Desk, service: MarketDataService, price: float, previous: float | None, *, jumps: bool = False, **row: object
) -> QuoteData:
    """What is given out for a row of the source, once everything that it raised has been answered. The first price that
    ``jumps`` from the close before waits for that."""
    desk.source.quote_overrides["AAPL"] = {"price": price, "prev_close": previous, **row}
    quote = await shown(service)
    await wait_until(lambda: not service._tasks)
    if jumps:
        assert quote is None or quote.price != price
        desk.clock.advance(16)
        quote = await shown(service)
    assert quote is not None
    return quote


@pytest.mark.parametrize("move", [1.02, 1.2, 0.5, 1.5, 2.0], ids=lambda move: f"x{move}")
@pytest.mark.parametrize("sources", ["one", "two that differ"])
async def test_an_evening_whose_change_counts_from_the_close_of_the_day(
    desk: Desk, clock: FakeClock, move: float, sources: str
) -> None:
    """On Friday the share moved by ``move``. After the bell its price goes on, and the source names the close of Friday
    as the previous one."""
    close = round(THURSDAY * move, 2)
    closes_at(desk, FRIDAY, close)
    clock.set(BELL - timedelta(hours=1))
    service = desk.service()
    assert await last_close(service) == THURSDAY
    clock.set(BELL - timedelta(seconds=40))
    assert (await told(desk, service, close, THURSDAY, jumps=abs(move - 1) > 0.15)).price == close

    asked = desk.asked()
    for step in range(40):  # from now on a row is asked for every five minutes
        clock.set(BELL + timedelta(minutes=6 * step, seconds=5))
        if step == 11:
            assert await last_close(service) == pytest.approx(close)
            asked = desk.asked()
        price = round(close * (1 + 0.003 * (step % 7) + 0.002 * step), 2)
        quote = await told(desk, service, price, THURSDAY if sources != "one" and step % 2 else close)
        assert (quote.price, quote.prev_close) == (price, THURSDAY), clock()
        assert service.awaits_split("AAPL") is None
        assert desk.asked() == asked, "nothing is in doubt"

    # The next session starts from Friday's close, whoever names it.
    clock.set(OPENING + timedelta(minutes=1))
    quote = await told(desk, service, close * 1.01, close)
    assert (quote.price, quote.prev_close, desk.heard) == (close * 1.01, close, [])


async def test_a_spin_off_and_its_evening(desk: Desk, clock: FakeClock) -> None:
    """The previous close of the ex-date was accepted for what it is. It stays the one of the day after the bell, also
    when nobody has asked for the price since then."""
    clock.set(OPENING - timedelta(hours=1))
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await told(desk, service, CLOSE, THURSDAY, ts=BELL)
    after = round(CLOSE / 1.23, 2)
    for minutes in (0, 5, 10, 14, 16):
        clock.set(OPENING + timedelta(minutes=minutes, seconds=5))
        assert (await told(desk, service, after, after)).price == before.price
    clock.set(OPENING + timedelta(minutes=17))
    assert (await told(desk, service, after, after)).price == after

    for step in range(40):
        clock.set(OPENING + timedelta(minutes=390 + 6 * step, seconds=5))
        price = round(after * (1.04 + 0.002 * (step % 5)), 2)
        quote = await told(desk, service, price, after if step % 2 else round(after * 1.04, 2))
        assert (quote.price, quote.prev_close) == (price, after), clock()
        assert service.awaits_split("AAPL") is None
    assert not desk.heard


@pytest.mark.parametrize("wrong", [2.0, 1.23], ids=["half", "a strange part"])
async def test_a_mistaken_row_does_not_count_hours_later(desk: Desk, clock: FakeClock, wrong: float) -> None:
    """A source errs three times on one day, and has been right in between."""
    clock.set(OPENING - timedelta(hours=1))
    service = desk.service()
    assert await last_close(service) == CLOSE
    for hours in (0, 3, 6):
        clock.set(OPENING + timedelta(hours=hours, minutes=5))
        right = CLOSE * (1.001 + hours / 1000)
        assert (await told(desk, service, right, CLOSE)).price == right
        for seconds in (15, 30, 45):
            clock.set(OPENING + timedelta(hours=hours, minutes=5, seconds=seconds))
            assert (await told(desk, service, right / wrong, CLOSE / wrong)).price == right
        clock.set(OPENING + timedelta(hours=hours, minutes=6))
        assert (await told(desk, service, right, CLOSE)).price == right
    assert not desk.heard


@pytest.mark.parametrize("move", [0.64, 0.496, 0.504, 1.49, 2.015])
async def test_after_an_afternoon_that_nobody_followed_the_bar_of_the_day_tells(
    desk: Desk, clock: FakeClock, move: float
) -> None:
    """Nobody asked for the share since noon, and it fell by a third. After the bell its source counts the change from
    there. A move that is nearly a simple ratio is a move, too."""
    noon, close = round(THURSDAY * 1.01, 2), round(THURSDAY * move, 2)
    closes_at(desk, FRIDAY, close)
    clock.set(BELL - timedelta(hours=4))
    service = desk.service()
    assert await last_close(service) == THURSDAY
    assert (await told(desk, service, noon, THURSDAY)).price == noon
    clock.set(BELL + timedelta(minutes=5))
    desk.source.published_until = FRIDAY - timedelta(days=1)
    assert (await told(desk, service, close, close)).price == noon
    desk.source.published_until = None
    clock.set(BELL + timedelta(minutes=30))
    await told(desk, service, close, close)
    clock.advance(301)
    quote = await told(desk, service, close, close)
    assert (quote.price, quote.prev_close) == (close, THURSDAY)
    clock.advance(16 * 60)
    await told(desk, service, close, close)
    clock.advance(301)
    assert (await told(desk, service, close, close)).price == close
    assert service.awaits_split("AAPL") is None and not desk.heard


@pytest.mark.parametrize("noted", [True, False], ids=["noted on the day", "not noted at all"])
@pytest.mark.parametrize("morning", ["a row per old share", "nobody asked"])
async def test_a_split_that_shows_in_the_evening_only(desk: Desk, clock: FakeClock, morning: str, noted: bool) -> None:
    """The share was not traded in the morning of its ex-date, when its source still showed the row of Friday, or the
    server was off. In the evening the price, the previous close and the bar of the day are per new share, and the price
    has not moved at all: that is no close of the day itself."""
    closes_at(desk, EX_DATE, CLOSE)
    clock.set(BELL + timedelta(hours=1))
    service = desk.service()
    assert await last_close(service) == CLOSE
    assert (await told(desk, service, CLOSE, THURSDAY, ts=BELL)).price == CLOSE
    if morning != "nobody asked":
        clock.set(OPENING + timedelta(minutes=10))
        assert (await told(desk, service, CLOSE, CLOSE)).price == CLOSE
    desk.splits(2.0, noted=noted)
    evening = OPENING + timedelta(hours=8)
    for minutes in (0, 6, 12, 18, 24):
        clock.set(evening + timedelta(minutes=minutes))
        # The fake source divides what it is told by the ratio of the split.
        await told(desk, service, CLOSE, CLOSE)
    quote = await told(desk, service, CLOSE, CLOSE)
    assert quote.price == pytest.approx(CLOSE / 2)
    assert [(split.ex_date, split.value) for split in desk.heard] == [(EX_DATE, 2.0)]


@pytest.mark.parametrize("ratio", [2.0, 0.1, 1.5])
@pytest.mark.parametrize("change", ["none", "that of friday", "restated already"])
async def test_the_row_of_the_day_before_on_the_ex_date(
    desk: Desk, clock: FakeClock, ratio: float, change: str
) -> None:
    """The split has been announced. The share has not been traded yet, and its source shows the last price per old share
    as if it were of now."""
    desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")]
    clock.set(OPENING - timedelta(hours=1))
    service = desk.service()
    await service.actions("AAPL")
    assert await last_close(service) == pytest.approx(CLOSE / ratio)
    previous = {"none": CLOSE, "that of friday": THURSDAY, "restated already": CLOSE / ratio}[change]
    for minutes in (0, 1, 10, 16, 17, 60):
        clock.set(OPENING + timedelta(minutes=minutes, seconds=5))
        quote = await told(desk, service, CLOSE, previous)
        assert (quote.price, quote.prev_close) == (pytest.approx(CLOSE / ratio), pytest.approx(CLOSE / ratio))
        assert service.awaits_split("AAPL") is None
    # The first trade, 4 % higher.
    clock.advance(16)
    quote = await told(desk, service, CLOSE * 1.04 / ratio, CLOSE / ratio)
    assert quote.price == pytest.approx(CLOSE * 1.04 / ratio)
    assert len(desk.heard) == 1


@pytest.mark.parametrize("previous", ["restated", "not restated"])
@pytest.mark.parametrize("ratio", [2.0, 0.1])
async def test_an_evening_before_an_announced_ex_date(
    desk: Desk, clock: FakeClock, ratio: float, previous: str
) -> None:
    """On Friday evening the source goes over to new shares, with its previous close or without it."""
    desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")]
    clock.set(BELL - timedelta(hours=1))
    service = desk.service()
    await service.actions("AAPL")
    assert await last_close(service) == THURSDAY
    clock.set(BELL - timedelta(seconds=20))
    assert (await told(desk, service, CLOSE, THURSDAY)).price == CLOSE
    by = ratio if previous == "restated" else 1.0
    for minutes in (30, 60, 120, 60 * 30):
        clock.set(BELL + timedelta(minutes=minutes))
        for named in (THURSDAY / by, CLOSE / by):
            clock.advance(301)
            quote = await told(desk, service, CLOSE / ratio, named, ts=BELL + timedelta(minutes=10))
            assert (quote.price, quote.prev_close) == (CLOSE, THURSDAY), (clock(), named)
    assert service.awaits_split("AAPL") is None and not desk.heard


@pytest.mark.parametrize("ratio", [2.0, 0.1])
@pytest.mark.parametrize("announced", [True, False], ids=["announced", "not announced"])
async def test_a_price_of_the_night_before_the_ex_date(
    desk: Desk, clock: FakeClock, ratio: float, announced: bool
) -> None:
    """On Sunday evening the trading day of Monday begins, per new share. The books follow in the morning."""
    split = ActionData("AAPL", EX_DATE, "split", ratio, "vendor")
    clock.set(BELL - timedelta(hours=1))
    service = desk.service()
    assert (await told(desk, service, CLOSE * 0.99, THURSDAY)).price == CLOSE * 0.99
    clock.set(BELL + timedelta(hours=1))
    assert await last_close(service) == CLOSE
    if announced:
        desk.source.split_list = [split]
        clock.set(BELL + timedelta(hours=25))
        await service.actions("AAPL")
    for minutes in (0, 6, 20, 40):
        clock.set(SUNDAY_NIGHT + timedelta(minutes=minutes))
        quote = await told(desk, service, CLOSE * 1.01 / ratio, CLOSE / ratio)
        assert quote.price == pytest.approx(CLOSE * (1.01 if announced else 0.99))
        assert not desk.heard
    desk.source.split_list = [split]
    clock.set(OPENING + timedelta(seconds=5))
    await told(desk, service, CLOSE * 1.01 / ratio, CLOSE / ratio)
    clock.advance(15)
    quote = await told(desk, service, CLOSE * 1.01 / ratio, CLOSE / ratio)
    assert quote.price == pytest.approx(CLOSE * 1.01 / ratio)
    assert [(item.ex_date, item.value) for item in desk.heard] == [(EX_DATE, ratio)]


@pytest.mark.parametrize(("move", "previous"), [(1.02, CLOSE), (0.8, CLOSE), (1.08, None), (1.0, THURSDAY)])
async def test_a_price_of_a_night_without_a_split(
    desk: Desk, clock: FakeClock, move: float, previous: float | None
) -> None:
    clock.set(BELL - timedelta(hours=1))
    service = desk.service()
    assert (await told(desk, service, CLOSE * 0.99, THURSDAY)).price == CLOSE * 0.99
    clock.set(SUNDAY_NIGHT)
    assert await last_close(service) == CLOSE
    quote = await told(desk, service, CLOSE * move, previous, jumps=move == 0.8)
    assert (quote.price, quote.prev_close) == (CLOSE * move, previous or CLOSE)
    assert service.awaits_split("AAPL") is None and not desk.heard
