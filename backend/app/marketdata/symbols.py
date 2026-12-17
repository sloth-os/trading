"""Canonical symbols.

The platform stores one spelling per instrument:

=====================  ==========================================================================
Kind                   Canonical form
=====================  ==========================================================================
US stock or ETF        upper-case ticker: ``AAPL``, ``SPY``
Share class            Nasdaq / CQS dot style: ``BRK.B`` (accepted: ``brk-b``, ``BRK/B``, ``BRK B``)
Index                  caret prefix: ``^SPX``, ``^DJI``, ``^IXIC`` (aliases such as ``^GSPC`` map here)
Crypto pair            ``BASE-QUOTE``: ``BTC-USD`` (accepted: ``btcusd``, ``BTC/USD``, ``BTC_USD``)
Synthetic instrument   reserved ``SYN-`` prefix: ``SYN-ALFA`` (accepted: ``syn alfa``, ``SYN_ALFA``)
=====================  ==========================================================================

Every canonical symbol matches :data:`app.quant.spec.SYMBOL_PATTERN`. Provider adapters translate the
canonical form into their own dialect; nothing else in the platform should handle other spellings.
"""

from __future__ import annotations

import re
from typing import Final

from app.quant.spec import SYMBOL_PATTERN

_SPEC_RE: Final = re.compile(SYMBOL_PATTERN)

SYNTHETIC_PREFIX: Final = "SYN-"

_TICKER_RE: Final = re.compile(r"[A-Z]{1,6}")
_CLASS_SHARE_RE: Final = re.compile(r"([A-Z]{1,5})[.\-/ ]([A-Z])")
_INDEX_RE: Final = re.compile(r"\^[A-Z0-9]{1,10}")
_SYNTHETIC_RE: Final = re.compile(r"SYN[\-_ ]([A-Z0-9]{1,12})")
_SYNTHETIC_CANONICAL_RE: Final = re.compile(r"SYN-[A-Z0-9]{1,12}")
_PAIR_RE: Final = re.compile(r"([A-Z0-9]{2,10})[\-/_ ]([A-Z]{3,4})")

#: Currencies a crypto pair may be quoted in.
CRYPTO_QUOTES: Final = frozenset({"USD", "USDT", "USDC"})

#: Bases recognised in the separator-less spelling (``btcusd``). With a separator any base is accepted.
_CRYPTO_BASES: Final = frozenset(
    {
        "AAVE", "ADA", "ALGO", "ATOM", "AVAX", "BCH", "BNB", "BTC", "DOGE", "DOT", "ETC", "ETH", "FIL",
        "LINK", "LTC", "MATIC", "NEAR", "SHIB", "SOL", "TRX", "UNI", "XLM", "XMR", "XRP",
    }
)  # fmt: skip

#: Other vendors' names for the indices the platform knows, without the caret.
_INDEX_ALIASES: Final = {
    "GSPC": "SPX",
    "INX": "SPX",
    "SP500": "SPX",
    "DJIA": "DJI",
    "DJX": "DJI",
    "COMP": "IXIC",
    "COMPQ": "IXIC",
    "NASDAQ": "IXIC",
    "NDX100": "NDX",
    "RUT2000": "RUT",
}

#: Widely held US exchange-traded funds; tickers alone do not tell a fund from a stock.
_KNOWN_ETFS: Final = frozenset(
    {
        "AGG", "ARKK", "BND", "DIA", "EEM", "EFA", "GLD", "HYG", "IEF", "IEFA", "IEMG", "IJH", "IJR", "IVV",
        "IWM", "LQD", "QQQ", "SCHD", "SHY", "SLV", "SMH", "SPY", "TLT", "USO", "VEA", "VNQ", "VOO", "VTI",
        "VTV", "VUG", "VWO", "VXUS", "XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV",
        "XLY",
    }
)  # fmt: skip


def _crypto_pair(text: str) -> str | None:
    match = _PAIR_RE.fullmatch(text)
    if match and match[2] in CRYPTO_QUOTES:
        return f"{match[1]}-{match[2]}"
    for quote in ("USDT", "USDC", "USD"):
        base = text.removesuffix(quote)
        if base != text and base in _CRYPTO_BASES:
            return f"{base}-{quote}"
    return None


def normalize_symbol(text: str) -> str:
    """The canonical symbol for a user-supplied spelling.

    Raises ``ValueError`` when the text cannot be a symbol the platform handles (US tickers and share
    classes, indices, crypto pairs and synthetic tickers). Normalization is purely syntactic: it does
    not check that the instrument exists.
    """
    cleaned = " ".join(text.strip().upper().split())
    if cleaned.startswith("$") and not cleaned.startswith("$$"):
        cleaned = cleaned[1:]  # cashtag
    if not cleaned:
        raise ValueError("empty symbol")

    canonical: str | None = None
    if cleaned.startswith("^"):
        if _INDEX_RE.fullmatch(cleaned):
            canonical = "^" + _INDEX_ALIASES.get(cleaned[1:], cleaned[1:])
    elif synthetic := _SYNTHETIC_RE.fullmatch(cleaned):
        canonical = SYNTHETIC_PREFIX + synthetic[1]
    elif pair := _crypto_pair(cleaned):
        canonical = pair
    elif share := _CLASS_SHARE_RE.fullmatch(cleaned):
        canonical = f"{share[1]}.{share[2]}"
    elif _TICKER_RE.fullmatch(cleaned):
        canonical = cleaned

    if canonical is None or not _SPEC_RE.fullmatch(canonical):
        raise ValueError(f"not a valid symbol: {text.strip()[:40]!r}")
    return canonical


def is_valid_symbol(symbol: str) -> bool:
    """True when ``symbol`` is already in canonical form."""
    try:
        return normalize_symbol(symbol) == symbol
    except ValueError:
        return False


def is_synthetic_symbol(symbol: str) -> bool:
    return _SYNTHETIC_CANONICAL_RE.fullmatch(symbol) is not None


def is_crypto_symbol(symbol: str) -> bool:
    base, sep, quote = symbol.partition("-")
    return bool(sep) and quote in CRYPTO_QUOTES and base != "SYN" and base.isalnum()


def guess_asset_class(symbol: str) -> str:
    """Best guess of the asset class from the symbol alone: ``index``, ``synthetic``, ``crypto``, ``etf``
    (a list of widely held funds) or ``equity``. Accepts any spelling :func:`normalize_symbol` accepts
    and raises ``ValueError`` otherwise. Reference data from a provider takes precedence over this guess.
    """
    canonical = normalize_symbol(symbol)
    if canonical.startswith("^"):
        return "index"
    if is_synthetic_symbol(canonical):
        return "synthetic"
    if is_crypto_symbol(canonical):
        return "crypto"
    if canonical in _KNOWN_ETFS:
        return "etf"
    return "equity"
