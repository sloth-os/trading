"""The ex-date of a split that nobody announced. The previous close that comes with the quotes tells of it: until it is
explained, no price on the new basis meets bars and books on the old one."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.service import MarketDataService, simple_split
from app.marketdata.types import ActionData, BarData, InstrumentRef, QuoteData, date_to_epoch

from .fakes import FakeClock, TradedProvider, price_on, wait_until

#: Friday 2026-12-18, an hour after the close, and the following Monday from its opening on (New York: 9:30).
EVENING = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
OPENING = datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
FRIDAY, EX_DATE = date(2026, 12, 18), date(2026, 12, 21)
CLOSE, THURSDAY = price_on(FRIDAY), price_on(date(2026, 12, 17))
SOURCE = (Capability.LOOKUP, Capability.DAILY_BARS, Capability.QUOTES, Capability.SPLITS, Capability.DIVIDENDS)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(EVENING)


class Desk:
    """One service with one source that trades as the market does and notes a split on the day of its ex-date."""

    def __init__(self, db: Database, clock: FakeClock) -> None:
        self.db, self.clock = db, clock
        self.source = TradedProvider("vendor", SOURCE, clock=clock)
        self.heard: list[ActionData] = []
        self.started: list[MarketDataService] = []

    def service(self) -> MarketDataService:
        settings = Settings(_env_file=None, market_data_mode="live", market_poller_enabled=False)  # type: ignore[call-arg]
        service = MarketDataService(settings, self.db, [self.source], clock=self.clock)  # type: ignore[arg-type]
        self.started.append(service)

        async def listen(split: ActionData) -> None:
            self.heard.append(split)

        service.add_split_listener(listen)
        return service

    def splits(self, ratio: float, *, noted: bool = True) -> None:
        self.source.traded_splits = [(EX_DATE, ratio)]
        if noted:
            self.source.split_list = [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")]

    def asked(self) -> int:
        return self.source.count("splits")


@pytest.fixture
async def desk(tmp_path: Path, database_url: str | None, clock: FakeClock) -> AsyncIterator[Desk]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    built = Desk(database, clock)
    yield built
    for service in built.started:
        await service.stop()
    await database.dispose()


async def shown(service: MarketDataService) -> QuoteData | None:
    return (await service.quotes(["AAPL"])).get("AAPL")


async def over(service: MarketDataService, clock: FakeClock) -> QuoteData | None:
    """The price once the wait for word of a split is over, at whose end the sources are asked for the last time."""
    before = await shown(service)
    await wait_until(lambda: not service._tasks)
    clock.advance(15)
    after = await shown(service)
    assert after != before
    return after


async def last_close(service: MarketDataService) -> float:
    return float((await service.bars("AAPL", limit=1)).close[-1])


def test_a_split_has_a_simple_ratio() -> None:
    assert [simple_split(100.0, after) for after in (10.0, 50.0, 66.67, 40.0, 2500.0, 200.0)] == [
        10,
        2,
        1.5,
        2.5,
        1 / 25,
        0.5,
    ]
    assert simple_split(1.23, 24.6) == 1 / 20
    assert simple_split(0.0512, 5.12) == 1 / 100
    assert simple_split(4.0, 25.0) == 4 / 25
    assert simple_split(100.0, 60.0) == 5 / 3
    # What rounding leaves open is taken for the simpler ratio.
    assert simple_split(0.0123, 1.235) == 1 / 100
    for before, after in ((100.0, 81.3), (100.0, 95.24), (100.0, 57.0), (100.0, 100.0), (0.0, 1.0), (-1.0, 1.0)):
        assert simple_split(before, after) is None, (before, after)


@pytest.mark.parametrize("off", [0.995, 1.002, 1.009])
def test_the_ratios_of_most_splits_are_recognized_although_a_close_was_corrected(off: float) -> None:
    usual = [1.5, 2.0, 3.0, 4.0, 7.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 100.0, 200.0]
    for ratio in [*usual, *(1 / ratio for ratio in usual)]:
        assert simple_split(100.0 * off, 100.0 / ratio) == pytest.approx(ratio), ratio
    # The others lie so close together that something nearly always fits: they have to be exact.
    for ratio in (4 / 3, 1.75, 2.5, 5 / 3, 8 / 3, 6.25, 1.15):
        assert simple_split(100.0 * off, 100.0 / ratio) is None, ratio
    assert simple_split(98.5, 50.0) is None


@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.04])
@pytest.mark.parametrize("fresh", [False, True], ids=["stored on friday", "stored on the ex-date"])
async def test_a_price_on_the_new_basis_waits_until_the_split_is_known(
    desk: Desk, clock: FakeClock, ratio: float, fresh: bool
) -> None:
    service = desk.service()
    await service.actions("AAPL")  # asked today already: not a reason to wait on Monday
    if fresh:
        clock.set(OPENING - timedelta(hours=9))
    assert await last_close(service) == CLOSE
    before = await shown(service)
    assert before is not None

    clock.set(OPENING + timedelta(seconds=30))
    desk.splits(ratio)
    assert await shown(service) == before, "the price of the other basis is not handed out"
    await wait_until(lambda: bool(desk.heard))
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")]
    assert await last_close(service) == pytest.approx(CLOSE / ratio)

    clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.price == pytest.approx((100 + desk.source.count("quotes")) / ratio)
    assert quote.prev_close == pytest.approx(CLOSE / ratio)

    # The evening and the next days: neither recorded nor told again, and every bar on the new basis.
    for later in (timedelta(hours=7), timedelta(days=1, hours=7), timedelta(days=2, hours=7)):
        clock.set(OPENING + later)
        await service.actions("AAPL")
        bars = await service.bars("AAPL", limit=4)
        days = [datetime.fromtimestamp(int(ts), tz=UTC).date() for ts in bars.ts]
        assert [float(price) for price in bars.close] == pytest.approx([price_on(day) / ratio for day in days])
    assert len(desk.heard) == 1
    assert [action.value for action in await service.actions("AAPL", kinds=("split",))] == [ratio]


@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.04])
async def test_a_source_that_restates_only_the_price(desk: Desk, clock: FakeClock, ratio: float) -> None:
    """Its previous close follows from the last one, and nothing but the size of the move tells of the split."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await shown(service)
    desk.source.forgets_previous_close = True
    desk.splits(ratio)
    clock.set(OPENING + timedelta(seconds=30))
    assert await shown(service) == before and service.awaits_split("AAPL") == EX_DATE
    await wait_until(lambda: bool(desk.heard))
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")]
    for _ in range(3):
        clock.advance(16)
        quote = await shown(service)
        assert quote is not None and quote.price == pytest.approx((100 + desk.source.count("quotes")) / ratio)
        assert quote.prev_close == pytest.approx(CLOSE / ratio), "else the page shows a change that nobody had"
        assert service.awaits_split("AAPL") is None
        await wait_until(lambda: not service._tasks)
    assert await last_close(service) == pytest.approx(CLOSE / ratio) and len(desk.heard) == 1


@pytest.mark.parametrize("move", [0.5, 0.8, 1.3, 3.0])
@pytest.mark.parametrize("answers", [True, False], ids=["", "sources that fail"])
async def test_a_price_that_jumps_waits_for_one_question(
    desk: Desk, clock: FakeClock, move: float, answers: bool
) -> None:
    """Bad news in the night: the previous close is the last one, and nobody tells of a split."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    before, price = await shown(service), {"price": CLOSE * move, "prev_close": CLOSE}
    if not answers:
        desk.source.errors["splits"] = UnavailableError("down")
    desk.source.quote_overrides["AAPL"] = price
    asked = desk.asked()
    clock.set(OPENING - timedelta(minutes=20))
    for moment in (clock(), OPENING + timedelta(seconds=1)):  # once ahead of the session, and once in it
        clock.set(moment)
        shown_before = await shown(service)
        assert shown_before is not None and shown_before.ts < moment
        await wait_until(lambda: not service._tasks)
        clock.advance(61)
        quote = await shown(service)
        assert quote is not None and (quote.price, quote.prev_close) == (CLOSE * move, CLOSE)
        assert service.awaits_split("AAPL") is None
    assert before is not None and not desk.heard
    assert desk.asked() - asked == 2

    # It stays there. A source may tell of a split hours after the opening, so it is asked now and then.
    for minutes in range(5, 125, 5):
        clock.set(OPENING + timedelta(minutes=minutes))
        quote = await shown(service)
        assert quote is not None and quote.ts == clock(), minutes
        await wait_until(lambda: not service._tasks)
    assert 6 <= desk.asked() - asked <= 11 and not desk.heard
    assert await last_close(service) == CLOSE


async def test_a_split_that_its_source_notes_hours_after_the_opening(desk: Desk, clock: FakeClock) -> None:
    service = desk.service()
    assert await last_close(service) == CLOSE
    desk.source.forgets_previous_close = True
    desk.splits(0.1, noted=False)
    for minutes in range(0, 180):
        clock.set(OPENING + timedelta(minutes=minutes))
        if minutes == 100:
            desk.splits(0.1)
        quote = await shown(service)
        await wait_until(lambda: not service._tasks)
        if minutes in (1, 99):
            assert quote is not None and quote.price > CLOSE * 9 and quote.prev_close == CLOSE
        if minutes == 116:
            assert quote is not None and quote.price > CLOSE * 9 and quote.prev_close == pytest.approx(CLOSE * 10)
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", 0.1, "vendor")]


@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.04])
async def test_without_word_of_it_a_simple_ratio_is_taken_for_a_split(
    desk: Desk, clock: FakeClock, ratio: float
) -> None:
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await shown(service)

    desk.splits(ratio, noted=False)
    asked = desk.asked()
    for minutes in (0, 5, 10, 14):
        clock.set(OPENING + timedelta(minutes=minutes, seconds=30))
        assert await shown(service) == before
        await wait_until(lambda: not service._tasks)
    assert desk.asked() - asked == 2, "not more often than the source renews its answers"
    assert not desk.heard

    clock.set(OPENING + timedelta(minutes=16))
    assert await shown(service) == before
    await wait_until(lambda: not service._tasks)
    assert desk.asked() - asked == 3, "asked for the last time at the end of the wait"
    clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.prev_close == pytest.approx(CLOSE / ratio)
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", pytest.approx(ratio), "inferred")]
    assert await last_close(service) == pytest.approx(CLOSE / ratio)

    # The source notes it in the evening.
    desk.splits(ratio)
    clock.set(OPENING + timedelta(days=1, hours=7))
    await service.actions("AAPL")
    assert await last_close(service) == pytest.approx(price_on(date(2026, 12, 22)) / ratio)
    assert len(desk.heard) == 1
    assert [action.value for action in await service.actions("AAPL", kinds=("split",))] == pytest.approx([ratio])


@pytest.mark.parametrize("ratio", [10.0, 1.25, 0.04])
@pytest.mark.parametrize("stored", [EVENING - timedelta(hours=7), EVENING], ids=["until thursday", "until friday"])
@pytest.mark.parametrize(
    "rewritten",
    [
        EVENING + timedelta(minutes=30),
        OPENING - timedelta(hours=8),
        OPENING,
        OPENING + timedelta(hours=5),
        OPENING + timedelta(days=1),
    ],
    ids=["on friday", "in the night", "at the opening", "at noon", "a day late"],
)
async def test_only_the_history_tells_of_a_split(
    desk: Desk, clock: FakeClock, stored: datetime, rewritten: datetime, ratio: float
) -> None:
    """The split counts from the day on whose prices are per new share, whenever its source rewrites the history."""
    desk.splits(ratio, noted=False)
    desk.source.rewrites_history(rewritten)
    clock.set(stored)
    service = desk.service()
    await service.bars("AAPL")
    prices = desk.source.quote_overrides["AAPL"] = {"price": CLOSE}
    for hours in (1, 7, 20, 40, 60, 64):
        clock.set(EVENING + timedelta(hours=hours))
        quote = await shown(service)
        assert quote is not None and quote.price == CLOSE, clock()
        assert await last_close(service) == pytest.approx(CLOSE), clock()
    assert not desk.heard

    for minutes in (0, 5, 10, 14, 16, 17, *range(60, 60 * 56, 120)):
        clock.set(OPENING + timedelta(minutes=minutes, seconds=30))
        prices["price"] = price_on(clock().date())
        await shown(service)
        await service.bars("AAPL")
        await wait_until(lambda: not service._tasks)
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", pytest.approx(ratio), "inferred")]
    bars = await service.bars("AAPL", limit=5)
    days = [datetime.fromtimestamp(int(ts), tz=UTC).date() for ts in bars.ts]
    assert days[-1] == date(2026, 12, 23)
    assert [float(price) for price in bars.close] == pytest.approx([price_on(day) / ratio for day in days])


@pytest.mark.parametrize("known", ["by the first price of the day", "by the last price per old share", "by nothing"])
async def test_the_day_of_a_split_that_only_the_history_tells(desk: Desk, clock: FakeClock, known: str) -> None:
    """The bars were asked for on Friday and then on Wednesday, after the split of Tuesday."""
    tuesday, wednesday = OPENING + timedelta(days=1), OPENING + timedelta(days=2)
    desk.source.traded_splits = [(tuesday.date(), 1.25)]
    desk.source.rewrites_history(wednesday)
    service = desk.service()
    await service.bars("AAPL")
    if known != "by nothing":
        clock.set(OPENING + timedelta(hours=3))
        desk.source.quote_overrides["AAPL"] = {"price": price_on(EX_DATE)}
        assert await shown(service) is not None
    if known == "by the first price of the day":
        clock.set(tuesday + timedelta(minutes=1))
        desk.source.quote_overrides["AAPL"] = {"price": price_on(tuesday.date())}
        assert await shown(service) is not None
        clock.set(tuesday + timedelta(minutes=17))
        await over(service, clock)
    assert not desk.heard
    service._bar_retry.clear()
    clock.set(wednesday + timedelta(hours=8))
    await service.bars("AAPL")
    ex_date = EX_DATE if known == "by nothing" else tuesday.date()
    assert desk.heard == [ActionData("AAPL", ex_date, "split", pytest.approx(1.25), "inferred")]


MIDNIGHT = OPENING - timedelta(hours=9, minutes=30)


@pytest.mark.parametrize("asked", [True, False], ids=["asked on monday evening", "not asked"])
async def test_a_day_without_a_trade_before_the_split(desk: Desk, clock: FakeClock, asked: bool) -> None:
    """Nobody trades the share on Monday, and in the night to Tuesday its source rewrites the history, which was as before
    on Monday evening."""
    desk.source.published_until = FRIDAY
    desk.source.traded_splits = [(date(2026, 12, 22), 1.25)]
    desk.source.rewrites_history(MIDNIGHT + timedelta(days=1))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE, "prev_close": THURSDAY, "ts": EVENING - timedelta(hours=1)}
    service = desk.service()
    await shown(service)
    assert await last_close(service) == CLOSE
    if asked:
        clock.set(OPENING + timedelta(hours=7))
        assert await last_close(service) == CLOSE
    clock.set(MIDNIGHT + timedelta(days=1, hours=5))
    assert await last_close(service) == pytest.approx(CLOSE / 1.25)
    ex_date = date(2026, 12, 22) if asked else EX_DATE
    assert desk.heard == [ActionData("AAPL", ex_date, "split", pytest.approx(1.25), "inferred")]


@pytest.mark.parametrize("quoted", [True, False], ids=["priced before", "never seen before"])
@pytest.mark.parametrize("told", ["on friday", "in the night"])
@pytest.mark.parametrize(
    ("rewritten", "ratio"),
    [(EVENING, 4.0), (MIDNIGHT, 0.04), (OPENING, 1.25), (OPENING + timedelta(days=1), 10.0)],
    ids=["rewritten on friday", "rewritten at midnight", "rewritten at the opening", "rewritten a day late"],
)
@pytest.mark.parametrize(
    "first",
    [
        EVENING - timedelta(hours=5),
        EVENING + timedelta(minutes=5),
        MIDNIGHT + timedelta(minutes=5),
        OPENING - timedelta(minutes=5),
        OPENING + timedelta(minutes=2),
        OPENING + timedelta(hours=8),
    ],
    ids=["friday noon", "friday evening", "midnight", "before the opening", "at the opening", "monday evening"],
)
async def test_the_first_bars_around_an_ex_date(
    desk: Desk, clock: FakeClock, first: datetime, rewritten: datetime, ratio: float, told: str, quoted: bool
) -> None:
    """Nobody has asked for the history before. Some sources rewrite it days before the ex-date, others hours after it
    has begun: the bars carry the split from midnight on, however it came."""
    desk.splits(ratio, noted=told == "on friday")
    desk.source.rewrites_history(rewritten)
    desk.source.closes_after = timedelta(minutes=20)  # type: ignore[misc]
    prices = desk.source.quote_overrides["AAPL"] = {}
    service = desk.service()
    steps = [EVENING - timedelta(hours=6), first, first + timedelta(seconds=30), EVENING + timedelta(hours=1)]
    steps += [MIDNIGHT + timedelta(hours=hours) for hours in (0.1, 0.6, 4, 9.4)]
    steps += [OPENING + timedelta(minutes=minutes) for minutes in (1, 2, 3, 16, 19, 125, 450, 600, 1441)]
    for moment in sorted(steps):
        clock.set(moment)
        if moment >= MIDNIGHT + timedelta(minutes=30):
            desk.splits(ratio)
        day = moment.date() if moment >= OPENING else FRIDAY
        opened = OPENING + (day - EX_DATE)
        prices |= {"price": price_on(day), "prev_close": THURSDAY if day == FRIDAY else price_on(day - timedelta(1))}
        prices |= {"ts": min(moment, opened + timedelta(hours=6.5))}
        if day == EX_DATE:
            prices |= {"prev_close": CLOSE}
        for _ in range(2):  # the first time may only make it ask
            quote = await shown(service) if quoted or moment >= first else None
            bars = await service.bars("AAPL", limit=1) if moment >= first else None
            await wait_until(lambda: not service._tasks)
        if quote is not None:
            basis = ratio if quote.ts >= OPENING else 1
            assert quote.price == pytest.approx(price_on(quote.ts.date()) / basis), clock()
        elif quoted or moment >= first:
            assert first < OPENING <= moment < OPENING + timedelta(minutes=16), clock()
        if bars is not None and (moment < MIDNIGHT or desk.heard):
            assert bars.last_date is not None
            basis = ratio if moment >= MIDNIGHT else 1
            assert float(bars.close[-1]) == pytest.approx(price_on(bars.last_date) / basis), clock()
    heard = [(split.ex_date, split.value) for split in desk.heard]
    if quoted or first < OPENING:  # else nobody can hold shares from before
        assert heard == [(EX_DATE, ratio)]


@pytest.mark.parametrize("extended", [EVENING, MIDNIGHT + timedelta(hours=3), OPENING + timedelta(hours=8)])
@pytest.mark.parametrize("rewritten", [EVENING, OPENING, OPENING + timedelta(days=1)])
async def test_an_older_part_of_the_history_goes_with_the_rest(
    desk: Desk, clock: FakeClock, extended: datetime, rewritten: datetime
) -> None:
    """It is asked for around an ex-date, whether or not its source has rewritten the history by then."""
    desk.splits(4.0)
    desk.source.rewrites_history(rewritten)
    clock.set(EVENING - timedelta(hours=1))
    service = desk.service()
    await service.bars("AAPL")
    await service.actions("AAPL")
    clock.set(extended)
    before = date(2005, 6, 1)
    await service.bars("AAPL", start=before)
    await wait_until(lambda: not service._tasks)
    for later in (0, 24, 72):
        clock.set(OPENING + timedelta(hours=8 + later))
        desk.source.quote_overrides["AAPL"] = {"price": price_on(clock().date())}
        bars = await service.bars("AAPL", start=before)
        await wait_until(lambda: not service._tasks)
        days = [datetime.fromtimestamp(int(ts), tz=UTC).date() for ts in bars.ts]
        assert days[0] < date(2005, 6, 5)
        assert bars.close.tolist() == pytest.approx([price_on(day) / 4 for day in days])


async def test_a_split_that_is_noted_while_the_bars_are_read(desk: Desk, clock: FakeClock) -> None:
    """Whoever has asked before for the splits of today does not leave an answer without it behind."""
    service = desk.service()
    await service.bars("AAPL")
    clock.set(OPENING - timedelta(hours=1))
    instrument, asked, answers = await service.resolve("AAPL"), asyncio.Event(), asyncio.Event()
    read = service._effective_splits

    async def slowly(ref: InstrumentRef) -> list[ActionData]:
        splits = await read(ref)
        asked.set()
        await answers.wait()
        return splits

    service._effective_splits = slowly  # type: ignore[method-assign]
    reading = asyncio.create_task(last_close(service))
    await asked.wait()
    service._effective_splits = read  # type: ignore[method-assign]
    desk.splits(4.0)
    await service._refresh_actions(instrument, splits_since=clock())
    answers.set()
    await reading
    assert await last_close(service) == CLOSE / 4


@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.04])
@pytest.mark.parametrize("asked", [True, False], ids=["asked for bars on friday", "asked on monday"])
async def test_a_share_that_was_not_traded_before_the_split(
    desk: Desk, clock: FakeClock, asked: bool, ratio: float
) -> None:
    """Friday has no bar, so the previous close of Monday is that of Thursday. Nobody tells of the split."""
    desk.splits(ratio, noted=False)
    desk.source.published_until = date(2026, 12, 17)
    rest = {"price": THURSDAY, "prev_close": price_on(date(2026, 12, 16)), "ts": EVENING - timedelta(hours=25)}
    desk.source.quote_overrides["AAPL"] = rest
    service = desk.service()
    before = await shown(service)
    assert before is not None and before.price == THURSDAY
    if asked:
        assert await last_close(service) == THURSDAY
    opened = {"price": THURSDAY * 1.01, "prev_close": THURSDAY, "ts": OPENING}
    desk.source.quote_overrides["AAPL"] = opened
    for minutes in (1, 7, 13):
        clock.set(OPENING + timedelta(minutes=minutes))
        assert await shown(service) == before
        await wait_until(lambda: not service._tasks)
    clock.set(OPENING + timedelta(minutes=17))
    quote = await shown(service)
    assert quote is not None and quote.price == pytest.approx(THURSDAY * 1.01 / ratio)
    assert [(split.ex_date, split.value) for split in desk.heard] == [(EX_DATE, pytest.approx(ratio))]
    assert await last_close(service) == pytest.approx(THURSDAY / ratio)


async def test_two_splits_of_the_same_ratio_within_a_week(desk: Desk, clock: FakeClock) -> None:
    """The stored bars carry the first one, and only the rewritten history tells of the second. The server was off from
    Friday noon until the morning of the ex-date."""
    first = ActionData("AAPL", date(2026, 12, 16), "split", 10.0, "vendor")
    desk.source.split_list = [first]
    desk.source.bar_basis = "split"  # type: ignore[misc]
    clock.set(EVENING - timedelta(hours=5))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE * 1.01, "prev_close": THURSDAY, "ts": clock()}
    service = desk.service()
    assert await shown(service) is not None
    assert await last_close(service) == THURSDAY
    await service.flush()
    await service.stop()

    desk.splits(10.0, noted=False)
    desk.source.rewrites_history(MIDNIGHT)
    desk.source.restates = OPENING - timedelta(hours=5, minutes=30)
    clock.set(OPENING - timedelta(minutes=5))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE, "prev_close": CLOSE, "ts": clock()}
    service = desk.service()
    held_back = await shown(service)
    assert held_back is None or held_back.ts < clock()
    await wait_until(lambda: not service._tasks)
    clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.price == pytest.approx(CLOSE / 10)
    splits = await service.actions("AAPL", kinds=("split",))
    assert [(split.ex_date, split.value) for split in splits] == [(first.ex_date, 10.0), (EX_DATE, 10.0)]
    assert (EX_DATE, 10.0) in [(split.ex_date, split.value) for split in desk.heard]
    assert await last_close(service) == pytest.approx(CLOSE / 10)


async def test_any_other_change_is_taken_for_what_it_is_after_a_while(desk: Desk, clock: FakeClock) -> None:
    """A spin-off, for example: nothing restates the bars, but the price is the price."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await shown(service)
    desk.splits(1.23, noted=False)
    clock.set(OPENING + timedelta(minutes=1))
    assert await shown(service) == before
    clock.set(OPENING + timedelta(minutes=17))
    quote = await over(service, clock)
    assert quote is not None and quote.prev_close == pytest.approx(CLOSE / 1.23)
    assert not desk.heard
    assert await last_close(service) == CLOSE

    # A restarted server does not know that it has waited, and does so once more.
    restarted = desk.service()
    clock.advance(60)
    assert await shown(restarted) is None
    clock.advance(16 * 60)
    assert await over(restarted, clock) is not None


@pytest.mark.parametrize("move", [0.5, 2.0])
@pytest.mark.parametrize("adjusted", [False, True], ids=["as traded", "adjusted for splits"])
async def test_the_first_history_beside_a_bar_that_is_not_final_is_stored_as_it_is(
    desk: Desk, clock: FakeClock, move: float, adjusted: bool
) -> None:
    """The share halves or doubles on Friday, and in the evening its bar still shows Thursday's close."""
    desk.source.closes_after = timedelta(minutes=20)  # type: ignore[misc]
    if adjusted:
        desk.source.rewrites_history(EVENING)
    service = desk.service()
    desk.source.quote_overrides["AAPL"] = {"price": THURSDAY * move, "prev_close": THURSDAY}
    assert await shown(service) is not None
    bars = desk.source.daily_bars

    async def daily_bars(*args: Any, **kwargs: Any) -> BarData:
        found = await bars(*args, **kwargs)
        for column in (found.open, found.high, found.low, found.close):
            column[found.ts == date_to_epoch(FRIDAY)] = THURSDAY if clock() < OPENING else THURSDAY * move
        return found

    desk.source.daily_bars = daily_bars  # type: ignore[method-assign]
    closes = (await service.bars("AAPL", limit=3)).close
    assert closes == pytest.approx([price_on(date(2026, 12, 16)), THURSDAY, THURSDAY])
    clock.set(OPENING + timedelta(minutes=1))
    desk.source.quote_overrides["AAPL"] = {"price": THURSDAY * move * 1.01, "prev_close": THURSDAY * move}
    for minutes in (1, 6, 17, 40):
        clock.set(OPENING + timedelta(minutes=minutes))
        quote = await shown(service)
        assert quote is not None and quote.price == pytest.approx(THURSDAY * move * 1.01), minutes
        await wait_until(lambda: not service._tasks)
    assert not desk.heard and await service.actions("AAPL", kinds=("split",)) == []
    assert (await service.bars("AAPL", limit=2)).close == pytest.approx([THURSDAY, THURSDAY * move])


async def test_the_end_of_the_wait_is_not_missed(desk: Desk, clock: FakeClock) -> None:
    """The quotes were silent for a quarter of an hour, in which the source has noted the split. It is no simple one with
    the dividend of the day."""
    service = desk.service()
    desk.source.dividend_list = [ActionData("AAPL", EX_DATE, "dividend", 12.0, "vendor")]
    assert await last_close(service) == CLOSE
    await service.actions("AAPL")
    before = await shown(service)
    assert before is not None
    after = CLOSE / 1.5 - 12.0
    desk.source.quote_overrides["AAPL"] = {"price": after * 1.01, "prev_close": after}
    clock.set(OPENING + timedelta(seconds=30))
    assert await shown(service) == before
    await wait_until(lambda: not service._tasks)

    desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", 1.5, "vendor")]
    clock.set(OPENING + timedelta(minutes=16))
    assert await shown(service) == before
    await wait_until(lambda: bool(desk.heard))
    clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.price == pytest.approx(after * 1.01)
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", 1.5, "vendor")]


@pytest.mark.parametrize("stated", ["per new share", "per old share"])
@pytest.mark.parametrize("ratio", [1.5, 10.0, 0.1])
async def test_a_dividend_on_the_day_of_a_split_that_nobody_tells(
    desk: Desk, clock: FakeClock, ratio: float, stated: str
) -> None:
    service = desk.service()
    amount = 2.0
    desk.source.dividend_list = [ActionData("AAPL", EX_DATE, "dividend", amount, "vendor")]
    assert await last_close(service) == CLOSE
    await service.actions("AAPL")
    assert await shown(service) is not None
    after = CLOSE / ratio - amount if stated == "per new share" else (CLOSE - amount) / ratio
    desk.source.quote_overrides["AAPL"] = {"price": after * 1.01, "prev_close": after}
    clock.set(OPENING + timedelta(seconds=30))
    await shown(service)
    clock.set(OPENING + timedelta(minutes=16))
    quote = await over(service, clock)
    assert quote is not None and quote.prev_close == pytest.approx(after)
    assert [split.value for split in desk.heard] == [pytest.approx(ratio)]


@pytest.mark.parametrize("known", ["a split", "a special dividend"])
async def test_what_is_known_needs_no_question(desk: Desk, clock: FakeClock, known: str) -> None:
    service = desk.service()
    assert await last_close(service) == CLOSE
    if known == "a split":  # announced the week before
        desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", 4.0, "vendor")]
        after = CLOSE / 4
    else:
        desk.source.dividend_list = [ActionData("AAPL", EX_DATE, "dividend", 25.0, "vendor")]
        after = CLOSE - 25
    clock.advance(24 * 3600)
    await service.actions("AAPL")
    asked = desk.asked()
    clock.set(OPENING + timedelta(seconds=30))
    desk.source.quote_overrides["AAPL"] = {"price": after * 1.01, "prev_close": after}
    quote = await shown(service)
    assert quote is not None and quote.prev_close == after
    assert await last_close(service) == pytest.approx(CLOSE / 4 if known == "a split" else CLOSE)
    assert desk.asked() == asked
    assert [split.value for split in desk.heard] == ([4.0] if known == "a split" else [])


async def announced(desk: Desk, clock: FakeClock, service: MarketDataService) -> QuoteData:
    """A split of 4 for 1 that the source has listed the week before. Returns the last price from before."""
    assert await last_close(service) == CLOSE
    before = await shown(service)
    assert before is not None
    desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", 4.0, "vendor")]
    clock.advance(24 * 3600)
    return before


def opens(desk: Desk, clock: FakeClock) -> None:
    clock.set(OPENING + timedelta(seconds=30))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE / 4 * 1.01, "prev_close": CLOSE / 4}


async def test_a_price_waits_until_the_books_know_of_the_split(desk: Desk, clock: FakeClock) -> None:
    """Whoever holds the shares counts their number and the price together."""
    service, noted = desk.service(), asyncio.Event()

    async def slowly(_split: ActionData) -> None:
        await noted.wait()

    service.add_split_listener(slowly)
    before = await announced(desk, clock, service)
    await service.actions("AAPL")
    opens(desk, clock)
    asking = [asyncio.create_task(shown(service)) for _ in range(2)]
    await wait_until(lambda: bool(desk.heard))
    await asyncio.sleep(0.02)
    assert not any(task.done() for task in asking)
    assert (service.cached_quote("AAPL"), service.splits_told) == (before, 0)
    noted.set()
    for quote in await asyncio.gather(*asking):
        assert quote is not None and quote.price == CLOSE / 4 * 1.01
    assert (len(desk.heard), service.splits_told) == (1, 1)


@pytest.mark.parametrize("traded", [False, True], ids=["", "after a first price of that day"])
@pytest.mark.parametrize("lost", ["the word", "the process"])
async def test_a_split_that_was_noted_and_not_told(
    desk: Desk, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, lost: str, traded: bool
) -> None:
    """On the ex-date, before the opening, the database fails right after it has taken the split."""
    service = desk.service()
    await announced(desk, clock, service)
    clock.set(OPENING - timedelta(hours=2))
    if traded:  # without a previous close, so it raises no question
        desk.source.quote_overrides["AAPL"] = {"price": CLOSE, "prev_close": None}
        early = await shown(service)
        assert early is not None and early.ts > OPENING - timedelta(hours=3)

    async def fails(*_args: Any, **_values: Any) -> None:
        raise OSError("the database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(service._store, "update_instrument", fails)
        with pytest.raises(OSError, match="locked"):
            await service.actions("AAPL")
    assert not desk.heard
    if lost == "the process":
        service = desk.service()
    opens(desk, clock)
    quote = await shown(service)
    assert quote is not None and quote.price == CLOSE / 4 * 1.01
    assert [split.value for split in desk.heard] == [4.0]


@pytest.mark.parametrize("ratio", [4.0, 0.1])
@pytest.mark.parametrize("bars", [True, False], ids=["bars until friday", "only the price of friday"])
@pytest.mark.parametrize("noted", [True, False], ids=["noted on the day", "not noted at all"])
@pytest.mark.parametrize("at_noon", [False, True], ids=["before the opening", "at noon"])
async def test_the_ex_date_passes_without_the_server(
    desk: Desk, clock: FakeClock, bars: bool, noted: bool, at_noon: bool, ratio: float
) -> None:
    """It was off on Monday and starts on Tuesday. Nobody has told it of the split."""
    service = desk.service()
    if bars:
        assert await last_close(service) == CLOSE
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE, "ts": EVENING - timedelta(minutes=59)}
    assert await shown(service) is not None
    await service.stop()  # which stores the price

    clock.set(OPENING + timedelta(hours=27 if at_noon else 21))
    desk.splits(ratio, noted=noted)
    monday, tuesday = price_on(EX_DATE), price_on(date(2026, 12, 22))
    closing = {"price": monday, "ts": OPENING + timedelta(hours=6, minutes=31), "prev_close": CLOSE}
    desk.source.quote_overrides["AAPL"] = {"price": tuesday, "prev_close": monday} if at_noon else closing
    service = desk.service()
    await service.start()
    always = set(service._tasks)
    for seconds in range(0, 17 * 60, 20):
        quote = await shown(service)
        await wait_until(lambda: service._tasks <= always)
        if quote is not None and quote.price != CLOSE:
            break
        assert not noted or seconds < 60
        clock.advance(20)
    assert quote is not None and quote.price == pytest.approx((tuesday if at_noon else monday) / ratio)
    if noted or (bars and not at_noon):  # bars as traded show a crash, and nobody says that it is none
        told_by = "vendor" if noted else "inferred"
        assert desk.heard == [ActionData("AAPL", EX_DATE, "split", pytest.approx(ratio), told_by)]
        assert await last_close(service) == pytest.approx(monday / ratio)


async def test_bars_from_the_morning_of_the_ex_date_follow_the_split(desk: Desk, clock: FakeClock) -> None:
    """They were refreshed before anybody knew of it. The server is off until Tuesday, and then no source has bars."""
    service = desk.service()
    clock.set(OPENING - timedelta(hours=9))
    assert await last_close(service) == CLOSE
    await service.stop()
    clock.set(OPENING + timedelta(days=1, minutes=1))
    desk.splits(4.0)
    desk.source.errors[Capability.DAILY_BARS] = UnavailableError("down")
    service = desk.service()
    assert await shown(service) is None
    await wait_until(lambda: not service._tasks)
    clock.advance(20)
    quote = await shown(service)
    assert quote is not None and quote.price < 50
    assert [split.value for split in desk.heard] == [4.0]
    assert await last_close(service) == CLOSE / 4


@pytest.mark.parametrize("restated", [False, True])
async def test_the_price_of_friday_on_the_morning_of_an_announced_split(
    desk: Desk, clock: FakeClock, restated: bool
) -> None:
    """The bars carry the split from midnight on. A source that is asked before the opening still shows Friday, some per
    new share already: prices from before the ex-date are given out per share of their day."""
    await announced(desk, clock, desk.service())
    clock.set(OPENING - timedelta(hours=7))
    basis = 4 if restated else 1
    friday = {"price": CLOSE / basis, "ts": EVENING - timedelta(minutes=59), "prev_close": THURSDAY / basis}
    desk.source.quote_overrides["AAPL"] = friday
    service = desk.service()
    await service.actions("AAPL")
    assert await last_close(service) == CLOSE / 4
    asked = desk.asked()
    quote = await shown(service)
    assert quote is not None and (quote.price, quote.prev_close) == (CLOSE, THURSDAY)
    assert desk.asked() == asked


@pytest.mark.parametrize("change", [0.7, 1.0, 1.4])
@pytest.mark.parametrize("answers", [True, False], ids=["", "no bars"])
async def test_the_first_price_after_two_weeks(desk: Desk, clock: FakeClock, change: float, answers: bool) -> None:
    """Without a split a price may have come far. It waits for the bars that tell the way, but not for ever."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    await service.stop()
    clock.set(OPENING + timedelta(days=14, minutes=1))
    desk.source.quote_overrides["AAPL"] = {"price": price_on(date(2026, 12, 31))}
    desk.source.traded_splits = [(date(2026, 12, 29), 1 / change)]
    if not answers:
        desk.source.errors[Capability.DAILY_BARS] = UnavailableError("down")
    service, waited = desk.service(), 0
    while await shown(service) is None:
        await wait_until(lambda: not service._tasks)
        clock.advance(20)
        waited += 20
        assert waited <= (20 if answers else 16 * 60)
    assert (waited > 0) == (change != 1.0)
    assert not desk.heard


@pytest.mark.parametrize("change", [4.0, 0.1, 1.3])
@pytest.mark.parametrize("told", [True, False])
async def test_the_first_price_of_a_day_without_a_previous_close(
    desk: Desk, clock: FakeClock, change: float, told: bool
) -> None:
    """Its row may lack it. The price itself is compared then: far away from the last close it waits for word of a split,
    and without one it has moved."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await shown(service)
    assert before is not None
    if told:
        desk.source.split_list = [ActionData("AAPL", EX_DATE, "split", change, "vendor")]
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE / change, "prev_close": None}
    clock.set(OPENING + timedelta(seconds=20))
    assert await shown(service) == before
    assert service.awaits_split("AAPL") == EX_DATE
    await wait_until(lambda: not service._tasks)
    clock.advance(15 if told else 60 * 17)
    if not told:
        assert await shown(service) == before, "the sources are asked once more at the end"
        await wait_until(lambda: not service._tasks)
        clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.price == pytest.approx(CLOSE / change)
    assert [split.value for split in desk.heard] == ([change] if told else [])
    assert quote.prev_close == pytest.approx(CLOSE / change if told else CLOSE)
    assert service.awaits_split("AAPL") is None


async def test_a_day_without_previous_closes(desk: Desk, clock: FakeClock) -> None:
    """Step by step a price gets far away from the last close. Only the first one of a day is compared with it."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    for minutes, price in enumerate((1.1, 1.2, 1.35, 1.6, 0.9)):
        clock.set(OPENING + timedelta(minutes=minutes, seconds=20))
        desk.source.quote_overrides["AAPL"] = {"price": CLOSE * price, "prev_close": None}
        quote = await shown(service)
        assert quote is not None and quote.price == CLOSE * price
        assert quote.prev_close == CLOSE
    assert not desk.heard


async def test_a_mistaken_previous_close_does_not_hold_the_price_back(desk: Desk, clock: FakeClock) -> None:
    """The price has not moved along with it, so its basis has not changed."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    clock.set(OPENING + timedelta(seconds=30))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE * 1.02, "prev_close": CLOSE / 2}
    quote = await shown(service)
    assert quote is not None and quote.price == CLOSE * 1.02
    # A crash is one: the previous close stays where it was. Only the splits are asked for before it is believed.
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE / 2, "prev_close": CLOSE}
    clock.advance(60)
    assert await shown(service) == quote
    await wait_until(lambda: not service._tasks)
    clock.advance(16)
    quote = await shown(service)
    assert quote is not None and quote.price == CLOSE / 2


async def test_without_bars_the_price_of_the_day_before_tells_of_the_split(desk: Desk, clock: FakeClock) -> None:
    service = desk.service()
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE, "ts": EVENING - timedelta(hours=1)}
    before = await shown(service)
    assert before is not None and before.price == CLOSE
    clock.set(OPENING + timedelta(seconds=30))
    desk.source.quote_overrides.clear()
    desk.splits(10.0)
    assert await shown(service) == before
    await wait_until(lambda: bool(desk.heard))
    clock.advance(15)
    quote = await shown(service)
    assert quote is not None and quote.price < 20


async def test_every_source_restates_its_quotes_alike(desk: Desk, clock: FakeClock) -> None:
    """After a restart within the ex-date the stored bars are read on the new basis, whoever asks first."""
    service = desk.service()
    clock.set(OPENING - timedelta(hours=9))
    assert await last_close(service) == CLOSE  # refreshed on the ex-date, before anybody knew of the split
    clock.set(OPENING + timedelta(minutes=2))
    desk.splits(10.0)
    await shown(service)
    await wait_until(lambda: bool(desk.heard))
    desk.heard.clear()
    restarted = desk.service()
    assert await last_close(restarted) == pytest.approx(CLOSE / 10)
    quote = await shown(restarted)
    assert quote is not None and quote.price < 20
    assert len(desk.heard) == 1
