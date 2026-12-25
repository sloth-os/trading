"""Deterministic synthetic market data.

A complete fictional market that needs no network: daily bars, minute bars, quotes and dividends for a
built-in universe of ``SYN-XXXX`` instruments and deterministic stand-in data for any other symbol.

Guarantees
----------
* **Bit-exact.** The price path uses integer arithmetic only and draws randomness from BLAKE2b hashes of
  text keys: no floats, no ``random``, no ``hash()``. Output is identical on every platform, process
  and Python version. Python's floor division of negative integers is part of the definition.
* **Random access.** A bar is a pure function of ``(seed, symbol, session)``; it does not depend on what
  was requested before or on which other symbols exist. Price paths are integrated outward from a fixed
  anchor session (:data:`REF_DATE`), where the close equals the instrument's reference price.
* **Hierarchical consistency.** Minute bars aggregate exactly to the daily bar (open, high, low, close
  and volume) and a quote lies inside the minute bar that contains its instant.
* **Versioned.** :data:`SYNTH_VERSION` is part of every hash key. Sessions are numbered with the trading
  calendar of the instrument (``XNYS`` or ``24x7``), so a calendar data update that changes *past*
  sessions shifts later prices and must come with a version bump (a test pins the session history).

Units: returns are integers in parts per million. The price path is integrated in 1e-8 USD, fine
enough that integer truncation does not bias even prices of a few cents. Published prices are rounded
to cents (as integers in 1e-4 USD, :data:`PIP` per dollar) and converted to ``float`` only at the very
end, so rounding never accumulates in the path.

Model
-----
Each calendar has one market factor per session (shared by all its instruments) and a slowly varying
volatility regime. An instrument's daily return is ``drift + beta * market + idiosyncratic shock``
(2 % of the shocks are three times larger: fat tails), split into an overnight gap and an intraday move.
Volume rises with the absolute return and the regime. Instruments on the 24x7 calendar have no gap.
Dividends are cash events that do not move the price path, which therefore is the platform's canonical
split-adjusted, not dividend-adjusted basis; the generator produces no splits.

Hash keys are ``"|"``-joined text: ``synth-v1|<seed>|mkt|<calendar>|<k>`` for the market factor,
``synth-v1|<seed>|sym|<symbol>|<field>[|<k>[|<minute>]]`` for everything belonging to an instrument.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import math
import struct
import threading
from array import array
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any, ClassVar, Final

import numpy as np

from app.core.clock import ensure_utc, utcnow
from app.marketdata.calendar import AlwaysOpenCalendar, XNYSCalendar, get_calendar
from app.marketdata.providers.base import (
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    BaseProvider,
    Capability,
    SymbolNotSupportedError,
)
from app.marketdata.symbols import SYNTHETIC_PREFIX, guess_asset_class, normalize_symbol
from app.marketdata.types import (
    ASSET_CLASSES,
    CALENDAR_24X7,
    CALENDAR_XNYS,
    TIMEFRAME_DAILY,
    ActionData,
    BarData,
    FloatArray,
    InstrumentRef,
    QuoteData,
    SearchHit,
    date_to_epoch,
)

SYNTH_VERSION: Final = 1
SOURCE: Final = "synthetic"
EXCHANGE: Final = "SYNTH"

PIP: Final = 10_000
PPM: Final = 1_000_000
#: Anchor session: every instrument closes at its reference price on this date.
REF_DATE: Final = date(2020, 1, 2)
#: The generator answers for this range of dates; requests are clipped to it.
FIRST_DATE: Final = date(1990, 1, 1)
LAST_DATE: Final = date(2099, 12, 31)
#: Quotes start a week later, so that the session a quote refers to and the one before it are in range.
_FIRST_QUOTE_DATE: Final = FIRST_DATE + timedelta(days=7)

Seed = int | str

_TAG: Final = f"synth-v{SYNTH_VERSION}"
_CENT: Final = PIP // 100
#: The price path is kept in units of 1e-8 USD: this many path units per pip.
_PATH_SCALE: Final = 10_000
_MIN_PRICE: Final = _CENT * _PATH_SCALE  # one cent, in path units
_MAX_PRICE: Final = 1_000_000 * PIP * _PATH_SCALE
_MARKET_SIGMA_PPM: Final = 10_000  # daily sigma of a market factor: 1 %
_JUMP_NORM_MILLI: Final = 1077  # 1000 * sqrt(0.98 + 0.02 * 9): keeps the variance despite the jumps
_REGIME_RMS_MILLI: Final = 1230  # RMS of the raw regime multiplier
_REGIME_KNOT_SESSIONS: Final = 40
_RETURN_LIMIT_PPM: Final = 350_000
_BRIDGE_NOISE_DIVISOR: Final = 12_000
_MINUTE: Final = 60
_INTRADAY_TIMEFRAMES: Final = {"1m": 1, "5m": 5}
#: Annual volatility in percent -> daily sigma in ppm: ``pct * 10_000 * factor // 1000`` with
#: ``factor / 1000`` close to ``1 / sqrt(sessions per year)``.
_VOL_FACTOR: Final = {CALENDAR_XNYS: 63, CALENDAR_24X7: 52}
_SESSIONS_PER_YEAR: Final = {CALENDAR_XNYS: 252, CALENDAR_24X7: 365}

KIND_STOCK: Final = "stock"
KIND_ETF: Final = "etf"
KIND_INDEX: Final = "index"
KIND_CRYPTO: Final = "crypto"

# --------------------------------------------------------------------------- hash primitives

#: Twelve big-endian unsigned 16-bit integers.
_TWELVE_WORDS: Final = struct.Struct(">12H")


def _hash64(key: str) -> int:
    return int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big")


def _gauss(key: str) -> int:
    words: tuple[int, ...] = _TWELVE_WORDS.unpack(hashlib.blake2b(key.encode(), digest_size=24).digest())
    return (sum(words) - 6 * 65535) * 1000 // 65536


def u64(*parts: object) -> int:
    """A uniform 64-bit integer derived from the ``"|"``-joined text of ``parts``."""
    return _hash64("|".join(map(str, parts)))


def uniform_int(n: int, *parts: object) -> int:
    """A uniform integer in ``[0, n)`` (the modulo bias is negligible for ``n`` far below 2**64)."""
    return u64(*parts) % n


def gauss_milli(*parts: object) -> int:
    """An approximately standard normal value in units of 1e-3: the Irwin-Hall sum of twelve uniform
    16-bit integers, computed exactly."""
    return _gauss("|".join(map(str, parts)))


def _seed_text(seed: Seed) -> str:
    text = str(seed)
    if not text or "|" in text or len(text) > 64:
        raise ValueError("a synthetic market seed is a non-empty text of at most 64 characters without '|'")
    return text


def _round_cents(pips: int) -> int:
    return (pips + _CENT // 2) // _CENT * _CENT


def _publish(units: int) -> int:
    """A path price as pips rounded to whole cents."""
    cent = _CENT * _PATH_SCALE
    return (units + cent // 2) // cent * _CENT


def _clamp_price(units: int) -> int:
    return max(_MIN_PRICE, min(_MAX_PRICE, units))


# --------------------------------------------------------------------------- instruments


@dataclass(frozen=True, slots=True)
class SyntheticListing:
    """Reference data of a synthetic instrument (independent of the seed)."""

    symbol: str
    name: str
    #: ``stock`` | ``etf`` | ``index`` | ``crypto``: what the instrument behaves like.
    kind: str
    sector: str
    #: Asset class published to the platform: ``synthetic`` for the built-in universe, the guessed
    #: class for stand-ins of other symbols.
    asset_class: str
    #: ``XNYS`` or ``24x7``.
    calendar: str
    builtin: bool


@dataclass(frozen=True, slots=True)
class SyntheticParams:
    """Everything that defines the price process of one instrument for one seed."""

    listing: SyntheticListing
    #: Close on :data:`REF_DATE` in pips.
    ref_price: int
    #: Expected return per session in ppm (includes the volatility-drag compensation).
    drift_ppm: int
    #: Idiosyncratic sigma per session in ppm.
    idio_sigma_ppm: int
    #: Loading on the market factor in 1e-3.
    beta_milli: int
    base_volume: int
    spread_bps: int
    #: Annual dividend yield in basis points; 0 = pays no dividend.
    dividend_yield_bps: int

    @property
    def symbol(self) -> str:
        return self.listing.symbol

    @property
    def market_sigma_ppm(self) -> int:
        return self.beta_milli * _MARKET_SIGMA_PPM // 1000

    @property
    def annual_volatility(self) -> float:
        """Approximate annualised volatility of the daily returns (for display)."""
        daily = math.hypot(self.idio_sigma_ppm, self.market_sigma_ppm) / PPM
        return round(daily * math.sqrt(_SESSIONS_PER_YEAR[self.listing.calendar]), 4)


@dataclass(frozen=True, slots=True)
class _Preset:
    """Pinned parameters: price in cents on the anchor date, target annual volatility in percent
    (0 = pure market factor), beta in 1e-3 and dividend yield in basis points."""

    name: str
    kind: str
    sector: str
    price_cents: int
    vol_pct: int
    beta_milli: int
    yield_bps: int


def _builtin(
    code: str, name: str, kind: str, sector: str, price: int, vol: int, beta: int, div: int
) -> tuple[str, _Preset]:
    return SYNTHETIC_PREFIX + code, _Preset(name, kind, sector, price, vol, beta, div)


_TECH, _HEALTH, _FIN = "Technology", "Health Care", "Financials"
_DISC, _STAPLES, _IND = "Consumer Discretionary", "Consumer Staples", "Industrials"
_ENERGY, _UTIL, _MAT = "Energy", "Utilities", "Materials"
_COMM, _REAL, _BROAD, _DIGITAL = "Communication Services", "Real Estate", "Broad Market", "Digital Assets"

#: The built-in universe: fictional companies, funds, one index and two always-open digital assets.
_BUILTIN: Final[dict[str, _Preset]] = dict(
    [
        _builtin("ALFA", "Alfa Robotics", KIND_STOCK, _TECH, 8450, 34, 1350, 0),
        _builtin("BYTE", "Bytefield Systems", KIND_STOCK, _TECH, 14200, 28, 1200, 60),
        _builtin("CHIP", "Chipwright Semiconductor", KIND_STOCK, _TECH, 6100, 38, 1600, 0),
        _builtin("CLOU", "Cloudharbor Software", KIND_STOCK, _TECH, 21500, 36, 1300, 0),
        _builtin("QBIT", "Qubit Dynamics", KIND_STOCK, _TECH, 4850, 46, 1700, 0),
        _builtin("HELX", "Helix Therapeutics", KIND_STOCK, _HEALTH, 7400, 40, 900, 0),
        _builtin("MEDI", "Meridian Medical Devices", KIND_STOCK, _HEALTH, 11800, 22, 800, 110),
        _builtin("VITA", "Vitacore Pharma", KIND_STOCK, _HEALTH, 7300, 19, 650, 290),
        _builtin("BANK", "Banyan Trust Bank", KIND_STOCK, _FIN, 5200, 25, 1150, 310),
        _builtin("INSU", "Ironshore Insurance", KIND_STOCK, _FIN, 9600, 20, 850, 220),
        _builtin("PAYS", "Paystream Financial", KIND_STOCK, _FIN, 18800, 27, 1100, 50),
        _builtin("LEND", "Lendwell Capital", KIND_STOCK, _FIN, 2900, 33, 1400, 180),
        _builtin("AUTO", "Autonova Motors", KIND_STOCK, _DISC, 11200, 42, 1650, 0),
        _builtin("SHOP", "Shopfront Retail", KIND_STOCK, _DISC, 12700, 26, 1000, 140),
        _builtin("TRVL", "Travelline Leisure", KIND_STOCK, _DISC, 4400, 38, 1450, 0),
        _builtin("GAME", "Gamewright Studios", KIND_STOCK, _DISC, 6700, 35, 1050, 0),
        _builtin("FOOD", "Foodbridge Brands", KIND_STOCK, _STAPLES, 5800, 16, 550, 330),
        _builtin("BREW", "Brewster Beverages", KIND_STOCK, _STAPLES, 4900, 17, 600, 300),
        _builtin("HOME", "Homestead Goods", KIND_STOCK, _STAPLES, 10300, 18, 600, 260),
        _builtin("AERO", "Aerolith Aerospace", KIND_STOCK, _IND, 23400, 27, 1100, 130),
        _builtin("RAIL", "Railspan Logistics", KIND_STOCK, _IND, 16100, 22, 950, 190),
        _builtin("MACH", "Machina Industrial", KIND_STOCK, _IND, 8800, 26, 1150, 170),
        _builtin("OILX", "Oilex Petroleum", KIND_STOCK, _ENERGY, 6400, 30, 1050, 400),
        _builtin("SOLR", "Solaris Renewables", KIND_STOCK, _ENERGY, 3600, 44, 1500, 0),
        _builtin("PIPE", "Pipeway Midstream", KIND_STOCK, _ENERGY, 3100, 24, 800, 390),
        _builtin("GRID", "Gridpoint Utilities", KIND_STOCK, _UTIL, 7100, 16, 450, 350),
        _builtin("AQUA", "Aquaterra Water", KIND_STOCK, _UTIL, 5500, 18, 500, 240),
        _builtin("STEL", "Steelmark Metals", KIND_STOCK, _MAT, 4100, 34, 1300, 150),
        _builtin("CHEM", "Chemwell Materials", KIND_STOCK, _MAT, 9200, 23, 1000, 230),
        _builtin("REIT", "Keystone Square Properties", KIND_STOCK, _REAL, 6600, 22, 850, 380),
        _builtin("TELE", "Telemont Communications", KIND_STOCK, _COMM, 3800, 18, 600, 400),
        _builtin("MDIA", "Mediaforge Entertainment", KIND_STOCK, _COMM, 10900, 30, 1100, 0),
        _builtin("MKTX", "Synthetic Total Market ETF", KIND_ETF, _BROAD, 31200, 0, 1000, 150),
        _builtin("TECX", "Synthetic Technology Sector ETF", KIND_ETF, _TECH, 14600, 22, 1250, 60),
        _builtin("DIVX", "Synthetic Dividend Leaders ETF", KIND_ETF, _BROAD, 8900, 14, 800, 320),
        _builtin("SMLX", "Synthetic Small Cap ETF", KIND_ETF, _BROAD, 15700, 21, 1150, 110),
        _builtin("LOWV", "Synthetic Low Volatility ETF", KIND_ETF, _BROAD, 6200, 12, 650, 210),
        _builtin("INDX", "Synthetic Composite Index", KIND_INDEX, _BROAD, 312_000, 0, 1000, 0),
        _builtin("COIN", "Synthcoin", KIND_CRYPTO, _DIGITAL, 720_000, 65, 3000, 0),
        _builtin("TOKN", "Tokenium", KIND_CRYPTO, _DIGITAL, 13_500, 85, 3400, 0),
    ]
)

#: Follows the symbol in the name of a stand-in.
STAND_IN_LABEL: Final = " (synthetic stand-in)"

#: Stand-ins for well-known real symbols, pinned near their split-adjusted level on the anchor date so
#: that a synthetic market looks familiar. The data is fiction and is labelled as such.
_STAND_INS: Final[dict[str, _Preset]] = {
    symbol: _Preset(f"{symbol}{STAND_IN_LABEL}", kind, "", price, vol, beta, div)
    for symbol, kind, price, vol, beta, div in (
        ("AAPL", KIND_STOCK, 7509, 28, 1200, 60),
        ("MSFT", KIND_STOCK, 16062, 26, 1100, 80),
        ("NVDA", KIND_STOCK, 600, 50, 1800, 0),
        ("AMZN", KIND_STOCK, 9490, 32, 1250, 0),
        ("GOOGL", KIND_STOCK, 6843, 28, 1100, 0),
        ("META", KIND_STOCK, 20978, 36, 1300, 0),
        ("TSLA", KIND_STOCK, 2868, 55, 1900, 0),
        ("JPM", KIND_STOCK, 14109, 24, 1100, 260),
        ("BRK.B", KIND_STOCK, 22839, 19, 850, 0),
        ("JNJ", KIND_STOCK, 14597, 17, 600, 270),
        ("XOM", KIND_STOCK, 7090, 27, 950, 400),
        ("KO", KIND_STOCK, 5499, 15, 600, 300),
        ("PG", KIND_STOCK, 12341, 17, 550, 250),
        ("WMT", KIND_STOCK, 3965, 19, 550, 150),
        ("V", KIND_STOCK, 19112, 24, 1000, 70),
        ("DIS", KIND_STOCK, 14820, 27, 1100, 0),
        ("AMD", KIND_STOCK, 4910, 52, 1700, 0),
        ("INTC", KIND_STOCK, 6084, 33, 1150, 200),
        ("BAC", KIND_STOCK, 3564, 28, 1300, 230),
        ("SPY", KIND_ETF, 32487, 0, 1000, 150),
        ("QQQ", KIND_ETF, 21616, 20, 1150, 60),
        ("IWM", KIND_ETF, 16560, 22, 1150, 120),
        ("DIA", KIND_ETF, 28800, 0, 950, 190),
        ("VTI", KIND_ETF, 16400, 0, 1000, 160),
        ("^SPX", KIND_INDEX, 325_785, 0, 1000, 0),
        ("^DJI", KIND_INDEX, 2_886_880, 0, 950, 0),
        ("^IXIC", KIND_INDEX, 909_219, 20, 1150, 0),
        ("^NDX", KIND_INDEX, 887_222, 20, 1150, 0),
        ("BTC-USD", KIND_CRYPTO, 698_500, 65, 3000, 0),
        ("ETH-USD", KIND_CRYPTO, 12_740, 85, 3400, 0),
    )
}

_KIND_OF_ASSET_CLASS: Final = {"equity": KIND_STOCK, "etf": KIND_ETF, "index": KIND_INDEX, "crypto": KIND_CRYPTO}
_ASSET_CLASS_OF_KIND: Final = {kind: asset_class for asset_class, kind in _KIND_OF_ASSET_CLASS.items()}


def _make_listing(symbol: str, preset: _Preset | None) -> SyntheticListing:
    guessed = guess_asset_class(symbol)
    if preset is not None:
        name, kind, sector = preset.name, preset.kind, preset.sector
    elif guessed == "synthetic":
        name, kind, sector = f"Synthetic {symbol.removeprefix(SYNTHETIC_PREFIX)}", KIND_STOCK, ""
    else:
        name, kind, sector = f"{symbol}{STAND_IN_LABEL}", _KIND_OF_ASSET_CLASS[guessed], ""
    return SyntheticListing(
        symbol=symbol,
        name=name,
        kind=kind,
        sector=sector,
        asset_class="synthetic" if guessed == "synthetic" else _ASSET_CLASS_OF_KIND[kind],
        calendar=CALENDAR_24X7 if kind == KIND_CRYPTO else CALENDAR_XNYS,
        builtin=symbol in _BUILTIN,
    )


@lru_cache(maxsize=4096)
def _listing_of_canonical(symbol: str) -> SyntheticListing:
    return _make_listing(symbol, _BUILTIN.get(symbol) or _STAND_INS.get(symbol))


def listing(symbol: str) -> SyntheticListing:
    """Reference data for any symbol (accepts every spelling ``normalize_symbol`` accepts; raises
    ``ValueError`` otherwise). Symbols outside the built-in universe get a labelled stand-in."""
    return _listing_of_canonical(normalize_symbol(symbol))


def universe() -> tuple[SyntheticListing, ...]:
    """The built-in ``SYN-XXXX`` instruments in a stable order."""
    return tuple(_listing_of_canonical(symbol) for symbol in _BUILTIN)


def catalogue() -> frozenset[str]:
    """The symbols that the generator offers on its own: the built-in universe and the pinned stand-ins. It has prices
    for any other symbol as well, and so for the first letters of every one."""
    return frozenset((*_BUILTIN, *_STAND_INS))


def calendar_name(symbol: str) -> str:
    """The trading calendar the generator uses for ``symbol``: ``24x7`` for crypto-like instruments
    (including the built-in ``SYN-COIN`` and ``SYN-TOKN``), ``XNYS`` for everything else."""
    return listing(symbol).calendar


@lru_cache(maxsize=4096)
def _params(seed: str, symbol: str) -> SyntheticParams:
    info = _listing_of_canonical(symbol)
    preset = _BUILTIN.get(symbol) or _STAND_INS.get(symbol)
    prefix = f"{_TAG}|{seed}|sym|{symbol}|"

    def draw(n: int, field: str) -> int:
        return _hash64(prefix + field) % n

    if preset is not None:
        ref_price = preset.price_cents * _CENT
        beta, vol_pct, yield_bps = preset.beta_milli, preset.vol_pct, preset.yield_bps
    elif info.kind == KIND_CRYPTO:
        ref_price = (1 + draw(999, "px")) * PIP
        beta, vol_pct, yield_bps = 1500 + draw(1500, "beta"), 50 + draw(60, "vol"), 0
    elif info.kind == KIND_INDEX:
        ref_price = (500 + draw(9500, "px")) * PIP
        beta, vol_pct, yield_bps = 800 + draw(400, "beta"), 0, 0
    elif info.kind == KIND_ETF:
        ref_price = (5 + draw(495, "px")) * PIP
        beta, vol_pct, yield_bps = 500 + draw(800, "beta"), 8 + draw(12, "vol"), 100 + draw(200, "yield")
    else:
        ref_price = (5 + draw(495, "px")) * PIP
        beta, vol_pct = 400 + draw(1400, "beta"), 15 + draw(45, "vol")
        yield_bps = 50 + draw(351, "yield") if draw(100, "payer") < 60 else 0

    total_sigma = vol_pct * 10_000 * _VOL_FACTOR[info.calendar] // 1000
    market_sigma = beta * _MARKET_SIGMA_PPM // 1000
    idio_sigma = (
        math.isqrt(total_sigma * total_sigma - market_sigma * market_sigma) if total_sigma > market_sigma else 0
    )
    sigma = max(total_sigma, market_sigma)
    return SyntheticParams(
        listing=info,
        ref_price=ref_price,
        drift_ppm=150 + draw(300, "mu") + sigma * sigma // (2 * PPM),
        idio_sigma_ppm=idio_sigma,
        beta_milli=beta,
        base_volume=(1 + draw(60, "vol0")) * (2_000 if info.kind == KIND_CRYPTO else 500_000),
        spread_bps=1 + draw(8, "spr"),
        dividend_yield_bps=yield_bps,
    )


def params(seed: Seed, symbol: str) -> SyntheticParams:
    """The process parameters of ``symbol`` under ``seed``: pinned values for the built-in universe and
    the well-known stand-ins, hash-derived values for every other symbol."""
    return _params(_seed_text(seed), normalize_symbol(symbol))


# --------------------------------------------------------------------------- sessions


def _calendar(name: str) -> XNYSCalendar | AlwaysOpenCalendar:
    return get_calendar(name)


@lru_cache(maxsize=4)
def _anchor_position(calendar: str) -> int:
    return _calendar(calendar).session_position(REF_DATE)


def session_index(calendar: str, day: date) -> int:
    """Signed number of sessions from :data:`REF_DATE` to ``day`` on the named calendar (0 at the
    anchor). A day without a session has the index of the next session."""
    return _calendar(calendar).session_position(day) - _anchor_position(calendar)


def _clip(start: date, end: date) -> tuple[date, date]:
    return max(start, FIRST_DATE), min(end, LAST_DATE)


# --------------------------------------------------------------------------- daily returns and the price path


@lru_cache(maxsize=65_536)
def _market(seed: str, calendar: str, k: int) -> tuple[int, int]:
    """``(regime multiplier in 1e-3, market shock in 1e-3 sigma)`` of session ``k``.

    The regime is value noise with a knot every 40 sessions (0.6 … 2.2), normalised to an RMS of one.
    """
    knot, step = divmod(k, _REGIME_KNOT_SESSIONS)
    prefix = f"{_TAG}|{seed}|regime|{calendar}|"
    left = 600 + (_hash64(f"{prefix}{knot}") % 1600) ** 2 // 1600
    right = 600 + (_hash64(f"{prefix}{knot + 1}") % 1600) ** 2 // 1600
    regime = (left + (right - left) * step // _REGIME_KNOT_SESSIONS) * 1000 // _REGIME_RMS_MILLI
    return regime, _gauss(f"{_TAG}|{seed}|mkt|{calendar}|{k}")


class _Path:
    """Opens, closes and total returns of one instrument, integrated outward from the anchor session.

    Session ``k > 0`` is derived from the close of ``k - 1``; session ``k <= 0`` from its own close
    (the reference price for ``k = 0``, otherwise the previous close implied by ``k + 1``). The value at
    ``k`` therefore never depends on how far the path has been extended.
    """

    def __init__(self, seed: str, spec: SyntheticParams) -> None:
        self._seed = seed
        self._spec = spec
        self._prefix = f"{_TAG}|{seed}|sym|{spec.symbol}|"
        self._gapless = spec.listing.calendar == CALENDAR_24X7
        self._lock = threading.Lock()
        # forward[i] is session i + 1, backward[i] is session -i.
        self._forward: tuple[array[int], array[int], array[int]] = (array("q"), array("q"), array("i"))
        self._backward: tuple[array[int], array[int], array[int]] = (array("q"), array("q"), array("i"))
        self._next_close_backward = spec.ref_price * _PATH_SCALE

    def _returns(self, k: int) -> tuple[int, int, int]:
        """``(total, overnight, intraday)`` return of session ``k`` in ppm."""
        spec, prefix = self._spec, self._prefix
        regime, market = _market(self._seed, spec.listing.calendar, k)
        shock = _gauss(f"{prefix}idio|{k}")
        if _hash64(f"{prefix}jump|{k}") % 100 < 2:
            shock *= 3
        total = (
            spec.drift_ppm
            + spec.market_sigma_ppm * market // 1000 * regime // 1000
            + spec.idio_sigma_ppm * shock // _JUMP_NORM_MILLI * regime // 1000
        )
        total = max(-_RETURN_LIMIT_PPM, min(_RETURN_LIMIT_PPM, total))
        if self._gapless:
            return total, 0, total
        overnight = total * (15 + _hash64(f"{prefix}gapshare|{k}") % 35) // 100
        return total, overnight, total - overnight

    def _extend_forward(self, hi: int) -> None:
        opens, closes, totals = self._forward
        close = closes[-1] if closes else self._spec.ref_price * _PATH_SCALE
        for k in range(len(closes) + 1, hi + 1):
            total, overnight, intraday = self._returns(k)
            open_ = _clamp_price(close + close * overnight // PPM)
            close = _clamp_price(open_ + open_ * intraday // PPM)
            opens.append(open_)
            closes.append(close)
            totals.append(total)

    def _extend_backward(self, lo: int) -> None:
        opens, closes, totals = self._backward
        close = self._next_close_backward
        for k in range(-len(closes), lo - 1, -1):
            total, overnight, intraday = self._returns(k)
            open_ = _clamp_price(close * PPM // (PPM + intraday))
            opens.append(open_)
            closes.append(close)
            totals.append(total)
            close = _clamp_price(open_ * PPM // (PPM + overnight))
        self._next_close_backward = close

    def span(self, lo: int, hi: int) -> list[tuple[int, int, int]]:
        """``(open, close, total return)`` in path units / ppm for the sessions ``lo … hi``."""
        with self._lock:
            if hi > 0:
                self._extend_forward(hi)
            if lo <= 0:
                self._extend_backward(lo)
            out = []
            for k in range(lo, hi + 1):
                opens, closes, totals = self._forward if k > 0 else self._backward
                index = k - 1 if k > 0 else -k
                out.append((opens[index], closes[index], totals[index]))
            return out


class _PathCache:
    """A small least-recently-used cache of price paths, safe to use from several threads."""

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._paths: OrderedDict[tuple[str, str], _Path] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, seed: str, spec: SyntheticParams) -> _Path:
        key = (seed, spec.symbol)
        with self._lock:
            path = self._paths.get(key)
            if path is None:
                path = self._paths[key] = _Path(seed, spec)
                if len(self._paths) > self._capacity:
                    self._paths.popitem(last=False)
            else:
                self._paths.move_to_end(key)
            return path

    def clear(self) -> None:
        with self._lock:
            self._paths.clear()


_PATHS: Final = _PathCache(capacity=256)


def clear_caches() -> None:
    """Drops every memoised path and bar. Results never depend on the caches; this only frees memory."""
    _PATHS.clear()
    _market.cache_clear()
    _intraday.cache_clear()
    _params.cache_clear()


# --------------------------------------------------------------------------- daily bars


@dataclass(frozen=True, slots=True)
class _Day:
    """A published daily bar in pips (every price a whole number of cents)."""

    open: int
    high: int
    low: int
    close: int
    volume: int


def _days(seed: str, spec: SyntheticParams, lo: int, hi: int) -> list[_Day]:
    """Daily bars of the sessions ``lo … hi``."""
    prefix = f"{_TAG}|{seed}|sym|{spec.symbol}|"
    calendar = spec.listing.calendar
    market_sigma = spec.market_sigma_ppm
    wick_sigma = max(spec.idio_sigma_ppm, market_sigma)
    typical_move = max(1, spec.idio_sigma_ppm + market_sigma)
    out = []
    for k, (open_, close, total) in enumerate(_PATHS.get(seed, spec).span(lo, hi), start=lo):
        regime, _ = _market(seed, calendar, k)
        wick = wick_sigma * regime // 1000
        top, bottom = max(open_, close), min(open_, close)
        high = top + top * (abs(_gauss(f"{prefix}hi|{k}")) * wick // 2000) // PPM
        low = bottom - bottom * (abs(_gauss(f"{prefix}lo|{k}")) * wick // 2000) // PPM
        volume = spec.base_volume * (1000 + 3000 * abs(total) // typical_move) // 1000
        volume = volume * (600 + _hash64(f"{prefix}v|{k}") % 900) // 1000 * regime // 1000
        open_, close = _publish(open_), _publish(close)
        out.append(
            _Day(
                open=open_,
                high=max(_publish(min(high, _MAX_PRICE)), open_, close),
                low=min(_publish(max(low, _MIN_PRICE)), open_, close),
                close=close,
                volume=volume,
            )
        )
    return out


def _prices(pips: Sequence[int]) -> FloatArray:
    """Whole-cent pip values as dollars."""
    return np.asarray(pips, dtype=np.int64) // _CENT / 100.0


def daily_bars(seed: Seed, symbol: str, start: date, end: date) -> BarData:
    """Daily bars of every session in ``[start, end]`` (clipped to the generator's date range).

    The function is pure: it also returns sessions that lie in the future of the caller's clock. Use
    :class:`SyntheticProvider` for a view that ends at "now".
    """
    seed_text = _seed_text(seed)
    spec = _params(seed_text, normalize_symbol(symbol))
    start, end = _clip(start, end)
    sessions = _calendar(spec.listing.calendar).sessions_between(start, end) if start <= end else []
    if not sessions:
        return BarData(symbol=spec.symbol, timeframe=TIMEFRAME_DAILY, source=SOURCE)
    first = session_index(spec.listing.calendar, sessions[0])
    days = _days(seed_text, spec, first, first + len(sessions) - 1)
    return BarData(
        symbol=spec.symbol,
        timeframe=TIMEFRAME_DAILY,
        ts=np.asarray([date_to_epoch(day) for day in sessions], dtype=np.int64),
        open=_prices([day.open for day in days]),
        high=_prices([day.high for day in days]),
        low=_prices([day.low for day in days]),
        close=_prices([day.close for day in days]),
        volume=np.asarray([day.volume for day in days], dtype=np.float64),
        source=SOURCE,
    )


# --------------------------------------------------------------------------- intraday


def _bridge(prefix: str, k: int, minutes: int, day: _Day) -> tuple[array[int], array[int]]:
    """Minute closes (pips) and volumes that aggregate exactly to ``day``.

    The close path is pinned to the open before the first minute, to the close at the last minute and,
    where they are not already the open or the close, to the high and the low at two hashed minutes.
    Between two pins it is a straight line plus bridge noise that vanishes at both pins, rounded to
    cents and clipped to ``[low, high]``. Volume follows a U-shaped profile with exact integer
    allocation (the remainder goes to the last minute).
    """
    at_high = _hash64(f"{prefix}thi|{k}") % minutes
    at_low = _hash64(f"{prefix}tlo|{k}") % minutes
    if at_low == at_high:
        at_low = (at_high + minutes // 2) % minutes
    pins = {-1: day.open, minutes - 1: day.close}
    if day.high > max(day.open, day.close):
        pins[min(at_high, minutes - 2)] = day.high
    if day.low < min(day.open, day.close):
        at_low = min(at_low, minutes - 2)
        if at_low in pins:
            at_low = at_low - 1 if at_low > 0 else at_low + 1
        pins[at_low] = day.low

    noise_key = f"{prefix}n|{k}|"
    scale = max(_CENT, day.high - day.low)
    closes = array("q", bytes(8 * minutes))
    ordered = sorted(pins)
    for left, right in itertools.pairwise(ordered):
        price_left, price_right = pins[left], pins[right]
        noise_left, noise_right = _gauss(f"{noise_key}{left}"), _gauss(f"{noise_key}{right}")
        span = right - left
        for minute in range(left + 1, right):
            line = price_left + (price_right - price_left) * (minute - left) // span
            noise = _gauss(f"{noise_key}{minute}") - (noise_left + (noise_right - noise_left) * (minute - left) // span)
            closes[minute] = min(day.high, max(day.low, _round_cents(line + noise * scale // _BRIDGE_NOISE_DIVISOR)))
        closes[right] = price_right

    weight_key = f"{prefix}w|{k}|"
    square = minutes * minutes
    weights = [
        (1000 + 6000 * (2 * minute - minutes) ** 2 // square) * (700 + _hash64(f"{weight_key}{minute}") % 600)
        for minute in range(minutes)
    ]
    total_weight = sum(weights)
    volumes = array("q", (day.volume * weight // total_weight for weight in weights))
    volumes[-1] += day.volume - sum(volumes)
    return closes, volumes


@dataclass(frozen=True, slots=True)
class _Intraday:
    """One session at minute resolution."""

    #: Epoch seconds of the first minute.
    start_ts: int
    day: _Day
    closes: array[int]
    volumes: array[int]

    def minute_open(self, minute: int) -> int:
        return self.day.open if minute == 0 else self.closes[minute - 1]


@lru_cache(maxsize=512)
def _intraday(seed: str, symbol: str, ordinal: int) -> _Intraday | None:
    """The minute path of the session on the day with the given ordinal; ``None`` without a session."""
    spec = _params(seed, symbol)
    day = date.fromordinal(ordinal)
    session = _calendar(spec.listing.calendar).session(day)
    if session is None:
        return None
    k = session_index(spec.listing.calendar, day)
    bar = _days(seed, spec, k, k)[0]
    minutes = int((session.close - session.open).total_seconds()) // _MINUTE
    closes, volumes = _bridge(f"{_TAG}|{seed}|sym|{symbol}|", k, minutes, bar)
    return _Intraday(start_ts=int(session.open.timestamp()), day=bar, closes=closes, volumes=volumes)


def _minute_bar_data(symbol: str, intraday: _Intraday, timeframe: str, completed: int | None, source: str) -> BarData:
    """Bars of ``timeframe`` built from the first ``completed`` minutes (all when ``None``); a bar
    spanning several minutes is included only when all its minutes are."""
    width = _INTRADAY_TIMEFRAMES[timeframe]
    total = len(intraday.closes)
    count = (total if completed is None else max(0, min(completed, total))) // width
    if count == 0:
        return BarData(symbol=symbol, timeframe=timeframe, source=source)
    closes = np.asarray(intraday.closes[: count * width], dtype=np.int64).reshape(count, width)
    opens = np.concatenate(([intraday.day.open], closes.reshape(-1)[:-1])).reshape(count, width)
    volumes = np.asarray(intraday.volumes[: count * width], dtype=np.int64).reshape(count, width)
    return BarData(
        symbol=symbol,
        timeframe=timeframe,
        ts=intraday.start_ts + _MINUTE * width * np.arange(count, dtype=np.int64),
        open=opens[:, 0] // _CENT / 100.0,
        high=np.maximum(opens, closes).max(axis=1) // _CENT / 100.0,
        low=np.minimum(opens, closes).min(axis=1) // _CENT / 100.0,
        close=closes[:, -1] // _CENT / 100.0,
        volume=volumes.sum(axis=1).astype(np.float64),
        source=source,
    )


def _check_timeframe(timeframe: str) -> None:
    if timeframe not in _INTRADAY_TIMEFRAMES:
        raise ValueError(f"unsupported intraday timeframe {timeframe!r}")


def minute_bars(seed: Seed, symbol: str, day: date, *, timeframe: str = "1m", until: datetime | None = None) -> BarData:
    """Intraday bars of the session on ``day``: 390 one-minute bars on a regular XNYS session, 210 on a
    shortened one, 1,440 on the 24x7 calendar; empty when ``day`` has no session.

    Bars are keyed by the epoch second at which they start and aggregate exactly to the daily bar.
    ``timeframe`` is ``"1m"`` or ``"5m"``. With ``until`` only bars that ended at or before that instant
    are returned (the view of a clock inside the session).
    """
    _check_timeframe(timeframe)
    seed_text = _seed_text(seed)
    canonical = normalize_symbol(symbol)
    intraday = _intraday(seed_text, canonical, day.toordinal()) if FIRST_DATE <= day <= LAST_DATE else None
    if intraday is None:
        return BarData(symbol=canonical, timeframe=timeframe, source=SOURCE)
    completed = None if until is None else (int(ensure_utc(until).timestamp()) - intraday.start_ts) // _MINUTE
    return _minute_bar_data(canonical, intraday, timeframe, completed, SOURCE)


def intraday_from_daily(
    seed: Seed,
    symbol: str,
    day: date,
    *,
    open: float,
    high: float,
    low: float,
    close: float,
    volume: float,
    timeframe: str = "1m",
    source: str = "synthetic-intraday",
) -> BarData:
    """A deterministic fictional minute path inside a **given** daily bar (hybrid replay).

    The result opens, peaks, bottoms and closes at the given prices and trades the given volume; only
    the path in between is generated. Prices are rounded to cents, the volume to whole units, and a
    high or low that does not contain the open and the close is widened. Returns an empty series when
    ``day`` is not a session of the symbol's calendar. Such bars are simulated: label them and never
    present them as historical intraday data.
    """
    _check_timeframe(timeframe)
    seed_text = _seed_text(seed)
    spec = _params(seed_text, normalize_symbol(symbol))
    session = _calendar(spec.listing.calendar).session(day)
    values = (open, high, low, close, volume)
    if not all(math.isfinite(value) for value in values) or min(open, high, low, close) <= 0 or volume < 0:
        raise ValueError("a daily bar needs finite positive prices and a non-negative volume")
    if session is None:
        return BarData(symbol=spec.symbol, timeframe=timeframe, source=source)
    open_, high_, low_, close_ = (
        _publish(_clamp_price(round(value * PIP * _PATH_SCALE))) for value in (open, high, low, close)
    )
    bar = _Day(
        open=open_,
        high=max(high_, open_, close_),
        low=min(low_, open_, close_),
        close=close_,
        volume=round(volume),
    )
    k = session_index(spec.listing.calendar, day)
    minutes = int((session.close - session.open).total_seconds()) // _MINUTE
    closes, volumes = _bridge(f"{_TAG}|{seed_text}|sym|{spec.symbol}|", k, minutes, bar)
    intraday = _Intraday(start_ts=int(session.open.timestamp()), day=bar, closes=closes, volumes=volumes)
    return _minute_bar_data(spec.symbol, intraday, timeframe, None, source)


# --------------------------------------------------------------------------- quotes


def _dollars(pips: int) -> float:
    return pips // _CENT / 100.0


def quote_at(seed: Seed, symbol: str, at: datetime) -> QuoteData:
    """The quote at the instant ``at``.

    Inside a session the price moves linearly from the open to the close of the current minute bar
    (rounded to cents), and ``open`` / ``high`` / ``low`` / ``volume`` describe the session so far.
    Outside a session the quote is the close of the last completed session with that session's bar.
    ``prev_close`` is always the close of the session before. Bid and ask are whole cents around the
    price, at least one cent apart. Raises ``ValueError`` outside the generator's date range.
    """
    seed_text = _seed_text(seed)
    spec = _params(seed_text, normalize_symbol(symbol))
    calendar = _calendar(spec.listing.calendar)
    at = ensure_utc(at)
    if not _FIRST_QUOTE_DATE <= at.date() <= LAST_DATE:
        raise ValueError(f"{at.date().isoformat()} is outside the synthetic market's date range")

    session = calendar.session_at(at)
    intraday = _intraday(seed_text, spec.symbol, session.day.toordinal()) if session is not None else None
    if session is not None and intraday is not None:
        minute, second = divmod(int((at - session.open).total_seconds()), _MINUTE)
        minute_open, minute_close = intraday.minute_open(minute), intraday.closes[minute]
        price = _round_cents(minute_open + (minute_close - minute_open) * (second + 1) // _MINUTE)
        seen = intraday.closes[:minute]
        day_open = intraday.day.open
        high = max(day_open, price, max(seen, default=price))
        low = min(day_open, price, min(seen, default=price))
        volume = sum(intraday.volumes[:minute]) + intraday.volumes[minute] * (second + 1) // _MINUTE
        session_day, ts = session.day, at.replace(microsecond=0)
    else:
        completed = calendar.last_completed_session(at)
        closed = calendar.session(completed) if completed is not None else None
        if completed is None or closed is None:
            raise ValueError("no completed session before the requested instant")
        k = session_index(spec.listing.calendar, completed)
        bar = _days(seed_text, spec, k, k)[0]
        price, day_open, high, low, volume = bar.close, bar.open, bar.high, bar.low, bar.volume
        session_day, ts = completed, closed.close

    k = session_index(spec.listing.calendar, session_day)
    prev_close = _days(seed_text, spec, k - 1, k - 1)[0].close
    spread = max(_CENT, _round_cents(price * spec.spread_bps // 10_000))
    bid = price - spread // (2 * _CENT) * _CENT
    return QuoteData(
        symbol=spec.symbol,
        ts=ts,
        observed_at=at,
        price=_dollars(price),
        bid=_dollars(bid),
        ask=_dollars(bid + spread),
        open=_dollars(day_open),
        high=_dollars(high),
        low=_dollars(low),
        prev_close=_dollars(prev_close),
        volume=float(volume),
        market_state=calendar.market_state(at),
        source=SOURCE,
        delayed=False,
    )


# --------------------------------------------------------------------------- dividends


def dividends(seed: Seed, symbol: str, start: date, end: date) -> list[ActionData]:
    """Cash dividends with ex-date in ``[start, end]``, ascending.

    Payers distribute quarterly on a fixed, symbol-specific day of the quarter (moved to the next
    session). The amount per share is constant within a calendar year: a quarter of the yield on the
    last close of the previous year, rounded to cents. Prices do not drop on the ex-date.
    """
    seed_text = _seed_text(seed)
    spec = _params(seed_text, normalize_symbol(symbol))
    start, end = _clip(start, end)
    if spec.dividend_yield_bps == 0 or start > end:
        return []
    calendar = _calendar(spec.listing.calendar)
    prefix = f"{_TAG}|{seed_text}|sym|{spec.symbol}|"
    first_month = 1 + _hash64(prefix + "divmonth") % 3
    day_of_month = 1 + _hash64(prefix + "divday") % 20
    path = _PATHS.get(seed_text, spec)
    out = []
    for year in range(start.year, end.year + 1):
        k = session_index(spec.listing.calendar, calendar.session_on_or_before(date(year - 1, 12, 31)))
        year_end_close = path.span(k, k)[0][1]
        cents = _publish(year_end_close * spec.dividend_yield_bps // 40_000) // _CENT
        if cents == 0:
            continue
        for quarter in range(4):
            ex_date = calendar.session_on_or_after(date(year, first_month + 3 * quarter, day_of_month))
            if start <= ex_date <= end:
                out.append(
                    ActionData(symbol=spec.symbol, ex_date=ex_date, kind="dividend", value=cents / 100.0, source=SOURCE)
                )
    return out


# --------------------------------------------------------------------------- provider


def _hit(info: SyntheticListing) -> SearchHit:
    return SearchHit(
        symbol=info.symbol, name=info.name, exchange=EXCHANGE, asset_class=info.asset_class, currency="USD"
    )


class SyntheticProvider(BaseProvider):
    """The generator behind the provider interface, as seen from a clock.

    Everything is computed on demand from ``(seed, symbol, time)``; nothing is stored and nothing is
    fetched. Unlike the pure functions of this module the provider never shows the future of its clock:
    daily bars end with the last completed session, intraday bars with the last completed minute and
    dividends with today's ex-dates. The calendar of an instrument follows from its symbol
    (:func:`calendar_name`), not from the instrument record.
    """

    name: ClassVar[str] = "synthetic"
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {
            Capability.QUOTES,
            Capability.DAILY_BARS,
            Capability.INTRADAY_BARS,
            Capability.SEARCH,
            Capability.LOOKUP,
            Capability.UNIVERSE,
            Capability.DIVIDENDS,
            Capability.PROFILE,
        }
    )
    asset_classes: ClassVar[frozenset[str]] = frozenset(ASSET_CLASSES)
    max_quote_batch: ClassVar[int] = 500
    delayed: ClassVar[bool] = False
    closes_after: ClassVar[timedelta | None] = timedelta(0)

    def __init__(self, seed: Seed, clock: Callable[[], datetime] = utcnow) -> None:
        self._seed = _seed_text(seed)
        self._clock = clock

    @property
    def seed(self) -> str:
        return self._seed

    @property
    def version(self) -> str:
        """Generator version tag (``synth-v1``); together with the seed it identifies the market."""
        return _TAG

    def _now(self) -> datetime:
        return ensure_utc(self._clock())

    def _spec(self, instrument: InstrumentRef) -> SyntheticParams:
        try:
            return params(self._seed, instrument.symbol)
        except ValueError as exc:
            raise SymbolNotSupportedError(str(exc), provider=self.name) from exc

    def _quotes(self, symbols: Sequence[str], now: datetime) -> dict[str, QuoteData]:
        out: dict[str, QuoteData] = {}
        for symbol in symbols:
            try:
                quote = quote_at(self._seed, symbol, now)
            except ValueError:
                continue
            out[quote.symbol] = quote
        return out

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        return await asyncio.to_thread(self._quotes, [instrument.symbol for instrument in instruments], self._now())

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        spec = self._spec(instrument)
        completed = _calendar(spec.listing.calendar).last_completed_session(self._now())
        if completed is None:
            return BarData(symbol=spec.symbol, timeframe=TIMEFRAME_DAILY, source=SOURCE)
        return await asyncio.to_thread(daily_bars, self._seed, spec.symbol, start, min(end, completed))

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        """One-minute bars of the session on ``day``, or of the session in progress (else the last
        completed one) when ``day`` is ``None``; only minutes that have ended on the provider's clock."""
        spec = self._spec(instrument)
        calendar = _calendar(spec.listing.calendar)
        now = self._now()
        if day is None:
            current = calendar.session_at(now)
            day = current.day if current is not None else calendar.last_completed_session(now)
        if day is None:
            return BarData(symbol=spec.symbol, timeframe="1m", source=SOURCE)
        return await asyncio.to_thread(minute_bars, self._seed, spec.symbol, day, until=now)

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        """Built-in instruments matching the query by symbol (exact, then prefix), then the stand-in for
        the query itself when it is a valid symbol of the real market, then matches by name or sector."""
        needle = " ".join(query.upper().split())
        if not needle or limit <= 0:
            return []
        ranked: list[tuple[int, int, SyntheticListing]] = []
        for position, info in enumerate(universe()):
            code = info.symbol.removeprefix(SYNTHETIC_PREFIX)
            if needle in (info.symbol, code):
                rank = 0
            elif info.symbol.startswith(needle) or code.startswith(needle):
                rank = 1
            elif len(needle) >= 2 and (needle in info.name.upper() or needle == info.sector.upper()):
                rank = 3
            else:
                continue
            ranked.append((rank, position, info))
        try:
            exact = listing(query)
        except ValueError:
            exact = None
        if exact is not None and exact.asset_class != "synthetic":
            ranked.append((2, 0, exact))
        hits = [_hit(info) for _, _, info in sorted(ranked, key=lambda item: item[:2])]
        return hits[:limit]

    async def lookup(self, symbol: str) -> SearchHit | None:
        try:
            return _hit(listing(symbol))
        except ValueError:
            return None

    async def universe(self) -> list[SearchHit]:
        return [_hit(info) for info in universe()]

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        spec = self._spec(instrument)
        today = self._now().astimezone(_calendar(spec.listing.calendar).tz).date()
        return await asyncio.to_thread(dividends, self._seed, spec.symbol, start, min(end, today))

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]:
        spec = self._spec(instrument)
        info = spec.listing
        return {
            "symbol": info.symbol,
            "name": info.name,
            "kind": info.kind,
            "asset_class": info.asset_class,
            "sector": info.sector,
            "exchange": EXCHANGE,
            "currency": "USD",
            "calendar": info.calendar,
            "description": (
                f"{info.name} is a simulated instrument of the built-in synthetic market."
                if info.builtin
                else f"Simulated stand-in data for {info.symbol}; it is unrelated to the real instrument."
            ),
            "synthetic": True,
            "generator": _TAG,
            "beta": spec.beta_milli / 1000,
            "annual_volatility": spec.annual_volatility,
            "dividend_yield": spec.dividend_yield_bps / 10_000,
        }
