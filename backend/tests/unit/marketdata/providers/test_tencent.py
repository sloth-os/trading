from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import pytest

from app.core.config import Settings
from app.marketdata.providers import tencent
from app.marketdata.providers.base import (
    BASIS_RAW,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    MarketDataProvider,
    NoDataError,
    NotSupportedError,
    SchemaChangedError,
    SymbolNotSupportedError,
)
from app.marketdata.providers.tencent import (
    KlineRow,
    TencentProvider,
    derive_splits,
    parse_kline,
    parse_quotes,
    parse_search,
    snap_ratio,
    step_windows,
    to_provider_symbol,
)
from app.marketdata.types import ActionData, InstrumentRef, epoch_to_date

from .helpers import AAPL, BRK_B, BTC, FIXTURES, IXIC, SPX, SPY, SYNTHETIC, fixture_json, fixture_text

#: After the close of the day before the quotes were captured.
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
GE = InstrumentRef(id=20, symbol="GE", asset_class="equity")
QQQ = InstrumentRef(id=21, symbol="QQQ", asset_class="etf")
BF_B = InstrumentRef(id=22, symbol="BF.B", asset_class="equity")
RUT = InstrumentRef(id=24, symbol="^RUT", asset_class="index", tradable=False)
UNKNOWN = InstrumentRef(id=23, symbol="ZZZZQ", asset_class="equity")


def quote_text() -> str:
    return (FIXTURES / "tencent_quotes_gbk.txt").read_bytes().decode(tencent.QUOTE_ENCODING)


def rows_of(name: str) -> list[list[Any]]:
    body = next(iter(fixture_json(name)["data"].values()))
    return next(value for value in body.values() if isinstance(value, list))


class Vendor:
    """Answers like the vendor: quotes from the capture, bars from scripted rows cut to the requested
    window and count."""

    def __init__(self) -> None:
        self.quotes = quote_text()
        self.search = fixture_text("tencent_search_spy.txt")
        #: (basis, code, period) -> rows in the vendor's column order.
        self.rows: dict[tuple[str, str, str], list[list[Any]]] = {}
        #: The latest session until the vendor files it, hours after its close: only a window without an end has it.
        self.unfiled: date | None = None
        #: Minute line answers by code.
        self.minutes: dict[str, Any] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.headers: list[Mapping[str, str] | None] = []

    async def get_text(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
        encoding: str | None = None,
    ) -> str:
        self.headers.append(headers)
        if group == tencent.GROUP_SEARCH:
            assert params is not None
            self.calls.append((group, str(params["q"]), priority))
            return self.search
        assert group == tencent.GROUP_QUOTES and encoding == "gb18030"
        asked = url.partition("q=")[2].split(",")
        self.calls.append((group, ",".join(asked), priority))
        lines = [line for line in self.quotes.splitlines() if line.partition("=")[0].removeprefix("v_") in asked]
        return "\n".join(lines) or 'v_pv_none_match="1";\n'

    async def get_json(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
    ) -> Any:
        assert params is not None and group == tencent.GROUP_BARS
        self.headers.append(headers)
        if url == tencent.MINUTE_URL:
            code = str(params["code"])
            self.calls.append((group, code, priority))
            return self.minutes[code]
        param = str(params["param"])
        self.calls.append((group, param, priority))
        code, period, first, last, count, *adjust = param.split(",")
        total = url == tencent.TOTAL_URL
        assert (adjust == ["qfq"]) == total
        assert int(count) <= (800 if total else 2000)
        rows = self.rows.get(("total" if total else "raw", code, period), [])
        if last and self.unfiled is not None and period == "day":
            rows = [row for row in rows if row[0] < self.unfiled.isoformat()]
        if total and not last:
            first = ""  # observed on 23 December 2026: the adjusted series ignores the start then
        window = [row for row in rows if (not first or row[0] >= first) and (not last or row[0] <= last)]
        key = f"qfq{period}" if total else period
        return {"code": 0, "msg": "", "data": {code: {key: window[-int(count) :], "version": "16"}}}

    def params(self) -> list[str]:
        return [detail for group, detail, _ in self.calls if group == tencent.GROUP_BARS]


def make(vendor: Vendor, now: datetime = NOW) -> TencentProvider:
    return TencentProvider(vendor, clock=lambda: now)


def generated(closes: list[tuple[date, float]], *, notes: dict[date, dict[str, str]] | None = None) -> list[list[Any]]:
    out: list[list[Any]] = []
    for day, close in closes:
        text = f"{close:.4f}"
        row: list[Any] = [day.isoformat(), text, text, f"{close * 1.01:.4f}", f"{close * 0.99:.4f}", "1000.000"]
        note = (notes or {}).get(day)
        out.append([*row, {"FHcontent": "", "hgcgContent": "", **note}] if note else row)
    return out


def weekdays(first: date, count: int) -> list[date]:
    days: list[date] = []
    day = first
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


# ------------------------------------------------------------------------------------ symbols and quotes


def test_create_and_protocol() -> None:
    provider = tencent.create(Settings(), Vendor())
    assert isinstance(provider, MarketDataProvider)
    assert provider.bar_basis == BASIS_RAW and provider.host_groups == (
        "qt.gtimg.cn",
        "web.ifzq.gtimg.cn",
        "smartbox.gtimg.cn",
    )


def test_symbol_mapping_both_ways() -> None:
    provider = make(Vendor())
    assert provider.provider_symbol(AAPL) == "usAAPL"
    assert provider.provider_symbol(BRK_B) == "usBRK.B"
    assert provider.provider_symbol(SPY) == "usSPY"
    assert [provider.provider_symbol(ref) for ref in (IXIC, SPX, RUT, BTC, SYNTHETIC)] == [
        "us.IXIC", "us.INX", None, None, None,
    ]  # fmt: skip
    assert to_provider_symbol("aapl,usMSFT", "equity") is None
    assert tencent.split_code("aapl.oq") == ("AAPL", "OQ")
    assert tencent.split_code("BRK.B.N") == ("BRK.B", "N")
    assert tencent.split_code("BRK.B") == ("BRK", "B")  # without a suffix the class letter looks like one
    assert tencent.split_code("700") is None and tencent.split_code(None) is None
    assert tencent.parse_codes(quote_text()) == {
        "AAPL": "usAAPL.OQ",
        "BF.B": "usBF.B.N",
        "QQQ": "usQQQ.OQ",
        "GE": "usGE.N",
    }


async def test_quotes_in_one_batch() -> None:
    vendor = Vendor()
    quotes = await make(vendor).quotes([AAPL, BF_B, QQQ, UNKNOWN, BTC])
    assert vendor.calls == [("qt.gtimg.cn", "usAAPL,usBF.B,usQQQ,usZZZZQ", "polling")]
    assert set(quotes) == {"AAPL", "BF.B", "QQQ"}
    apple = quotes["AAPL"]
    assert (apple.price, apple.prev_close, apple.open, apple.high, apple.low) == (342.01, 337.76, 336.2, 342.59, 336.0)
    assert (apple.bid, apple.ask, apple.volume) == (342.34, 342.5, 39085316.0)
    assert apple.ts == datetime(2026, 12, 21, 21, 0, 1, tzinfo=UTC)  # 16:00:01 in New York
    assert apple.source == "tencent" and not apple.delayed
    assert vendor.headers == [None]  # no Referer, no identification


async def test_unknown_symbols_are_not_an_error() -> None:
    provider = make(Vendor())
    assert await provider.quotes([UNKNOWN]) == {}
    assert await provider.quotes([IXIC]) == {}
    assert await provider.lookup("ZZZZQ") is None
    assert await provider.lookup("^RUT") is None
    with pytest.raises(SymbolNotSupportedError):
        await provider.daily_bars(UNKNOWN, date(2026, 12, 1), date(2026, 12, 21))


def test_bad_ticks_and_changed_layouts() -> None:
    text = quote_text()
    bad_tick = text.replace("~342.01~", "~34.20~", 1)
    quotes = parse_quotes(bad_tick, ["AAPL", "GE"], NOW)
    assert set(quotes) == {"GE"}
    with pytest.raises(SchemaChangedError):
        parse_quotes(bad_tick.splitlines()[0], ["AAPL"], NOW)
    with pytest.raises(SchemaChangedError):
        parse_quotes("<html>busy</html>", ["AAPL"], NOW)
    with pytest.raises(SchemaChangedError):
        parse_quotes('v_usAAPL="200~x~AAPL.OQ~342.01";', ["AAPL"], NOW)
    # A price from the future is no quote.
    assert "AAPL" not in parse_quotes(text, ["AAPL"], datetime(2026, 12, 21, 20, 0, tzinfo=UTC))


async def test_lookup_and_search() -> None:
    vendor = Vendor()
    provider = make(vendor)
    fund, stock = await provider.lookup("QQQ"), await provider.lookup("BF.B")
    assert fund is not None and stock is not None
    assert (fund.symbol, fund.asset_class, fund.exchange) == ("QQQ", "etf", "NASDAQ")
    assert (stock.name, stock.asset_class, stock.exchange) == ("Brown Forman Inc", "equity", "NYSE")

    hits = await provider.search("  SPY ", limit=3)
    assert vendor.calls[-1][:2] == ("smartbox.gtimg.cn", "spy")
    assert [(hit.symbol, hit.asset_class) for hit in hits] == [("SPY", "etf"), ("SGP", "equity"), ("SPYA", "etf")]
    assert hits[1].name == "Spyglass Pharma, Inc"
    assert parse_search('v_hint="N";') == []
    assert [hit.symbol for hit in parse_search('v_hint="us~brk.b.n~x~y~GP^hk~00700~x~y~GP"')] == ["BRK.B"]
    for broken in ("", 'v_hint="a^b"', "<html>"):
        with pytest.raises(SchemaChangedError):
            parse_search(broken)


# --------------------------------------------------------------- indices, minute line, names and key figures

#: 10:03 in New York, when the session fixtures were captured.
SESSION = datetime(2026, 12, 22, 15, 3, 30, tzinfo=UTC)
ATT = InstrumentRef(id=25, symbol="T", asset_class="equity")


def session_vendor() -> Vendor:
    vendor = Vendor()
    vendor.quotes = (FIXTURES / "tencent_quotes_session_gbk.txt").read_bytes().decode(tencent.QUOTE_ENCODING)
    return vendor


async def test_indices_have_quotes_and_history_but_no_actions() -> None:
    vendor = session_vendor()
    vendor.rows["raw", "us.INX", "day"] = rows_of("tencent_raw_day_INX.json")
    provider = make(vendor, SESSION)
    quotes = await provider.quotes([SPX, IXIC, AAPL, RUT])
    assert vendor.calls == [("qt.gtimg.cn", "us.INX,us.IXIC,usAAPL", "polling")]
    assert set(quotes) == {"^SPX", "^IXIC", "AAPL"}
    index = quotes["^SPX"]
    assert (index.symbol, index.price, index.prev_close) == ("^SPX", 7298.85, 7349.16)
    assert index.change_pct == pytest.approx(-0.0068, abs=5e-5)
    assert (index.bid, index.ask) == (None, None)  # nobody bids for an index
    assert index.ts == datetime(2026, 12, 22, 15, 2, 21, tzinfo=UTC)

    vendor.calls.clear()
    bars = await provider.daily_bars(SPX, date(2026, 12, 17), date(2026, 12, 22))
    assert vendor.params() == ["us.INX,day,2026-12-17,,2000"] and len(vendor.calls) == 1
    assert [epoch_to_date(int(ts)) for ts in bars.ts] == [date(2026, 12, day) for day in (17, 18, 21)]
    assert (bars.open[-1], bars.high[-1], bars.low[-1], bars.close[-1]) == (7345.25, 7366.67, 7316.62, 7349.16)

    for method in (provider.splits, provider.dividends):
        with pytest.raises(NotSupportedError):
            await method(SPX, date(2020, 1, 1), date(2026, 12, 22))
    assert len(vendor.calls) == 1


async def test_minute_line_of_the_session() -> None:
    vendor = session_vendor()
    vendor.minutes = {
        "usAAPL.OQ": fixture_json("tencent_minute_AAPL.json"),
        "us.INX": fixture_json("tencent_minute_INX.json"),
    }
    provider = make(vendor, SESSION)
    bars = await provider.intraday_bars(AAPL)
    assert (bars.timeframe, bars.source, len(bars)) == ("1m", "tencent", 34)
    assert bars.ts[0] == int(datetime(2026, 12, 22, 14, 30, tzinfo=UTC).timestamp())  # 09:30 in New York
    assert np.all(np.diff(bars.ts) == 60)
    assert bars.open[0] == bars.high[0] == bars.low[0] == bars.close[0] == 344.93
    # The vendor counts the volume since the open.
    assert list(bars.volume[:3]) == [441_574.0, 1_394_116.0 - 441_574.0, 1_578_674.0 - 1_394_116.0]
    assert bars.volume.sum() == 3_652_920.0

    assert len(await provider.intraday_bars(SPX, date(2026, 12, 22))) == 6
    with pytest.raises(NoDataError):
        await provider.intraday_bars(SPX, date(2026, 12, 21))


def minute_answer(points: object, day: str = "20261222") -> dict[str, Any]:
    return {"code": 0, "msg": "", "data": {"usX.N": {"data": {"data": points, "date": day}}}}


def test_minute_line_edge_cases() -> None:
    parse = tencent.parse_minutes
    assert parse(minute_answer([]), "usX.N") == []
    # Summer time, a dropped point and a counter that goes back.
    bars = parse(
        minute_answer(["0930 10 5", "0931 0 6", "0932 11 9", "0933 11.5 8", "1600 12 20"], "20260701"), "usX.N"
    )
    assert [row[4] for row in bars] == [10.0, 11.0, 11.5, 12.0]
    assert [row[5] for row in bars] == [5.0, 4.0, 0.0, 11.0]
    assert bars[-1][0] == int(datetime(2026, 7, 1, 20, 0, tzinfo=UTC).timestamp())
    for broken in (
        {"code": -1, "msg": "param error"},
        minute_answer(None),
        minute_answer(["0930 10 5"], ""),
        minute_answer(["9:30 10 5", "x", None]),
    ):
        with pytest.raises(SchemaChangedError):
            parse(broken, "usX.N")


async def test_english_names_come_from_the_quote_line() -> None:
    vendor = session_vendor()
    provider = make(vendor, SESSION)
    found = await provider.listings(["AAPL", "T", "SPY", "^DJI", "ZZZZQ"])
    assert vendor.calls == [("qt.gtimg.cn", "usAAPL,usT,usSPY,us.DJI,usZZZZQ", "interactive")]
    assert {symbol: hit.name for symbol, hit in found.items()} == {
        "AAPL": "Apple Inc.",
        "T": "AT&T Inc.",
        "SPY": "State Street SPDR S&P 500 ETF",
        "^DJI": "Dow Jones",
    }
    assert found["SPY"].asset_class == "etf" and found["^DJI"].asset_class == "index"
    assert await provider.listings([]) == {} and len(vendor.calls) == 1


async def test_key_figures_from_the_quote_line() -> None:
    provider = make(session_vendor(), SESSION)
    assert await provider.profile(BRK_B) == {
        "symbol": "BRK.B",
        "name": "Berkshire Hathaway Inc. New",
        "exchange": "NYSE",
        "market_cap": 1_237_064_847_000,
        "pe_ratio": 16.3,
        "week_52_high": 596.92,
        "week_52_low": 464.01,
        "volume": 363_320.0,
        "as_of": "2026-12-22T15:02:21+00:00",
        "source": "tencent",
    }
    fund = await provider.profile(SPY)  # neither a market value nor earnings
    assert "market_cap" not in fund and "pe_ratio" not in fund and fund["week_52_high"] == 779.12
    assert (await provider.profile(SPX))["week_52_low"] == 6316.91
    with pytest.raises(SymbolNotSupportedError):
        await provider.profile(UNKNOWN)


def test_a_loss_has_no_price_earnings_ratio() -> None:
    text = session_vendor().quotes
    assert "pe_ratio" not in tencent.parse_profile(text.replace("~38.21~", "~-12.40~"), "AAPL")
    with pytest.raises(SchemaChangedError):
        tencent.parse_profile(text.replace("~360.83~242.57~", "~242.57~360.83~"), "AAPL")


# ------------------------------------------------------------------------------------------------- bars


async def test_daily_bars_are_as_traded_with_the_vendor_column_order() -> None:
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = rows_of("tencent_raw_day_AAPL_2020.json")
    bars = await make(vendor).daily_bars(AAPL, date(2020, 8, 28), date(2020, 8, 31), priority=PRIORITY_BACKFILL)
    assert vendor.calls == [
        ("qt.gtimg.cn", "usAAPL", "backfill"),
        ("web.ifzq.gtimg.cn", "usAAPL.OQ,day,2020-08-28,2020-08-31,2000", "backfill"),
    ]
    assert [epoch_to_date(int(ts)) for ts in bars.ts] == [date(2020, 8, 28), date(2020, 8, 31)]
    assert int(bars.ts[0]) % 86_400 == 0
    # Research section 5.3: 499.23 before the 4-for-1 split, not the adjusted 124.8075.
    np.testing.assert_allclose(bars.close, [499.23, 129.04])
    assert (bars.open[1], bars.high[1], bars.low[1], bars.volume[1]) == (127.58, 131.0, 126.0, 225702688.0)


async def test_long_ranges_are_read_backwards_and_reused() -> None:
    days = weekdays(date(2010, 1, 4), 4300)
    vendor = Vendor()
    note = {days[4000]: {"FHcontent": "每股分配0.27美元"}}
    vendor.rows["raw", "usAAPL.OQ", "day"] = generated([(day, 50.0) for day in days], notes=note)
    provider = make(vendor)
    bars = await provider.daily_bars(AAPL, date(2009, 1, 1), days[-1])
    assert len(bars) == 4300 and bool((np.diff(bars.ts) > 0).all())
    assert vendor.params() == [
        f"usAAPL.OQ,day,2009-01-01,{days[-1]},2000",
        f"usAAPL.OQ,day,2009-01-01,{days[2300] - timedelta(days=1)},2000",
        f"usAAPL.OQ,day,2009-01-01,{days[300] - timedelta(days=1)},2000",
    ]
    # The same response holds the dividends: no further download.
    assert await provider.dividends(AAPL, date(2009, 1, 1), days[-1]) == [
        ActionData("AAPL", days[4000], "dividend", 0.27, "tencent")
    ]
    assert len(vendor.params()) == 3


async def test_the_newest_page_is_the_first_part_of_the_whole_download() -> None:
    days = weekdays(date(2010, 1, 4), 4300)
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = generated([(day, 50.0) for day in days])
    provider = make(vendor)
    page = await provider.newest_bars(AAPL, date(2009, 1, 1), days[-1])
    assert (page.first_date, page.last_date, len(page)) == (days[2300], days[-1], 2000)
    assert [call[2] for call in vendor.calls] == ["interactive", "interactive"]  # exchange, newest page
    bars = await provider.daily_bars(AAPL, date(2009, 1, 1), days[-1], priority=PRIORITY_BACKFILL)
    assert len(bars) == 4300 and bool((np.diff(bars.ts) > 0).all())
    assert vendor.params() == [
        f"usAAPL.OQ,day,2009-01-01,{days[-1]},2000",
        f"usAAPL.OQ,day,2009-01-01,{days[2300] - timedelta(days=1)},2000",
        f"usAAPL.OQ,day,2009-01-01,{days[300] - timedelta(days=1)},2000",
    ]

    # A short history is complete with one request, and the running session is left out of the answer only.
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = generated([(day, 50.0) for day in days[-30:]])
    noon = datetime.combine(days[-1], datetime.min.time(), tzinfo=UTC) + timedelta(hours=17)
    provider = make(vendor, noon)
    page = await provider.newest_bars(AAPL, date(2009, 1, 1), days[-1])
    assert (page.last_date, len(page)) == (days[-2], 29)
    assert len(await provider.daily_bars(AAPL, date(2009, 1, 1), days[-1])) == 29
    assert len(vendor.params()) == 1


async def test_the_splits_of_the_newest_page_cost_the_whole_history_nothing_twice() -> None:
    vendor = Vendor()
    for basis in ("raw", "total"):
        vendor.rows[basis, "usAAPL.OQ", "month"] = rows_of(f"tencent_{basis}_month_AAPL.json")
        vendor.rows[basis, "usAAPL.OQ", "day"] = rows_of(f"tencent_{basis}_day_AAPL_2014.json")
    vendor.rows["raw", "usAAPL.OQ", "day"] += rows_of("tencent_raw_day_AAPL_2020.json")
    provider = make(vendor)
    recent = await provider.splits(AAPL, date(2018, 1, 1), date(2027, 2, 1), priority=PRIORITY_INTERACTIVE)
    assert [split.ex_date for split in recent] == [date(2020, 8, 31)]
    # Two monthly series and the days around the split of 2020; the one of 2014 is not looked at.
    assert len(vendor.params()) == 3 and {call[2] for call in vendor.calls} == {"interactive"}
    first = await provider.splits(AAPL, date(2014, 1, 1), date(2027, 2, 1))
    assert [split.ex_date for split in first] == [date(2014, 6, 9), date(2020, 8, 31)]
    asked = len(vendor.params())
    assert asked <= 6
    assert await provider.splits(AAPL, date(1980, 1, 1), date(2027, 2, 1)) == first
    assert len([param for param in vendor.params()[asked:] if "month" in param or "qfq" in param]) == 0


async def test_bars_and_actions_of_one_instrument_share_a_download() -> None:
    days = weekdays(date(2026, 12, 1), 16)  # through Tuesday the 22nd, today
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = generated(
        [(day, 100.0) for day in days], notes={days[-1]: {"FHcontent": "每股分配0.5美元"}}
    )
    provider = make(vendor)
    assert (await provider.daily_bars(AAPL, days[0], days[-2])).last_date == days[-2]
    found = await provider.dividends(AAPL, days[0], date(2027, 2, 20))
    assert [(item.ex_date, item.value) for item in found] == [(days[-1], 0.5)]
    assert vendor.params() == ["usAAPL.OQ,day,2026-12-01,,2000"]


@pytest.mark.parametrize(
    ("last", "close"),
    [
        (date(2026, 12, 21), datetime(2026, 12, 21, 21, 0, tzinfo=UTC)),
        pytest.param(date(2026, 12, 24), datetime(2026, 12, 24, 18, 0, tzinfo=UTC), id="half day"),
    ],
)
async def test_the_latest_session_is_a_bar_from_twenty_minutes_after_its_close(last: date, close: datetime) -> None:
    days = [day for day in weekdays(date(2026, 12, 14), 9) if day <= last]
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = generated([(day, 100.0) for day in days])
    vendor.unfiled = last
    clock = [close + timedelta(minutes=18)]
    provider = TencentProvider(vendor, clock=lambda: clock[0])
    assert (await provider.daily_bars(AAPL, days[0], last)).last_date == days[-2]
    assert (await provider.newest_bars(AAPL, days[0], last)).last_date == days[-2]
    downloads = len(vendor.params())
    # Rows downloaded before the bar was final are not used for it.
    clock[0] = close + timedelta(minutes=21)
    assert (await provider.daily_bars(AAPL, days[0], last)).last_date == last
    assert len(vendor.params()) == downloads + 1
    clock[0] = close + timedelta(minutes=30)
    assert (await provider.newest_bars(AAPL, days[0], last)).last_date == last
    # A window that ends earlier keeps its end.
    clock[0] = close + timedelta(days=30)
    assert (await provider.daily_bars(AAPL, days[0], days[-2])).last_date == days[-2]
    assert vendor.params()[-1] == f"usAAPL.OQ,day,{days[0]},{days[-2]},2000"


async def test_empty_and_changed_bar_responses() -> None:
    vendor = Vendor()
    provider = make(vendor)
    with pytest.raises(NoDataError):
        await provider.daily_bars(AAPL, date(2026, 12, 1), date(2026, 12, 21))
    # Were the columns ever delivered as open, high, low, close, most rows would contradict themselves.
    raw = rows_of("tencent_raw_day_AAPL_2020.json")
    vendor.rows["raw", "usAAPL.OQ", "day"] = [[r[0], r[1], r[3], r[4], r[2], *r[5:]] for r in raw]
    with pytest.raises(SchemaChangedError):
        await make(vendor).daily_bars(AAPL, date(2020, 8, 1), date(2020, 9, 10))
    for payload in ({"code": 0, "msg": "param error", "data": []}, [], {"data": {"usX.N": {"week": []}}}):
        with pytest.raises(SchemaChangedError):
            parse_kline(payload, "usX.N", "day")
    with pytest.raises(SchemaChangedError):
        parse_kline({"data": {"usX.N": {"day": [["20260101", "1"], {"d": 1}]}}}, "usX.N", "day")
    assert parse_kline({"data": {"usX.N": {"day": []}}}, "usX.N", "day") == []


# ------------------------------------------------------------------------------------- corporate actions


@pytest.mark.parametrize(
    ("measured", "expected"),
    [
        (6.98, 7.0),
        (0.12508, 1 / 8),
        (1.4985, 1.5),
        (1.0498, 1.05),
        (0.0501, 0.05),
        (20.03, 20.0),
        (1.2815, 1.2815),  # the GE HealthCare spin-off, not a split
        (0.7803, 0.7803),
    ],
)
def test_snap_ratio(measured: float, expected: float) -> None:
    assert snap_ratio(measured) == pytest.approx(expected, rel=1e-9)


def test_derive_splits_from_captured_pairs() -> None:
    def pair(name: str, code: str) -> tuple[list[KlineRow], list[KlineRow]]:
        raw = parse_kline(fixture_json(f"tencent_raw_day_{name}.json"), code, "day")
        return raw, parse_kline(fixture_json(f"tencent_total_day_{name}.json"), code, "day")

    # Apple's 7-for-1 split is not annotated by the vendor.
    raw, total = pair("AAPL_2014", "usAAPL.OQ")
    assert all(row.split is None for row in raw)
    assert derive_splits(raw, total) == {date(2014, 6, 9): 7.0}
    # A spin-off (GE HealthCare) changes the adjusted series only.
    raw, total = pair("GE_2023", "usGE.N")
    assert derive_splits(raw, total) == {date(2023, 1, 4): pytest.approx(1.28, abs=0.005)}
    # A reverse split is annotated.
    raw = parse_kline(fixture_json("tencent_raw_day_GE_2021.json"), "usGE.N", "day")
    assert {row.day: row.split for row in raw if row.split} == {date(2021, 8, 2): 0.125}


def test_derive_splits_ignores_dividends_glitches_and_false_notes() -> None:
    days = weekdays(date(2024, 1, 2), 30)

    def row(index: int, close: float, **extra: float) -> KlineRow:
        return KlineRow(days[index], close, close, close, close, 1.0, **extra)

    # A special dividend of 10 % on day 15.
    raw = [row(i, 100.0) if i != 15 else row(i, 100.0, dividend=10.0) for i in range(30)]
    total = [row(i, 90.0 if i < 15 else 100.0) for i in range(30)]
    assert derive_splits(raw, total) == {}
    # One wrong print does not persist.
    glitch = [row(i, 100.0 if i != 12 else 50.0) for i in range(30)]
    assert derive_splits([row(i, 100.0) for i in range(30)], glitch) == {}
    # A noted split that neither series shows.
    noted = [row(i, 100.0) if i != 20 else row(i, 100.0, split=2.0) for i in range(30)]
    assert derive_splits(noted, [row(i, 100.0) for i in range(30)]) == {}
    # On the ex-date itself the adjusted series may lag; the jump of the traded price is enough.
    fresh = [row(i, 100.0) for i in range(29)] + [row(29, 25.5, split=4.0)]
    assert derive_splits(fresh, [row(i, 100.0) for i in range(29)] + [row(29, 25.5)]) == {days[29]: 4.0}


async def test_split_history_narrows_months_down_to_days() -> None:
    raw_month = parse_kline(fixture_json("tencent_raw_month_AAPL.json"), "usAAPL.OQ", "month")
    total_month = parse_kline(fixture_json("tencent_total_month_AAPL.json"), "usAAPL.OQ", "month")
    windows = step_windows(raw_month, total_month)
    assert [(w.first, w.last) for w in windows] == [
        (date(2014, 5, 30), date(2014, 6, 30)),
        (date(2020, 7, 31), date(2020, 8, 31)),
    ]
    assert math.exp(windows[0].step) == pytest.approx(7.0, rel=0.01)

    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "month"] = rows_of("tencent_raw_month_AAPL.json")
    vendor.rows["total", "usAAPL.OQ", "month"] = rows_of("tencent_total_month_AAPL.json")
    vendor.rows["raw", "usAAPL.OQ", "day"] = [
        *rows_of("tencent_raw_day_AAPL_2014.json"),
        *rows_of("tencent_raw_day_AAPL_2020.json"),
    ]
    vendor.rows["total", "usAAPL.OQ", "day"] = rows_of("tencent_total_day_AAPL_2014.json")
    provider = make(vendor)
    assert await provider.splits(AAPL, date(1980, 1, 1), date(2027, 2, 1)) == [
        ActionData("AAPL", date(2014, 6, 9), "split", 7.0, "tencent"),
        ActionData("AAPL", date(2020, 8, 31), "split", 4.0, "tencent"),
    ]
    # Two monthly series, two series for the unannotated split, one for the annotated one.
    assert len(vendor.params()) == 5
    assert {priority for _, _, priority in vendor.calls} == {"backfill"}

    # A recent window needs the two daily series only.
    vendor.calls.clear()
    recent = TencentProvider(vendor, clock=lambda: datetime(2020, 9, 11, 1, 0, tzinfo=UTC))
    vendor.rows["total", "usAAPL.OQ", "day"] = [
        [row[0], *(f"{float(p) / (4 if row[0] < '2020-08-31' else 1):.2f}" for p in row[1:5]), row[5]]
        for row in rows_of("tencent_raw_day_AAPL_2020.json")
    ]
    found = await recent.splits(AAPL, date(2020, 8, 15), date(2020, 11, 1))
    assert [(split.ex_date, split.value) for split in found] == [(date(2020, 8, 31), 4.0)]
    assert len(vendor.params()) == 2


async def test_dividends_are_as_paid() -> None:
    vendor = Vendor()
    vendor.rows["raw", "usAAPL.OQ", "day"] = rows_of("tencent_raw_day_AAPL_2020.json")
    provider = make(vendor)
    # Research section 5.3: 0.82 USD were paid before the 4-for-1 split, 0.205 on today's shares.
    assert await provider.dividends(AAPL, date(2020, 8, 1), date(2020, 9, 30)) == [
        ActionData("AAPL", date(2020, 8, 7), "dividend", 0.82, "tencent")
    ]
    with pytest.raises(NoDataError):
        await provider.dividends(GE, date(2020, 8, 1), date(2020, 9, 30))
    with pytest.raises(NoDataError):
        await provider.splits(GE, date(1980, 1, 1), date(2026, 12, 22))
