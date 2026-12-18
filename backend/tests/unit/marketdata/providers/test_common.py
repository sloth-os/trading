from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.marketdata.providers.common import (
    build_bars,
    build_quote,
    clean_text,
    clean_url,
    display_parts,
    epoch_ms_to_utc,
    parse_decimal,
    parse_display_timestamp,
    parse_float,
    parse_iso_instant,
    parse_positive,
    parse_us_date,
    wall_clock_ms_to_utc,
)
from app.marketdata.types import date_to_epoch

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$352.27", "352.27"),
        ("24,063.38", "24063.38"),
        ("391,547.786440", "391547.786440"),
        ("+37.27", "37.27"),
        ("-0.85%", "-0.85"),
        ("-$321,000", "-321000"),
        ("$-5", "-5"),
        ("(1,234.5)", "-1234.5"),
        ("\u22123.59", "-3.59"),
        (" 23.713716599999998 ", "23.713716599999998"),
        ("1e3", "1000"),
        (".5", "0.5"),
        (42, "42"),
        (4.37, "4.37"),
        (Decimal("1.10"), "1.10"),
    ],
)
def test_parse_decimal_reads_vendor_number_formats(text: object, expected: str) -> None:
    assert parse_decimal(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text",
    ["", "  ", "--", "N/A", "n/a", "null", "abc", "1.2.3", "12abc", "+-5", "$", "1,2,x", "nan", "inf",
     "Infinity", None, True, float("nan"), float("inf"), [1], "9" * 80],
)  # fmt: skip
def test_parse_decimal_rejects_placeholders_and_garbage(text: object) -> None:
    assert parse_decimal(text) is None


def test_parse_float_and_positive() -> None:
    assert parse_float("$1,000.50") == 1000.5
    assert parse_positive("0") is None
    assert parse_positive("-3") is None
    assert parse_positive("0.0001") == 0.0001


def test_timestamp_decoding() -> None:
    # Daily chart keys are UTC midnights in milliseconds.
    assert epoch_ms_to_utc(1796774400000) == datetime(2026, 12, 9, tzinfo=UTC)
    # Intraday keys are New York wall-clock time written as if it were UTC: 9:00 PM ET = 02:00 UTC.
    assert wall_clock_ms_to_utc(1796850000000) == datetime(2026, 12, 10, 2, 0, tzinfo=UTC)
    # Summer time: 9:30 AM EDT = 13:30 UTC.
    assert wall_clock_ms_to_utc(1_782_898_200_000) == datetime(2026, 7, 1, 13, 30, tzinfo=UTC)
    assert epoch_ms_to_utc("soon") is None
    assert epoch_ms_to_utc(1e30) is None


def test_date_and_instant_parsing() -> None:
    assert parse_us_date("12/09/2026") == date(2026, 12, 9)
    assert parse_us_date("1/2/1990") == date(1990, 1, 2)
    assert parse_us_date("13/40/2026") is None
    assert parse_us_date("N/A") is None
    assert parse_iso_instant("2026-12-10T13:45:58.575720396Z") == datetime(2026, 12, 10, 13, 45, 58, 575720, tzinfo=UTC)
    assert parse_iso_instant("2026-12-10T09:31:11.7176607-05:00") == datetime(
        2026, 12, 10, 14, 31, 11, 717660, tzinfo=UTC
    )
    assert parse_iso_instant("2026-12-09T17:16:00") is None
    assert parse_iso_instant("yesterday at noon") is None


def test_display_timestamps() -> None:
    assert parse_display_timestamp("Dec 10, 2026 9:31 AM ET") == datetime(2026, 12, 10, 14, 31, tzinfo=UTC)
    assert parse_display_timestamp("Closed at Dec 9, 2026 4:00 PM ET") == datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
    assert parse_display_timestamp("Jul 1, 2026 12:05 AM ET") == datetime(2026, 7, 1, 4, 5, tzinfo=UTC)
    # A date alone means the regular close of that day.
    assert parse_display_timestamp("Dec 9, 2026") == datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
    assert display_parts("Dec 9, 2026") == (date(2026, 12, 9), None)
    assert display_parts("Dec 10, 2026 12:30 PM ET") == (date(2026, 12, 10), time(12, 30))
    assert display_parts("Foo 10, 2026") is None
    assert display_parts("Dec 10, 2026 13:30 PM ET") is None
    assert parse_display_timestamp(None) is None


def test_build_bars_validates_rows() -> None:
    day = date_to_epoch(date(2026, 12, 7))
    step = 86_400
    rows = [
        (day + step, 10.0, 11.0, 9.5, 10.5, 1000.0),
        (day, 0.0, 12.0, 0.0, 11.123456789, None),  # zero open and low stand for "missing"
        (day + 2 * step, 10.0, 9.0, 9.5, 10.0, 5.0),  # high below low
        (day + 3 * step, 10.0, 10.2, 9.9, 12.0, 5.0),  # close far above the high
        (day + 4 * step, 10.0, 11.0, 9.0, 0.0, 5.0),  # no close
        (day + 30 * step, 10.0, 11.0, 9.0, 10.0, 5.0),  # in the future
        (day + step, 10.0, 11.0, 9.5, 10.6, -4.0),  # duplicate key: the later row wins
    ]
    bars = build_bars("TEST", rows, now=NOW, source="unit")

    assert [int(ts) for ts in bars.ts] == [day, day + step]
    assert bars.source == "unit"
    assert bars.open[0] == bars.close[0] == 11.123457  # substituted and rounded
    assert bars.low[0] == 11.123457 and bars.high[0] == 12.0
    assert bars.close[1] == 10.6 and bars.volume.tolist() == [0.0, 0.0]


def test_build_bars_widens_rounding_noise_and_filters_range() -> None:
    day = date_to_epoch(date(2026, 12, 7))
    rows = [(day, 10.0, 10.0, 9.0, 10.0004, 1.0), (day + 86_400, 10.0, 11.0, 9.0, 10.0, 1.0)]
    bars = build_bars("TEST", rows, now=NOW, start=date(2026, 12, 7), end=date(2026, 12, 7))
    assert len(bars) == 1
    assert bars.high[0] == 10.0004  # high within rounding of the close is widened, not rejected


def test_build_quote_validation() -> None:
    quote = build_quote(
        symbol="X", price=10.0, ts=NOW - timedelta(minutes=1), now=NOW, source="unit", delayed=True,
        bid=10.2, ask=10.1, high=9.0, low=9.5, open=0.0, prev_close=-1.0, volume=-5.0,
    )  # fmt: skip
    assert quote is not None
    assert (quote.bid, quote.ask, quote.high, quote.low, quote.open, quote.prev_close, quote.volume) == (None,) * 7
    assert quote.observed_at == NOW

    ok = build_quote(symbol="X", price=10.0, ts=NOW, now=NOW, source="unit", delayed=False, bid=9.9, ask=10.1)
    assert ok is not None and (ok.bid, ok.ask, ok.delayed) == (9.9, 10.1, False)

    def reject(price: float | None, ts: datetime | None) -> bool:
        return build_quote(symbol="X", price=price, ts=ts, now=NOW, source="unit", delayed=True) is None

    assert reject(0.0, NOW)
    assert reject(None, NOW)
    assert reject(float("nan"), NOW)
    assert reject(10.0, None)
    assert reject(10.0, NOW + timedelta(minutes=10))  # from the future
    assert reject(10.0, datetime(2026, 12, 10, 15, 0))  # naive
    assert not reject(10.0, NOW + timedelta(seconds=30))  # clock skew is tolerated


def test_clean_text_reduces_untrusted_markup_to_plain_text() -> None:
    dirty = (
        "<b>Buy</b>&nbsp;now &lt;script&gt;alert(1)&lt;/script&gt;\x00\u202e evil\u200b\n\n  news <img src=x onerror=y>"
    )
    assert clean_text(dirty) == "Buy now alert(1) evil news"
    assert clean_text("a" * 50, limit=10) == "a" * 9 + "…"
    assert clean_text(None) == ""
    assert clean_text(12) == ""


def test_clean_url_accepts_only_web_links() -> None:
    base = "https://www.nasdaq.com"
    assert clean_url("/articles/x", base=base, allowed_hosts=("nasdaq.com",)) == "https://www.nasdaq.com/articles/x"
    assert clean_url("https://www.apple.com") == "https://www.apple.com"
    assert clean_url("javascript:alert(1)", base=base) == ""
    assert clean_url("data:text/html,x") == ""
    assert clean_url("https://evil.example/x", base=base, allowed_hosts=("nasdaq.com",)) == ""
    assert clean_url("//evil.example/x", base=base, allowed_hosts=("nasdaq.com",)) == ""
    assert clean_url("https://user:pw@www.nasdaq.com/x") == ""
    assert clean_url("https://www.nasdaq.com/a b") == ""
    assert clean_url(None) == ""
