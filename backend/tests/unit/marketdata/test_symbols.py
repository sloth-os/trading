from __future__ import annotations

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.marketdata.symbols import (
    guess_asset_class,
    is_crypto_symbol,
    is_synthetic_symbol,
    is_valid_symbol,
    normalize_symbol,
)
from app.quant.spec import SYMBOL_PATTERN

SPELLINGS = [
    # plain tickers
    ("AAPL", "AAPL"),
    ("aapl", "AAPL"),
    ("  msft\n", "MSFT"),
    ("$tsla", "TSLA"),
    ("F", "F"),
    ("GOOGL", "GOOGL"),
    ("SYN", "SYN"),
    # share classes: dot style
    ("BRK.B", "BRK.B"),
    ("brk.b", "BRK.B"),
    ("brk-b", "BRK.B"),
    ("BRK/B", "BRK.B"),
    ("BRK B", "BRK.B"),
    ("brk  b", "BRK.B"),
    ("BRK-A", "BRK.A"),
    ("bf-b", "BF.B"),
    ("BF/B", "BF.B"),
    # indices
    ("^SPX", "^SPX"),
    ("^spx", "^SPX"),
    ("^GSPC", "^SPX"),
    ("^gspc", "^SPX"),
    ("^INX", "^SPX"),
    ("^DJI", "^DJI"),
    ("^DJIA", "^DJI"),
    ("^IXIC", "^IXIC"),
    ("^COMP", "^IXIC"),
    ("^NDX", "^NDX"),
    ("^VIX", "^VIX"),
    ("^RUT", "^RUT"),
    # crypto pairs
    ("BTC-USD", "BTC-USD"),
    ("btcusd", "BTC-USD"),
    ("BTCUSD", "BTC-USD"),
    ("BTC/USD", "BTC-USD"),
    ("btc-usd", "BTC-USD"),
    ("btc_usd", "BTC-USD"),
    ("BTC USD", "BTC-USD"),
    ("ethusd", "ETH-USD"),
    ("ETH/USD", "ETH-USD"),
    ("ethusdt", "ETH-USDT"),
    ("BTC/USDT", "BTC-USDT"),
    ("sol-usdc", "SOL-USDC"),
    ("doge-usd", "DOGE-USD"),
    ("PEPE/USD", "PEPE-USD"),
    # synthetic tickers
    ("SYN-ALFA", "SYN-ALFA"),
    ("syn-alfa", "SYN-ALFA"),
    ("SYN ALFA", "SYN-ALFA"),
    ("syn_mktx", "SYN-MKTX"),
    ("SYN-X1", "SYN-X1"),
    ("SYN-USD", "SYN-USD"),
]

INVALID = [
    "",
    "   ",
    "$",
    "^",
    "^^SPX",
    "SYN-",
    "A B C",
    "BRK.BB",
    "BRK..B",
    ".B",
    "TOOLONGTICKER",
    "EURUSD=X",
    "0700.HK",
    "600519.SS",
    "AAPL;DROP TABLE",
    "AAPL|MSFT",
    "AAPL,MSFT",
    "ÄÖÜ",
    "AAPL\x00",
    "123",
    "X" * 200,
]


@pytest.mark.parametrize(("spelling", "canonical"), SPELLINGS)
def test_normalize_symbol(spelling: str, canonical: str) -> None:
    assert normalize_symbol(spelling) == canonical
    assert normalize_symbol(canonical) == canonical
    assert is_valid_symbol(canonical)
    assert re.fullmatch(SYMBOL_PATTERN, canonical)
    assert is_valid_symbol(spelling) == (spelling == canonical)


@pytest.mark.parametrize("text", INVALID)
def test_invalid_symbols_are_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="symbol"):
        normalize_symbol(text)
    assert not is_valid_symbol(text)
    with pytest.raises(ValueError, match="symbol"):
        guess_asset_class(text)


def test_error_message_does_not_echo_long_input() -> None:
    with pytest.raises(ValueError, match="not a valid symbol") as caught:
        normalize_symbol("?" * 500)
    assert len(str(caught.value)) < 80


@pytest.mark.parametrize(
    ("symbol", "asset_class"),
    [
        ("AAPL", "equity"),
        ("brk-b", "equity"),
        ("SYN", "equity"),
        ("BTC", "equity"),
        ("SPY", "etf"),
        ("qqq", "etf"),
        ("VTI", "etf"),
        ("^SPX", "index"),
        ("^GSPC", "index"),
        ("BTC-USD", "crypto"),
        ("btcusd", "crypto"),
        ("ETH/USDT", "crypto"),
        ("SYN-ALFA", "synthetic"),
        ("syn-coin", "synthetic"),
        ("SYN-USD", "synthetic"),
    ],
)
def test_guess_asset_class(symbol: str, asset_class: str) -> None:
    assert guess_asset_class(symbol) == asset_class


def test_symbol_kind_predicates() -> None:
    assert is_synthetic_symbol("SYN-ALFA") and not is_synthetic_symbol("SYN") and not is_synthetic_symbol("AAPL")
    assert is_crypto_symbol("BTC-USD") and is_crypto_symbol("ETH-USDT")
    assert not is_crypto_symbol("SYN-USD") and not is_crypto_symbol("BRK.B") and not is_crypto_symbol("AAPL")


@given(st.text(max_size=40))
def test_normalization_is_idempotent_and_agrees_with_the_spec_pattern(text: str) -> None:
    try:
        canonical = normalize_symbol(text)
    except ValueError:
        assert not is_valid_symbol(text)
        return
    assert re.fullmatch(SYMBOL_PATTERN, canonical)
    assert normalize_symbol(canonical) == canonical
    assert is_valid_symbol(canonical)
    assert guess_asset_class(canonical) == guess_asset_class(text)


@given(st.from_regex(r"[A-Za-z]{1,5}([.\-/ ][A-Za-z])?", fullmatch=True))
def test_tickers_and_share_classes_always_normalize(text: str) -> None:
    canonical = normalize_symbol(text)
    assert canonical == canonical.upper()
    assert re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", canonical) or canonical.startswith("SYN-")
