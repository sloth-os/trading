"""Live smoke tests of the market data adapters against the real public sources.

Skipped unless ``SQ_LIVE_TESTS=1``. Each test talks to one source through the real paced fetcher, with
a budget of one request every four seconds per host, and sends only a handful of requests. A source
that cannot be reached from the machine (timeout, block, rate limit) skips its test with the reason;
an answer that no longer parses fails it.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import date, timedelta

import pytest

from app.core.clock import utcnow
from app.core.config import Settings
from app.marketdata.http import HttpFetcher
from app.marketdata.pacing import GroupLimits, Pacer
from app.marketdata.providers import coinbase, nasdaq, tencent, treasury
from app.marketdata.providers.base import BlockedError, RateLimitedError, UnavailableError
from app.marketdata.types import CALENDAR_24X7, InstrumentRef

pytestmark = pytest.mark.skipif(os.environ.get("SQ_LIVE_TESTS") != "1", reason="live tests need SQ_LIVE_TESTS=1")

_GENTLE = GroupLimits(rate=1 / 4, burst=1, concurrency=1, connect_timeout=5.0, read_timeout=15.0)
_UNREACHABLE = (UnavailableError, BlockedError, RateLimitedError)

AAPL = InstrumentRef(id=1, symbol="AAPL", asset_class="equity")
MSFT = InstrumentRef(id=2, symbol="MSFT", asset_class="equity")
SPY = InstrumentRef(id=3, symbol="SPY", asset_class="etf")
IXIC = InstrumentRef(id=4, symbol="^IXIC", asset_class="index")
BTC = InstrumentRef(id=5, symbol="BTC-USD", asset_class="crypto", calendar=CALENDAR_24X7)
ETH = InstrumentRef(id=6, symbol="ETH-USD", asset_class="crypto", calendar=CALENDAR_24X7)


@pytest.fixture
async def fetcher() -> AsyncIterator[HttpFetcher]:
    settings = Settings()
    hosts = (*nasdaq.NasdaqProvider.host_groups, *tencent.TencentProvider.host_groups, coinbase.GROUP, treasury.GROUP)
    live = HttpFetcher(settings, Pacer(dict.fromkeys(hosts, _GENTLE), default_limits=_GENTLE))
    try:
        yield live
    finally:
        await live.aclose()


async def test_nasdaq_quotes_and_daily_bars(fetcher: HttpFetcher) -> None:
    provider = nasdaq.create(Settings(), fetcher)
    assert provider is not None
    today = utcnow().date()
    try:
        quotes = await provider.quotes([AAPL, MSFT, SPY, IXIC])
        bars = await provider.daily_bars(AAPL, today - timedelta(days=14), today)
    except _UNREACHABLE as exc:
        pytest.skip(f"api.nasdaq.com is not reachable from this machine: {type(exc).__name__}: {exc}")
    assert {"AAPL", "MSFT", "SPY"} <= set(quotes)
    assert all(quote.price > 0 and quote.source == "nasdaq" for quote in quotes.values())
    assert 3 <= len(bars) <= 11
    assert bool((bars.high >= bars.low).all()) and bool((bars.close > 0).all())


async def test_tencent_quotes_bars_splits_and_search(fetcher: HttpFetcher) -> None:
    provider = tencent.create(Settings(), fetcher)
    today = utcnow().date()
    try:
        quotes = await provider.quotes([AAPL, MSFT, SPY])
        bars = await provider.daily_bars(AAPL, today - timedelta(days=14), today)
        splits = await provider.splits(AAPL, date(1980, 1, 1), today)
        dividends = await provider.dividends(AAPL, date(2020, 7, 20), date(2020, 11, 30))
        hits = await provider.search("apple")
    except _UNREACHABLE as exc:
        pytest.skip(f"Tencent is not reachable from this machine: {type(exc).__name__}: {exc}")
    assert set(quotes) == {"AAPL", "MSFT", "SPY"}
    assert all(quote.price > 0 and quote.source == "tencent" for quote in quotes.values())
    assert 3 <= len(bars) <= 11
    assert {(split.ex_date, split.value) for split in splits} >= {(date(2014, 6, 9), 7.0), (date(2020, 8, 31), 4.0)}
    assert [(item.ex_date, item.value) for item in dividends] == [(date(2020, 8, 7), 0.82), (date(2020, 11, 6), 0.205)]
    assert "AAPL" in {hit.symbol for hit in hits}


async def test_coinbase_quotes_daily_bars_and_lookup(fetcher: HttpFetcher) -> None:
    provider = coinbase.create(Settings(), fetcher)
    assert provider is not None
    today = utcnow().date()
    try:
        quotes = await provider.quotes([BTC, ETH])
        bars = await provider.daily_bars(BTC, today - timedelta(days=7), today)
        hit = await provider.lookup("BTC-USD")
    except _UNREACHABLE as exc:
        pytest.skip(f"api.exchange.coinbase.com is not reachable from this machine: {type(exc).__name__}: {exc}")
    assert set(quotes) == {"BTC-USD", "ETH-USD"}
    assert all(quote.price > 0 and quote.bid and quote.ask for quote in quotes.values())
    assert len(bars) == 7 and bars.last_date == today - timedelta(days=1)
    assert hit is not None and hit.asset_class == "crypto"


async def test_treasury_bill_rates(fetcher: HttpFetcher) -> None:
    provider = treasury.create(Settings(), fetcher)
    assert provider is not None
    today = utcnow().date()
    start = max(today - timedelta(days=21), today.replace(month=1, day=1))  # one yearly file is enough
    try:
        rates = await provider.rates(start, today)
    except _UNREACHABLE as exc:
        pytest.skip(f"home.treasury.gov is not reachable from this machine: {type(exc).__name__}: {exc}")
    assert rates, "no bill rates published in the last three weeks"
    assert all(start <= day <= today and 0.0 <= rate < 0.2 for day, rate in rates)
