"""Adapter for the public Nasdaq.com website API (``https://api.nasdaq.com/api``).

The API is undocumented and unofficial: best effort, delayed by about 15 minutes, no redistribution
rights. It answers HTTP 200 even for failures, with an envelope

``{"data": … | null, "message": …, "status": {"rCode": 200, "bCodeMessage": [{"code", "errorMessage"}]}}``

that this module classifies: code 1001 ("Symbol not exists") is an unknown symbol, any other answer
without ``data`` is an empty answer, and everything that does not look like the envelope is a schema
change. Prices of the daily series are split-adjusted and not dividend-adjusted.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, ClassVar, Final
from urllib.parse import quote as url_quote

from app.core.clock import utcnow
from app.core.config import Settings
from app.marketdata.providers.base import (
    BASIS_SPLIT,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    BaseProvider,
    Capability,
    Fetcher,
    NoDataError,
    SchemaChangedError,
    SymbolNotSupportedError,
    UnknownBatchSymbolError,
)
from app.marketdata.providers.common import (
    NEW_YORK,
    RawBar,
    build_bars,
    build_quote,
    clean_text,
    clean_url,
    display_parts,
    epoch_ms_to_utc,
    parse_decimal,
    parse_float,
    parse_iso_instant,
    parse_positive,
    parse_us_date,
    wall_clock_ms_to_utc,
)
from app.marketdata.symbols import guess_asset_class
from app.marketdata.types import (
    SECONDS_PER_DAY,
    ActionData,
    BarData,
    InstrumentRef,
    NewsData,
    QuoteData,
    SearchHit,
    date_to_epoch,
)

NAME: Final = "nasdaq"
API_BASE: Final = "https://api.nasdaq.com/api"
SITE_BASE: Final = "https://www.nasdaq.com"
GROUP_API: Final = "api.nasdaq.com"
GROUP_SITE: Final = "www.nasdaq.com"

_HEADERS: Final = {"Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}

#: Value of the ``assetclass`` parameter per platform asset class.
_ASSET_PARAM: Final = {"equity": "stocks", "etf": "etf", "index": "index"}
#: The vendor's asset labels (autocomplete ``asset``, quote ``assetClass``) as platform asset classes.
_ASSET_CLASS: Final = {"STOCKS": "equity", "ETF": "etf", "INDEX": "index"}
#: Indices the API serves (only Nasdaq's own), canonical symbol to vendor symbol.
_INDEX_SYMBOLS: Final = {"^IXIC": "COMP", "^NDX": "NDX"}
_INDEX_CANONICAL: Final = {vendor: canonical for canonical, vendor in _INDEX_SYMBOLS.items()}

_TICKER_RE: Final = re.compile(r"[A-Z]{1,6}(?:\.[A-Z])?")

_CODE_UNKNOWN_SYMBOL: Final = 1001
_AUTOCOMPLETE_MAX: Final = 10
_HISTORICAL_LIMIT: Final = 9999
_NEWS_MAX: Final = 50
#: Local time after which the bar of the current session counts as final.
_SESSION_SETTLED: Final = time(16, 15)

_MARKET_STATES: Final = {
    "pre market": "pre",
    "pre-market": "pre",
    "market open": "regular",
    "open": "regular",
    "u.s. trading session": "regular",
    "after hours": "post",
    "after-hours": "post",
    "market closed": "closed",
    "closed": "closed",
}

_RATIO_RE: Final = re.compile(r"(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)")
_AGO_RE: Final = re.compile(r"(\d{1,4})\s+(minute|min|hour|hr)s?\s+ago", re.IGNORECASE)

_STATEMENTS: Final = (
    ("income_statement", "incomeStatementTable", "amount"),
    ("balance_sheet", "balanceSheetTable", "amount"),
    ("cash_flow", "cashFlowTable", "amount"),
    ("ratios", "financialRatiosTable", "ratio"),
)


def create(settings: Settings, fetcher: Fetcher) -> NasdaqProvider | None:
    """The adapter, or ``None`` without a User-Agent: the API leaves requests without a browser-like
    one unanswered until they time out."""
    if not settings.http_user_agent.strip():
        return None
    return NasdaqProvider(fetcher)


# ------------------------------------------------------------------------------------------- symbology


def to_provider_symbol(symbol: str, asset_class: str) -> str | None:
    """The vendor ticker for a canonical symbol: ``BRK.B`` stays, ``^IXIC`` becomes ``COMP``; ``None``
    for everything the API cannot serve (other indices, crypto, synthetic instruments)."""
    if asset_class == "index":
        return _INDEX_SYMBOLS.get(symbol)
    if asset_class in ("equity", "etf") and _TICKER_RE.fullmatch(symbol):
        return symbol
    return None


def to_canonical_symbol(vendor_symbol: object, asset_class: str) -> str | None:
    """The canonical symbol for a ticker the vendor returned (``BRK/B`` and ``BRK.B`` are one share
    class); ``None`` when the platform has no spelling for it."""
    if not isinstance(vendor_symbol, str):
        return None
    ticker = vendor_symbol.strip().upper().replace("/", ".")
    if asset_class == "index":
        return _INDEX_CANONICAL.get(ticker)
    return ticker if _TICKER_RE.fullmatch(ticker) else None


# -------------------------------------------------------------------------------------------- envelope


def unwrap(payload: object, *, what: str, allow_empty: bool = False) -> Any:
    """The ``data`` member of a response envelope.

    Raises :class:`SymbolNotSupportedError` for the vendor's "Symbol not exists", :class:`NoDataError`
    for a vendor failure or an answer without data and :class:`SchemaChangedError` when the payload is
    not an envelope. With ``allow_empty`` an answer that reports no error but carries no data yields
    ``None`` instead of an error.
    """
    if not isinstance(payload, Mapping) or "data" not in payload or not isinstance(payload.get("status"), Mapping):
        raise SchemaChangedError(f"{what}: not a response envelope", provider=NAME)
    status = payload["status"]
    raw_codes = status.get("bCodeMessage")
    entries = [entry for entry in raw_codes if isinstance(entry, Mapping)] if isinstance(raw_codes, list) else []
    codes = {entry.get("code") for entry in entries}
    messages = " ".join(str(entry.get("errorMessage", "")) for entry in entries).lower()
    if _CODE_UNKNOWN_SYMBOL in codes or "symbol not exists" in messages:
        raise SymbolNotSupportedError(f"{what}: unknown symbol", provider=NAME)
    data = payload["data"]
    r_code = status.get("rCode")
    if entries or (r_code is not None and r_code != 200):
        listed = ", ".join(sorted(str(code) for code in codes if isinstance(code, int))) or str(r_code)
        raise NoDataError(f"{what}: vendor error ({listed})", provider=NAME)
    if data is None:
        if allow_empty:
            return None
        raise NoDataError(f"{what}: empty answer", provider=NAME)
    return data


def _mapping(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SchemaChangedError(f"{what}: expected an object", provider=NAME)
    return value


def _rows(value: object, what: str) -> list[Any]:
    """A list of rows; ``null`` counts as no rows."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise SchemaChangedError(f"{what}: expected a list of rows", provider=NAME)
    return value


def _all_malformed(what: str) -> SchemaChangedError:
    return SchemaChangedError(f"{what}: no row has the expected fields", provider=NAME)


# ---------------------------------------------------------------------------------------------- quotes


def watchlist_url(pairs: Sequence[tuple[str, str]]) -> str:
    """The batch quote URL for ``(vendor symbol, assetclass)`` pairs (``symbol=aapl%7cstocks&…``)."""
    query = "&".join(f"symbol={url_quote(symbol.lower(), safe='.')}%7c{asset}" for symbol, asset in pairs)
    return f"{API_BASE}/quote/watchlist?{query}"


def parse_watchlist(data: object, wanted: Mapping[str, str], now: datetime) -> dict[str, QuoteData]:
    """Quotes from the ``watchlist`` rows, keyed by canonical symbol.

    ``wanted`` maps vendor symbols to canonical symbols. Rows for other symbols, rows without a usable
    price and rows without a readable time are left out.

    The previous close is derived as ``price - netChange``: the vendor's own ``previousClosePrice`` lags
    one session before the open while the change is computed against the right close. The vendor's
    ``openingPrice`` is unreliable and not used.
    """
    rows = _rows(data, "watchlist")
    quotes: dict[str, QuoteData] = {}
    shaped = 0
    for row in rows:
        if not isinstance(row, Mapping) or "symbol" not in row or "lastSalePrice" not in row:
            continue
        shaped += 1
        vendor = str(row["symbol"]).strip().upper().replace("/", ".")
        canonical = wanted.get(vendor)
        if canonical is None:
            continue
        price = parse_positive(row.get("lastSalePrice"))
        change = parse_float(row.get("netChange"))
        volume = parse_float(row.get("volume"))
        state = str(row.get("marketStatus") or "").strip().lower()
        quote = build_quote(
            symbol=canonical,
            price=price,
            ts=_quote_time(row, now),
            now=now,
            source=NAME,
            delayed=True,
            prev_close=None if price is None or change is None else round(price - change, 6),
            volume=None if volume is None else float(round(volume)),
            market_state=_MARKET_STATES.get(state, ""),
        )
        if quote is not None:
            quotes[canonical] = quote
    if rows and not shaped:
        raise _all_malformed("watchlist")
    return quotes


def _quote_time(row: Mapping[str, Any], now: datetime) -> datetime | None:
    """Market time of a watchlist row.

    The display text (``"Dec 10, 2026 9:31 AM ET"``) is the trade time to the minute. Index rows often
    carry only a date; then the ISO field is used when it lies on that date, else the regular close of
    that date, never later than now.
    """
    as_of = parse_iso_instant(row.get("lastTradeTimestampDateTime"), naive_zone=NEW_YORK)
    parts = display_parts(row.get("lastTradeTimestamp"))
    if parts is None:
        return as_of
    day, clock = parts
    if clock is not None:
        return datetime.combine(day, clock, tzinfo=NEW_YORK).astimezone(UTC)
    if as_of is not None and as_of.astimezone(NEW_YORK).date() == day:
        return as_of
    return min(datetime.combine(day, time(16, 0), tzinfo=NEW_YORK).astimezone(UTC), now)


# ------------------------------------------------------------------------------------------------ bars


def parse_daily_chart(data: object) -> list[RawBar]:
    """Rows of the dated ``chart`` endpoint.

    ``x`` is the session date at 00:00 UTC in milliseconds. Stocks and funds carry OHLCV in ``z``,
    indices only ``z.lastSalePrice`` (the close), which then stands for all four prices.
    """
    points = _rows(_mapping(data, "chart").get("chart"), "chart")
    bars: list[RawBar] = []
    for point in points:
        if not isinstance(point, Mapping):
            continue
        moment = epoch_ms_to_utc(point.get("x"))
        z = point.get("z")
        detail: Mapping[str, Any] = z if isinstance(z, Mapping) else {}
        close = parse_positive(detail.get("close")) or parse_positive(detail.get("lastSalePrice"))
        close = close or parse_positive(point.get("y"))
        if moment is None or close is None:
            continue
        key = int(moment.timestamp())
        bars.append(
            (
                key - key % SECONDS_PER_DAY,
                parse_positive(detail.get("open")),
                parse_positive(detail.get("high")),
                parse_positive(detail.get("low")),
                close,
                parse_float(detail.get("volume")),
            )
        )
    if points and not bars:
        raise _all_malformed("chart")
    return bars


def parse_historical(data: object) -> list[RawBar]:
    """Rows of the ``historical`` table (``date: "12/09/2026"``, ``close: "$352.27"``, index volume
    ``"--"``), newest first as delivered."""
    table = _mapping(_mapping(data, "historical").get("tradesTable"), "historical")
    rows = _rows(table.get("rows"), "historical")
    bars: list[RawBar] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = parse_us_date(row.get("date"))
        close = parse_positive(row.get("close"))
        if day is None or close is None:
            continue
        bars.append(
            (
                date_to_epoch(day),
                parse_positive(row.get("open")),
                parse_positive(row.get("high")),
                parse_positive(row.get("low")),
                close,
                parse_float(row.get("volume")),
            )
        )
    if rows and not bars:
        raise _all_malformed("historical")
    return bars


def parse_intraday_chart(data: object) -> list[RawBar]:
    """Points of the undated ``chart`` endpoint: one price per minute, no volume.

    ``x`` encodes New York wall-clock time as if it were UTC and is converted to the real instant.
    """
    points = _rows(_mapping(data, "chart").get("chart"), "chart")
    bars: list[RawBar] = []
    for point in points:
        if not isinstance(point, Mapping):
            continue
        moment = wall_clock_ms_to_utc(point.get("x"))
        z = point.get("z")
        price = parse_positive(point.get("y")) or parse_positive(z.get("value") if isinstance(z, Mapping) else None)
        if moment is None or price is None:
            continue
        key = int(moment.timestamp())
        bars.append((key - key % 60, price, price, price, price, 0.0))
    if points and not bars:
        raise _all_malformed("chart")
    return bars


# ---------------------------------------------------------------------------------------------- search


def parse_autocomplete(data: object) -> list[SearchHit]:
    """Stocks, funds and supported indices from the autocomplete rows; mutual funds and tickers the
    platform cannot spell are left out."""
    rows = _rows(data, "autocomplete")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    shaped = 0
    for row in rows:
        if not isinstance(row, Mapping) or "symbol" not in row or "asset" not in row:
            continue
        shaped += 1
        asset_class = _ASSET_CLASS.get(str(row["asset"]).strip().upper())
        if asset_class is None:
            continue
        symbol = to_canonical_symbol(row["symbol"], asset_class)
        if symbol is None or symbol in seen:
            continue
        seen.add(symbol)
        hits.append(
            SearchHit(
                symbol=symbol,
                name=clean_text(row.get("name"), limit=120),
                exchange=clean_text(row.get("exchange"), limit=32),
                asset_class=asset_class,
            )
        )
    if rows and not shaped:
        raise _all_malformed("autocomplete")
    return hits


def parse_quote_info(data: object, symbol: str) -> SearchHit | None:
    """Reference data of one instrument from the ``info`` endpoint."""
    info = _mapping(data, "info")
    if "symbol" not in info or "assetClass" not in info:
        raise SchemaChangedError("info: reference fields are missing", provider=NAME)
    asset_class = _ASSET_CLASS.get(str(info["assetClass"]).strip().upper())
    if asset_class is None or to_canonical_symbol(info["symbol"], asset_class) != symbol:
        return None
    return SearchHit(
        symbol=symbol,
        name=clean_text(info.get("companyName"), limit=120),
        exchange=clean_text(info.get("exchange"), limit=32),
        asset_class=asset_class,
    )


# ------------------------------------------------------------------------------------- corporate actions


def parse_dividends(data: object, symbol: str, start: date, end: date) -> list[ActionData]:
    """Cash dividends with ex-date in ``[start, end]``, oldest first.

    Raises :class:`NoDataError` when the vendor has no dividend table for the instrument at all (it
    keeps history for Nasdaq-listed securities only), which is different from an empty table.
    Amounts are per share **as paid**: the vendor does not restate them for later splits.
    """
    table = _mapping(_mapping(data, "dividends").get("dividends"), "dividends")
    if table.get("rows") is None:
        raise NoDataError("dividends: no dividend history for this instrument", provider=NAME)
    rows = _rows(table["rows"], "dividends")
    actions: dict[date, float] = {}
    shaped = 0
    for row in rows:
        if not isinstance(row, Mapping) or "exOrEffDate" not in row or "amount" not in row:
            continue
        shaped += 1
        ex_date = parse_us_date(row["exOrEffDate"])
        amount = parse_positive(row["amount"])
        kind = str(row.get("type") or "Cash").strip().lower()
        if ex_date is None or amount is None or kind != "cash" or not start <= ex_date <= end:
            continue
        actions[ex_date] = round(actions.get(ex_date, 0.0) + amount, 6)
    if rows and not shaped:
        raise _all_malformed("dividends")
    return [ActionData(symbol, day, "dividend", value, NAME) for day, value in sorted(actions.items())]


def parse_split_ratio(value: object) -> float | None:
    """New shares per old share from ``"10 : 1"`` (forward split, 10.0) or ``"1:40"`` (reverse, 0.025)."""
    if not isinstance(value, str):
        return None
    match = _RATIO_RE.fullmatch(value.strip())
    if not match:
        return None
    new, old = float(match[1]), float(match[2])
    if new <= 0 or old <= 0 or new == old:
        return None
    return new / old


def parse_splits_calendar(data: object, vendor_symbol: str, symbol: str, start: date, end: date) -> list[ActionData]:
    """Splits of one instrument from the market-wide splits calendar, oldest first."""
    rows = _rows(_mapping(data, "splits calendar").get("rows"), "splits calendar")
    actions: dict[date, float] = {}
    shaped = 0
    for row in rows:
        if not isinstance(row, Mapping) or "symbol" not in row or "ratio" not in row:
            continue
        shaped += 1
        if str(row["symbol"]).strip().upper().replace("/", ".") != vendor_symbol:
            continue
        ex_date = parse_us_date(row.get("executionDate"))
        ratio = parse_split_ratio(row["ratio"])
        if ex_date is not None and ratio is not None and start <= ex_date <= end:
            actions[ex_date] = ratio
    if rows and not shaped:
        raise _all_malformed("splits calendar")
    return [ActionData(symbol, day, "split", value, NAME) for day, value in sorted(actions.items())]


# ---------------------------------------------------------------------------------------- fundamentals


def parse_profile(data: object, symbol: str) -> dict[str, Any]:
    """Company profile as plain values: ``symbol``, ``name``, ``sector``, ``industry``, ``region``,
    ``description`` and ``website`` (members the vendor leaves empty are omitted)."""
    fields = _mapping(data, "company profile")

    def text(key: str, limit: int) -> str:
        entry = fields.get(key)
        return clean_text(entry.get("value"), limit=limit) if isinstance(entry, Mapping) else ""

    url_entry = fields.get("CompanyUrl")
    profile = {
        "name": text("CompanyName", 120),
        "sector": text("Sector", 80),
        "industry": text("Industry", 80),
        "region": text("Region", 80),
        "description": text("CompanyDescription", 4000),
        "website": clean_url(url_entry.get("value")) if isinstance(url_entry, Mapping) else "",
    }
    filled = {key: value for key, value in profile.items() if value}
    if not filled:
        raise NoDataError("company profile: empty answer", provider=NAME)
    return {"symbol": symbol, **filled, "source": NAME}


def parse_financials(data: object, symbol: str) -> dict[str, Any]:
    """Annual statements as plain values.

    ``periods`` holds the fiscal period end dates (ISO, newest first). Each statement
    (``income_statement``, ``balance_sheet``, ``cash_flow``, ``ratios``) is a list of
    ``{"label", "values"}`` rows aligned with ``periods``; ``None`` marks a figure the vendor does not
    report, and a row with ``"heading": True`` is a section title. Amounts are in USD (the vendor
    states thousands), ratios are fractions (``1.0232`` for ``102.32%``).
    """
    tables = _mapping(data, "financials")
    periods: list[str] = []
    statements: dict[str, list[dict[str, Any]]] = {}
    for key, table_key, unit in _STATEMENTS:
        table = tables.get(table_key)
        if not isinstance(table, Mapping):
            continue
        headers = table.get("headers")
        if not isinstance(headers, Mapping):
            continue
        columns = [name for name in sorted(headers, key=_column_order) if name != "value1"]
        ends = [parse_us_date(headers[name]) for name in columns]
        if not columns or any(end is None for end in ends):
            raise SchemaChangedError("financials: unreadable period headers", provider=NAME)
        labels = [end.isoformat() for end in ends if end is not None]
        if not periods:
            periods = labels
        elif labels != periods:
            continue
        lines: list[dict[str, Any]] = []
        for row in _rows(table.get("rows"), "financials"):
            if not isinstance(row, Mapping):
                continue
            label = clean_text(row.get("value1"), limit=80)
            if not label:
                continue
            cells = [row.get(name) for name in columns]
            line: dict[str, Any] = {"label": label, "values": [_statement_value(cell, unit) for cell in cells]}
            if all(isinstance(cell, str) and not cell.strip() for cell in cells):
                line["heading"] = True
            lines.append(line)
        if lines:
            statements[key] = lines
    if not statements:
        raise NoDataError("financials: no statements for this instrument", provider=NAME)
    return {"symbol": symbol, "frequency": "annual", "currency": "USD", "periods": periods, **statements}


def _column_order(name: str) -> tuple[int, str]:
    digits = name.removeprefix("value")
    return (int(digits), name) if digits.isdigit() else (10_000, name)


def _statement_value(cell: object, unit: str) -> float | None:
    number = parse_decimal(cell)
    if number is None:
        return None
    return float(number * 1000) if unit == "amount" else float(number / 100)


# ------------------------------------------------------------------------------------------------ news


def parse_news(data: object, symbol: str, now: datetime, limit: int, *, tag: str = "") -> list[NewsData]:
    """Headlines of one instrument, newest first as delivered.

    ``tag`` is the vendor's label of the instrument (``"aapl|stocks"``). The endpoint pads its answer
    with general market news; an article that lists related symbols without this one is left out.

    The vendor gives a publication date and a relative age (``"2 hours ago"``): the age is used while
    it is counted in minutes or hours, otherwise the start of the publication date in New York.
    Titles and descriptions are reduced to plain text and remain untrusted.
    """
    rows = _rows(_mapping(data, "news").get("rows"), "news")
    items: list[NewsData] = []
    seen: set[str] = set()
    shaped = 0
    for row in rows:
        if not isinstance(row, Mapping) or "title" not in row:
            continue
        shaped += 1
        title = clean_text(row["title"], limit=300)
        published = _published_at(row, now)
        related = row.get("related_symbols")
        if not title or published is None:
            continue
        if tag and isinstance(related, list) and related and tag not in {str(item).strip().lower() for item in related}:
            continue
        url = clean_url(row.get("url"), base=SITE_BASE, allowed_hosts=("nasdaq.com",))
        identifier = row.get("id")
        if isinstance(identifier, (int, str)) and not isinstance(identifier, bool) and str(identifier).strip():
            uid = f"{NAME}:{str(identifier).strip()[:64]}"
        else:
            digest = hashlib.blake2b(f"{url}\n{title}".encode(), digest_size=12).hexdigest()
            uid = f"{NAME}:{digest}"
        if uid in seen:
            continue
        seen.add(uid)
        items.append(
            NewsData(
                uid=uid,
                symbol=symbol,
                published_at=published,
                title=title,
                url=url,
                source=clean_text(row.get("publisher"), limit=100) or "Nasdaq",
                summary=clean_text(row.get("description"), limit=500),
            )
        )
        if len(items) >= limit:
            break
    if rows and not shaped:
        raise _all_malformed("news")
    return items


def _published_at(row: Mapping[str, Any], now: datetime) -> datetime | None:
    age = row.get("ago")
    match = _AGO_RE.fullmatch(age.strip()) if isinstance(age, str) else None
    if match:
        unit = match[2].lower()
        delta = timedelta(minutes=int(match[1])) if unit.startswith("min") else timedelta(hours=int(match[1]))
        return (now - delta).replace(second=0, microsecond=0)
    parts = display_parts(row.get("created"))
    if parts is None:
        return None
    return min(datetime.combine(parts[0], time(0, 0), tzinfo=NEW_YORK).astimezone(UTC), now)


# -------------------------------------------------------------------------------------------- provider


class NasdaqProvider(BaseProvider):
    """US stocks, ETFs and Nasdaq's own indices from the Nasdaq.com website API."""

    name: ClassVar[str] = NAME
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {
            Capability.QUOTES,
            Capability.DAILY_BARS,
            Capability.INTRADAY_BARS,
            Capability.SEARCH,
            Capability.LOOKUP,
            Capability.SPLITS,
            Capability.DIVIDENDS,
            Capability.PROFILE,
            Capability.FINANCIALS,
            Capability.NEWS,
        }
    )
    asset_classes: ClassVar[frozenset[str]] = frozenset({"equity", "etf", "index"})
    host_groups: ClassVar[tuple[str, ...]] = (GROUP_API, GROUP_SITE)
    max_quote_batch: ClassVar[int] = 20
    bar_basis: ClassVar[str] = BASIS_SPLIT
    requires_key: ClassVar[bool] = False
    delayed: ClassVar[bool] = True
    complete_split_history: ClassVar[bool] = False

    def __init__(self, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._fetcher = fetcher
        self._clock = clock

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return to_provider_symbol(instrument.symbol, instrument.asset_class)

    def _target(self, instrument: InstrumentRef, *, classes: Sequence[str] = ("equity", "etf", "index")) -> str:
        symbol = self.provider_symbol(instrument)
        if symbol is None or instrument.asset_class not in classes:
            raise SymbolNotSupportedError(f"{NAME} does not serve {instrument.symbol} here", provider=NAME)
        return symbol

    async def _get(
        self,
        path: str,
        *,
        what: str,
        params: Mapping[str, str | int | float] | None = None,
        priority: str = PRIORITY_INTERACTIVE,
        allow_empty: bool = False,
        base: str = API_BASE,
        group: str = GROUP_API,
    ) -> Any:
        payload = await self._fetcher.get_json(
            f"{base}{path}", group=group, params=params, headers=_HEADERS, priority=priority
        )
        return unwrap(payload, what=what, allow_empty=allow_empty)

    # ------------------------------------------------------------------ quotes

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        """One ``watchlist`` request for up to :attr:`max_quote_batch` instruments.

        Instruments the adapter cannot map are left out. When the vendor rejects the request because of
        an unknown symbol, that is reported as :class:`SymbolNotSupportedError` for a single instrument
        and as :class:`UnknownBatchSymbolError` for a batch, where the culprit cannot be told.
        """
        wanted: dict[str, str] = {}
        pairs: list[tuple[str, str]] = []
        for instrument in instruments:
            symbol = self.provider_symbol(instrument)
            if symbol is not None and symbol not in wanted:
                wanted[symbol] = instrument.symbol
                pairs.append((symbol, _ASSET_PARAM[instrument.asset_class]))
        if not pairs:
            return {}
        payload = await self._fetcher.get_json(
            watchlist_url(pairs), group=GROUP_API, headers=_HEADERS, priority=priority
        )
        try:
            data = unwrap(payload, what="watchlist")
        except SymbolNotSupportedError as exc:
            if len(pairs) == 1:
                raise
            raise UnknownBatchSymbolError(
                "watchlist: the batch holds a symbol the vendor does not know", provider=NAME
            ) from exc
        return parse_watchlist(data, wanted, self._clock())

    # ------------------------------------------------------------------ bars

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        """Daily bars from the ``chart`` endpoint (back to 1990).

        The vendor fails on long ranges for class shares (``BRK.B``); for those the ``historical``
        table (trailing ten years) is asked instead. The bar of the running session is left out until
        shortly after the regular close. Index bars carry the close in all four prices and no volume.
        """
        symbol = self._target(instrument)
        asset = _ASSET_PARAM[instrument.asset_class]
        now = self._clock()
        try:
            data = await self._get(
                f"/quote/{symbol}/chart",
                what="chart",
                params={"assetclass": asset, "fromdate": start.isoformat(), "todate": end.isoformat()},
                priority=priority,
            )
            rows = parse_daily_chart(data)
        except NoDataError:
            if "." not in symbol:
                raise
            rows = await self._historical(symbol, asset, start, now, priority)
        local = now.astimezone(NEW_YORK)
        final_day = local.date() if local.time() >= _SESSION_SETTLED else local.date() - timedelta(days=1)
        bars = build_bars(instrument.symbol, rows, now=now, source=NAME, start=start, end=min(end, final_day))
        if bars.is_empty:
            raise NoDataError(f"chart: no completed bars between {start} and {end}", provider=NAME)
        return bars

    async def _historical(self, symbol: str, asset: str, start: date, now: datetime, priority: str) -> list[RawBar]:
        # The table only answers for ranges that end today; the caller filters to its own window.
        data = await self._get(
            f"/quote/{symbol}/historical",
            what="historical",
            params={
                "assetclass": asset,
                "fromdate": start.isoformat(),
                "todate": now.astimezone(NEW_YORK).date().isoformat(),
                "limit": _HISTORICAL_LIMIT,
                "offset": 0,
            },
            priority=priority,
        )
        return parse_historical(data)

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        """The vendor's one-minute price line of the current session, including the overnight and
        pre-market part. Each bar holds one price and no volume. Only the current session is
        available: asking for another ``day`` raises :class:`NoDataError`."""
        symbol = self._target(instrument)
        data = await self._get(
            f"/quote/{symbol}/chart", what="chart", params={"assetclass": _ASSET_PARAM[instrument.asset_class]}
        )
        bars = build_bars(instrument.symbol, parse_intraday_chart(data), now=self._clock(), timeframe="1m", source=NAME)
        if bars.is_empty:
            raise NoDataError("chart: no intraday points", provider=NAME)
        session = datetime.fromtimestamp(int(bars.ts[-1]), tz=UTC).astimezone(NEW_YORK).date()
        if day is not None and day != session:
            raise NoDataError(f"chart: intraday points exist for {session} only", provider=NAME)
        return bars

    # ------------------------------------------------------------------ reference data

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        needle = " ".join(query.split())[:40]
        if not needle or limit <= 0:
            return []
        data = await self._get(
            f"/autocomplete/slookup/{_AUTOCOMPLETE_MAX}",
            what="autocomplete",
            params={"search": needle},
            allow_empty=True,
        )
        return parse_autocomplete(data)[:limit]

    async def lookup(self, symbol: str) -> SearchHit | None:
        """Reference data for a canonical symbol, or ``None`` when the vendor does not list it.

        Stocks and funds are looked up through the autocomplete (which also tells the asset class); if
        the exact ticker is not among its suggestions, the ``info`` endpoint is asked directly.
        """
        if symbol.startswith("^"):
            vendor = _INDEX_SYMBOLS.get(symbol)
            return None if vendor is None else await self._info(symbol, vendor, "index")
        if not _TICKER_RE.fullmatch(symbol):
            return None
        for hit in await self.search(symbol, limit=_AUTOCOMPLETE_MAX):
            if hit.symbol == symbol:
                return hit
        return await self._info(symbol, symbol, _ASSET_PARAM["etf" if guess_asset_class(symbol) == "etf" else "equity"])

    async def _info(self, symbol: str, vendor: str, asset: str) -> SearchHit | None:
        try:
            data = await self._get(f"/quote/{vendor}/info", what="info", params={"assetclass": asset})
        except (SymbolNotSupportedError, NoDataError):
            return None
        return parse_quote_info(data, symbol)

    # ------------------------------------------------------------------ corporate actions

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        """Splits of the instrument from the market-wide calendar.

        The calendar is a rolling window of roughly the past six months plus announced splits; older
        splits are not available here (they are already applied in the daily series).
        """
        symbol = self._target(instrument, classes=("equity", "etf"))
        today = self._clock().astimezone(NEW_YORK).date()
        data = await self._get(
            "/calendar/splits",
            what="splits calendar",
            params={"date": min(start, today).isoformat()},
            priority=priority,
        )
        return parse_splits_calendar(data, symbol, instrument.symbol, start, end)

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        """Cash dividends per share as paid (see :func:`parse_dividends`)."""
        symbol = self._target(instrument, classes=("equity", "etf"))
        data = await self._get(
            f"/quote/{symbol}/dividends",
            what="dividends",
            params={"assetclass": _ASSET_PARAM[instrument.asset_class], "limit": _HISTORICAL_LIMIT},
        )
        return parse_dividends(data, instrument.symbol, start, end)

    # ------------------------------------------------------------------ fundamentals and news

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]:
        symbol = self._target(instrument, classes=("equity", "etf"))
        data = await self._get(f"/company/{symbol}/company-profile", what="company profile")
        return parse_profile(data, instrument.symbol)

    async def financials(self, instrument: InstrumentRef) -> dict[str, Any]:
        symbol = self._target(instrument, classes=("equity",))
        data = await self._get(f"/company/{symbol}/financials", what="financials", params={"frequency": 1})
        return parse_financials(data, instrument.symbol)

    async def news(self, instrument: InstrumentRef | None, *, limit: int = 20) -> list[NewsData]:
        if instrument is None:
            raise self._unsupported("market-wide news")
        symbol = self._target(instrument)
        count = max(1, min(limit, _NEWS_MAX))
        tag = f"{symbol.lower()}|{_ASSET_PARAM[instrument.asset_class]}"
        data = await self._get(
            "/api/news/topic/articlebysymbol",
            what="news",
            params={
                "q": tag,
                "offset": 0,
                "limit": count,
                "fallback": "true",
            },
            allow_empty=True,
            base=SITE_BASE,
            group=GROUP_SITE,
        )
        return [] if data is None else parse_news(data, instrument.symbol, self._clock(), count, tag=tag)
