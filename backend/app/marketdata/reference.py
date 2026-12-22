"""Reference data of the instruments every installation shows from its first minute on.

The market overview, the default benchmark and the main crypto pairs are asked for as soon as the server runs.
Looking each of them up first would take one paced request per symbol, so their listings are known here. Anything
else is looked up at the sources when it is first used.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from app.marketdata.types import SearchHit

__all__ = ["BUILT_IN_SOURCE", "MAIN_CRYPTO_PAIRS", "MARKET_INDICES", "WELL_KNOWN"]

#: ``meta["source"]`` of an instrument whose listing comes from :data:`WELL_KNOWN`.
BUILT_IN_SOURCE: Final = "built-in"

_LISTINGS: Final = (
    ("SPY", "State Street SPDR S&P 500 ETF Trust", "NYSE Arca", "etf"),
    ("QQQ", "Invesco QQQ Trust, Series 1", "NASDAQ", "etf"),
    ("DIA", "State Street SPDR Dow Jones Industrial Average ETF Trust", "NYSE Arca", "etf"),
    ("IWM", "iShares Russell 2000 ETF", "NYSE Arca", "etf"),
    ("TLT", "iShares 20+ Year Treasury Bond ETF", "NASDAQ", "etf"),
    ("GLD", "SPDR Gold Shares", "NYSE Arca", "etf"),
    ("^SPX", "S&P 500 Index", "S&P Dow Jones", "index"),
    ("^DJI", "Dow Jones Industrial Average", "S&P Dow Jones", "index"),
    ("^IXIC", "Nasdaq Composite", "NASDAQ", "index"),
    ("^NDX", "Nasdaq 100", "NASDAQ", "index"),
    ("BTC-USD", "Bitcoin / US Dollar", "COINBASE", "crypto"),
    ("ETH-USD", "Ether / US Dollar", "COINBASE", "crypto"),
    ("SOL-USD", "Solana / US Dollar", "COINBASE", "crypto"),
)

WELL_KNOWN: Final[Mapping[str, SearchHit]] = {
    symbol: SearchHit(symbol=symbol, name=name, exchange=exchange, asset_class=asset_class)
    for symbol, name, exchange, asset_class in _LISTINGS
}

MAIN_CRYPTO_PAIRS: Final = tuple(symbol for symbol, hit in WELL_KNOWN.items() if hit.asset_class == "crypto")

#: The indices of the market overview, as it calls them. They cannot be traded.
MARKET_INDICES: Final[tuple[tuple[str, str], ...]] = (
    ("^SPX", "S&P 500"),
    ("^DJI", "Dow Jones Industrial Average"),
    ("^IXIC", "Nasdaq Composite"),
)
