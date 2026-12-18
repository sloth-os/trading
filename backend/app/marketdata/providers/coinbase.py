"""Adapter for the public Coinbase Exchange REST API (``https://api.exchange.coinbase.com``).

Keyless market data for crypto pairs quoted in US dollars. Crypto trades around the clock: a daily
candle covers 00:00 to 24:00 UTC and is keyed by its start. The API answers an unknown product with
HTTP 404, which the fetcher reports as :class:`NoDataError`; where the request names exactly one product
this adapter reports it as an unknown symbol.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar, Final

from app.core.clock import utcnow
from app.core.config import Settings
from app.marketdata.providers.base import (
    BASIS_SPLIT,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    BaseProvider,
    Capability,
    Fetcher,
    NoDataError,
    SchemaChangedError,
    SymbolNotSupportedError,
)
from app.marketdata.providers.common import (
    RawBar,
    build_bars,
    build_quote,
    clean_text,
    epoch_to_utc,
    parse_float,
    parse_iso_instant,
    parse_positive,
)
from app.marketdata.types import SECONDS_PER_DAY, BarData, InstrumentRef, QuoteData, SearchHit, date_to_epoch

NAME: Final = "coinbase"
API_BASE: Final = "https://api.exchange.coinbase.com"
GROUP: Final = "api.exchange.coinbase.com"
EXCHANGE: Final = "COINBASE"

_HEADERS: Final = {"Accept": "application/json"}
_PRODUCT_RE: Final = re.compile(r"[A-Z0-9]{2,10}-USD")
_DAILY: Final = 86_400
#: The API refuses ranged candle requests that span more than 300 buckets.
_CANDLES_PER_REQUEST: Final = 300
#: Upper bound of candle requests for one call (about 16 years of daily history).
_MAX_CANDLE_REQUESTS: Final = 20


def create(settings: Settings, fetcher: Fetcher) -> CoinbaseProvider | None:
    """The adapter; it needs no configuration."""
    return CoinbaseProvider(fetcher)


def to_provider_symbol(symbol: str, asset_class: str) -> str | None:
    """The product id of a canonical crypto pair quoted in US dollars (``BTC-USD``), else ``None``."""
    return symbol if asset_class == "crypto" and _PRODUCT_RE.fullmatch(symbol) else None


def parse_ticker(data: object, symbol: str, now: datetime) -> QuoteData | None:
    """A quote from ``/products/{id}/ticker`` (``price``, ``bid``, ``ask``, ``volume`` as strings,
    ``time`` in ISO-8601 UTC). ``volume`` is the base-currency volume of the trailing 24 hours."""
    if not isinstance(data, Mapping) or "price" not in data or "time" not in data:
        raise SchemaChangedError("ticker: price or time is missing", provider=NAME)
    return build_quote(
        symbol=symbol,
        price=parse_positive(data["price"]),
        ts=parse_iso_instant(data["time"]),
        now=now,
        source=NAME,
        delayed=False,
        bid=parse_positive(data.get("bid")),
        ask=parse_positive(data.get("ask")),
        volume=parse_float(data.get("volume")),
        market_state="regular",
    )


def parse_candles(data: object) -> list[RawBar]:
    """Candle rows ``[time, low, high, open, close, volume]`` (bucket start in epoch seconds, newest
    first) as ``(time, open, high, low, close, volume)``. Malformed rows are skipped."""
    if not isinstance(data, list):
        raise SchemaChangedError("candles: expected a list of rows", provider=NAME)
    bars: list[RawBar] = []
    for row in data:
        if not isinstance(row, list) or len(row) < 6:
            continue
        moment = epoch_to_utc(row[0])
        close = parse_positive(row[4])
        if moment is None or close is None:
            continue
        bars.append(
            (
                int(moment.timestamp()),
                parse_positive(row[3]),
                parse_positive(row[2]),
                parse_positive(row[1]),
                close,
                parse_float(row[5]),
            )
        )
    if data and not bars:
        raise SchemaChangedError("candles: no row has the expected fields", provider=NAME)
    return bars


def parse_product(data: object, symbol: str) -> SearchHit | None:
    """Reference data from ``/products/{id}``; ``None`` for a pair that is not the requested USD
    product or is delisted."""
    if not isinstance(data, Mapping) or "id" not in data or "quote_currency" not in data:
        raise SchemaChangedError("product: id or quote currency is missing", provider=NAME)
    if data["id"] != symbol or data["quote_currency"] != "USD" or data.get("status") == "delisted":
        return None
    base = clean_text(data.get("base_currency"), limit=16) or symbol.partition("-")[0]
    return SearchHit(symbol=symbol, name=f"{base} / US Dollar", exchange=EXCHANGE, asset_class="crypto")


class CoinbaseProvider(BaseProvider):
    """Crypto quotes, daily candles and product lookup for USD pairs."""

    name: ClassVar[str] = NAME
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP}
    )
    asset_classes: ClassVar[frozenset[str]] = frozenset({"crypto"})
    host_groups: ClassVar[tuple[str, ...]] = (GROUP,)
    #: The ticker endpoint serves one product per request; a batch costs one request per instrument.
    max_quote_batch: ClassVar[int] = 10
    bar_basis: ClassVar[str] = BASIS_SPLIT
    requires_key: ClassVar[bool] = False
    delayed: ClassVar[bool] = False

    def __init__(self, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return to_provider_symbol(instrument.symbol, instrument.asset_class)

    async def _get(
        self, path: str, *, params: Mapping[str, str | int | float] | None = None, priority: str = PRIORITY_INTERACTIVE
    ) -> Any:
        return await self._fetcher.get_json(
            f"{API_BASE}{path}", group=GROUP, params=params, headers=_HEADERS, priority=priority
        )

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        """One ticker request per instrument, in order.

        A product the exchange does not know or has no trade for is left out of a batch; for a single
        instrument it raises :class:`SymbolNotSupportedError`. Transport failures end the batch.
        """
        products = list(dict.fromkeys(p for p in map(self.provider_symbol, instruments) if p is not None))
        quotes: dict[str, QuoteData] = {}
        for product in products:
            try:
                data = await self._get(f"/products/{product}/ticker", priority=priority)
            except NoDataError as exc:
                if len(products) == 1:
                    raise SymbolNotSupportedError(f"ticker: unknown product {product}", provider=NAME) from exc
                continue
            quote = parse_ticker(data, product, self._clock())
            if quote is not None:
                quotes[product] = quote
        return quotes

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        """Completed daily candles (UTC days) in ``[start, end]``.

        The range is fetched newest first in windows of 300 days and stops at the first window without
        candles, which is where the product's history begins. The candle of the running UTC day is
        never included.
        """
        product = self.provider_symbol(instrument)
        if product is None:
            raise SymbolNotSupportedError(f"{NAME} does not serve {instrument.symbol}", provider=NAME)
        now = self._clock()
        final = last = min(end, now.date() - timedelta(days=1))
        rows: list[RawBar] = []
        requests = 0
        while last >= start and requests < _MAX_CANDLE_REQUESTS:
            first = max(start, last - timedelta(days=_CANDLES_PER_REQUEST - 1))
            data = await self._get(
                f"/products/{product}/candles",
                params={"granularity": _DAILY, "start": _iso(first), "end": _iso(last)},
                priority=priority,
            )
            requests += 1
            chunk = [row for row in parse_candles(data) if row[0] % SECONDS_PER_DAY == 0]
            if not chunk:
                break
            rows.extend(chunk)
            last = first - timedelta(days=1)
        bars = build_bars(instrument.symbol, rows, now=now, source=NAME, start=start, end=final)
        if bars.is_empty:
            raise NoDataError(f"candles: none between {start} and {end}", provider=NAME)
        return bars

    async def lookup(self, symbol: str) -> SearchHit | None:
        """Reference data for a canonical ``BASE-USD`` pair, or ``None`` when Coinbase does not list it."""
        if not _PRODUCT_RE.fullmatch(symbol):
            return None
        try:
            data = await self._get(f"/products/{symbol}")
        except NoDataError:
            return None
        return parse_product(data, symbol)


def _iso(day: date) -> str:
    return datetime.fromtimestamp(date_to_epoch(day), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
