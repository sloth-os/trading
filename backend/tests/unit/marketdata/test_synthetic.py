from __future__ import annotations

import hashlib
import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.marketdata import synthetic
from app.marketdata.calendar import get_calendar
from app.marketdata.providers.base import (
    Capability,
    MarketDataProvider,
    NotSupportedError,
    SymbolNotSupportedError,
)
from app.marketdata.symbols import is_valid_symbol
from app.marketdata.synthetic import (
    FIRST_DATE,
    LAST_DATE,
    REF_DATE,
    SYNTH_VERSION,
    SyntheticProvider,
    daily_bars,
    dividends,
    gauss_milli,
    intraday_from_daily,
    minute_bars,
    quote_at,
    u64,
    uniform_int,
    universe,
)
from app.marketdata.types import BarData, InstrumentRef, date_to_epoch

SEED = 1
XNYS = get_calendar("XNYS")
BACKEND_ROOT = Path(__file__).resolve().parents[3]

#: (seed, symbol, session) -> (open, high, low, close, volume). Any change here changes every stored
#: synthetic market: bump SYNTH_VERSION instead of editing the numbers.
GOLDEN_DAILY = [
    (1, "SYN-ALFA", date(2020, 1, 2), (85.65, 85.99, 84.13, 84.5, 38537577)),
    (1, "SYN-ALFA", date(2020, 1, 3), (84.08, 84.13, 83.53, 83.55, 27309509)),
    (1, "SYN-ALFA", date(2019, 12, 31), (85.92, 86.11, 85.55, 85.99, 11828478)),
    (1, "SYN-ALFA", date(1990, 1, 2), (14.48, 14.78, 14.23, 14.66, 83406188)),
    (1, "SYN-ALFA", date(2026, 12, 16), (82.19, 82.51, 80.99, 81.61, 35600097)),
    (1, "SYN-ALFA", date(2035, 6, 15), (1487.78, 1490.91, 1475.07, 1476.5, 30291441)),
    (1, "SYN-MKTX", date(2008, 10, 10), (96.23, 96.91, 95.66, 96.5, 9072539)),
    (1, "SYN-MKTX", date(2026, 12, 24), (269.77, 271.51, 269.33, 271.38, 10095840)),
    (1, "SYN-GRID", date(2001, 9, 17), (18.95, 19.01, 18.87, 18.97, 23093118)),
    (1, "SYN-QBIT", date(1995, 7, 3), (0.7, 0.7, 0.69, 0.69, 28094341)),
    (1, "SYN-INDX", date(2024, 2, 29), (3797.04, 3810.92, 3790.97, 3804.05, 14779118)),
    (1, "SYN-COIN", date(2020, 1, 2), (7311.09, 7401.74, 7074.09, 7200.0, 159348)),
    (1, "SYN-COIN", date(2026, 12, 19), (7023.09, 7030.23, 6823.92, 6896.78, 113669)),
    (1, "SYN-TOKN", date(1999, 12, 31), (1813.21, 1875.35, 1811.54, 1871.91, 117960)),
    (1, "AAPL", date(2020, 1, 2), (74.76, 75.22, 74.45, 75.09, 3616097)),
    (1, "AAPL", date(2026, 12, 16), (76.14, 76.31, 75.0, 75.39, 5071324)),
    (1, "BRK.B", date(2015, 8, 24), (122.12, 125.06, 121.62, 124.73, 141669168)),
    (1, "^SPX", date(2012, 11, 1), (889.5, 889.85, 884.11, 884.4, 79730155)),
    (1, "BTC-USD", date(2026, 12, 20), (16596.24, 17075.27, 16404.54, 16971.95, 116737)),
    (1, "ZZZZ", date(2024, 6, 3), (1205.78, 1210.17, 1179.01, 1181.05, 28792581)),
    (7, "SYN-ALFA", date(2026, 12, 16), (765.84, 768.21, 749.38, 752.5, 50577010)),
    ("demo", "SYN-BANK", date(2010, 5, 6), (18.53, 18.62, 18.35, 18.46, 17413311)),
    ("demo", "QQQQ", date(2022, 6, 17), (143.46, 146.96, 143.18, 145.71, 3878188)),
]

#: (seed, symbol, session, minute) -> (epoch second, open, high, low, close, volume)
GOLDEN_MINUTES = [
    (1, "SYN-ALFA", date(2026, 12, 16), 0, (1797431400, 82.19, 82.21, 82.19, 82.21, 246153)),
    (1, "SYN-ALFA", date(2026, 12, 16), 137, (1797439620, 81.3, 81.42, 81.3, 81.42, 42409)),
    (1, "SYN-ALFA", date(2026, 12, 16), 389, (1797454740, 81.62, 81.62, 81.61, 81.61, 247967)),
    (1, "SYN-MKTX", date(2026, 12, 24), 209, (1798135140, 271.51, 271.51, 271.38, 271.38, 127065)),
    (1, "SYN-COIN", date(2026, 12, 19), 1439, (1797724740, 6893.82, 6896.78, 6893.82, 6896.78, 904)),
    (1, "SYN-COIN", date(2026, 12, 19), 720, (1797681600, 7030.23, 7030.23, 7030.23, 7030.23, 22)),
    (1, "AAPL", date(2020, 1, 2), 5, (1577975700, 74.79, 74.79, 74.62, 74.62, 16961)),
    ("demo", "SYN-BANK", date(2010, 5, 6), 200, (1273164600, 18.6, 18.6, 18.6, 18.6, 17199)),
]

#: BLAKE2b digest of three years of daily bars of the whole universe under seed 1.
UNIVERSE_DIGEST = "4089654b49f9b7e7"

SAMPLE_SYMBOLS = [
    "SYN-ALFA",
    "SYN-MKTX",
    "SYN-QBIT",
    "SYN-GRID",
    "SYN-INDX",
    "SYN-COIN",
    "SYN-TOKN",
    "AAPL",
    "ZZZZ",
    "^NDX",
]


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def one_day(seed: int | str, symbol: str, day: date) -> tuple[float, float, float, float, int]:
    bars = daily_bars(seed, symbol, day, day)
    assert len(bars) == 1
    return float(bars.open[0]), float(bars.high[0]), float(bars.low[0]), float(bars.close[0]), int(bars.volume[0])


def universe_digest() -> str:
    digest = hashlib.blake2b(digest_size=8)
    for info in universe():
        bars = daily_bars(SEED, info.symbol, date(2019, 1, 1), date(2021, 12, 31))
        for column in (bars.ts, bars.open, bars.high, bars.low, bars.close, bars.volume):
            digest.update(column.tobytes())
    return digest.hexdigest()


def assert_same_bars(left: BarData, right: BarData) -> None:
    assert (left.symbol, left.timeframe, left.source) == (right.symbol, right.timeframe, right.source)
    for name in ("ts", "open", "high", "low", "close", "volume"):
        assert np.array_equal(getattr(left, name), getattr(right, name)), name


def log_returns(symbol: str, start: date = date(2006, 1, 1), end: date = date(2026, 12, 17)) -> np.ndarray:
    return np.diff(np.log(daily_bars(SEED, symbol, start, end).close))


# --------------------------------------------------------------------------- hash primitives


def test_golden_hash_vectors() -> None:
    assert u64("synth-v1", "x", 1) == 15120648244417037020
    assert gauss_milli("synth-v1", "MKT", 5) == 1606
    assert SYNTH_VERSION == 1
    assert synthetic._TAG == "synth-v1"


def test_hash_primitives_are_well_behaved() -> None:
    assert u64("a", "b") == u64("a|b") != u64("a", "c")
    assert all(0 <= u64("range", i) < 2**64 for i in range(100))
    draws = [uniform_int(7, "uniform", i) for i in range(7000)]
    assert set(draws) == set(range(7))
    assert all(800 < draws.count(value) < 1200 for value in range(7))
    normal = np.array([gauss_milli("normal", i) for i in range(20_000)]) / 1000
    assert abs(normal.mean()) < 0.03
    assert 0.97 < normal.std() < 1.03
    assert normal.min() >= -6.0 and normal.max() <= 6.0


def test_seed_validation() -> None:
    for bad in ("", "a|b", "x" * 65):
        with pytest.raises(ValueError, match="seed"):
            daily_bars(bad, "SYN-ALFA", date(2024, 1, 2), date(2024, 1, 5))
    assert_same_bars(
        daily_bars(1, "SYN-ALFA", date(2024, 1, 2), date(2024, 1, 5)),
        daily_bars("1", "SYN-ALFA", date(2024, 1, 2), date(2024, 1, 5)),
    )


# --------------------------------------------------------------------------- golden bars and determinism


@pytest.mark.parametrize(("seed", "symbol", "day", "expected"), GOLDEN_DAILY)
def test_golden_daily_bars(seed: int | str, symbol: str, day: date, expected: tuple[float, ...]) -> None:
    assert one_day(seed, symbol, day) == expected


@pytest.mark.parametrize(("seed", "symbol", "day", "minute", "expected"), GOLDEN_MINUTES)
def test_golden_minute_bars(seed: int | str, symbol: str, day: date, minute: int, expected: tuple[float, ...]) -> None:
    bars = minute_bars(seed, symbol, day)
    row = bars.rows()[minute]
    assert (row["t"], row["o"], row["h"], row["l"], row["c"], row["v"]) == expected


def test_golden_quote() -> None:
    quote = quote_at(SEED, "SYN-ALFA", utc(2026, 12, 16, 16, 17, 42))
    assert (quote.price, quote.bid, quote.ask) == (81.35, 81.32, 81.39)
    assert (quote.open, quote.high, quote.low, quote.prev_close) == (82.19, 82.33, 80.99, 82.57)
    assert quote.volume == 14200187.0


def test_universe_digest_is_stable() -> None:
    assert universe_digest() == UNIVERSE_DIGEST


def test_output_does_not_depend_on_the_interpreter_hash_seed() -> None:
    code = "from tests.unit.marketdata.test_synthetic import universe_digest; print(universe_digest())"
    for hash_seed in ("0", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(BACKEND_ROOT)}
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env=env,
            cwd=BACKEND_ROOT,
            timeout=120,
            check=True,
        )
        assert result.stdout.strip() == UNIVERSE_DIGEST


def test_anchor_session_closes_at_the_reference_price() -> None:
    assert one_day(SEED, "SYN-ALFA", REF_DATE)[3] == 84.50
    assert one_day(SEED, "SYN-INDX", REF_DATE)[3] == 3120.00
    assert one_day(SEED, "SYN-COIN", REF_DATE)[3] == 7200.00
    assert one_day("another seed", "SYN-ALFA", REF_DATE)[3] == 84.50
    assert one_day(SEED, "AAPL", REF_DATE)[3] == 75.09
    spec = synthetic.params(SEED, "ZZZZ")
    assert one_day(SEED, "ZZZZ", REF_DATE)[3] == spec.ref_price / synthetic.PIP


def test_seeds_and_symbols_give_different_markets() -> None:
    window = (date(2024, 1, 1), date(2024, 12, 31))
    base = daily_bars(1, "SYN-ALFA", *window)
    assert not np.array_equal(base.close, daily_bars(2, "SYN-ALFA", *window).close)
    assert not np.array_equal(base.close, daily_bars(1, "SYN-BYTE", *window).close)
    assert synthetic.params(1, "ZZZZ") != synthetic.params(2, "ZZZZ")
    assert synthetic.params(1, "ZZZZ") == synthetic.params("1", "zzzz")


def test_results_are_independent_of_request_order() -> None:
    days = XNYS.sessions_between(date(2012, 1, 1), date(2026, 12, 17))[::173]
    requests = [(symbol, day) for symbol in ("SYN-ALFA", "SYN-MKTX", "AAPL", "ZZZZ") for day in days]

    synthetic.clear_caches()
    in_order = {request: one_day(SEED, *request) for request in requests}
    full = {symbol: daily_bars(SEED, symbol, date(1990, 1, 1), date(2030, 12, 31)) for symbol in ("SYN-ALFA", "AAPL")}

    synthetic.clear_caches()
    shuffled = requests[:]
    random.Random(7).shuffle(shuffled)
    assert {request: one_day(SEED, *request) for request in shuffled} == in_order

    for symbol, bars in full.items():
        synthetic.clear_caches()
        # A cold request far from the anchor, in pieces and backwards, yields the same numbers.
        pieces = [
            daily_bars(SEED, symbol, date(2025, 1, 1), date(2030, 12, 31)),
            daily_bars(SEED, symbol, date(1990, 1, 1), date(1999, 12, 31)),
            daily_bars(SEED, symbol, date(2000, 1, 1), date(2024, 12, 31)),
        ]
        ordered = sorted(pieces, key=lambda piece: int(piece.ts[0]))
        for name in ("ts", "open", "high", "low", "close", "volume"):
            assert np.array_equal(np.concatenate([getattr(piece, name) for piece in ordered]), getattr(bars, name))
        for symbol_day in [(symbol, day) for day in days[:5]]:
            index = bars.index_at_or_before(symbol_day[1])
            assert one_day(SEED, *symbol_day)[3] == bars.close[index]


def test_symbols_do_not_influence_each_other() -> None:
    synthetic.clear_caches()
    alone = daily_bars(SEED, "SYN-BANK", date(2020, 1, 1), date(2022, 12, 31))
    synthetic.clear_caches()
    for other in ("SYN-ALFA", "SYN-COIN", "MSFT"):
        daily_bars(SEED, other, date(2001, 1, 1), date(2026, 1, 1))
    assert_same_bars(daily_bars(SEED, "SYN-BANK", date(2020, 1, 1), date(2022, 12, 31)), alone)


def test_concurrent_requests_agree_with_sequential_ones() -> None:
    windows = [(date(1995 + 3 * i, 1, 1), date(1999 + 3 * i, 12, 31)) for i in range(10)]
    synthetic.clear_caches()
    expected = [daily_bars(SEED, "SYN-RAIL", *window) for window in windows]
    synthetic.clear_caches()
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = list(pool.map(lambda window: daily_bars(SEED, "SYN-RAIL", *window), reversed(windows)))
    for left, right in zip(reversed(got), expected, strict=True):
        assert_same_bars(left, right)


# --------------------------------------------------------------------------- daily bars


def test_daily_bars_follow_the_trading_calendar() -> None:
    bars = daily_bars(SEED, "SYN-ALFA", date(2026, 11, 20), date(2026, 12, 31))
    sessions = XNYS.sessions_between(date(2026, 11, 20), date(2026, 12, 31))
    assert [int(ts) for ts in bars.ts] == [date_to_epoch(day) for day in sessions]
    assert date(2026, 11, 26) not in sessions and date(2026, 12, 25) not in sessions
    assert (bars.symbol, bars.timeframe, bars.source) == ("SYN-ALFA", "1d", "synthetic")
    assert bars.ts.dtype == np.int64 and bars.close.dtype == np.float64

    crypto = daily_bars(SEED, "SYN-COIN", date(2026, 12, 18), date(2026, 12, 27))
    assert len(crypto) == 10  # weekends and Christmas included
    assert np.array_equal(crypto.open[1:], crypto.close[:-1])  # no overnight gap on the 24x7 calendar
    assert not np.array_equal(bars.open[1:], bars.close[:-1])


def test_daily_bar_requests_are_clipped_and_may_be_empty() -> None:
    assert daily_bars(SEED, "SYN-ALFA", date(2026, 12, 19), date(2026, 12, 20)).is_empty  # a weekend
    assert daily_bars(SEED, "SYN-ALFA", date(2026, 12, 18), date(2026, 12, 17)).is_empty
    assert daily_bars(SEED, "SYN-ALFA", date(1900, 1, 1), date(1989, 12, 31)).is_empty
    assert daily_bars(SEED, "SYN-ALFA", date(2100, 1, 1), date(2200, 1, 1)).is_empty
    everything = daily_bars(SEED, "SYN-ALFA", date(1, 1, 1), date(9999, 12, 31))
    assert everything.first_date == date(1990, 1, 2) and everything.last_date == date(2099, 12, 31)
    assert date(1990, 1, 1) == FIRST_DATE
    assert date(2099, 12, 31) == LAST_DATE
    lowercase = daily_bars(SEED, "syn-alfa", date(2026, 12, 14), date(2026, 12, 18))
    assert lowercase.symbol == "SYN-ALFA"
    with pytest.raises(ValueError, match="symbol"):
        daily_bars(SEED, "not a symbol!", date(2026, 12, 14), date(2026, 12, 18))


def assert_valid_daily_bars(bars: BarData) -> None:
    assert np.all(np.diff(bars.ts) > 0)
    assert np.all(bars.low <= np.minimum(bars.open, bars.close))
    assert np.all(bars.high >= np.maximum(bars.open, bars.close))
    assert bars.low.min() >= 0.01
    assert bars.high.max() <= 1_000_000.0
    assert np.all(bars.volume >= 0) and np.all(bars.volume == np.floor(bars.volume))
    for column in (bars.open, bars.high, bars.low, bars.close):
        assert np.array_equal(column, np.round(column, 2))


def test_daily_bar_invariants_for_the_whole_universe() -> None:
    for info in universe():
        bars = daily_bars(SEED, info.symbol, date(2005, 1, 1), date(2027, 12, 31))
        assert len(bars) > 5_700
        assert_valid_daily_bars(bars)


@pytest.mark.parametrize("seed", [2, "demo"])
def test_daily_bar_invariants_over_the_whole_date_range(seed: int | str) -> None:
    for symbol in ("SYN-QBIT", "SYN-GRID", "SYN-INDX", "SYN-TOKN", "NVDA", "PENNY"):
        bars = daily_bars(seed, symbol, FIRST_DATE, LAST_DATE)
        assert len(bars) > 27_000
        assert_valid_daily_bars(bars)


def test_prices_survive_the_floor_and_the_ceiling() -> None:
    # A path pushed against the one-cent floor still yields valid bars.
    listing = synthetic.listing("PENY")
    spec = synthetic.SyntheticParams(
        listing=listing,
        ref_price=150,
        drift_ppm=-20_000,
        idio_sigma_ppm=40_000,
        beta_milli=1000,
        base_volume=1_000_000,
        spread_bps=5,
        dividend_yield_bps=0,
    )
    days = synthetic._days("floor-test", spec, -50, 400)
    assert min(day.low for day in days) == 100  # one cent, in pips
    assert all(100 <= day.low <= min(day.open, day.close) <= max(day.open, day.close) <= day.high for day in days)
    rich = synthetic.SyntheticParams(
        listing=listing,
        ref_price=900_000 * synthetic.PIP,
        drift_ppm=50_000,
        idio_sigma_ppm=40_000,
        beta_milli=1000,
        base_volume=1_000_000,
        spread_bps=5,
        dividend_yield_bps=0,
    )
    days = synthetic._days("ceiling-test", rich, 1, 200)
    assert max(day.high for day in days) == 1_000_000 * synthetic.PIP
    assert all(day.low <= min(day.open, day.close) <= max(day.open, day.close) <= day.high for day in days)


# --------------------------------------------------------------------------- minute bars


def aggregate(bars: BarData) -> tuple[float, float, float, float, int]:
    return (
        float(bars.open[0]),
        float(bars.high.max()),
        float(bars.low.min()),
        float(bars.close[-1]),
        int(bars.volume.sum()),
    )


def test_minute_bars_of_regular_early_close_and_crypto_sessions() -> None:
    regular = minute_bars(SEED, "SYN-ALFA", date(2026, 12, 16))
    assert len(regular) == 390
    assert int(regular.ts[0]) == int(utc(2026, 12, 16, 14, 30).timestamp())
    assert np.all(np.diff(regular.ts) == 60)
    assert (regular.symbol, regular.timeframe, regular.source) == ("SYN-ALFA", "1m", "synthetic")

    early = minute_bars(SEED, "SYN-ALFA", date(2026, 12, 24))
    assert len(early) == 210
    assert int(early.ts[-1]) + 60 == int(utc(2026, 12, 24, 18, 0).timestamp())

    crypto = minute_bars(SEED, "SYN-COIN", date(2026, 12, 19))
    assert len(crypto) == 1440
    assert int(crypto.ts[0]) == date_to_epoch(date(2026, 12, 19))

    for bars, symbol, day in (
        (regular, "SYN-ALFA", date(2026, 12, 16)),
        (early, "SYN-ALFA", date(2026, 12, 24)),
        (crypto, "SYN-COIN", date(2026, 12, 19)),
    ):
        assert aggregate(bars) == one_day(SEED, symbol, day)
        assert np.array_equal(bars.open[1:], bars.close[:-1])
        assert np.array_equal(bars.high, np.maximum(bars.open, bars.close))
        assert np.array_equal(bars.low, np.minimum(bars.open, bars.close))
        assert np.all(bars.volume >= 0)

    assert minute_bars(SEED, "SYN-ALFA", date(2026, 12, 25)).is_empty
    assert minute_bars(SEED, "SYN-ALFA", date(2026, 12, 19)).is_empty
    assert minute_bars(SEED, "SYN-ALFA", date(1989, 12, 29)).is_empty
    with pytest.raises(ValueError, match="timeframe"):
        minute_bars(SEED, "SYN-ALFA", date(2026, 12, 16), timeframe="1h")


def test_intraday_volume_is_u_shaped() -> None:
    volume = sum(
        minute_bars(SEED, "SYN-ALFA", day).volume
        for day in XNYS.sessions_between(date(2026, 11, 2), date(2026, 11, 20))
    )
    assert volume[:15].mean() > 3 * volume[180:210].mean()
    assert volume[-15:].mean() > 3 * volume[180:210].mean()


def test_five_minute_bars_aggregate_the_minute_bars() -> None:
    day = date(2026, 12, 16)
    one, five = minute_bars(SEED, "SYN-ALFA", day), minute_bars(SEED, "SYN-ALFA", day, timeframe="5m")
    assert len(five) == 78 and five.timeframe == "5m"
    assert np.array_equal(five.ts, one.ts[::5])
    assert np.array_equal(five.open, one.open[::5])
    assert np.array_equal(five.close, one.close[4::5])
    assert np.array_equal(five.high, one.high.reshape(78, 5).max(axis=1))
    assert np.array_equal(five.low, one.low.reshape(78, 5).min(axis=1))
    assert np.array_equal(five.volume, one.volume.reshape(78, 5).sum(axis=1))
    assert aggregate(five) == one_day(SEED, "SYN-ALFA", day)


def test_minute_bars_until_an_instant() -> None:
    day = date(2026, 12, 16)
    full = minute_bars(SEED, "SYN-ALFA", day)
    assert minute_bars(SEED, "SYN-ALFA", day, until=utc(2026, 12, 16, 14, 30)).is_empty
    assert minute_bars(SEED, "SYN-ALFA", day, until=utc(2026, 12, 16, 9, 0)).is_empty
    assert len(minute_bars(SEED, "SYN-ALFA", day, until=utc(2026, 12, 16, 14, 30, 59))) == 0
    assert_same_bars(minute_bars(SEED, "SYN-ALFA", day, until=utc(2026, 12, 16, 15, 0, 30)), full.slice(0, 30))
    assert_same_bars(minute_bars(SEED, "SYN-ALFA", day, until=utc(2026, 12, 17, 3, 0)), full)
    five = minute_bars(SEED, "SYN-ALFA", day, timeframe="5m", until=utc(2026, 12, 16, 14, 44, 59))
    assert len(five) == 2  # 14:30 and 14:35 are complete, 14:40 is still forming


@settings(max_examples=120, deadline=None)
@given(
    symbol=st.sampled_from(SAMPLE_SYMBOLS),
    offset=st.integers(min_value=0, max_value=(date(2035, 12, 31) - date(1990, 1, 2)).days),
    seed=st.sampled_from([1, 2, "demo"]),
)
def test_minute_bars_aggregate_exactly_to_the_daily_bar(symbol: str, offset: int, seed: int | str) -> None:
    calendar = get_calendar(synthetic.calendar_name(symbol))
    day = calendar.session_on_or_after(date(1990, 1, 2) + timedelta(days=offset))
    session = calendar.session(day)
    assert session is not None
    bars = minute_bars(seed, symbol, day)
    assert len(bars) == (session.close - session.open) // timedelta(minutes=1)
    assert aggregate(bars) == one_day(seed, symbol, day)
    assert np.all(bars.low <= np.minimum(bars.open, bars.close))
    assert np.all(bars.high >= np.maximum(bars.open, bars.close))
    assert bars.low.min() >= 0.01
    assert np.all(bars.volume >= 0)
    assert aggregate(minute_bars(seed, symbol, day, timeframe="5m")) == one_day(seed, symbol, day)


# --------------------------------------------------------------------------- hybrid intraday


def test_intraday_from_a_given_daily_bar_aggregates_exactly() -> None:
    day = date(2024, 3, 15)
    bars = intraday_from_daily(
        SEED, "MSFT", day, open=412.37, high=419.9, low=409.115, close=416.42, volume=45_049_812.0
    )
    assert len(bars) == 390
    assert aggregate(bars) == (412.37, 419.9, 409.12, 416.42, 45_049_812)
    assert bars.source == "synthetic-intraday" and bars.symbol == "MSFT"
    assert_same_bars(
        bars,
        intraday_from_daily(SEED, "msft", day, open=412.37, high=419.9, low=409.115, close=416.42, volume=45_049_812.0),
    )
    labelled = intraday_from_daily(
        SEED,
        "MSFT",
        day,
        open=412.37,
        high=419.9,
        low=409.12,
        close=416.42,
        volume=45_049_812,
        source="synthetic-intraday/nasdaq",
    )
    assert labelled.source == "synthetic-intraday/nasdaq"
    assert np.array_equal(labelled.close, bars.close)


def test_intraday_from_daily_matches_the_generator_for_its_own_bars() -> None:
    day = date(2026, 12, 16)
    open_, high, low, close, volume = one_day(SEED, "SYN-ALFA", day)
    rebuilt = intraday_from_daily(
        SEED, "SYN-ALFA", day, open=open_, high=high, low=low, close=close, volume=volume, source="synthetic"
    )
    assert_same_bars(rebuilt, minute_bars(SEED, "SYN-ALFA", day))


def test_intraday_from_daily_cleans_its_input() -> None:
    day = date(2024, 3, 15)
    # High below the close and low above the open: widened to contain both.
    bars = intraday_from_daily(SEED, "MSFT", day, open=10.0, high=10.2, low=10.1, close=10.5, volume=1000)
    assert aggregate(bars) == (10.0, 10.5, 10.0, 10.5, 1000)
    flat = intraday_from_daily(SEED, "MSFT", day, open=7.0, high=7.0, low=7.0, close=7.0, volume=0)
    assert np.all(flat.close == 7.0) and flat.volume.sum() == 0
    assert intraday_from_daily(SEED, "MSFT", date(2024, 3, 16), open=1, high=1, low=1, close=1, volume=1).is_empty
    five = intraday_from_daily(
        SEED, "MSFT", day, open=10.0, high=10.6, low=9.9, close=10.5, volume=1000, timeframe="5m"
    )
    assert len(five) == 78 and aggregate(five) == (10.0, 10.6, 9.9, 10.5, 1000)
    for bad in ({"open": 0.0}, {"low": -1.0}, {"close": float("nan")}, {"high": float("inf")}, {"volume": -5.0}):
        values = {"open": 10.0, "high": 10.6, "low": 9.9, "close": 10.5, "volume": 1000.0, **bad}
        with pytest.raises(ValueError, match="daily bar"):
            intraday_from_daily(SEED, "MSFT", day, **values)


# --------------------------------------------------------------------------- quotes


def test_quote_moves_inside_its_minute_bar() -> None:
    day = date(2026, 12, 16)
    bars = minute_bars(SEED, "SYN-ALFA", day)
    session = XNYS.session(day)
    assert session is not None
    prev_close = one_day(SEED, "SYN-ALFA", date(2026, 12, 15))[3]
    for minute in (0, 1, 57, 200, 388, 389):
        for second in (0, 1, 30, 59):
            at = session.open + timedelta(minutes=minute, seconds=second)
            quote = quote_at(SEED, "SYN-ALFA", at)
            assert bars.low[minute] <= quote.price <= bars.high[minute]
            assert quote.market_state == "regular" and quote.ts == at and quote.observed_at == at
            assert quote.open == bars.open[0] and quote.prev_close == prev_close
            assert quote.high == max(bars.high[:minute].max(initial=quote.price), quote.price, bars.open[minute])
            assert quote.low == min(bars.low[:minute].min(initial=quote.price), quote.price, bars.open[minute])
            assert quote.low <= quote.price <= quote.high
            assert bars.volume[:minute].sum() <= quote.volume <= bars.volume[: minute + 1].sum()
        assert (
            quote_at(SEED, "SYN-ALFA", session.open + timedelta(minutes=minute, seconds=59)).price == bars.close[minute]
        )


def test_last_quote_of_the_session_equals_the_daily_bar() -> None:
    for symbol, at, day in (
        ("SYN-ALFA", utc(2026, 12, 16, 20, 59, 59), date(2026, 12, 16)),
        ("SYN-ALFA", utc(2026, 12, 24, 17, 59, 59), date(2026, 12, 24)),
        ("SYN-COIN", utc(2026, 12, 19, 23, 59, 59), date(2026, 12, 19)),
    ):
        quote = quote_at(SEED, symbol, at)
        assert (quote.open, quote.high, quote.low, quote.price, quote.volume) == one_day(SEED, symbol, day)


def test_quote_outside_the_session_is_the_last_close() -> None:
    thursday, friday = one_day(SEED, "SYN-ALFA", date(2026, 12, 17)), one_day(SEED, "SYN-ALFA", date(2026, 12, 18))
    cases = [
        (utc(2026, 12, 18, 21, 0), "post"),  # the instant of the close
        (utc(2026, 12, 19, 0, 30), "post"),
        (utc(2026, 12, 19, 12, 0), "closed"),  # Saturday
        (utc(2026, 12, 20, 12, 0), "closed"),
        (utc(2026, 12, 21, 10, 0), "pre"),  # Monday before the open
        (utc(2026, 12, 21, 14, 29, 59), "pre"),
    ]
    for at, state in cases:
        quote = quote_at(SEED, "SYN-ALFA", at)
        assert quote.market_state == state
        assert (quote.open, quote.high, quote.low, quote.price, quote.volume) == friday
        assert quote.prev_close == thursday[3]
        assert quote.ts == utc(2026, 12, 18, 21, 0) and quote.observed_at == at
    # Christmas Day after the shortened session of the 24th.
    holiday = quote_at(SEED, "SYN-ALFA", utc(2026, 12, 25, 15, 0))
    assert holiday.market_state == "closed" and holiday.ts == utc(2026, 12, 24, 18, 0)
    assert holiday.price == one_day(SEED, "SYN-ALFA", date(2026, 12, 24))[3]
    # The first tick after the open belongs to the new session.
    opening = quote_at(SEED, "SYN-ALFA", utc(2026, 12, 21, 14, 30))
    assert opening.market_state == "regular" and opening.prev_close == friday[3]
    assert opening.open == one_day(SEED, "SYN-ALFA", date(2026, 12, 21))[0]


def test_quote_attributes() -> None:
    for symbol in SAMPLE_SYMBOLS:
        for at in (
            utc(2026, 12, 16, 15, 3, 11),
            utc(2026, 12, 19, 15, 3, 11),
            utc(1995, 6, 1, 18, 0),
            utc(2060, 3, 3, 17, 0),
        ):
            quote = quote_at(SEED, symbol, at)
            assert quote.source == "synthetic" and not quote.delayed
            assert quote.bid is not None and quote.ask is not None
            assert 0 < quote.bid <= quote.price <= quote.ask
            assert round((quote.ask - quote.bid) * 100) >= 1
            for value in (quote.price, quote.bid, quote.ask, quote.open, quote.high, quote.low, quote.prev_close):
                assert value is not None and value == round(value, 2)
            assert quote.change is not None and quote.change_pct is not None
    crypto = quote_at(SEED, "SYN-COIN", utc(2026, 12, 20, 3, 0))
    assert crypto.market_state == "regular" and crypto.ts == utc(2026, 12, 20, 3, 0)
    assert crypto.prev_close == one_day(SEED, "SYN-COIN", date(2026, 12, 19))[3]
    naive = quote_at(SEED, "SYN-ALFA", datetime(2026, 12, 16, 15, 3, 11))
    assert naive == quote_at(SEED, "SYN-ALFA", utc(2026, 12, 16, 15, 3, 11))
    assert quote_at(SEED, "SYN-ALFA", utc(2026, 12, 16, 15, 3, 11)).ts.microsecond == 0


def test_quote_outside_the_date_range_is_rejected() -> None:
    for at in (utc(1989, 12, 31), utc(1990, 1, 3), utc(2100, 1, 1)):
        with pytest.raises(ValueError, match="date range"):
            quote_at(SEED, "SYN-ALFA", at)
    assert quote_at(SEED, "SYN-ALFA", utc(1990, 1, 8, 12)).price == one_day(SEED, "SYN-ALFA", date(1990, 1, 5))[3]
    assert quote_at(SEED, "SYN-ALFA", utc(2099, 12, 31, 23)).price == one_day(SEED, "SYN-ALFA", date(2099, 12, 31))[3]


# --------------------------------------------------------------------------- statistics


@pytest.mark.parametrize(
    "symbol", ["SYN-ALFA", "SYN-GRID", "SYN-QBIT", "SYN-BANK", "SYN-MKTX", "SYN-TECX", "AAPL", "ZZZZ"]
)
def test_volatility_fat_tails_and_clustering(symbol: str) -> None:
    returns = log_returns(symbol)
    target = synthetic.params(SEED, symbol).annual_volatility
    realised = returns.std() * np.sqrt(252)
    assert abs(realised / target - 1) < 0.15
    centred = returns - returns.mean()
    assert (centred**4).mean() / returns.var() ** 2 > 4.0  # a normal distribution has 3
    magnitude = np.abs(returns)
    assert np.corrcoef(magnitude[:-1], magnitude[1:])[0, 1] > 0.05


def test_crypto_like_instruments_are_volatile_and_trade_every_day() -> None:
    for symbol in ("SYN-COIN", "SYN-TOKN", "BTC-USD"):
        bars = daily_bars(SEED, symbol, date(2010, 1, 1), date(2026, 12, 17))
        assert len(bars) == (date(2026, 12, 17) - date(2010, 1, 1)).days + 1
        realised = np.diff(np.log(bars.close)).std() * np.sqrt(365)
        assert abs(realised / synthetic.params(SEED, symbol).annual_volatility - 1) < 0.15
        assert realised > 0.5


def test_correlation_with_the_market_increases_with_the_market_share_of_risk() -> None:
    market = log_returns("SYN-MKTX")
    measured = []
    for symbol in ("SYN-HELX", "SYN-GRID", "SYN-ALFA", "SYN-BYTE", "SYN-LOWV", "SYN-TECX", "SYN-INDX"):
        spec = synthetic.params(SEED, symbol)
        expected = spec.market_sigma_ppm / float(np.hypot(spec.market_sigma_ppm, spec.idio_sigma_ppm))
        correlation = float(np.corrcoef(market, log_returns(symbol))[0, 1])
        assert abs(correlation - expected) < 0.06
        measured.append((expected, correlation))
    assert [pair[1] for pair in measured] == sorted(pair[1] for pair in measured)
    assert measured[0][1] < 0.4 and measured[-1][1] > 0.99


def test_pairwise_correlation_increases_with_beta() -> None:
    """Instruments with the same idiosyncratic risk correlate more the larger their beta."""
    seed = "beta-test"

    def returns(spec: synthetic.SyntheticParams) -> np.ndarray:
        closes = np.array([day.close for day in synthetic._days(seed, spec, 1, 3000)], dtype=float)
        return np.diff(np.log(closes))

    def spec_with(symbol: str, beta_milli: int) -> synthetic.SyntheticParams:
        return synthetic.SyntheticParams(
            listing=synthetic.listing(symbol),
            ref_price=50 * synthetic.PIP,
            drift_ppm=300,
            idio_sigma_ppm=12_000,
            beta_milli=beta_milli,
            base_volume=1_000_000,
            spread_bps=3,
            dividend_yield_bps=0,
        )

    market = returns(synthetic.params(seed, "SYN-MKTX"))
    low, mid, high = (
        returns(spec_with(symbol, beta)) for symbol, beta in (("BETAL", 300), ("BETAM", 900), ("BETAH", 1800))
    )
    with_market = [float(np.corrcoef(market, series)[0, 1]) for series in (low, mid, high)]
    assert with_market[0] < with_market[1] < with_market[2]
    assert with_market[0] > 0.1 and with_market[2] > 0.75
    pairs = [float(np.corrcoef(left, right)[0, 1]) for left, right in ((low, mid), (low, high), (mid, high))]
    assert pairs[0] < pairs[1] < pairs[2]


def test_volume_rises_with_the_absolute_return() -> None:
    bars = daily_bars(SEED, "SYN-ALFA", date(2006, 1, 1), date(2026, 12, 17))
    moves = np.abs(np.diff(np.log(bars.close)))
    assert np.corrcoef(moves, bars.volume[1:])[0, 1] > 0.3


# --------------------------------------------------------------------------- universe and parameters


def test_builtin_universe() -> None:
    listings = universe()
    symbols = [info.symbol for info in listings]
    assert 38 <= len(listings) <= 45
    assert len(set(symbols)) == len(symbols)
    assert len({info.name for info in listings}) == len(listings)
    for info in listings:
        assert info.symbol.startswith("SYN-") and len(info.symbol) == 8 and is_valid_symbol(info.symbol)
        assert info.asset_class == "synthetic" and info.builtin
        assert info.name and info.sector
        assert info.calendar == ("24x7" if info.kind == "crypto" else "XNYS")
        assert synthetic.listing(info.symbol) is info
    kinds = [info.kind for info in listings]
    assert kinds.count("crypto") == 2 and kinds.count("etf") >= 3 and kinds.count("index") >= 1
    assert kinds.count("stock") >= 30
    assert len({info.sector for info in listings if info.kind == "stock"}) >= 8
    assert universe() == listings


def test_parameters_of_builtin_instruments() -> None:
    payers = 0
    for info in universe():
        spec = synthetic.params(SEED, info.symbol)
        assert spec.listing is info and spec.symbol == info.symbol
        assert spec.ref_price > 0 and spec.base_volume > 0 and 1 <= spec.spread_bps <= 8
        assert 0 <= spec.dividend_yield_bps <= 400
        payers += spec.dividend_yield_bps > 0
        if info.kind in ("crypto", "index"):
            assert spec.dividend_yield_bps == 0
        # Pinned parameters do not depend on the seed.
        other = synthetic.params("other", info.symbol)
        assert (other.ref_price, other.beta_milli, other.idio_sigma_ppm) == (
            spec.ref_price,
            spec.beta_milli,
            spec.idio_sigma_ppm,
        )
    assert 15 <= payers <= 30
    # Index-like instruments carry no idiosyncratic risk.
    assert synthetic.params(SEED, "SYN-MKTX").idio_sigma_ppm == 0
    assert synthetic.params(SEED, "SYN-INDX").idio_sigma_ppm == 0
    assert 0 < synthetic.params(SEED, "SYN-LOWV").idio_sigma_ppm < synthetic.params(SEED, "SYN-ALFA").idio_sigma_ppm


def test_stand_ins_for_other_symbols() -> None:
    apple = synthetic.listing("aapl")
    assert (apple.symbol, apple.asset_class, apple.kind, apple.calendar, apple.builtin) == (
        "AAPL",
        "equity",
        "stock",
        "XNYS",
        False,
    )
    assert "synthetic" in apple.name
    assert synthetic.listing("SPY").asset_class == "etf"
    assert synthetic.listing("brk-b").symbol == "BRK.B"
    index = synthetic.listing("^GSPC")
    assert (index.symbol, index.asset_class, index.kind) == ("^SPX", "index", "index")
    bitcoin = synthetic.listing("btcusd")
    assert (bitcoin.symbol, bitcoin.asset_class, bitcoin.calendar) == ("BTC-USD", "crypto", "24x7")
    unknown = synthetic.listing("SYN-ZZ9")
    assert (unknown.asset_class, unknown.kind, unknown.builtin) == ("synthetic", "stock", False)
    assert synthetic.calendar_name("DOGE-USD") == "24x7" and synthetic.calendar_name("SYN-TOKN") == "24x7"
    assert synthetic.calendar_name("XLK") == "XNYS"
    for symbol in ("ABCD", "XLK", "^RUT", "DOGE-USD", "SYN-ZZ9"):
        spec = synthetic.params(SEED, symbol)
        assert spec == synthetic.params(SEED, symbol)
        assert spec.ref_price >= synthetic.PIP and spec.drift_ppm > 0 and spec.beta_milli > 0
        assert len(daily_bars(SEED, symbol, date(2026, 12, 1), date(2026, 12, 17))) >= 13
    assert synthetic.params(SEED, "^RUT").idio_sigma_ppm == 0
    with pytest.raises(ValueError, match="symbol"):
        synthetic.listing("no such symbol")


def test_session_index() -> None:
    assert synthetic.session_index("XNYS", REF_DATE) == 0
    assert synthetic.session_index("XNYS", date(2020, 1, 3)) == 1
    assert synthetic.session_index("XNYS", date(2019, 12, 31)) == -1
    assert synthetic.session_index("XNYS", date(2020, 1, 4)) == synthetic.session_index("XNYS", date(2020, 1, 6)) == 2
    assert synthetic.session_index("24x7", date(2020, 1, 4)) == 2
    assert synthetic.session_index("24x7", date(2019, 12, 31)) == -2


# --------------------------------------------------------------------------- dividends


def test_dividends_are_deterministic_and_quarterly() -> None:
    window = (date(2010, 1, 1), date(2026, 12, 31))
    first = dividends(SEED, "SYN-BANK", *window)
    synthetic.clear_caches()
    assert dividends(SEED, "SYN-BANK", *window) == first
    assert len(first) == 17 * 4
    assert [action.ex_date for action in first] == sorted(action.ex_date for action in first)
    spec = synthetic.params(SEED, "SYN-BANK")
    for action in first:
        assert (action.symbol, action.kind, action.source) == ("SYN-BANK", "dividend", "synthetic")
        assert XNYS.is_session(action.ex_date)
        assert action.value > 0 and action.value == round(action.value, 2)
    by_year: dict[int, list[float]] = {}
    for action in first:
        by_year.setdefault(action.ex_date.year, []).append(action.value)
    for year, values in by_year.items():
        assert len(values) == 4 and len(set(values)) == 1
        year_end_close = one_day(SEED, "SYN-BANK", XNYS.session_on_or_before(date(year - 1, 12, 31)))[3]
        annual_yield = 4 * values[0] / year_end_close
        assert abs(annual_yield - spec.dividend_yield_bps / 10_000) < 0.004
    months = {action.ex_date.month % 3 for action in first}
    assert len(months) == 1  # the same month of every quarter


def test_dividend_windows_and_non_payers() -> None:
    year = dividends(SEED, "SYN-BANK", date(2025, 1, 1), date(2025, 12, 31))
    assert [(action.ex_date, action.value) for action in year] == [
        (date(2025, 1, 2), 0.54),
        (date(2025, 4, 1), 0.54),
        (date(2025, 7, 1), 0.54),
        (date(2025, 10, 1), 0.54),
    ]
    assert dividends(SEED, "SYN-BANK", date(2025, 4, 1), date(2025, 7, 1)) == year[1:3]
    assert dividends(SEED, "SYN-BANK", date(2025, 4, 2), date(2025, 6, 30)) == []
    assert dividends(SEED, "SYN-BANK", date(2025, 7, 1), date(2025, 4, 1)) == []
    assert dividends(SEED, "SYN-ALFA", date(1990, 1, 1), date(2030, 1, 1)) == []
    assert dividends(SEED, "SYN-COIN", date(1990, 1, 1), date(2030, 1, 1)) == []
    assert dividends(SEED, "SYN-INDX", date(1990, 1, 1), date(2030, 1, 1)) == []
    assert dividends(SEED, "SYN-MKTX", date(2024, 1, 1), date(2024, 12, 31))
    assert dividends(2, "SYN-BANK", date(2025, 1, 1), date(2025, 12, 31)) != year
    assert len(dividends(SEED, "KO", date(2024, 1, 1), date(2024, 12, 31))) == 4
    everything = dividends(SEED, "SYN-TELE", date(1, 1, 1), date(9999, 12, 31))
    assert date(1990, 1, 1) <= everything[0].ex_date and everything[-1].ex_date <= date(2099, 12, 31)
    assert len(everything) <= 110 * 4


# --------------------------------------------------------------------------- provider


def ref(symbol: str, **changes: object) -> InstrumentRef:
    return InstrumentRef(id=1, symbol=symbol, **changes)  # type: ignore[arg-type]


def provider_at(at: datetime, seed: int | str = SEED) -> SyntheticProvider:
    return SyntheticProvider(seed, clock=lambda: at)


def test_provider_implements_the_protocol() -> None:
    provider = SyntheticProvider(SEED)
    assert isinstance(provider, MarketDataProvider)
    assert provider.name == "synthetic"
    assert provider.capabilities == {
        Capability.QUOTES,
        Capability.DAILY_BARS,
        Capability.INTRADAY_BARS,
        Capability.SEARCH,
        Capability.LOOKUP,
        Capability.UNIVERSE,
        Capability.DIVIDENDS,
        Capability.PROFILE,
    }
    assert provider.delayed is False and provider.requires_key is False
    assert provider.host_groups == () and provider.bar_basis == "split"
    assert provider.asset_classes == {"equity", "etf", "index", "crypto", "synthetic"}
    assert provider.seed == "1" and provider.version == "synth-v1"
    assert provider.provider_symbol(ref("SYN-ALFA", asset_class="synthetic")) == "SYN-ALFA"
    assert provider.provider_symbol(ref("AAPL")) == "AAPL"
    assert "seed" not in repr(provider).lower() or "1" in repr(provider)


async def test_provider_default_clock_is_the_wall_clock() -> None:
    provider = SyntheticProvider(SEED)
    quotes = await provider.quotes([ref("SYN-ALFA")])
    assert abs((quotes["SYN-ALFA"].observed_at - datetime.now(UTC)).total_seconds()) < 60


async def test_provider_quotes() -> None:
    at = utc(2026, 12, 16, 16, 17, 42)
    provider = provider_at(at)
    quotes = await provider.quotes([ref("SYN-ALFA"), ref("SYN-COIN"), ref("AAPL"), ref("not valid!"), ref("BTC-USD")])
    assert set(quotes) == {"SYN-ALFA", "SYN-COIN", "AAPL", "BTC-USD"}
    assert quotes["SYN-ALFA"] == quote_at(SEED, "SYN-ALFA", at)
    assert quotes["SYN-ALFA"].price == 81.35
    assert all(
        quote.source == "synthetic" and not quote.delayed and quote.observed_at == at for quote in quotes.values()
    )
    assert await provider.quotes([]) == {}
    naive = SyntheticProvider(SEED, clock=lambda: datetime(2026, 12, 16, 16, 17, 42))
    assert await naive.quotes([ref("SYN-ALFA")]) == {"SYN-ALFA": quotes["SYN-ALFA"]}


async def test_provider_daily_bars_end_with_the_last_completed_session() -> None:
    start, end = date(2026, 12, 1), date(2026, 12, 31)
    during = await provider_at(utc(2026, 12, 16, 16, 0)).daily_bars(ref("SYN-ALFA"), start, end)
    assert during.last_date == date(2026, 12, 15)
    after = await provider_at(utc(2026, 12, 16, 21, 0)).daily_bars(ref("SYN-ALFA"), start, end)
    assert after.last_date == date(2026, 12, 16)
    assert_same_bars(after, daily_bars(SEED, "SYN-ALFA", start, date(2026, 12, 16)))
    weekend = await provider_at(utc(2026, 12, 20, 12, 0)).daily_bars(ref("SYN-ALFA"), start, end)
    assert weekend.last_date == date(2026, 12, 18)
    crypto = await provider_at(utc(2026, 12, 20, 12, 0)).daily_bars(ref("SYN-COIN"), start, end)
    assert crypto.last_date == date(2026, 12, 19)
    past = await provider_at(utc(2026, 12, 20, 12, 0)).daily_bars(ref("SYN-ALFA"), date(2020, 1, 1), date(2020, 1, 31))
    assert_same_bars(past, daily_bars(SEED, "SYN-ALFA", date(2020, 1, 1), date(2020, 1, 31)))
    future = await provider_at(utc(2026, 12, 20, 12, 0)).daily_bars(ref("SYN-ALFA"), date(2027, 1, 1), date(2027, 6, 1))
    assert future.is_empty and future.symbol == "SYN-ALFA"
    # The calendar follows from the symbol, whatever the instrument record says.
    mislabelled = await provider_at(utc(2026, 12, 20, 12, 0)).daily_bars(ref("SYN-COIN", calendar="XNYS"), start, end)
    assert_same_bars(mislabelled, crypto)


async def test_provider_intraday_bars_show_completed_minutes_only() -> None:
    day = date(2026, 12, 16)
    full = minute_bars(SEED, "SYN-ALFA", day)
    during = provider_at(utc(2026, 12, 16, 16, 17, 42))
    assert_same_bars(await during.intraday_bars(ref("SYN-ALFA")), full.slice(0, 107))
    assert_same_bars(await during.intraday_bars(ref("SYN-ALFA"), day), full.slice(0, 107))
    assert_same_bars(
        await during.intraday_bars(ref("SYN-ALFA"), date(2026, 12, 15)),
        minute_bars(SEED, "SYN-ALFA", date(2026, 12, 15)),
    )
    assert (await during.intraday_bars(ref("SYN-ALFA"), date(2026, 12, 17))).is_empty
    assert (await during.intraday_bars(ref("SYN-ALFA"), date(2026, 12, 12))).is_empty
    # Before the open and on a weekend the latest session is the last completed one.
    before_open = provider_at(utc(2026, 12, 16, 12, 0))
    assert_same_bars(
        await before_open.intraday_bars(ref("SYN-ALFA")), minute_bars(SEED, "SYN-ALFA", date(2026, 12, 15))
    )
    weekend = provider_at(utc(2026, 12, 20, 12, 0))
    assert_same_bars(await weekend.intraday_bars(ref("SYN-ALFA")), minute_bars(SEED, "SYN-ALFA", date(2026, 12, 18)))
    crypto = await weekend.intraday_bars(ref("SYN-COIN"))
    assert len(crypto) == 720 and int(crypto.ts[0]) == date_to_epoch(date(2026, 12, 20))


async def test_provider_search_lookup_and_universe() -> None:
    provider = SyntheticProvider(SEED)
    listing = await provider.universe()
    assert [hit.symbol for hit in listing] == [info.symbol for info in universe()]
    assert all(hit.asset_class == "synthetic" and hit.exchange == "SYNTH" and hit.currency == "USD" for hit in listing)

    assert [hit.symbol for hit in await provider.search("syn-alfa")] == ["SYN-ALFA"]
    by_code = await provider.search("alfa")
    assert by_code[0].symbol == "SYN-ALFA" and by_code[0].name == "Alfa Robotics"
    assert [hit.symbol for hit in by_code[1:]] == ["ALFA"]  # the stand-in for a ticker of that spelling
    by_name = await provider.search("robotics")
    assert [hit.symbol for hit in by_name] == ["SYN-ALFA"]
    by_sector = await provider.search("Utilities")
    assert {"SYN-GRID", "SYN-AQUA"} <= {hit.symbol for hit in by_sector}
    prefix = await provider.search("SYN-", limit=5)
    assert len(prefix) == 5 and all(hit.symbol.startswith("SYN-") for hit in prefix)
    stand_in = await provider.search("aapl")
    assert [(hit.symbol, hit.asset_class) for hit in stand_in] == [("AAPL", "equity")]
    assert "synthetic" in stand_in[0].name
    assert [hit.symbol for hit in await provider.search("btc/usd")] == ["BTC-USD"]
    assert await provider.search("   ") == []
    assert await provider.search("?!") == []
    assert await provider.search("alfa", limit=0) == []
    assert len(await provider.search("s", limit=3)) == 3

    hit = await provider.lookup("SYN-MKTX")
    assert hit is not None and (hit.symbol, hit.name, hit.asset_class) == (
        "SYN-MKTX",
        "Synthetic Total Market ETF",
        "synthetic",
    )
    spx = await provider.lookup("^GSPC")
    assert spx is not None and (spx.symbol, spx.asset_class) == ("^SPX", "index")
    assert await provider.lookup("not a symbol") is None


async def test_provider_dividends_stop_at_the_clock() -> None:
    provider = provider_at(utc(2026, 7, 1, 12, 0))
    actions = await provider.dividends(ref("SYN-BANK"), date(2026, 1, 1), date(2026, 12, 31))
    assert [action.ex_date for action in actions] == [date(2026, 1, 2), date(2026, 4, 1), date(2026, 7, 1)]
    assert actions == dividends(SEED, "SYN-BANK", date(2026, 1, 1), date(2026, 7, 1))
    assert await provider.dividends(ref("SYN-ALFA"), date(2020, 1, 1), date(2026, 12, 31)) == []


async def test_provider_profile() -> None:
    provider = SyntheticProvider(SEED)
    profile = await provider.profile(ref("SYN-BANK"))
    assert profile["name"] == "Banyan Trust Bank" and profile["sector"] == "Financials"
    assert profile["synthetic"] is True and profile["generator"] == "synth-v1"
    assert profile["calendar"] == "XNYS" and profile["kind"] == "stock" and profile["exchange"] == "SYNTH"
    assert profile["dividend_yield"] == 0.031 and profile["beta"] == 1.15
    assert abs(profile["annual_volatility"] - 0.25) < 0.005
    assert "simulated" in profile["description"]
    stand_in = await provider.profile(ref("AAPL"))
    assert stand_in["synthetic"] is True and "unrelated to the real instrument" in stand_in["description"]
    assert (await provider.profile(ref("SYN-COIN")))["calendar"] == "24x7"


async def test_provider_errors() -> None:
    provider = SyntheticProvider(SEED)
    with pytest.raises(SymbolNotSupportedError) as caught:
        await provider.daily_bars(ref("not valid!"), date(2026, 1, 1), date(2026, 2, 1))
    assert caught.value.provider == "synthetic"
    with pytest.raises(SymbolNotSupportedError):
        await provider.intraday_bars(ref("not valid!"))
    with pytest.raises(SymbolNotSupportedError):
        await provider.profile(ref("not valid!"))
    with pytest.raises(NotSupportedError):
        await provider.news(ref("SYN-ALFA"))
    with pytest.raises(NotSupportedError):
        await provider.splits(ref("SYN-ALFA"), date(2020, 1, 1), date(2026, 1, 1))
    with pytest.raises(NotSupportedError):
        await provider.financials(ref("SYN-ALFA"))
    with pytest.raises(NotSupportedError):
        await provider.rates(date(2020, 1, 1), date(2026, 1, 1))
    with pytest.raises(ValueError, match="seed"):
        SyntheticProvider("a|b")
