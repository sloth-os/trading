"""Adapter for the public quote and k-line endpoints of Tencent Finance (``gtimg.cn``).

Undocumented website back-ends without a licence for redistribution. Three hosts are used:

* ``qt.gtimg.cn``: batch quotes as GBK text, one ``v_usAAPL="…~…~…";`` statement per symbol,
* ``web.ifzq.gtimg.cn``: daily and monthly bars and the minute line of the current session as JSON,
* ``smartbox.gtimg.cn``: symbol search.

**Price bases.** The ``kline`` endpoint returns prices **as traded** (:data:`BASIS_RAW`), back to
March 2007, up to 2,000 rows per request; ``usfqkline`` returns the same bars adjusted for splits, spin-offs *and*
dividends (basis *total*, 800 rows per request), which is never used as a bar source. Daily rows carry
an annotation on ex-dates: the cash dividend per share as paid and, for splits since about 2020, the
split ratio. Older splits and all spin-offs are not annotated; they are derived from the ratio of the
two series (:func:`derive_splits`), which only changes on ex-dates.

**Symbols.** Quotes take ``us`` + ticker (``usBRK.B``); bars need the exchange suffix as well
(``usBRK.B.N``), which only the quote endpoint tells. Four US indices have codes of their own
(``us.INX``), the same for quotes and bars.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from statistics import median
from string import capwords
from typing import Any, ClassVar, Final, NamedTuple

from app.core.clock import utcnow
from app.core.config import Settings
from app.marketdata.providers.base import (
    BASIS_RAW,
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    BaseProvider,
    Capability,
    Fetcher,
    NoDataError,
    NotSupportedError,
    SchemaChangedError,
    SymbolNotSupportedError,
)
from app.marketdata.providers.common import (
    NEW_YORK,
    RawBar,
    build_bars,
    build_quote,
    clean_text,
    parse_float,
    parse_iso_instant,
    parse_positive,
    snap_ratio,
)
from app.marketdata.symbols import guess_asset_class
from app.marketdata.types import (
    ActionData,
    BarData,
    InstrumentRef,
    QuoteData,
    SearchHit,
    date_to_epoch,
    epoch_to_datetime,
)

logger = logging.getLogger(__name__)

NAME: Final = "tencent"
GROUP_QUOTES: Final = "qt.gtimg.cn"
GROUP_BARS: Final = "web.ifzq.gtimg.cn"
GROUP_SEARCH: Final = "smartbox.gtimg.cn"

RAW_URL: Final = f"https://{GROUP_BARS}/appstock/app/kline/kline"
TOTAL_URL: Final = f"https://{GROUP_BARS}/appstock/app/usfqkline/get"
MINUTE_URL: Final = f"https://{GROUP_BARS}/appstock/app/UsMinute/query"
SEARCH_URL: Final = f"https://{GROUP_SEARCH}/s3/"

#: The quote endpoint answers in GBK; GB18030 is its superset.
QUOTE_ENCODING: Final = "gb18030"

_RAW_PAGE: Final = 2000
_TOTAL_PAGE: Final = 800
_MONTHS: Final = 400
_MAX_PAGES: Final = 12
#: Before the first bar of any instrument (the history starts in March 2007).
_HISTORY_START: Final = date(2007, 1, 1)

_TICKER_RE: Final = re.compile(r"[A-Z]{1,6}(?:\.[A-Z])?")
_QUOTE_RE: Final = re.compile(r'v_us([A-Z.]{1,12})="([^"]*)"')
_MINUTE_RE: Final = re.compile(r"([01]\d|2[0-3])([0-5]\d) (\d+(?:\.\d+)?) (\d+(?:\.\d+)?)")
_CODE_RE: Final = re.compile(r"([A-Z]{1,6}(?:\.[A-Z])?)\.([A-Z]{1,3})")
_HINT_RE: Final = re.compile(r'v_hint=("(?:[^"\\]|\\.)*")')
_FUND_RE: Final = re.compile(r"etf|\betns?\b", re.IGNORECASE)
_NO_MATCH: Final = "v_pv_none_match"

#: ``每股分配0.27美元``: "distributes 0.27 US dollars per share".
_DIVIDEND_RE: Final = re.compile(r"每股分配(\d+(?:\.\d+)?)美元")
#: ``每1股拆分成4股`` / ``每8股合成1股``: "every 1 share is split into 4" / "every 8 are merged into 1".
_SPLIT_RE: Final = re.compile(r"每(\d+(?:\.\d+)?)股(?:拆分|拆|合并|合)成?(\d+(?:\.\d+)?)股")

_EXCHANGES: Final = {"OQ": "NASDAQ", "N": "NYSE", "AM": "NYSE Arca", "PS": "OTC"}
#: Canonical index symbol: the vendor's code and who publishes the index.
_INDICES: Final = {
    "^SPX": ("INX", "S&P Dow Jones"),
    "^DJI": ("DJI", "S&P Dow Jones"),
    "^IXIC": ("IXIC", "NASDAQ"),
    "^NDX": ("NDX", "NASDAQ"),
}
#: Statement keys of the indices (``v_us.INX``).
_INDEX_KEYS: Final = {f".{code}": symbol for symbol, (code, _) in _INDICES.items()}
_QUOTE_FIELDS: Final = 50
_ETF_MARK: Final = "GP-ETF"
#: Market values are given in units of 100 million.
_VALUE_UNIT: Final = 1e8

#: Local time after which the bar of the current session counts as final.
_SESSION_SETTLED: Final = time(16, 15)

#: Ranges up to this long are compared day by day at once instead of by month first.
_SHORT_RANGE: Final = timedelta(days=120)
#: More months than this with an unexplained step (funds with large monthly payouts): compare all days.
_MAX_STEP_WINDOWS: Final = 6
#: Sessions around an ex-date that must agree on the ratio.
_PERSISTENCE: Final = 5
_MIN_PERSISTENCE: Final = 3
#: Smallest unannotated change of basis that counts as a split or spin-off.
_MIN_STEP: Final = math.log(1.04)
#: Adjusted prices are rounded to cents.
_CENT_ROUNDING: Final = 0.005

#: How long downloaded rows are kept, so that bars, splits and dividends of one instrument, which
#: the vendor delivers in the same response, do not cost three downloads.
_REUSE: Final = timedelta(minutes=5)
_REUSE_CODES: Final = 8
_RECENT: Final = timedelta(days=7)


def create(settings: Settings, fetcher: Fetcher) -> TencentProvider:
    return TencentProvider(fetcher)


# ------------------------------------------------------------------------------------------- symbology


def to_provider_symbol(symbol: str, asset_class: str) -> str | None:
    """The quote symbol of a canonical symbol: ``usAAPL``, ``usBRK.B``, ``us.INX``; ``None`` for anything
    that is not a US stock, a fund or one of the known indices."""
    if asset_class == "index":
        listed = _INDICES.get(symbol)
        return None if listed is None else f"us.{listed[0]}"
    if asset_class in ("equity", "etf") and _TICKER_RE.fullmatch(symbol):
        return f"us{symbol}"
    return None


def split_code(code: object) -> tuple[str, str] | None:
    """Canonical symbol and exchange suffix of a qualified code: ``BRK.B.N`` is ``("BRK.B", "N")``."""
    if not isinstance(code, str):
        return None
    match = _CODE_RE.fullmatch(code.strip().upper())
    return None if match is None else (match[1], match[2])


# ---------------------------------------------------------------------------------------------- quotes


def _statements(text: str) -> dict[str, list[str]]:
    """Fields per canonical symbol of a quote response; unknown tickers are simply missing from it."""
    found = {_INDEX_KEYS.get(match[1], match[1]): match[2].split("~") for match in _QUOTE_RE.finditer(text)}
    if not found and _NO_MATCH not in text:
        raise SchemaChangedError("quotes: no statement found", provider=NAME)
    if found and all(len(fields) < _QUOTE_FIELDS or fields[0] != "200" for fields in found.values()):
        raise SchemaChangedError("quotes: unexpected field layout", provider=NAME)
    return found


def parse_codes(text: str) -> dict[str, str]:
    """Bar symbols (``usAAPL.OQ``) by canonical symbol."""
    codes: dict[str, str] = {}
    for ticker, fields in _statements(text).items():
        parts = split_code(fields[2]) if len(fields) > 2 else None
        if parts is not None and parts[0] == ticker:
            codes[ticker] = f"us{parts[0]}.{parts[1]}"
    return codes


def parse_quotes(text: str, wanted: Sequence[str], now: datetime) -> dict[str, QuoteData]:
    """Quotes of the ``wanted`` canonical symbols.

    A row whose last price, previous close and change contradict each other is a bad tick or a shifted
    layout and is left out; when that is true for every row the layout has changed.
    """
    quotes: dict[str, QuoteData] = {}
    contradictions = 0
    for ticker, fields in _statements(text).items():
        if ticker not in wanted or len(fields) < _QUOTE_FIELDS or fields[35] != "USD":
            continue
        price, previous, change = parse_positive(fields[3]), parse_positive(fields[4]), parse_float(fields[31])
        if price is None:
            continue
        if previous is not None and change is not None and abs(price - previous - change) > 0.011 + price * 1e-4:
            contradictions += 1
            continue
        tradable = ticker not in _INDICES  # an index has a value, but nobody bids for it
        quote = build_quote(
            symbol=ticker,
            price=price,
            ts=parse_iso_instant(fields[30], naive_zone=NEW_YORK),
            now=now,
            source=NAME,
            delayed=TencentProvider.delayed,
            bid=parse_positive(fields[9]) if tradable else None,
            ask=parse_positive(fields[19]) if tradable else None,
            open=parse_positive(fields[5]),
            high=parse_positive(fields[33]),
            low=parse_positive(fields[34]),
            prev_close=previous,
            volume=parse_float(fields[6]),
        )
        if quote is not None:
            quotes[ticker] = quote
    if contradictions and not quotes:
        raise SchemaChangedError("quotes: price, previous close and change contradict each other", provider=NAME)
    return quotes


def _title(text: str, symbol: str) -> str:
    """The vendor's English name. It capitalizes every word (``Invesco Qqq Trust``, ``At&T Inc.``): the
    ticker itself and the usual abbreviations get their capitals back."""
    name = clean_text(text, limit=120)
    return re.sub(
        rf"\b(?:Etf|Spdr|Adr|\w{{1,2}}&\w{{1,2}}|{re.escape(symbol.capitalize())})\b",
        lambda found: found[0].upper(),
        name,
    )


def _listing(symbol: str, fields: Sequence[str]) -> SearchHit | None:
    if len(fields) < _QUOTE_FIELDS or fields[35] != "USD":
        return None
    if symbol in _INDICES:
        return SearchHit(
            symbol=symbol, name=clean_text(fields[46], limit=120), exchange=_INDICES[symbol][1], asset_class="index"
        )
    parts = split_code(fields[2])
    if parts is None or parts[0] != symbol:
        return None
    is_fund = _ETF_MARK in fields or guess_asset_class(symbol) == "etf"
    return SearchHit(
        symbol=symbol,
        name=_title(fields[46], symbol),
        exchange=_EXCHANGES.get(parts[1], ""),
        asset_class="etf" if is_fund else "equity",
    )


def parse_listings(text: str) -> dict[str, SearchHit]:
    """Reference data by canonical symbol, with the English names, from a quote answer."""
    return {
        symbol: hit for symbol, fields in _statements(text).items() if (hit := _listing(symbol, fields)) is not None
    }


def parse_profile(text: str, symbol: str) -> dict[str, Any]:
    """What a quote statement tells about an instrument: name, exchange, market value in US dollars, ratio of
    price to earnings, 52-week range and volume, as of the time of the quote. Entries the vendor leaves empty
    (a fund has no earnings) or gives without meaning (a loss has no such ratio) are omitted."""
    fields = _statements(text).get(symbol)
    hit = None if fields is None else _listing(symbol, fields)
    if fields is None or hit is None:
        raise SymbolNotSupportedError(f"{NAME} does not list {symbol}", provider=NAME)
    moment = parse_iso_instant(fields[30], naive_zone=NEW_YORK)
    if moment is None:
        raise SchemaChangedError("quotes: the time is missing", provider=NAME)
    value = parse_positive(fields[45])
    high, low = parse_positive(fields[48]), parse_positive(fields[49])
    if high is not None and low is not None and high < low:
        raise SchemaChangedError("quotes: the 52-week range contradicts itself", provider=NAME)
    figures = {
        "name": hit.name,
        "exchange": hit.exchange,
        "market_cap": None if value is None else round(value * _VALUE_UNIT),
        "pe_ratio": parse_positive(fields[39]),
        "week_52_high": high,
        "week_52_low": low,
        "volume": parse_positive(fields[6]),
    }
    return {
        "symbol": symbol,
        **{key: figure for key, figure in figures.items() if figure},
        "as_of": moment.isoformat(),
        "source": NAME,
    }


def parse_search(text: str) -> list[SearchHit]:
    """US stocks and funds from a symbol search answer (``us~aapl.oq~Apple~apple~GP^…``)."""
    match = _HINT_RE.search(text)
    if match is None:
        raise SchemaChangedError("search: no result statement found", provider=NAME)
    try:
        hint = str(json.loads(match[1]))
    except ValueError:
        raise SchemaChangedError("search: unreadable result statement", provider=NAME) from None
    if hint in ("", "N"):
        return []
    hits: dict[str, SearchHit] = {}
    shaped = 0
    for record in hint.split("^"):
        fields = record.split("~")
        if len(fields) < 5:
            continue
        shaped += 1
        parts = split_code(fields[1])
        if fields[0] != "us" or parts is None or not fields[4].startswith("GP") or parts[0] in hits:
            continue
        name = clean_text(fields[2], limit=120)
        is_fund = fields[4] == _ETF_MARK or bool(_FUND_RE.search(name)) or guess_asset_class(parts[0]) == "etf"
        hits[parts[0]] = SearchHit(
            symbol=parts[0],
            name=capwords(name) if name.islower() else name,
            exchange=_EXCHANGES.get(parts[1], ""),
            asset_class="etf" if is_fund else "equity",
        )
    if not shaped:
        raise SchemaChangedError("search: unexpected record layout", provider=NAME)
    return list(hits.values())


# ------------------------------------------------------------------------------------------------ bars


class KlineRow(NamedTuple):
    """One bar as delivered, with the corporate actions the vendor notes on its ex-date."""

    day: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: float | None
    #: Cash per share as paid.
    dividend: float | None = None
    #: New shares per old share.
    split: float | None = None


def _annotation(cell: object) -> tuple[float | None, float | None]:
    if not isinstance(cell, Mapping):
        return None, None
    amounts = [float(amount) for amount in _DIVIDEND_RE.findall(str(cell.get("FHcontent") or ""))]
    dividend = round(sum(amounts), 6) if amounts else None
    match = _SPLIT_RE.search(str(cell.get("hgcgContent") or ""))
    ratio = None
    if match is not None:
        old, new = float(match[1]), float(match[2])
        ratio = new / old if old > 0 and new > 0 and new != old else None
    return dividend or None, ratio


def parse_kline(payload: object, code: str, period: str) -> list[KlineRow]:
    """Bars of a k-line response, oldest first. The columns are date, open, **close, high, low**, volume
    and, on ex-dates, an annotation. An unknown code yields an empty list."""
    data = payload.get("data") if isinstance(payload, Mapping) else None
    body = data.get(code) if isinstance(data, Mapping) else None
    if not isinstance(body, Mapping):
        reason = clean_text(payload.get("msg"), limit=80) if isinstance(payload, Mapping) else ""
        raise SchemaChangedError(f"k-line: no data object ({reason or 'no message'})", provider=NAME)
    rows = body.get(f"qfq{period}", body.get(period))
    if not isinstance(rows, list):
        raise SchemaChangedError("k-line: no bar list", provider=NAME)
    parsed: dict[date, KlineRow] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 6 or not isinstance(row[0], str):
            continue
        try:
            day = date.fromisoformat(row[0])
        except ValueError:
            continue
        close = parse_positive(row[2])
        if close is None:
            continue
        dividend, split = _annotation(row[6] if len(row) > 6 else None)
        parsed[day] = KlineRow(
            day,
            parse_float(row[1]),
            parse_float(row[3]),
            parse_float(row[4]),
            close,
            parse_float(row[5]),
            dividend,
            split,
        )
    if len(parsed) * 2 < len(rows):
        raise SchemaChangedError("k-line: most rows are malformed", provider=NAME)
    return [parsed[day] for day in sorted(parsed)]


def parse_minutes(payload: object, code: str) -> list[RawBar]:
    """One-minute points of the latest session (``"0931 344.93 1394116"``: New York time, price, volume since
    the open). Each bar holds one price and the volume since the point before."""
    data = payload.get("data") if isinstance(payload, Mapping) else None
    body = data.get(code) if isinstance(data, Mapping) else None
    line = body.get("data") if isinstance(body, Mapping) else None
    points = line.get("data") if isinstance(line, Mapping) else None
    if not isinstance(line, Mapping) or not isinstance(points, list):
        raise SchemaChangedError("minute line: no point list", provider=NAME)
    if not points:
        return []
    try:
        day = datetime.strptime(str(line.get("date")), "%Y%m%d").date()
    except ValueError:
        raise SchemaChangedError("minute line: unreadable date", provider=NAME) from None
    bars: list[RawBar] = []
    before = 0.0
    for point in points:
        match = _MINUTE_RE.fullmatch(point) if isinstance(point, str) else None
        price = None if match is None else parse_positive(match[3])
        if match is None or price is None:
            continue
        moment = datetime.combine(day, time(int(match[1]), int(match[2])), tzinfo=NEW_YORK)
        volume = float(match[4])
        bars.append((int(moment.timestamp()), price, price, price, price, max(0.0, volume - before)))
        before = max(before, volume)
    if len(bars) * 2 < len(points):
        raise SchemaChangedError("minute line: most points are malformed", provider=NAME)
    return bars


# ---------------------------------------------------------------------------------------------- splits


@dataclass(frozen=True, slots=True)
class _Basis:
    """The as-traded and the adjusted close of one bar."""

    row: KlineRow
    factor: float
    #: Relative uncertainty of the factor because adjusted prices are rounded to cents.
    noise: float


def _bases(raw: Sequence[KlineRow], total: Sequence[KlineRow]) -> list[_Basis]:
    adjusted = {row.day: row.close for row in total}
    return [
        _Basis(row, row.close / close, _CENT_ROUNDING / close)
        for row in raw
        if (close := adjusted.get(row.day)) is not None
    ]


def _dividend_step(previous: KlineRow, row: KlineRow) -> float:
    """What the dividend noted on ``row`` contributes to the logarithmic change of basis."""
    if row.dividend is None:
        return 0.0
    reference = previous.close / (row.split or 1.0)
    return -math.log1p(-row.dividend / reference) if row.dividend < reference else 0.0


def derive_splits(raw: Sequence[KlineRow], total: Sequence[KlineRow]) -> dict[date, float]:
    """Splits and spin-offs between two daily series of one instrument, as new shares per old share.

    ``raw close / total close`` is the product of the adjustment factors of all later corporate actions,
    so it changes on ex-dates only. A step is explained by what the vendor notes on that day; an annotated
    split must show either in this step or as a jump of the as-traded price. A remaining step of at least
    4 % that the following sessions confirm is an action the vendor does not annotate.
    """
    bases = _bases(raw, total)
    found: dict[date, float] = {}
    for index in range(1, len(bases)):
        before, after = bases[index - 1], bases[index]
        noise = before.noise + after.noise
        step = math.log(before.factor / after.factor) - _dividend_step(before.row, after.row)
        noted = after.row.split
        if noted is not None:
            jump = math.log(before.row.close / after.row.close)
            expected = math.log(noted)
            if abs(step - expected) <= max(_MIN_STEP, 3 * noise) or abs(jump - expected) < abs(jump):
                found[after.row.day] = noted
            else:
                logger.warning("%s notes a split of %g on %s that its prices do not show", NAME, noted, after.row.day)
            continue
        if abs(step) < max(_MIN_STEP, 3 * noise):
            continue
        head = bases[max(0, index - _PERSISTENCE) : index]
        tail = bases[index : index + _PERSISTENCE]
        if min(len(head), len(tail)) < _MIN_PERSISTENCE:
            continue
        measured = math.log(median(b.factor for b in head) / median(b.factor for b in tail)) - _dividend_step(
            before.row, after.row
        )
        if abs(measured - step) <= max(0.02, 3 * noise):
            found[after.row.day] = snap_ratio(math.exp(measured))
    return found


@dataclass(frozen=True, slots=True)
class StepWindow:
    """Days in which the basis changed by more than ordinary dividends explain."""

    first: date
    last: date
    #: Logarithm of the change and its tolerance.
    step: float
    tolerance: float

    def explained_by(self, rows: Sequence[KlineRow]) -> bool:
        """Whether the actions noted on ``rows`` (daily bars, one more before the window) add up to it."""
        total = 0.0
        for previous, row in itertools.pairwise(rows):
            if self.first < row.day <= self.last:
                total += _dividend_step(previous, row) + math.log(row.split or 1.0)
        return abs(total - self.step) <= self.tolerance


def step_windows(raw: Sequence[KlineRow], total: Sequence[KlineRow]) -> list[StepWindow]:
    """The months of two monthly series between whose closes the basis changed noticeably."""
    bases = _bases(raw, total)
    windows = []
    for before, after in itertools.pairwise(bases):
        tolerance = max(_MIN_STEP, 3 * (before.noise + after.noise))
        step = math.log(before.factor / after.factor)
        if abs(step) >= tolerance:
            windows.append(StepWindow(before.row.day, after.row.day, step, tolerance))
    return windows


# -------------------------------------------------------------------------------------------- provider


@dataclass(frozen=True, slots=True)
class _Download:
    """As-traded daily rows of one code for ``[start, end]``."""

    start: date
    end: date
    at: datetime
    rows: list[KlineRow]


@dataclass(frozen=True, slots=True)
class _Months:
    """The two monthly series of one code: as traded and fully adjusted."""

    at: datetime
    raw: list[KlineRow]
    total: list[KlineRow]


class TencentProvider(BaseProvider):
    """US stocks, funds and indices from Tencent Finance; the platform's source of split history."""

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
        }
    )
    asset_classes: ClassVar[frozenset[str]] = frozenset({"equity", "etf", "index"})
    host_groups: ClassVar[tuple[str, ...]] = (GROUP_QUOTES, GROUP_BARS, GROUP_SEARCH)
    max_quote_batch: ClassVar[int] = 20
    bar_basis: ClassVar[str] = BASIS_RAW
    requires_key: ClassVar[bool] = False
    #: Trade times lag by seconds in the regular session; there is no extended-hours trading in it.
    delayed: ClassVar[bool] = False

    def __init__(self, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._fetcher = fetcher
        self._clock = clock
        #: Bar symbols learned from quote answers (they do not change while a listing exists).
        self._codes: dict[str, str] = {}
        self._downloads: dict[str, _Download] = {}
        self._months: dict[str, _Months] = {}
        #: Pages of adjusted daily rows by code and last day: the splits of the newest bars and those of the
        #: whole history look at the same days.
        self._adjusted: dict[tuple[str, date], _Download] = {}

    def provider_symbol(self, instrument: InstrumentRef) -> str | None:
        return to_provider_symbol(instrument.symbol, instrument.asset_class)

    def _today(self) -> date:
        return self._clock().astimezone(NEW_YORK).date()

    async def _quote_text(self, symbols: Sequence[str], priority: str) -> str:
        text = await self._fetcher.get_text(
            f"https://{GROUP_QUOTES}/q={','.join(symbols)}",
            group=GROUP_QUOTES,
            priority=priority,
            encoding=QUOTE_ENCODING,
        )
        self._codes.update(parse_codes(text))
        return text

    async def _action_code(self, instrument: InstrumentRef, priority: str = PRIORITY_BACKFILL) -> str:
        if instrument.asset_class == "index":
            raise NotSupportedError(f"{instrument.symbol} is an index: it has no corporate actions", provider=NAME)
        return await self._code(instrument, priority)

    async def _code(self, instrument: InstrumentRef, priority: str = PRIORITY_INTERACTIVE) -> str:
        symbol = self.provider_symbol(instrument)
        if symbol is None:
            raise SymbolNotSupportedError(f"{NAME} does not serve {instrument.symbol}", provider=NAME)
        if instrument.asset_class == "index":
            return symbol  # the same code everywhere
        if instrument.symbol not in self._codes:
            await self._quote_text([symbol], priority)
        code = self._codes.get(instrument.symbol)
        if code is None:
            raise SymbolNotSupportedError(f"{NAME} does not list {instrument.symbol}", provider=NAME)
        return code

    # ------------------------------------------------------------------ quotes

    async def quotes(
        self, instruments: Sequence[InstrumentRef], *, priority: str = PRIORITY_POLLING
    ) -> dict[str, QuoteData]:
        """One request for up to :attr:`max_quote_batch` instruments; unknown ones are left out."""
        wanted = {ref.symbol: code for ref in instruments if (code := self.provider_symbol(ref)) is not None}
        if not wanted:
            return {}
        text = await self._quote_text(list(wanted.values()), priority)
        return parse_quotes(text, list(wanted), self._clock())

    # ------------------------------------------------------------------ bars

    async def _kline(
        self, url: str, code: str, period: str, first: date | None, last: date | None, count: int, priority: str
    ) -> list[KlineRow]:
        window = [day.isoformat() if day is not None else "" for day in (first, last)]
        fields = [code, period, *window, str(count), *(["qfq"] if url == TOTAL_URL else [])]
        payload = await self._fetcher.get_json(
            url, group=GROUP_BARS, params={"param": ",".join(fields)}, priority=priority
        )
        return parse_kline(payload, code, period)

    async def _pages(self, url: str, code: str, start: date, end: date, size: int, priority: str) -> list[KlineRow]:
        """Daily rows in ``[start, end]``. The vendor returns the last ``size`` rows of a window, so
        longer ranges are read backwards."""
        rows: list[KlineRow] = []
        last = end
        for _ in range(_MAX_PAGES):
            if url == TOTAL_URL:
                page = await self._adjusted_page(code, start, last, priority)
            else:
                page = await self._kline(url, code, "day", start, last, size, priority)
            rows = [row for row in page if row.day <= last] + rows
            if len(page) < size or page[0].day <= start:
                break
            last = page[0].day - timedelta(days=1)
        return [row for row in rows if start <= row.day <= end]

    def _recent_downloads(self) -> dict[str, _Download]:
        now = self._clock()
        self._downloads = {key: item for key, item in self._downloads.items() if now - item.at < _REUSE}
        return self._downloads

    def _keep(self, code: str, download: _Download) -> None:
        """Remembers the download unless a longer one of the same code is there."""
        previous = self._downloads.get(code)
        if previous is None or previous.end - previous.start <= download.end - download.start:
            self._downloads.pop(code, None)
            while len(self._downloads) >= _REUSE_CODES:
                del self._downloads[next(iter(self._downloads))]
            self._downloads[code] = download

    def _until(self, end: date) -> date:
        """Corporate actions are asked for up to today: the running session is downloaded along."""
        today = self._today()
        return today if timedelta(0) <= today - end <= _RECENT else end

    async def _daily(
        self, code: str, start: date, end: date, priority: str, *, not_before: datetime | None = None
    ) -> list[KlineRow]:
        """As-traded daily rows, as far as possible from the last download (unless that was made before
        ``not_before``): only what is older than its first day is asked for."""
        start = max(start, _HISTORY_START)
        known = self._recent_downloads().get(code)
        if known is not None and (known.end < end or (not_before is not None and known.at < not_before)):
            known = None
        if known is None or end < known.start:
            until = self._until(end)
            now = self._clock()
            known = _Download(start, until, now, await self._pages(RAW_URL, code, start, until, _RAW_PAGE, priority))
            self._keep(code, known)
        elif start < known.start:
            older = await self._pages(RAW_URL, code, start, known.start - timedelta(days=1), _RAW_PAGE, priority)
            known = _Download(start, known.end, known.at, older + known.rows)
            self._keep(code, known)
        return [row for row in known.rows if start <= row.day <= end]

    def _last_final(self, end: date) -> date:
        """The last day up to ``end`` whose bar is final: the one of the running session is not until shortly
        after the regular close."""
        local = self._clock().astimezone(NEW_YORK)
        return min(end, local.date() if local.time() >= _SESSION_SETTLED else local.date() - timedelta(days=1))

    def _completed_bars(self, instrument: InstrumentRef, rows: Sequence[KlineRow], start: date, end: date) -> BarData:
        bars = build_bars(
            instrument.symbol,
            ((date_to_epoch(row.day), row.open, row.high, row.low, row.close, row.volume) for row in rows),
            now=self._clock(),
            source=NAME,
        )
        if len(bars) * 2 < len(rows):
            raise SchemaChangedError("k-line: open, high, low and close contradict each other", provider=NAME)
        if bars.is_empty:
            raise NoDataError(f"k-line: no completed bars between {start} and {end}", provider=NAME)
        return bars

    async def daily_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        """As-traded daily bars back to March 2007. The bar of the running session is left out until
        shortly after the regular close."""
        code = await self._code(instrument, priority)
        last = self._last_final(end)
        settled = datetime.combine(last, _SESSION_SETTLED, tzinfo=NEW_YORK)
        rows = await self._daily(code, start, last, priority, not_before=settled) if start <= last else []
        return self._completed_bars(instrument, rows, start, end)

    async def newest_bars(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_INTERACTIVE
    ) -> BarData:
        """The last 2,000 bars. It is the first request of :meth:`daily_bars`, which goes on from there."""
        code = await self._code(instrument, priority)
        first, last, until = max(start, _HISTORY_START), self._last_final(end), self._until(end)
        now = self._clock()
        page = await self._kline(RAW_URL, code, "day", first, until, _RAW_PAGE, priority)
        rows = [row for row in page if first <= row.day <= until]
        self._keep(code, _Download(first if len(page) < _RAW_PAGE else rows[0].day, until, now, rows))
        return self._completed_bars(instrument, [row for row in rows if row.day <= last], start, end)

    async def intraday_bars(self, instrument: InstrumentRef, day: date | None = None) -> BarData:
        """The vendor's one-minute price line of the current session, or of the last one before the open.
        Asking for another ``day`` raises :class:`NoDataError`."""
        code = await self._code(instrument)
        payload = await self._fetcher.get_json(MINUTE_URL, group=GROUP_BARS, params={"code": code})
        bars = build_bars(
            instrument.symbol, parse_minutes(payload, code), now=self._clock(), timeframe="1m", source=NAME
        )
        if bars.is_empty:
            raise NoDataError("minute line: no points", provider=NAME)
        session = epoch_to_datetime(int(bars.ts[-1])).astimezone(NEW_YORK).date()
        if day is not None and day != session:
            raise NoDataError(f"minute line: points exist for {session} only", provider=NAME)
        return bars

    # ------------------------------------------------------------------ reference data

    async def search(self, query: str, *, limit: int = 12) -> list[SearchHit]:
        needle = " ".join(query.split())[:40]
        if not needle or limit <= 0:
            return []
        text = await self._fetcher.get_text(
            SEARCH_URL, group=GROUP_SEARCH, params={"v": 2, "q": needle.lower(), "t": "us"}
        )
        return parse_search(text)[:limit]

    async def lookup(self, symbol: str) -> SearchHit | None:
        return (await self.listings([symbol])).get(symbol)

    async def listings(self, symbols: Sequence[str]) -> dict[str, SearchHit]:
        codes = [
            code
            for symbol in symbols[: self.max_quote_batch]
            if (code := to_provider_symbol(symbol, "index" if symbol in _INDICES else "equity")) is not None
        ]
        return parse_listings(await self._quote_text(codes, PRIORITY_INTERACTIVE)) if codes else {}

    async def profile(self, instrument: InstrumentRef) -> dict[str, Any]:
        """Present figures from the quote statement (see :func:`parse_profile`); the vendor has no sector and
        no description."""
        code = self.provider_symbol(instrument)
        if code is None:
            raise SymbolNotSupportedError(f"{NAME} does not serve {instrument.symbol}", provider=NAME)
        return parse_profile(await self._quote_text([code], PRIORITY_INTERACTIVE), instrument.symbol)

    # ------------------------------------------------------------------ corporate actions

    async def splits(
        self, instrument: InstrumentRef, start: date, end: date, *, priority: str = PRIORITY_BACKFILL
    ) -> list[ActionData]:
        """Splits and spin-offs since March 2007 (a spin-off as the factor by which it changes the price
        basis). Long ranges are narrowed down with the monthly series (two requests); each month with an
        unexplained step costs one or two more."""
        code = await self._action_code(instrument, priority)
        start, end = max(start, _HISTORY_START), min(end, self._today())
        found: dict[date, float] = {}
        if end - start <= _SHORT_RANGE:
            found = await self._compare_days(code, start - timedelta(days=10), end, priority)
        else:
            months = await self._monthly(code, priority)
            windows = [window for window in step_windows(months.raw, months.total) if window.last >= start]
            if len(windows) > _MAX_STEP_WINDOWS:
                found = await self._compare_days(code, start, end, priority)
            else:
                for window in windows:
                    found |= await self._resolve(code, window, end, priority)
        return [
            ActionData(instrument.symbol, day, "split", ratio, NAME)
            for day, ratio in sorted(found.items())
            if start <= day <= end
        ]

    async def _monthly(self, code: str, priority: str) -> _Months:
        now = self._clock()
        self._months = {key: item for key, item in self._months.items() if now - item.at < _REUSE}
        known = self._months.get(code)
        if known is None:
            raw = await self._kline(RAW_URL, code, "month", None, None, _MONTHS, priority)
            if not raw:
                raise NoDataError("k-line: no monthly bars", provider=NAME)
            known = _Months(now, raw, await self._kline(TOTAL_URL, code, "month", None, None, _MONTHS, priority))
            self._months[code] = known
        return known

    async def _resolve(self, code: str, window: StepWindow, end: date, priority: str) -> dict[date, float]:
        margin = timedelta(days=12)
        first, last = window.first - margin, min(window.last + margin, end)
        rows = await self._daily(code, first, last, priority)
        if window.explained_by(rows):
            return {row.day: row.split for row in rows if row.split is not None}
        return await self._compare_days(code, first, last, priority)

    async def _adjusted_page(self, code: str, first: date, last: date, priority: str) -> list[KlineRow]:
        """The last rows of ``[first, last]`` in the adjusted series, as many as one request brings."""
        now = self._clock()
        self._adjusted = {key: item for key, item in self._adjusted.items() if now - item.at < _REUSE}
        known = self._adjusted.get((code, last))
        # A full page is the same for every earlier first day.
        if known is None or not (known.start == first or (len(known.rows) == _TOTAL_PAGE and first < known.start)):
            rows = await self._kline(TOTAL_URL, code, "day", first, last, _TOTAL_PAGE, priority)
            known = self._adjusted[code, last] = _Download(first, last, now, rows)
        return known.rows

    async def _compare_days(self, code: str, first: date, last: date, priority: str) -> dict[date, float]:
        raw = await self._daily(code, first, last, priority)
        if not raw:
            return {}
        return derive_splits(raw, await self._pages(TOTAL_URL, code, first, last, _TOTAL_PAGE, priority))

    async def dividends(self, instrument: InstrumentRef, start: date, end: date) -> list[ActionData]:
        """Cash dividends in US dollars per share, as paid."""
        code = await self._action_code(instrument)
        rows = await self._daily(code, start, min(end, self._today()), PRIORITY_BACKFILL)
        if not rows:
            raise NoDataError(f"k-line: no bars between {start} and {end}", provider=NAME)
        return [
            ActionData(instrument.symbol, row.day, "dividend", row.dividend, NAME)
            for row in rows
            if row.dividend is not None
        ]
