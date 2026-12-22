from __future__ import annotations

import copy
from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.core.config import Settings
from app.marketdata.providers import nasdaq
from app.marketdata.providers.base import (
    PRIORITY_BACKFILL,
    Capability,
    MarketDataProvider,
    NoDataError,
    NotSupportedError,
    RateLimitedError,
    SchemaChangedError,
    SymbolNotSupportedError,
)
from app.marketdata.providers.nasdaq import NasdaqProvider, parse_split_ratio, unwrap
from app.marketdata.types import epoch_to_date

from .helpers import (
    AAPL,
    BRK_B,
    BTC,
    IBM,
    IXIC,
    KO,
    MSFT,
    NOW,
    SPX,
    SPY,
    SYNTHETIC,
    FakeFetcher,
    envelope,
    fixture_json,
    sequence,
)

UNKNOWN = "nasdaq_error_symbol_not_exists.json"
VENDOR_ERROR = "nasdaq_error_vendor_chart_BRK.B.json"


def make(fetcher: FakeFetcher, now: datetime = NOW) -> NasdaqProvider:
    return NasdaqProvider(fetcher, clock=lambda: now)


def test_create_needs_a_user_agent_and_satisfies_the_protocol() -> None:
    provider = nasdaq.create(Settings(), FakeFetcher())
    assert isinstance(provider, MarketDataProvider)
    assert provider is not None and Capability.QUOTES in provider.capabilities
    assert nasdaq.create(Settings(http_user_agent=" "), FakeFetcher()) is None


def test_symbol_mapping() -> None:
    provider = make(FakeFetcher())
    assert provider.provider_symbol(AAPL) == "AAPL"
    assert provider.provider_symbol(BRK_B) == "BRK.B"
    assert provider.provider_symbol(SPY) == "SPY"
    assert provider.provider_symbol(IXIC) == "COMP"
    assert provider.provider_symbol(SPX) is None  # not a Nasdaq index
    assert provider.provider_symbol(BTC) is None
    assert provider.provider_symbol(SYNTHETIC) is None
    assert nasdaq.to_canonical_symbol("brk/b", "equity") == "BRK.B"
    assert nasdaq.to_canonical_symbol("COMP", "index") == "^IXIC"
    assert nasdaq.to_canonical_symbol("ABR$D", "equity") is None


def test_envelope_classification() -> None:
    assert unwrap(envelope({"a": 1}), what="t") == {"a": 1}
    with pytest.raises(SymbolNotSupportedError):
        unwrap(fixture_json(UNKNOWN), what="t")
    with pytest.raises(NoDataError, match="2001"):
        unwrap(fixture_json(VENDOR_ERROR), what="t")
    with pytest.raises(NoDataError):
        unwrap(envelope(None), what="t")
    assert unwrap(envelope(None), what="t", allow_empty=True) is None
    for broken in ([], "<html>", {"data": {}}, {"data": {}, "status": "ok"}, {"status": {"rCode": 200}}):
        with pytest.raises(SchemaChangedError):
            unwrap(broken, what="t")


async def test_quotes_batch_regular_session() -> None:
    fetcher = FakeFetcher().on("/quote/watchlist", "nasdaq_watchlist_regular.json")
    quotes = await make(fetcher).quotes([AAPL, MSFT, SPY, IXIC, SPX, BTC])

    call = fetcher.calls[0]
    assert call.url == (
        "https://api.nasdaq.com/api/quote/watchlist"
        "?symbol=aapl%7cstocks&symbol=msft%7cstocks&symbol=spy%7cetf&symbol=comp%7cindex"
    )
    assert (call.group, call.priority) == ("api.nasdaq.com", "polling")
    assert "User-Agent" not in call.headers  # the fetcher owns the User-Agent

    assert set(quotes) == {"AAPL", "MSFT", "SPY", "^IXIC"}
    aapl = quotes["AAPL"]
    assert aapl.price == 349.28
    assert aapl.prev_close == 352.27
    assert aapl.ts == datetime(2026, 12, 10, 14, 31, tzinfo=UTC)
    assert aapl.observed_at == NOW
    assert (aapl.volume, aapl.market_state, aapl.source, aapl.delayed) == (1_359_170.0, "regular", "nasdaq", True)
    assert (aapl.bid, aapl.ask, aapl.open, aapl.high, aapl.low) == (None,) * 5  # not provided or unreliable
    index = quotes["^IXIC"]
    assert index.price == 24_063.38 and index.volume is None
    assert index.ts == datetime(2026, 12, 9, 22, 16, tzinfo=UTC)


async def test_quotes_pre_market_derive_the_previous_close_from_the_change() -> None:
    fetcher = FakeFetcher().on("/quote/watchlist", "nasdaq_watchlist.json")
    now = datetime(2026, 12, 10, 13, 41, tzinfo=UTC)
    quotes = await make(fetcher, now).quotes([AAPL, SPY, IXIC])

    assert quotes["AAPL"].market_state == "pre"
    # The vendor's own previousClosePrice (354.05) is one session behind; price - netChange is right.
    assert quotes["AAPL"].prev_close == 352.27
    assert quotes["SPY"].price == 718.9918 and quotes["SPY"].prev_close == 724.75
    # The index row carries only a date: its time is never in the future.
    assert quotes["^IXIC"].ts <= now and quotes["^IXIC"].ts.date() == date(2026, 12, 9)


async def test_quotes_skip_malformed_rows_and_detect_schema_change() -> None:
    rows = copy.deepcopy(fixture_json("nasdaq_watchlist_regular.json")["data"])
    rows[0]["lastSalePrice"] = "N/A"  # AAPL without a price
    rows[1]["lastTradeTimestamp"] = "soon"
    rows[1]["lastTradeTimestampDateTime"] = None  # MSFT without a readable time
    rows[2]["lastTradeTimestamp"] = "Dec 11, 2026 9:31 AM ET"  # SPY from the future
    rows.append("garbage")
    quotes = await make(FakeFetcher().on("/quote/watchlist", envelope(rows))).quotes([AAPL, MSFT, SPY, IXIC])
    assert set(quotes) == {"^IXIC"}

    with pytest.raises(SchemaChangedError):
        await make(FakeFetcher().on("/quote/watchlist", envelope([{"ticker": "AAPL"}]))).quotes([AAPL])
    with pytest.raises(SchemaChangedError):
        await make(FakeFetcher().on("/quote/watchlist", envelope({"rows": []}))).quotes([AAPL])


async def test_quotes_unknown_symbol_and_unmappable_batch() -> None:
    with pytest.raises(SymbolNotSupportedError):
        await make(FakeFetcher().on("/quote/watchlist", UNKNOWN)).quotes([AAPL])
    with pytest.raises(NoDataError):
        await make(FakeFetcher().on("/quote/watchlist", UNKNOWN)).quotes([AAPL, MSFT])
    idle = FakeFetcher()
    assert await make(idle).quotes([BTC, SPX]) == {}
    assert idle.calls == []


async def test_daily_bars_from_the_chart_are_split_adjusted() -> None:
    fetcher = FakeFetcher().on("/quote/AAPL/chart", "nasdaq_chart_AAPL_daily_split2020.json")
    bars = await make(fetcher).daily_bars(AAPL, date(2020, 8, 24), date(2020, 9, 3), priority=PRIORITY_BACKFILL)

    call = fetcher.calls[0]
    assert call.params == {"assetclass": "stocks", "fromdate": "2020-08-24", "todate": "2020-09-03"}
    assert call.priority == PRIORITY_BACKFILL
    assert bars.symbol == "AAPL" and bars.source == "nasdaq" and bars.timeframe == "1d"
    assert bars.first_date == date(2020, 8, 24)
    at = bars.index_at_or_before(date(2020, 8, 28))  # the last session before the 4-for-1 split
    assert epoch_to_date(int(bars.ts[at])) == date(2020, 8, 28)
    assert (bars.open[at], bars.high[at], bars.low[at], bars.close[at]) == (126.0125, 126.4425, 124.5775, 124.8075)
    assert bars.volume[at] == 187_629_920.0
    assert all(int(ts) % 86_400 == 0 for ts in bars.ts)

    # The caller's window is enforced even when the vendor returns more.
    narrow = await make(fetcher).daily_bars(AAPL, date(2020, 8, 26), date(2020, 8, 27))
    assert (narrow.first_date, narrow.last_date) == (date(2020, 8, 26), date(2020, 8, 27))


async def test_daily_bars_substitute_missing_prices_and_round_float_noise() -> None:
    fetcher = FakeFetcher().on("/quote/IBM/chart", "nasdaq_chart_IBM_daily_1990.json")
    bars = await make(fetcher).daily_bars(IBM, date(1990, 1, 1), date(2026, 12, 9))
    assert bars.first_date == date(1990, 1, 2)
    assert bars.close[0] == 23.713717
    assert bars.open[0] == bars.close[0]  # the vendor's open "0" means missing
    assert bars.high[0] == 23.743964 and bars.low[0] == 22.866798


async def test_daily_bars_of_an_index_carry_the_close_only() -> None:
    fetcher = FakeFetcher().on("/quote/COMP/chart", "nasdaq_chart_COMP_index_daily.json")
    bars = await make(fetcher).daily_bars(IXIC, date(2026, 12, 1), date(2026, 12, 9))
    assert fetcher.calls[0].params["assetclass"] == "index"
    assert bars.symbol == "^IXIC" and bars.last_date == date(2026, 12, 9)
    assert bars.open[-1] == bars.high[-1] == bars.low[-1] == bars.close[-1] == 24_063.38
    assert bars.volume[-1] == 0.0


async def test_daily_bars_leave_out_the_running_session() -> None:
    data = copy.deepcopy(fixture_json("nasdaq_chart_COMP_index_daily.json"))
    today = dict(data["data"]["chart"][-1], x=1796860800000)  # 2026-12-10
    data["data"]["chart"].append(today)
    during = await make(FakeFetcher().on("/chart", data)).daily_bars(IXIC, date(2026, 12, 1), date(2026, 12, 10))
    assert during.last_date == date(2026, 12, 9)
    evening = datetime(2026, 12, 10, 21, 30, tzinfo=UTC)  # 16:30 in New York
    after = await make(FakeFetcher().on("/chart", data), evening).daily_bars(
        IXIC, date(2026, 12, 1), date(2026, 12, 10)
    )
    assert after.last_date == date(2026, 12, 10)


async def test_daily_bars_fall_back_to_the_historical_table_for_class_shares() -> None:
    fetcher = (
        FakeFetcher()
        .on("/quote/BRK.B/chart", VENDOR_ERROR)
        .on("/quote/BRK.B/historical", "nasdaq_historical_AAPL.json")
    )
    bars = await make(fetcher).daily_bars(BRK_B, date(2026, 12, 3), date(2026, 12, 8))

    assert [call.url.rsplit("/", 1)[-1] for call in fetcher.calls] == ["chart", "historical"]
    assert fetcher.calls[1].params == {
        "assetclass": "stocks", "fromdate": "2026-12-03", "todate": "2026-12-10", "limit": 9999, "offset": 0,
    }  # fmt: skip
    assert (bars.first_date, bars.last_date, len(bars)) == (date(2026, 12, 3), date(2026, 12, 8), 4)
    assert bars.close[-1] == 354.05 and bars.volume[-1] == 38_083_150.0
    assert bars.high[1] == 350.9199

    # Ordinary tickers do not fall back: the vendor error is the answer.
    plain = FakeFetcher().on("/quote/AAPL/chart", VENDOR_ERROR)
    with pytest.raises(NoDataError):
        await make(plain).daily_bars(AAPL, date(2026, 12, 3), date(2026, 12, 8))
    assert len(plain.calls) == 1


async def test_daily_bars_error_cases() -> None:
    with pytest.raises(SymbolNotSupportedError):
        await make(FakeFetcher().on("/chart", UNKNOWN)).daily_bars(AAPL, date(2026, 1, 1), date(2026, 12, 1))
    with pytest.raises(SymbolNotSupportedError):
        await make(FakeFetcher()).daily_bars(SPX, date(2026, 1, 1), date(2026, 12, 1))
    with pytest.raises(NoDataError):
        await make(FakeFetcher().on("/chart", envelope({"chart": None}))).daily_bars(
            AAPL, date(2026, 1, 1), date(2026, 12, 1)
        )
    with pytest.raises(SchemaChangedError):
        await make(FakeFetcher().on("/chart", envelope({"chart": [{"t": 1, "c": 2}]}))).daily_bars(
            AAPL, date(2026, 1, 1), date(2026, 12, 1)
        )
    with pytest.raises(SchemaChangedError):
        await make(FakeFetcher().on("/chart", envelope([1, 2]))).daily_bars(AAPL, date(2026, 1, 1), date(2026, 12, 1))
    empty_table = (
        FakeFetcher().on("/chart", VENDOR_ERROR).on("/historical", "nasdaq_historical_AAPL_past_window_empty.json")
    )
    with pytest.raises(NoDataError):
        await make(empty_table).daily_bars(BRK_B, date(2020, 8, 24), date(2020, 9, 3))


async def test_intraday_line_decodes_new_york_wall_clock_time() -> None:
    fetcher = FakeFetcher().on("/quote/AAPL/chart", "nasdaq_chart_AAPL_intraday_regular.json")
    bars = await make(fetcher).intraday_bars(AAPL)

    assert fetcher.calls[0].params == {"assetclass": "stocks"}
    assert bars.timeframe == "1m" and len(bars) == 8
    assert int(bars.ts[0]) == int(datetime(2026, 12, 10, 2, 0, tzinfo=UTC).timestamp())  # 9:00 PM ET
    assert int(bars.ts[-1]) == int(datetime(2026, 12, 10, 14, 30, tzinfo=UTC).timestamp())  # 9:30 AM ET
    assert bars.open[-1] == bars.high[-1] == bars.low[-1] == bars.close[-1] == 347.65
    assert bars.volume.sum() == 0.0

    assert len(await make(fetcher).intraday_bars(AAPL, date(2026, 12, 10))) == 8
    with pytest.raises(NoDataError):
        await make(fetcher).intraday_bars(AAPL, date(2026, 12, 8))


async def test_search_keeps_stocks_and_funds_only() -> None:
    fetcher = FakeFetcher().on("/autocomplete/slookup/10", "nasdaq_autocomplete_appl.json")
    hits = await make(fetcher).search("  appl ", limit=5)

    assert fetcher.calls[0].params == {"search": "appl"}
    assert [hit.symbol for hit in hits] == ["AADX", "AAOI", "AAPL"]  # mutual funds are left out
    apple = hits[2]
    assert (apple.name, apple.exchange, apple.asset_class) == ("Apple Inc. Common Stock", "NASDAQ-GS", "equity")
    assert len(await make(fetcher).search("appl", limit=2)) == 2

    assert await make(FakeFetcher().on("/autocomplete", envelope(None))).search("zzzz") == []
    idle = FakeFetcher()
    assert await make(idle).search("   ") == []
    assert idle.calls == []


async def test_lookup_exact_symbol() -> None:
    fetcher = FakeFetcher().on("/autocomplete", "nasdaq_autocomplete_appl.json")
    hit = await make(fetcher).lookup("AAPL")
    assert hit is not None and (hit.symbol, hit.asset_class) == ("AAPL", "equity")
    assert len(fetcher.calls) == 1

    # Not among the suggestions: the info endpoint answers.
    fallback = (
        FakeFetcher().on("/autocomplete", envelope([])).on("/quote/AAPL/info", "nasdaq_quote_info_AAPL_regular.json")
    )
    hit = await make(fallback).lookup("AAPL")
    assert hit is not None and (hit.name, hit.exchange) == ("Apple Inc. Common Stock", "NASDAQ-GS")
    assert fallback.calls[1].params == {"assetclass": "stocks"}

    unknown = FakeFetcher().on("/autocomplete", envelope([])).on("/info", UNKNOWN)
    assert await make(unknown).lookup("ZZZZQ") is None

    idle = FakeFetcher()
    assert await make(idle).lookup("BTC-USD") is None
    assert await make(idle).lookup("^SPX") is None
    assert idle.calls == []


async def test_dividends_are_cash_amounts_in_the_requested_window() -> None:
    fetcher = FakeFetcher().on("/quote/AAPL/dividends", "nasdaq_dividends_AAPL.json")
    actions = await make(fetcher).dividends(AAPL, date(2026, 1, 1), date(2026, 12, 31))

    assert fetcher.calls[0].params == {"assetclass": "stocks", "limit": 9999}
    assert [(a.ex_date, a.value) for a in actions] == [
        (date(2026, 2, 9), 0.26),
        (date(2026, 5, 11), 0.27),
        (date(2026, 8, 10), 0.27),
        (date(2026, 11, 12), 0.27),
    ]
    assert {(a.symbol, a.kind, a.source) for a in actions} == {("AAPL", "dividend", "nasdaq")}

    # The vendor keeps no history for securities listed elsewhere: that is "no data", not "no dividends".
    with pytest.raises(NoDataError):
        await make(FakeFetcher().on("/dividends", "nasdaq_dividends_KO_not_available.json")).dividends(
            KO, date(2026, 1, 1), date(2026, 12, 31)
        )
    with pytest.raises(SymbolNotSupportedError):
        await make(FakeFetcher()).dividends(IXIC, date(2026, 1, 1), date(2026, 12, 31))


async def test_dividends_skip_malformed_rows() -> None:
    rows: list[Any] = [
        {"exOrEffDate": "11/12/2026", "type": "Cash", "amount": "$0.27"},
        {"exOrEffDate": "N/A", "type": "Cash", "amount": "$0.27"},
        {"exOrEffDate": "08/10/2026", "type": "Cash", "amount": "--"},
        {"exOrEffDate": "05/11/2026", "type": "Stock", "amount": "$5.00"},
        None,
    ]
    fetcher = FakeFetcher().on("/dividends", envelope({"dividends": {"rows": rows}}))
    actions = await make(fetcher).dividends(AAPL, date(2026, 1, 1), date(2026, 12, 31))
    assert [(a.ex_date, a.value) for a in actions] == [(date(2026, 11, 12), 0.27)]

    with pytest.raises(SchemaChangedError):
        await make(FakeFetcher().on("/dividends", envelope({"dividends": {"rows": [{"date": "x"}]}}))).dividends(
            AAPL, date(2026, 1, 1), date(2026, 12, 31)
        )


async def test_splits_calendar() -> None:
    fetcher = FakeFetcher().on("/calendar/splits", "nasdaq_calendar_splits.json")
    gltr = AAPL.__class__(id=20, symbol="GLTR", asset_class="etf")
    igc = AAPL.__class__(id=21, symbol="IGC", asset_class="equity")

    forward = await make(fetcher).splits(gltr, date(2026, 1, 1), date(2027, 1, 31))
    assert fetcher.calls[0].params == {"date": "2026-01-01"}
    assert [(a.symbol, a.ex_date, a.kind, a.value, a.source) for a in forward] == [
        ("GLTR", date(2026, 12, 21), "split", 10.0, "nasdaq")
    ]
    reverse = await make(fetcher).splits(igc, date(2026, 1, 1), date(2027, 1, 31))
    assert [(a.ex_date, a.value) for a in reverse] == [(date(2026, 12, 15), 0.1)]
    assert await make(fetcher).splits(AAPL, date(2026, 1, 1), date(2027, 1, 31)) == []
    assert await make(fetcher).splits(gltr, date(2026, 1, 1), date(2026, 12, 20)) == []
    assert (
        await make(FakeFetcher().on("/calendar/splits", envelope({"rows": None}))).splits(
            AAPL, date(2026, 1, 1), date(2027, 1, 31)
        )
        == []
    )

    assert parse_split_ratio("1:40") == 0.025
    assert parse_split_ratio("3 : 2") == 1.5
    for bad in ("1 : 1", "0 : 5", "ten for one", "", None):
        assert parse_split_ratio(bad) is None


async def test_profile() -> None:
    fetcher = FakeFetcher().on("/company/AAPL/company-profile", "nasdaq_company_profile_AAPL.json")
    profile = await make(fetcher).profile(AAPL)
    assert profile["symbol"] == "AAPL" and profile["name"] == "Apple Inc."
    assert (profile["sector"], profile["industry"], profile["region"]) == (
        "Technology", "Computer Manufacturing", "North America",
    )  # fmt: skip
    assert profile["description"].startswith("Apple revolutionized personal technology")
    assert profile["website"] == "https://www.apple.com"

    hostile = envelope(
        {
            "CompanyName": {"value": "<script>x</script>Acme\u202e"},
            "CompanyUrl": {"value": "javascript:alert(1)"},
            "CompanyDescription": {"value": None},
        }
    )
    assert await make(FakeFetcher().on("/company-profile", hostile)).profile(AAPL) == {
        "symbol": "AAPL",
        "name": "x Acme",
        "source": "nasdaq",
    }
    with pytest.raises(NoDataError):
        await make(FakeFetcher().on("/company-profile", envelope({"Symbol": {"value": "AAPL"}}))).profile(AAPL)


async def test_financials() -> None:
    fetcher = FakeFetcher().on("/company/AAPL/financials", "nasdaq_financials_AAPL_annual.json")
    result = await make(fetcher).financials(AAPL)

    assert fetcher.calls[0].params == {"frequency": 1}
    assert result["periods"] == ["2026-09-26", "2025-09-27", "2024-09-28", "2023-09-30"]
    assert (result["symbol"], result["frequency"], result["currency"]) == ("AAPL", "annual", "USD")
    revenue = result["income_statement"][0]
    assert revenue == {
        "label": "Total Revenue",
        "values": [478_834_000_000.0, 416_161_000_000.0, 391_035_000_000.0, 383_285_000_000.0],
    }
    assert result["income_statement"][3] == {"label": "Operating Expenses", "values": [None] * 4, "heading": True}
    assert result["balance_sheet"][1]["values"][0] == 36_305_000_000.0
    assert result["ratios"][1]["label"] == "Current Ratio"
    assert result["ratios"][1]["values"][0] == pytest.approx(1.0231998)

    with pytest.raises(SymbolNotSupportedError):
        await make(FakeFetcher()).financials(SPY)
    with pytest.raises(NoDataError):
        await make(FakeFetcher().on("/financials", envelope({"symbol": "AAPL", "tabs": {}}))).financials(AAPL)


async def test_news() -> None:
    fetcher = FakeFetcher().on("/api/news/topic/articlebysymbol", "nasdaq_news_AAPL.json")
    items = await make(fetcher).news(AAPL, limit=5)

    call = fetcher.calls[0]
    assert call.url == "https://www.nasdaq.com/api/news/topic/articlebysymbol"
    assert call.group == "www.nasdaq.com"
    assert call.params == {"q": "aapl|stocks", "offset": 0, "limit": 5, "fallback": "true"}
    assert len(items) == 3
    first = items[0]
    assert first.uid == "nasdaq:29016821" and first.symbol == "AAPL"
    assert first.title == "Warren Buffett’s Favorite Compounders: 3 Stocks to Hold Forever"
    assert first.url == "https://www.nasdaq.com/articles/warren-buffetts-favorite-compounders-3-stocks-hold-forever"
    assert first.source == "The Motley Fool"
    assert first.published_at == datetime(2026, 12, 10, 13, 0, tzinfo=UTC)  # "2 hours ago"
    assert first.summary.startswith("Key PointsAmerican Express")
    assert all(item.published_at <= NOW for item in items)

    with pytest.raises(NotSupportedError):
        await make(fetcher).news(None)


async def test_news_rows_are_untrusted() -> None:
    rows = [
        {"title": "<img src=x onerror=alert(1)>Rate cut\u202e", "created": "Dec 8, 2026", "ago": "2 days ago",
         "url": "javascript:alert(1)", "id": 7, "publisher": "<b>Wire</b>", "related_symbols": ["aapl|stocks"]},
        {"title": "Unrelated filler", "created": "Dec 8, 2026", "ago": "2 days ago", "url": "/articles/filler",
         "id": 8, "related_symbols": ["ko|stocks"]},
        {"title": "", "created": "Dec 8, 2026", "id": 9},
        {"title": "No date", "created": "recently", "id": 10},
        {"title": "Elsewhere", "created": "Dec 9, 2026", "url": "https://evil.example/x", "id": None},
    ]  # fmt: skip
    fetcher = FakeFetcher().on("/api/news", envelope({"rows": rows}))
    items = await make(fetcher).news(AAPL)
    assert [item.title for item in items] == ["Rate cut", "Elsewhere"]
    assert items[0].url == "" and items[0].source == "Wire"
    assert items[0].published_at == datetime(2026, 12, 8, 5, 0, tzinfo=UTC)  # midnight in New York
    assert items[1].url == "" and items[1].uid.startswith("nasdaq:") and len(items[1].uid) == 31
    assert await make(FakeFetcher().on("/api/news", envelope({"rows": None}))).news(AAPL) == []


async def test_transport_errors_pass_through_unchanged() -> None:
    fetcher = FakeFetcher().on("/quote/watchlist", sequence(RateLimitedError("HTTP 429", retry_after=30.0)))
    with pytest.raises(RateLimitedError):
        await make(fetcher).quotes([AAPL])
    assert len(fetcher.calls) == 1  # the adapter does not retry
