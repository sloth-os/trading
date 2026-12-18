from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.core.config import Settings
from app.marketdata.providers import coinbase, treasury
from app.marketdata.providers.base import (
    Capability,
    MarketDataProvider,
    NoDataError,
    NotSupportedError,
    SchemaChangedError,
    SymbolNotSupportedError,
    UnavailableError,
)
from app.marketdata.providers.coinbase import CoinbaseProvider, parse_candles
from app.marketdata.providers.treasury import TreasuryProvider, parse_bill_rates, rates_url

from .helpers import AAPL, BTC, BTC_USDT, NOW, FakeFetcher, clock, fixture_json, fixture_text, sequence

ETH = BTC.__class__(id=30, symbol="ETH-USD", asset_class="crypto", calendar="24x7")
MISSING = NoDataError("api.exchange.coinbase.com/products/X: HTTP 404")


def make_coinbase(fetcher: FakeFetcher, now: datetime = NOW) -> CoinbaseProvider:
    return CoinbaseProvider(fetcher, clock=lambda: now)


def test_coinbase_create_and_symbol_mapping() -> None:
    provider = coinbase.create(Settings(), FakeFetcher())
    assert isinstance(provider, MarketDataProvider)
    assert provider is not None
    assert provider.capabilities == {Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP}
    assert provider.asset_classes == {"crypto"} and provider.delayed is False
    assert provider.provider_symbol(BTC) == "BTC-USD"
    assert provider.provider_symbol(BTC_USDT) is None  # USD pairs only
    assert provider.provider_symbol(AAPL) is None


async def test_coinbase_quotes() -> None:
    fetcher = FakeFetcher().on("/products/BTC-USD/ticker", "coinbase_ticker_BTC-USD.json")
    quotes = await make_coinbase(fetcher).quotes([BTC, AAPL])

    call = fetcher.calls[0]
    assert call.url == "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
    assert (call.group, call.priority) == ("api.exchange.coinbase.com", "polling")
    quote = quotes["BTC-USD"]
    assert set(quotes) == {"BTC-USD"}
    assert (quote.price, quote.bid, quote.ask) == (48_098.99, 48_098.98, 48_098.99)
    assert quote.ts == datetime(2026, 12, 10, 13, 45, 58, 575720, tzinfo=UTC)
    assert quote.volume == pytest.approx(24_953.65527042)
    assert (quote.market_state, quote.source, quote.delayed) == ("regular", "coinbase", False)
    assert (quote.open, quote.high, quote.low, quote.prev_close) == (None,) * 4


async def test_coinbase_quotes_unknown_product_and_bad_payloads() -> None:
    with pytest.raises(SymbolNotSupportedError):
        await make_coinbase(FakeFetcher().on("/ticker", MISSING)).quotes([BTC])

    # In a batch the unknown product is left out and the others are still served.
    batch = FakeFetcher().on("/products/ETH-USD/ticker", MISSING).on("/ticker", "coinbase_ticker_BTC-USD.json")
    assert set(await make_coinbase(batch).quotes([ETH, BTC])) == {"BTC-USD"}

    with pytest.raises(SchemaChangedError):
        await make_coinbase(FakeFetcher().on("/ticker", {"message": "NotFound"})).quotes([BTC])
    stale = dict(fixture_json("coinbase_ticker_BTC-USD.json"), price="0")
    assert await make_coinbase(FakeFetcher().on("/ticker", stale)).quotes([BTC]) == {}
    with pytest.raises(UnavailableError):
        await make_coinbase(FakeFetcher().on("/ticker", UnavailableError("timed out"))).quotes([ETH, BTC])


async def test_coinbase_daily_candles_map_the_vendor_column_order() -> None:
    fetcher = FakeFetcher().on("/products/BTC-USD/candles", "coinbase_candles_BTC-USD_1d_2015.json")
    bars = await make_coinbase(fetcher).daily_bars(BTC, date(2015, 7, 20), date(2015, 8, 10))

    assert fetcher.calls[0].params == {
        "granularity": 86_400, "start": "2015-07-20T00:00:00Z", "end": "2015-08-10T00:00:00Z",
    }  # fmt: skip
    assert len(fetcher.calls) == 1
    assert (bars.first_date, bars.last_date, len(bars)) == (date(2015, 7, 20), date(2015, 8, 10), 7)
    # Vendor row: [time, low, high, open, close, volume]
    assert (bars.open[-1], bars.high[-1], bars.low[-1], bars.close[-1]) == (267.6, 268.89, 263.17, 265.15)
    assert bars.volume[-1] == pytest.approx(5478.58214893)
    assert bars.source == "coinbase" and bars.symbol == "BTC-USD"


async def test_coinbase_daily_candles_page_backwards_and_skip_the_running_day() -> None:
    def candle(day: date) -> list[float]:
        return [int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()), 9.0, 11.0, 10.0, 10.5, 3.0]

    newest = [candle(date(2026, 12, 10)), candle(date(2026, 12, 9)), candle(date(2026, 2, 13))]
    older = [candle(date(2026, 2, 12)), candle(date(2025, 6, 1))]
    fetcher = FakeFetcher().on("/candles", sequence(newest, older, []))
    bars = await make_coinbase(fetcher).daily_bars(BTC, date(2020, 1, 1), date(2026, 12, 31))

    windows = [(call.params["start"], call.params["end"]) for call in fetcher.calls]
    assert windows == [
        ("2026-02-13T00:00:00Z", "2026-12-09T00:00:00Z"),  # 300 days ending yesterday
        ("2025-04-19T00:00:00Z", "2026-02-12T00:00:00Z"),
        ("2024-06-23T00:00:00Z", "2025-04-18T00:00:00Z"),  # empty: history starts here, paging stops
    ]
    assert [d.isoformat() for d in map(lambda ts: datetime.fromtimestamp(int(ts), tz=UTC).date(), bars.ts)] == [
        "2025-06-01", "2026-02-12", "2026-02-13", "2026-12-09",
    ]  # fmt: skip


async def test_coinbase_candle_errors() -> None:
    assert parse_candles([[1439164800, 263.17, 268.89, 267.6, 265.15, 5478.5], [1, 2], "x", [None] * 6]) == [
        (1439164800, 267.6, 268.89, 263.17, 265.15, 5478.5)
    ]
    with pytest.raises(SchemaChangedError):
        parse_candles({"message": "NotFound"})
    with pytest.raises(SchemaChangedError):
        parse_candles([["a", "b"], [1, 2, 3]])
    with pytest.raises(NoDataError):
        await make_coinbase(FakeFetcher().on("/candles", [])).daily_bars(BTC, date(2010, 1, 1), date(2010, 3, 1))
    with pytest.raises(SymbolNotSupportedError):
        await make_coinbase(FakeFetcher()).daily_bars(AAPL, date(2026, 1, 1), date(2026, 3, 1))
    with pytest.raises(NotSupportedError):
        await make_coinbase(FakeFetcher()).intraday_bars(BTC)


async def test_coinbase_lookup() -> None:
    fetcher = FakeFetcher().on("/products/BTC-USD", "coinbase_product_BTC-USD.json")
    hit = await make_coinbase(fetcher).lookup("BTC-USD")
    assert hit is not None
    assert (hit.symbol, hit.name, hit.exchange, hit.asset_class, hit.currency) == (
        "BTC-USD", "BTC / US Dollar", "COINBASE", "crypto", "USD",
    )  # fmt: skip

    delisted = dict(fixture_json("coinbase_product_BTC-USD.json"), status="delisted")
    assert await make_coinbase(FakeFetcher().on("/products/BTC-USD", delisted)).lookup("BTC-USD") is None
    assert await make_coinbase(FakeFetcher().on("/products/", MISSING)).lookup("NOPE-USD") is None
    with pytest.raises(SchemaChangedError):
        await make_coinbase(FakeFetcher().on("/products/", [])).lookup("BTC-USD")
    idle = FakeFetcher()
    assert await make_coinbase(idle).lookup("AAPL") is None
    assert await make_coinbase(idle).lookup("BTC-USDT") is None
    assert idle.calls == []


def test_treasury_parses_by_header_name() -> None:
    rates = parse_bill_rates(fixture_text("treasury_bill_rates_sample.csv"))
    assert rates[0] == (date(2026, 12, 3), 0.0432)  # oldest first
    assert rates[-1] == (date(2026, 12, 9), 0.0437)  # 13 WEEKS COUPON EQUIVALENT 4.37 %
    assert len(rates) == 5

    reordered = 'Date,"13 WEEKS COUPON EQUIVALENT","4 WEEKS BANK DISCOUNT"\n12/09/2026,4.37,4.10\n'
    assert parse_bill_rates(reordered) == [(date(2026, 12, 9), 0.0437)]


def test_treasury_skips_malformed_rows_and_detects_schema_change() -> None:
    text = (
        'Date,"13 WEEKS BANK DISCOUNT","13 WEEKS COUPON EQUIVALENT"\n'
        "12/09/2026,4.26,4.37\n"
        "12/08/2026,4.26,\n"  # the tenor has no value that day
        "not a date,4.26,4.37\n"
        "12/07/2026,4.26,N/A\n"
        "12/04/2026,4.26,437\n"  # implausible
        "12/03/2026\n"
        "\n"
        "12/02/2026,4.20,4.31\n"
    )
    assert parse_bill_rates(text) == [(date(2026, 12, 2), 0.0431), (date(2026, 12, 9), 0.0437)]

    with pytest.raises(SchemaChangedError):
        parse_bill_rates('Date,"3 Mo","6 Mo"\n12/09/2026,4.3,4.4\n')
    with pytest.raises(SchemaChangedError):
        parse_bill_rates("<html><body>Access denied</body></html>")
    with pytest.raises(SchemaChangedError):
        parse_bill_rates('Date,"13 WEEKS COUPON EQUIVALENT"\nfoo,bar\n')
    with pytest.raises(NoDataError):
        parse_bill_rates("")
    assert parse_bill_rates('Date,"13 WEEKS COUPON EQUIVALENT"\n') == []


async def test_treasury_rates_requests_one_file_per_year() -> None:
    provider = treasury.create(Settings(), FakeFetcher())
    assert isinstance(provider, MarketDataProvider)
    assert provider is not None and provider.capabilities == {Capability.RATES}
    assert provider.provider_symbol(AAPL) is None

    fetcher = FakeFetcher().on("daily-treasury-rates.csv/2026/", "treasury_bill_rates_sample.csv")
    rates = await TreasuryProvider(fetcher, clock=clock).rates(date(2026, 12, 4), date(2026, 12, 31))
    assert rates == [(date(2026, 12, 4), 0.0433), (date(2026, 12, 7), 0.0437), (date(2026, 12, 8), 0.0437),
                     (date(2026, 12, 9), 0.0437)]  # fmt: skip
    call = fetcher.calls[0]
    assert call.url == rates_url(2026) and call.url.endswith(
        "/2026/all?type=daily_treasury_bill_rates&field_tdr_date_value=2026&page&_format=csv"
    )
    assert (call.group, call.priority, call.params) == ("home.treasury.gov", "backfill", {})

    # Nothing published in the window is an empty answer, not an error; a window in the future is not fetched.
    assert await TreasuryProvider(fetcher, clock=clock).rates(date(2026, 12, 10), date(2026, 12, 10)) == []
    idle = FakeFetcher()
    assert await TreasuryProvider(idle, clock=clock).rates(date(2027, 1, 1), date(2027, 2, 1)) == []
    assert idle.calls == []


async def test_treasury_rates_long_ranges_use_the_complete_history() -> None:
    two_years = (
        FakeFetcher()
        .on("csv/2025/", 'Date,"13 WEEKS COUPON EQUIVALENT"\n12/31/2025,4.50\n')
        .on("csv/2026/", "treasury_bill_rates_sample.csv")
    )
    rates = await TreasuryProvider(two_years, clock=clock).rates(date(2025, 12, 1), date(2026, 12, 10))
    assert len(two_years.calls) == 2 and rates[0] == (date(2025, 12, 31), 0.045) and len(rates) == 6

    history = FakeFetcher().on("csv/all/all", "treasury_bill_rates_sample.csv")
    rates = await TreasuryProvider(history, clock=clock).rates(date(2006, 12, 1), date(2026, 12, 10))
    assert [call.url for call in history.calls] == [rates_url(None)]
    assert "field_tdr_date_value=all" in history.calls[0].url and len(rates) == 5

    with pytest.raises(NotSupportedError):
        await TreasuryProvider(history, clock=clock).quotes([AAPL])
