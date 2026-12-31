"""The split-adjusted basis when it has to be made here: as-traded bars, dividends as paid, ex-dates, and the
fall-back from Nasdaq to Tencent with the real adapters."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from app.core.caller import caller_id_var
from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.calendar import get_calendar
from app.marketdata.providers import nasdaq, tencent
from app.marketdata.providers.base import (
    Capability,
    UnavailableError,
)
from app.marketdata.service import MarketDataService, compare_overlap, restate_dividends, without_known_splits
from app.marketdata.store import MarketStore
from app.marketdata.types import ActionData, BarData, date_to_epoch

from .fakes import FakeClock, FakeProvider, TradedProvider, synthetic_history, wait_until

#: Friday 2026-12-18: 10:00 and 17:00 in New York.
MORNING = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
EVENING = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)
THURSDAY, FRIDAY = date(2026, 12, 17), date(2026, 12, 18)
BARS = (Capability.LOOKUP, Capability.DAILY_BARS)
ACTIONS = (Capability.SPLITS, Capability.DIVIDENDS)


@pytest.fixture
async def db(tmp_path: Path, database_url: str | None) -> AsyncIterator[Database]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield database
    await database.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(MORNING)


@pytest.fixture
async def build(db: Database, clock: FakeClock) -> AsyncIterator[Callable[..., MarketDataService]]:
    created: list[MarketDataService] = []

    def make(providers: Sequence[object], *, mode: str = "live") -> MarketDataService:
        settings = Settings(_env_file=None, market_data_mode=mode, market_poller_enabled=False, market_backfill_years=2)
        created.append(MarketDataService(settings, db, providers, clock=clock))  # type: ignore[arg-type]
        return created[-1]

    yield make
    for service in created:
        await service.stop()


def split(day: date, ratio: float, source: str = "actions") -> ActionData:
    return ActionData("AAPL", day, "split", ratio, source)


def dividend(day: date, amount: float, source: str = "actions") -> ActionData:
    return ActionData("AAPL", day, "dividend", amount, source)


# --------------------------------------------------------------------------------------------- pure rules


def test_restate_dividends() -> None:
    splits = [split(date(2014, 6, 9), 7.0), split(date(2020, 8, 31), 4.0), split(date(2027, 1, 4), 2.0)]
    paid = [
        dividend(date(2014, 5, 8), 3.29),
        dividend(date(2020, 8, 7), 0.82),
        dividend(date(2020, 8, 31), 0.1),  # on the ex-date itself the amount is per new share
        dividend(date(2026, 11, 12), 0.27),
        splits[0],
        dividend(date(2014, 5, 8), 1.0, "synthetic"),
    ]
    values = [action.value for action in restate_dividends(paid, splits, THURSDAY)]
    # The split announced for January does not count yet.
    np.testing.assert_allclose(values, [3.29 / 28, 0.205, 0.1, 0.27, 7.0, 1.0])
    assert restate_dividends(paid[1:2], splits, date(2027, 1, 4))[0].value == pytest.approx(0.1025)


def test_a_split_is_not_recorded_twice() -> None:
    detected = split(date(2026, 12, 14), 2.0, "nasdaq")
    history = [split(date(2020, 8, 31), 4.0, "tencent"), split(FRIDAY, 2.0, "tencent")]
    assert without_known_splits(history, [detected]) == history[:1]
    # A different ratio, the same date, or two real splits of one source are separate records.
    assert without_known_splits(history, [split(date(2026, 12, 14), 3.0, "nasdaq")]) == history
    assert without_known_splits(history, [split(FRIDAY, 2.0, "nasdaq")]) == history
    assert without_known_splits(history[1:], [split(date(2026, 3, 2), 2.0, "tencent")]) == history[1:]


# ----------------------------------------------------------------------------------------------- service


async def test_dividends_are_stored_as_paid_and_served_on_the_basis_of_the_bars(
    db: Database, clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    ex_split, ex_dividend = date(2026, 6, 1), date(2026, 5, 8)
    traded = TradedProvider("traded", BARS, clock=clock)
    traded.traded_splits = [(ex_split, 4.0)]
    actions = FakeProvider("actions", ACTIONS, clock=clock)
    actions.split_list = [split(ex_split, 4.0)]
    actions.dividend_list = [dividend(ex_dividend, 0.82), dividend(date(2026, 8, 7), 0.21)]
    service = build([traded, actions])

    found = await service.actions("AAPL", kinds=("dividend",))
    assert [(item.ex_date, item.value) for item in found] == [
        (ex_dividend, pytest.approx(0.205)),
        (date(2026, 8, 7), pytest.approx(0.21)),
    ]
    instrument = await service.resolve("AAPL")
    stored = await MarketStore(db).read_actions(instrument.id, "AAPL", kinds=("dividend",))
    assert [item.value for item in stored] == [0.82, 0.21]

    # 1,000 USD invested before the split earn the same cash in split-adjusted shares as in real ones.
    bars = await service.bars("AAPL")
    entry = bars.window(end=ex_dividend - timedelta(days=1)).close[-1]
    as_traded = synthetic_history("AAPL", ex_dividend - timedelta(days=5), ex_dividend - timedelta(days=1)).close[-1]
    assert 1000 / entry * found[0].value == pytest.approx(1000 / as_traded * 0.82)


async def test_as_traded_bars_survive_a_split_that_the_table_did_not_know_yet(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    traded = TradedProvider("traded", [*BARS, *ACTIONS], clock=clock)
    service = build([traded])
    heard: list[ActionData] = []
    service.add_split_listener(heard.append)
    before = await service.bars("AAPL")
    assert (traded.count("daily_bars"), traded.count("splits")) == (1, 1)

    # Seven hours later the table is younger than its TTL, but older than the close of the ex-date.
    clock.set(EVENING)
    traded.traded_splits = [(FRIDAY, 4.0)]
    traded.split_list = [split(FRIDAY, 4.0, "traded")]
    after = await service.bars("AAPL")
    assert after.last_date == FRIDAY
    np.testing.assert_allclose(after.close[:-1], before.close / 4)
    assert abs(after.close[-1] / after.close[-2] - 1) < 0.05
    assert heard == [split(FRIDAY, 4.0, "traded")]

    # Without a current table the new session is not appended at all.
    clock.advance(3 * 24 * 3600)
    traded.errors["splits"] = UnavailableError("down")
    assert (await service.bars("AAPL")).last_date == FRIDAY


@pytest.mark.parametrize("basis", ["as traded", "adjusted on time", "adjusted days before", "adjusted a day late"])
async def test_bars_change_to_the_new_basis_on_the_ex_date_whenever_they_were_downloaded(
    clock: FakeClock, build: Callable[..., MarketDataService], basis: str
) -> None:
    """Dividends, quotes and books change then, whether or not anybody downloaded the bars again."""
    ex_date = date(2026, 12, 16)
    if basis == "as traded":
        source: FakeProvider = TradedProvider("bars", BARS, clock=clock)
        source.traded_splits = [(ex_date, 2.0)]  # type: ignore[attr-defined]
        rewritten = None
    else:
        source = FakeProvider("bars", BARS, clock=clock)
        days = {"adjusted on time": 0, "adjusted days before": -2, "adjusted a day late": 1}[basis]
        rewritten = datetime(2026, 12, 16, 5, 0, tzinfo=UTC) + timedelta(days=days)
    actions = FakeProvider("actions", ACTIONS, clock=clock)
    actions.split_list = [split(ex_date, 2.0)]
    service = build([source, actions])
    clock.set(datetime(2026, 12, 11, 22, 0, tzinfo=UTC))
    known = (await service.bars("AAPL")).close[-1]
    await service.actions("AAPL")
    for day in range(12, 19):
        for hour in (3, 8, 15, 22):  # New York: the evening before, night, morning, after the close
            clock.set(datetime(2026, 12, day, hour, 0, tzinfo=UTC))
            if rewritten is not None:
                source.divisor = 2.0 if clock() >= rewritten else 1.0
            bars = await service.bars("AAPL")
            today = clock().astimezone(get_calendar("XNYS").tz).date()
            factor = 2.0 if today >= ex_date else 1.0
            old = bars.window(end=date(2026, 12, 11))
            assert old.close[-1] == pytest.approx(known / factor), clock()


async def test_a_calendar_of_recent_splits_is_no_split_history(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    traded = TradedProvider("traded", BARS, clock=clock)
    announced = FakeProvider("announced", ACTIONS, clock=clock)
    announced.complete_split_history = False  # type: ignore[misc]
    announced.split_list = [split(date(2026, 11, 2), 2.0, "announced")]
    service = build([traded, announced])
    assert (await service.bars("AAPL")).is_empty
    assert await service.actions("AAPL", kinds=("split",)) == announced.split_list


async def test_ex_dates_of_detected_splits_come_from_the_split_history(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    adjusted = FakeProvider("adjusted", BARS, clock=clock)
    actions = FakeProvider("actions", ACTIONS, clock=clock)
    clock.set(datetime(2026, 12, 11, 15, 0, tzinfo=UTC))
    service = build([adjusted, actions])
    heard: list[ActionData] = []
    service.add_split_listener(heard.append)
    await service.bars("AAPL")
    # Nobody looked for a week; in between a split became effective and the source rewrote its history.
    clock.set(EVENING)
    adjusted.divisor = 2.0
    actions.split_list = [split(date(2026, 12, 16), 2.0)]
    await service.bars("AAPL")
    assert heard == actions.split_list
    assert await service.actions("AAPL", kinds=("split",)) == actions.split_list


async def test_an_unavailable_split_history_does_not_cause_a_second_split_later(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    adjusted = FakeProvider("adjusted", BARS, clock=clock)
    actions = FakeProvider("actions", ACTIONS, clock=clock)
    actions.errors["splits"] = UnavailableError("down")
    clock.set(datetime(2026, 12, 11, 15, 0, tzinfo=UTC))
    service = build([adjusted, actions])
    heard: list[ActionData] = []
    service.add_split_listener(heard.append)
    await service.bars("AAPL")
    clock.set(EVENING)
    adjusted.divisor = 2.0
    await service.bars("AAPL")
    assert heard == [split(FRIDAY - timedelta(days=7), 2.0, "inferred")]  # the first session after the stored ones
    actions.errors.clear()
    actions.split_list = [split(date(2026, 12, 16), 2.0)]
    clock.advance(3600)
    assert await service.actions("AAPL", kinds=("split",)) == heard


async def test_a_known_history_is_only_topped_up(clock: FakeClock, build: Callable[..., MarketDataService]) -> None:
    first = FakeProvider("first", ACTIONS, clock=clock)
    second = FakeProvider("second", [Capability.LOOKUP, *ACTIONS], clock=clock)
    first.dividend_list = [dividend(date(2025, 3, 3), 1.0, "first"), dividend(date(2026, 12, 21), 1.1, "first")]
    service = build([first, second])
    await service.actions("AAPL")
    assert first.calls["splits"][0][1] == date(1980, 1, 1)
    assert first.calls["dividends"][0][1] == date(2024, 12, 18)

    clock.advance(25 * 3600)
    assert [item.value for item in await service.actions("AAPL")] == [1.0, 1.1]
    assert first.calls["splits"][1][1] == first.calls["dividends"][1][1] == date(2026, 11, 18)

    # Another source has to deliver everything.
    clock.advance(25 * 3600)
    first.errors["splits"] = first.errors["dividends"] = UnavailableError("down")
    await service.actions("AAPL")
    assert second.calls["splits"][0][1] == date(1980, 1, 1)


# ------------------------------------------------------------------------------------- the default sources


class DeadNasdaq:
    """api.nasdaq.com does not answer; Tencent serves a few months of generated as-traded bars."""

    def __init__(self, today: date) -> None:
        self.groups: list[str] = []
        self.days = get_calendar("XNYS").sessions_between(today - timedelta(days=400), today)

    async def get_text(self, url: str, *, group: str, **_options: Any) -> str:
        self.groups.append(group)
        if group != tencent.GROUP_QUOTES:
            raise UnavailableError("timeout")
        names = {"AAPL": ("AAPL.OQ", "GP"), "MSFT": ("MSFT.OQ", "GP"), "SPY": ("SPY.AM", "GP-ETF")}
        lines = []
        for vendor in url.partition("q=")[2].split(","):
            symbol = vendor.removeprefix("us")
            if symbol in names:
                fields = [""] * 70
                fields[0], fields[2] = "200", names[symbol][0]
                fields[3], fields[4], fields[31], fields[35] = "101.00", "100.00", "1.00", "USD"
                fields[30], fields[46], fields[60] = "2026-12-18 09:59:50", f"{symbol} name", names[symbol][1]
                lines.append(f'v_us{symbol}="{"~".join(fields)}";')
        return "\n".join(lines) or 'v_pv_none_match="1";'

    async def get_json(
        self, url: str, *, group: str, params: Mapping[str, str | int | float] | None = None, **_options: Any
    ) -> Any:
        self.groups.append(group)
        if group != tencent.GROUP_BARS:
            raise UnavailableError("timeout")
        assert params is not None
        code, period, first, last, count, *_ = str(params["param"]).split(",")
        rows = [
            [day.isoformat(), "100.00", "100.00", "101.00", "99.00", "1000"]
            for day in self.days
            if (not first or day >= date.fromisoformat(first)) and (not last or day <= date.fromisoformat(last))
        ]
        return {"code": 0, "msg": "", "data": {code: {period: rows[-int(count) :]}}}


async def test_equities_stay_live_when_nasdaq_does_not_answer(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    fetcher = DeadNasdaq(FRIDAY)
    service = build(
        [nasdaq.NasdaqProvider(fetcher, clock=clock), tencent.TencentProvider(fetcher, clock=clock)], mode="auto"
    )
    assert await service.self_test() == "live"
    assert service.mode_reason == "self-test passed: quotes from tencent, history from tencent"
    # The silent source was asked once, not once more for the history.
    assert fetcher.groups.count(nasdaq.GROUP_API) == 1

    quote = (await service.quotes(["AAPL"]))["AAPL"]
    assert (quote.price, quote.source, quote.market_state, quote.delayed) == (101.0, "tencent", "regular", False)
    bars = await service.bars("SPY")
    assert bars.source == "tencent" and bars.last_date == THURSDAY and len(bars) > 250
    assert (await service.resolve("SPY")).asset_class == "etf"
    assert await service.actions("SPY") == []
    status = {entry.name: entry for entry in await service.status()}
    assert status["nasdaq"].ok_count == 0 and status["tencent"].error_count == 0


async def test_a_silent_source_is_asked_last_for_a_while(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    first = FakeProvider("first", [Capability.QUOTES, Capability.LOOKUP], clock=clock)
    second = FakeProvider("second", [Capability.QUOTES, Capability.LOOKUP], clock=clock)
    first.errors["lookup"] = [UnavailableError("timed out")]
    service = build([first, second])
    assert (await service.quotes(["AAPL", "KO"]))["AAPL"].source == "second"
    assert (first.count("quotes"), first.count("lookup")) == (0, 1)
    await service.resolve("MSFT")
    assert first.count("lookup") == 1
    clock.advance(301)
    assert (await service.quotes(["AAPL"], max_age=0))["AAPL"].source == "first"
    second.errors["quotes"] = UnavailableError("timed out")
    clock.advance(1)
    assert (await service.quotes(["AAPL"], max_age=0))["AAPL"].source == "first"


async def test_who_waited_for_a_turn_does_not_ask_a_source_that_fell_silent_meanwhile(
    clock: FakeClock, build: Callable[..., MarketDataService]
) -> None:
    capabilities = [Capability.LOOKUP, Capability.SEARCH]
    first = FakeProvider("first", capabilities, clock=clock)
    second = FakeProvider("second", capabilities, clock=clock, known=["XOM", "PEP", "EXMPL"])
    first.gate = asyncio.Event()
    first.errors["lookup"] = [UnavailableError("timed out")]
    service = build([first, second])
    async with asyncio.TaskGroup() as group:
        lookups = [group.create_task(service.resolve(symbol)) for symbol in ("XOM", "PEP")]
        await wait_until(lambda: service._discovery.waiting(caller_id_var.get()) == 2)
        search = group.create_task(service.search("EXMPL"))
        await wait_until(lambda: service._discovery.waiting(caller_id_var.get()) == 3)
        first.gate.set()
    assert [task.result().symbol for task in lookups] == ["XOM", "PEP"]
    assert [hit.symbol for hit in search.result()] == ["EXMPL"]
    assert (first.count("lookup"), first.count("search")) == (1, 0)


@given(
    ratio=st.sampled_from(
        [1.5, 2, 3, 4, 5, 7, 10, 15, 20, 25, 50, 1 / 2, 1 / 3, 1 / 8, 1 / 10, 1 / 15, 1 / 25, 1 / 40]
    ),
    base=st.floats(0.8, 900),
    moves=st.lists(st.floats(-0.08, 0.08), min_size=10, max_size=10),
    ex_index=st.none() | st.integers(1, 9),
)
@example(ratio=50, base=1.16, moves=[0.0] * 10, ex_index=4)
@example(ratio=1.5, base=1.005, moves=[0.0] * 10, ex_index=None)
def test_a_split_is_measured_exactly_from_prices_rounded_to_cents(
    ratio: float, base: float, moves: list[float], ex_index: int | None
) -> None:
    """The ratio multiplies share counts, so rounding noise must not end up in it.

    Below one dollar whole cents no longer tell 50 from 51; such ratios come from the reported splits.
    """
    days = get_calendar("XNYS").sessions_between(date(2026, 12, 1), date(2026, 12, 14))[:10]
    traded = [
        base * max(1.0, ratio, 1 / ratio) * float(np.prod([1 + move for move in moves[: n + 1]])) for n in range(10)
    ]
    assume(min(traded) / max(1.0, ratio) >= 1.0 and min(traded) >= 1.0)
    rows = [(date_to_epoch(day), price) for day, price in zip(days, traded, strict=True)]
    first_new = 10 if ex_index is None else ex_index
    stored = [(ts, price if n < first_new else price / ratio) for n, (ts, price) in enumerate(rows)]

    def series(values: list[tuple[int, float]]) -> BarData:
        return BarData.from_rows("X", [(ts, *[round(price, 2)] * 4, 1.0) for ts, price in values])

    check = compare_overlap(series(stored), series([(ts, price / ratio) for ts, price in rows]))
    assert (check.verdict, check.ratio) == ("split", pytest.approx(ratio, rel=1e-12))
    assert check.ex_date == (None if ex_index is None else days[ex_index])


@given(
    ratio=st.sampled_from([1.5, 2, 3, 10, 50, 2 / 3, 1 / 2, 1 / 8, 1 / 10, 1 / 25, 1 / 40]),
    base=st.floats(0.05, 3),
    moves=st.lists(st.floats(-0.08, 0.08), min_size=10, max_size=10),
)
@example(ratio=1.5, base=0.015, moves=[0.0] * 10)
def test_prices_below_a_dollar_have_four_decimals_and_give_the_exact_ratio(
    ratio: float, base: float, moves: list[float]
) -> None:
    days = get_calendar("XNYS").sessions_between(date(2026, 12, 1), date(2026, 12, 14))[:10]
    factor = max(1.0, ratio)
    before = [base * factor * float(np.prod([1 + move for move in moves[: n + 1]])) for n in range(10)]

    def series(values: list[float]) -> BarData:
        rounded = [round(price, 4 if price < 1 else 2) for price in values]
        rows = [(date_to_epoch(day), *[price] * 4, 1.0) for day, price in zip(days, rounded, strict=True)]
        return BarData.from_rows("X", rows)

    check = compare_overlap(series(before), series([price / ratio for price in before]))
    assert (check.verdict, check.ratio) == ("split", pytest.approx(ratio, rel=1e-12))


@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.1])
@pytest.mark.parametrize("off", [0.93, 0.996, 1.004, 1.07])
def test_a_rewritten_history_tells_of_a_split_although_the_last_close_was_not_final(ratio: float, off: float) -> None:
    days = get_calendar("XNYS").sessions_between(date(2026, 12, 1), date(2026, 12, 14))[:10]
    prices = [100.0 + n for n in range(10)]

    def series(values: list[float]) -> BarData:
        rows = [(date_to_epoch(day), *[round(price, 2)] * 4, 1.0) for day, price in zip(days, values, strict=True)]
        return BarData.from_rows("X", rows)

    fresh = series([price / ratio for price in prices])
    check = compare_overlap(series([*prices[:-1], prices[-1] * off]), fresh)
    assert (check.verdict, check.ratio, check.ex_date) == ("split", pytest.approx(ratio, rel=1e-3), None)
    # One in the middle that is off, or two at the end, are another history.
    assert compare_overlap(series([*prices[:4], prices[4] * off, *prices[5:]]), fresh).verdict == "mismatch"
    assert compare_overlap(series([*prices[:-2], prices[-2] * off, prices[-1] * off]), fresh).verdict == "mismatch"


def test_a_correction_of_a_penny_stock_is_not_a_split() -> None:
    days = get_calendar("XNYS").sessions_between(date(2026, 12, 1), date(2026, 12, 14))[:10]
    wrong = [0.0512, 0.0498, 0.0534, 0.0511, 0.0472, 0.0509, 0.0533, 0.0481, 0.0522, 0.0497]
    right = [0.0462, 0.0471, 0.0449, 0.0466, 0.0451, 0.0442, 0.0499, 0.0463, 0.0451, 0.0472]

    def series(values: list[float]) -> BarData:
        rows = [(date_to_epoch(day), *[price] * 4, 1.0) for day, price in zip(days, values, strict=True)]
        return BarData.from_rows("X", rows)

    assert compare_overlap(series(wrong), series(right)).verdict == "mismatch"
