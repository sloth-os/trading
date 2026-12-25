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
from app.marketdata.types import ActionData, QuoteData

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
    quote = await shown(service)
    assert quote is not None and quote.prev_close == pytest.approx(CLOSE / ratio)
    assert desk.heard == [ActionData("AAPL", EX_DATE, "split", pytest.approx(ratio), "vendor")]
    assert await last_close(service) == pytest.approx(CLOSE / ratio)

    # The source notes it in the evening.
    desk.splits(ratio)
    clock.set(OPENING + timedelta(days=1, hours=7))
    await service.actions("AAPL")
    assert await last_close(service) == pytest.approx(price_on(date(2026, 12, 22)) / ratio)
    assert len(desk.heard) == 1
    assert [action.value for action in await service.actions("AAPL", kinds=("split",))] == pytest.approx([ratio])


async def test_any_other_change_is_taken_for_what_it_is_after_a_while(desk: Desk, clock: FakeClock) -> None:
    """A spin-off, for example: nothing restates the bars, but the price is the price."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    before = await shown(service)
    desk.splits(1.23, noted=False)
    clock.set(OPENING + timedelta(minutes=1))
    assert await shown(service) == before
    clock.set(OPENING + timedelta(minutes=17))
    quote = await shown(service)
    assert quote is not None and quote.prev_close == pytest.approx(CLOSE / 1.23)
    assert not desk.heard
    assert await last_close(service) == CLOSE

    # A restarted server does not know that it has waited, and does so once more.
    restarted = desk.service()
    clock.advance(60)
    assert await shown(restarted) is None
    clock.advance(16 * 60)
    assert await shown(restarted) is not None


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
        assert desk.heard == [ActionData("AAPL", EX_DATE, "split", pytest.approx(ratio), "vendor")]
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
    """The bars carry the split from midnight on. A source that is asked before the opening still shows Friday."""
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
    assert quote is not None and (quote.price, quote.prev_close) == (CLOSE / basis, THURSDAY / basis)
    assert desk.asked() == asked


@pytest.mark.parametrize("change", [0.7, 1.0, 1.4])
@pytest.mark.parametrize("answers", [True, False], ids=["", "no bars"])
async def test_the_first_price_after_two_weeks(desk: Desk, clock: FakeClock, change: float, answers: bool) -> None:
    """Without a split a price may have come far. It waits for the bars that tell the way, but not for ever."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    await service.stop()
    clock.set(OPENING + timedelta(days=14, minutes=1))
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


async def test_a_mistaken_previous_close_does_not_hold_the_price_back(desk: Desk, clock: FakeClock) -> None:
    """The price has not moved along with it, so its basis has not changed."""
    service = desk.service()
    assert await last_close(service) == CLOSE
    clock.set(OPENING + timedelta(seconds=30))
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE * 1.02, "prev_close": CLOSE / 2}
    quote = await shown(service)
    assert quote is not None and quote.price == CLOSE * 1.02
    # A crash overnight is one: the previous close stays where it was.
    desk.source.quote_overrides["AAPL"] = {"price": CLOSE / 2, "prev_close": CLOSE}
    clock.advance(60)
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
