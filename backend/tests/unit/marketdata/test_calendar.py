from __future__ import annotations

import hashlib
import itertools
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from app.marketdata.api import TradingCalendar
from app.marketdata.calendar import (
    DATA_FILE,
    FIRST_YEAR,
    LAST_YEAR,
    AlwaysOpenCalendar,
    CalendarRangeError,
    XNYSCalendar,
    XNYSData,
    get_calendar,
    rule_closures,
    rule_early_closes,
)

XNYS = get_calendar("XNYS")
assert isinstance(XNYS, XNYSCalendar)

#: Unscheduled full-day closures that no holiday rule predicts.
AD_HOC_CLOSURES = {
    date(1994, 4, 27): "funeral of President Nixon",
    date(2001, 9, 11): "terrorist attacks",
    date(2001, 9, 12): "terrorist attacks",
    date(2001, 9, 13): "terrorist attacks",
    date(2001, 9, 14): "terrorist attacks",
    date(2004, 6, 11): "funeral of President Reagan",
    date(2007, 1, 2): "funeral of President Ford",
    date(2012, 10, 29): "hurricane Sandy",
    date(2012, 10, 30): "hurricane Sandy",
    date(2018, 12, 5): "funeral of President G. H. W. Bush",
    date(2025, 1, 9): "funeral of President Carter",
}

#: Shortened sessions the exchange declared ad hoc (a Friday or a year end next to a holiday).
AD_HOC_EARLY_CLOSES = {date(1996, 7, 5), date(1997, 12, 26), date(1999, 12, 31), date(2002, 7, 5), date(2003, 12, 26)}
#: Days today's practice would shorten but the exchange did not: the 13:00 close on 3 July and after
#: Thanksgiving was not yet established in 1990-91, and in 1996 and 2002 5 July was shortened instead.
RULE_ONLY_EARLY_CLOSES = {
    date(1990, 7, 3),
    date(1990, 11, 23),
    date(1991, 7, 3),
    date(1991, 11, 29),
    date(1996, 7, 3),
    date(2002, 7, 3),
}
#: Early closes at 14:00 instead of 13:00 (the practice until 1992).
CLOSES_AT_14 = {date(1990, 12, 24), date(1991, 12, 24), date(1992, 11, 27), date(1992, 12, 24)}

SESSIONS_PER_YEAR = {
    1990: 253, 1991: 253, 1992: 254, 1993: 253, 1994: 252, 1995: 252, 1996: 254, 1997: 253, 1998: 252,
    1999: 252, 2000: 252, 2001: 248, 2002: 252, 2003: 252, 2004: 252, 2005: 252, 2006: 251, 2007: 251,
    2008: 253, 2009: 252, 2010: 252, 2011: 252, 2012: 250, 2013: 252, 2014: 252, 2015: 252, 2016: 252,
    2017: 251, 2018: 251, 2019: 252, 2020: 253, 2021: 252, 2022: 251, 2023: 250, 2024: 252, 2025: 250,
    2026: 251, 2027: 251,
}  # fmt: skip


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def year_sessions(calendar: TradingCalendar, year: int) -> list[date]:
    return calendar.sessions_between(date(year, 1, 1), date(year, 12, 31))


# --------------------------------------------------------------------------- protocol, registry, data file


def test_calendars_implement_the_protocol() -> None:
    assert isinstance(XNYS, TradingCalendar)
    assert isinstance(get_calendar("24x7"), TradingCalendar)
    assert XNYS.name == "XNYS" and str(XNYS.tz) == "America/New_York"
    assert get_calendar("24x7").name == "24x7"


def test_get_calendar_returns_shared_instances_and_rejects_unknown_names() -> None:
    assert get_calendar("XNYS") is get_calendar("XNYS")
    assert get_calendar("24x7") is get_calendar("24x7")
    with pytest.raises(ValueError, match="unknown trading calendar"):
        get_calendar("XLON")


def test_data_version_exposes_provenance_and_range() -> None:
    version = XNYS.data_version
    assert version is not None
    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    assert version.library == "exchange_calendars"
    assert version.library_version == raw["library_version"]
    assert version.generated_on == date.fromisoformat(raw["generated_on"])
    assert version.first_day == date(1990, 1, 1)
    assert version.last_day >= date(2027, 12, 31)
    assert raw["library_version"] in str(version) and raw["generated_on"] in str(version)
    assert get_calendar("24x7").data_version is None
    assert XNYSCalendar(use_data=False).data_version is None


def test_data_file_is_internally_consistent() -> None:
    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    data = XNYSData.from_json(raw)
    assert raw["closures"] == sorted(raw["closures"])
    assert all(day.weekday() < 5 for day in data.closures)
    assert all(day.weekday() < 5 and day not in data.closures for day in data.early_closes)
    assert len(data.sessions()) == raw["session_count"]
    with pytest.raises(ValueError, match="session count"):
        XNYSData.from_json({**raw, "session_count": raw["session_count"] + 1})
    with pytest.raises(ValueError, match="not an XNYS"):
        XNYSData.from_json({**raw, "calendar": "XLON"})


def test_history_is_frozen() -> None:
    """The synthetic generator numbers sessions with this calendar: a change to past sessions shifts
    synthetic prices. If this fails after regenerating the data file, bump ``SYNTH_VERSION``."""
    sessions = XNYS.sessions_between(date(1990, 1, 1), date(2026, 12, 17))
    digest = hashlib.blake2b(",".join(day.isoformat() for day in sessions).encode(), digest_size=8).hexdigest()
    assert len(sessions) == 9309
    assert digest == "38451277c634d788"


# --------------------------------------------------------------------------- sessions


def test_2027_holidays() -> None:
    weekdays = {date(2027, 1, 1) + timedelta(days=i) for i in range(365)}
    weekdays = {day for day in weekdays if day.weekday() < 5}
    closed = sorted(weekdays - set(year_sessions(XNYS, 2027)))
    assert closed == [
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
    ]
    assert len(year_sessions(XNYS, 2027)) == 251


@pytest.mark.parametrize("year", sorted(SESSIONS_PER_YEAR))
def test_session_counts_per_year(year: int) -> None:
    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    weekdays = sum(
        1 for i in range(366) if (d := date(year, 1, 1) + timedelta(days=i)).year == year and d.weekday() < 5
    )
    closures = sum(1 for text in raw["closures"] if text.startswith(str(year)))
    assert len(year_sessions(XNYS, year)) == weekdays - closures == SESSIONS_PER_YEAR[year]


def test_session_count_of_the_data_range_matches_the_file() -> None:
    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    sessions = XNYS.sessions_between(date.fromisoformat(raw["first_day"]), date.fromisoformat(raw["last_day"]))
    assert len(sessions) == raw["session_count"]
    assert sessions[0] == date(1990, 1, 2)


def test_rules_agree_with_data_except_for_ad_hoc_closures() -> None:
    data = XNYSData.load()
    years = range(data.version.first_day.year, data.version.last_day.year + 1)
    by_rule = set().union(*(rule_closures(year) for year in years))
    assert data.closures - by_rule == set(AD_HOC_CLOSURES)
    assert by_rule - data.closures == set()


def test_early_close_rules_agree_with_data_except_for_documented_days() -> None:
    data = XNYSData.load()
    years = range(data.version.first_day.year, data.version.last_day.year + 1)
    by_rule = set().union(*(rule_early_closes(year) for year in years))
    assert set(data.early_closes) - by_rule == AD_HOC_EARLY_CLOSES
    assert by_rule - set(data.early_closes) == RULE_ONLY_EARLY_CLOSES
    assert {day for day, minutes in data.early_closes.items() if minutes != 13 * 60} == CLOSES_AT_14
    assert all(data.early_closes[day] == 14 * 60 for day in CLOSES_AT_14)


def test_rule_based_calendar_matches_data_based_calendar_in_recent_years() -> None:
    rules = XNYSCalendar(use_data=False)
    for year in range(2013, 2028):
        expected = [day for day in year_sessions(XNYS, year) if day not in AD_HOC_CLOSURES]
        assert [day for day in year_sessions(rules, year) if day not in AD_HOC_CLOSURES] == expected
        for day in expected:
            assert rules.session(day) == XNYS.session(day)


def test_rules_apply_outside_the_data_range() -> None:
    # 2030: Thanksgiving on 28 November, Christmas on a Wednesday, Independence Day on a Thursday.
    assert not XNYS.is_session(date(2030, 11, 28))
    assert not XNYS.is_session(date(2030, 12, 25))
    assert not XNYS.is_session(date(2030, 4, 19))  # Good Friday
    for early in (date(2030, 7, 3), date(2030, 11, 29), date(2030, 12, 24)):
        info = XNYS.session(early)
        assert info is not None and info.early_close
        assert info.close.astimezone(XNYS.tz).hour == 13
    # 2033: Christmas and New Year's Day 2034 fall on Sundays, Juneteenth on a Sunday.
    assert not XNYS.is_session(date(2033, 12, 26))
    assert not XNYS.is_session(date(2033, 6, 20))
    assert not XNYS.is_session(date(2034, 1, 2))
    # New Year's Day on a Saturday is not observed on the Friday before.
    assert date(2028, 1, 1).weekday() == 5
    assert XNYS.is_session(date(2027, 12, 31))
    assert XNYS.is_session(date(2028, 1, 3))
    # Before the data starts: no Martin Luther King Jr. Day and no Juneteenth yet.
    assert XNYS.is_session(date(1989, 1, 16))
    assert not XNYS.is_session(date(1989, 12, 25))
    assert len(year_sessions(XNYS, 2030)) == 251


def test_rule_helpers() -> None:
    assert rule_closures(2024) == {
        date(2024, 1, 1),
        date(2024, 1, 15),
        date(2024, 2, 19),
        date(2024, 3, 29),
        date(2024, 5, 27),
        date(2024, 6, 19),
        date(2024, 7, 4),
        date(2024, 9, 2),
        date(2024, 11, 28),
        date(2024, 12, 25),
    }
    assert rule_early_closes(2024) == {date(2024, 7, 3), date(2024, 11, 29), date(2024, 12, 24)}
    # 2021: Christmas on a Saturday is observed on Friday the 24th, which therefore is no early close.
    assert date(2021, 12, 24) in rule_closures(2021)
    assert rule_early_closes(2021) == {date(2021, 11, 26)}


def test_sessions_between_and_weekends() -> None:
    assert XNYS.sessions_between(date(2026, 12, 21), date(2026, 12, 28)) == [
        date(2026, 12, 21),
        date(2026, 12, 22),
        date(2026, 12, 23),
        date(2026, 12, 24),
        date(2026, 12, 28),
    ]
    assert XNYS.sessions_between(date(2026, 12, 19), date(2026, 12, 20)) == []
    assert XNYS.sessions_between(date(2026, 12, 22), date(2026, 12, 21)) == []
    assert not XNYS.is_session(date(2026, 12, 19))
    assert XNYS.session(date(2026, 12, 25)) is None


def test_next_previous_and_snapping() -> None:
    friday, saturday, monday = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 21)
    assert XNYS.next_session(friday) == monday
    assert XNYS.next_session(saturday) == monday
    assert XNYS.previous_session(monday) == friday
    assert XNYS.previous_session(saturday) == friday
    assert XNYS.session_on_or_after(saturday) == monday
    assert XNYS.session_on_or_after(monday) == monday
    assert XNYS.session_on_or_before(saturday) == friday
    assert XNYS.session_on_or_before(friday) == friday
    # Thanksgiving 2026 and the following weekend.
    assert XNYS.next_session(date(2026, 11, 25)) == date(2026, 11, 27)
    assert XNYS.previous_session(date(2026, 11, 30)) == date(2026, 11, 27)


def test_next_previous_add_sessions_round_trips() -> None:
    sessions = XNYS.sessions_between(date(1989, 6, 1), date(2029, 6, 30))
    assert sessions == sorted(set(sessions))
    for earlier, later in itertools.pairwise(sessions):
        assert XNYS.next_session(earlier) == later
        assert XNYS.previous_session(later) == earlier
    for index in range(0, len(sessions) - 300, 97):
        day = sessions[index]
        for n in (0, 1, 5, 21, 252):
            ahead = XNYS.add_sessions(day, n)
            assert ahead == sessions[index + n]
            assert XNYS.add_sessions(ahead, -n) == day
            assert XNYS.session_position(ahead) - XNYS.session_position(day) == n


def test_add_sessions_snaps_forward_first() -> None:
    saturday = date(2026, 12, 19)
    assert XNYS.add_sessions(saturday, 0) == date(2026, 12, 21)
    assert XNYS.add_sessions(saturday, 1) == date(2026, 12, 22)
    assert XNYS.add_sessions(saturday, -1) == date(2026, 12, 18)
    assert XNYS.session_position(saturday) == XNYS.session_position(date(2026, 12, 21))


def test_out_of_range_dates_raise() -> None:
    with pytest.raises(CalendarRangeError):
        XNYS.is_session(date(FIRST_YEAR - 1, 12, 31))
    with pytest.raises(CalendarRangeError):
        XNYS.next_session(date(LAST_YEAR, 12, 31))
    with pytest.raises(CalendarRangeError):
        XNYS.previous_session(date(FIRST_YEAR, 1, 1))
    with pytest.raises(CalendarRangeError):
        XNYS.add_sessions(date(2026, 1, 2), 10**6)
    assert XNYS.sessions_between(date(1, 1, 1), date(FIRST_YEAR, 1, 5)) == [
        date(FIRST_YEAR, 1, 2),
        date(FIRST_YEAR, 1, 3),
        date(FIRST_YEAR, 1, 4),
        date(FIRST_YEAR, 1, 5),
    ]
    assert XNYS.last_completed_session(utc(FIRST_YEAR, 1, 1, 12)) is None


# --------------------------------------------------------------------------- session times


def test_regular_session_hours_follow_daylight_saving_time() -> None:
    winter = XNYS.session(date(2026, 1, 5))
    summer = XNYS.session(date(2026, 7, 6))
    assert winter is not None and summer is not None
    assert (winter.open, winter.close) == (utc(2026, 1, 5, 14, 30), utc(2026, 1, 5, 21, 0))
    assert (summer.open, summer.close) == (utc(2026, 7, 6, 13, 30), utc(2026, 7, 6, 20, 0))
    assert not winter.early_close and not summer.early_close


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (date(2026, 3, 6), date(2026, 3, 9)),  # DST starts on Sunday 8 March 2026
        (date(2026, 10, 30), date(2026, 11, 2)),  # and ends on Sunday 1 November 2026
        (date(2027, 3, 12), date(2027, 3, 15)),
        (date(2027, 11, 5), date(2027, 11, 8)),
    ],
)
def test_dst_boundaries(before: date, after: date) -> None:
    first, second = XNYS.session(before), XNYS.session(after)
    assert first is not None and second is not None
    assert XNYS.next_session(before) == after
    shift = (second.open - first.open) - timedelta(days=(after - before).days)
    assert abs(shift) == timedelta(hours=1)
    for info in (first, second):
        assert info.close - info.open == timedelta(hours=6, minutes=30)
        local_open = info.open.astimezone(XNYS.tz)
        assert (local_open.hour, local_open.minute) == (9, 30)
        assert info.close.astimezone(XNYS.tz).hour == 16


def test_early_closes() -> None:
    christmas_eve = XNYS.session(date(2026, 12, 24))
    assert christmas_eve is not None
    assert christmas_eve.early_close
    assert christmas_eve.open == utc(2026, 12, 24, 14, 30)
    assert christmas_eve.close == utc(2026, 12, 24, 18, 0)
    black_friday = XNYS.session(date(2026, 11, 27))
    assert black_friday is not None and black_friday.close == utc(2026, 11, 27, 18, 0)
    summer = XNYS.session(date(2025, 7, 3))
    assert summer is not None and summer.close == utc(2025, 7, 3, 17, 0)
    old = XNYS.session(date(1992, 12, 24))
    assert old is not None and old.early_close and old.close == utc(1992, 12, 24, 19, 0)


def test_market_state_around_open_and_close() -> None:
    # Thursday 17 December 2026: 09:30 ET = 14:30 UTC, 16:00 ET = 21:00 UTC.
    assert XNYS.market_state(utc(2026, 12, 17, 8, 59, 59)) == "closed"
    assert XNYS.market_state(utc(2026, 12, 17, 9, 0)) == "pre"
    assert XNYS.market_state(utc(2026, 12, 17, 14, 29, 59)) == "pre"
    assert XNYS.market_state(utc(2026, 12, 17, 14, 30)) == "regular"
    assert XNYS.market_state(utc(2026, 12, 17, 20, 59, 59)) == "regular"
    assert XNYS.market_state(utc(2026, 12, 17, 21, 0)) == "post"
    assert XNYS.market_state(utc(2026, 12, 18, 0, 59, 59)) == "post"
    assert XNYS.market_state(utc(2026, 12, 18, 1, 0)) == "closed"
    # Weekend and holiday.
    assert XNYS.market_state(utc(2026, 12, 19, 16, 0)) == "closed"
    assert XNYS.market_state(utc(2026, 12, 25, 16, 0)) == "closed"
    # Early close: regular until 13:00 ET, post-market until 17:00 ET.
    assert XNYS.market_state(utc(2026, 12, 24, 17, 59, 59)) == "regular"
    assert XNYS.market_state(utc(2026, 12, 24, 18, 0)) == "post"
    assert XNYS.market_state(utc(2026, 12, 24, 21, 59, 59)) == "post"
    assert XNYS.market_state(utc(2026, 12, 24, 22, 0)) == "closed"
    # Naive datetimes are UTC.
    assert XNYS.market_state(datetime(2026, 12, 17, 14, 30)) == "regular"


def test_is_open_and_session_at() -> None:
    assert not XNYS.is_open(utc(2026, 12, 17, 14, 29, 59))
    assert XNYS.is_open(utc(2026, 12, 17, 14, 30))
    assert XNYS.is_open(utc(2026, 12, 17, 20, 59, 59))
    assert not XNYS.is_open(utc(2026, 12, 17, 21, 0))
    info = XNYS.session_at(utc(2026, 12, 17, 15, 0))
    assert info is not None and info.day == date(2026, 12, 17)
    assert XNYS.session_at(utc(2026, 12, 17, 21, 0)) is None
    assert XNYS.session_at(utc(2026, 12, 19, 15, 0)) is None
    # An instant in another time zone is converted, not reinterpreted.
    tokyo = datetime(2026, 12, 18, 0, 0, tzinfo=XNYS.tz).astimezone(UTC) - timedelta(hours=9)
    assert XNYS.session_at(tokyo) == XNYS.session(date(2026, 12, 17))


def test_extended_hours() -> None:
    assert XNYS.extended_hours(date(2026, 12, 17)) == (utc(2026, 12, 17, 9, 0), utc(2026, 12, 18, 1, 0))
    assert XNYS.extended_hours(date(2026, 12, 24)) == (utc(2026, 12, 24, 9, 0), utc(2026, 12, 24, 22, 0))
    assert XNYS.extended_hours(date(2026, 12, 25)) is None


def test_next_open() -> None:
    thursday_open = utc(2026, 12, 17, 14, 30)
    friday_open = utc(2026, 12, 18, 14, 30)
    assert XNYS.next_open(utc(2026, 12, 17, 9, 0)) == thursday_open
    assert XNYS.next_open(utc(2026, 12, 17, 14, 29, 59)) == thursday_open
    assert XNYS.next_open(thursday_open) == friday_open  # strictly after
    assert XNYS.next_open(utc(2026, 12, 17, 22, 0)) == friday_open
    assert XNYS.next_open(utc(2026, 12, 18, 23, 0)) == utc(2026, 12, 21, 14, 30)
    # 03:00 UTC on Friday is still Thursday evening in New York.
    assert XNYS.next_open(utc(2026, 12, 18, 3, 0)) == friday_open
    assert XNYS.next_open(utc(2026, 12, 24, 20, 0)) == utc(2026, 12, 28, 14, 30)


def test_last_completed_session() -> None:
    assert XNYS.last_completed_session(utc(2026, 12, 17, 20, 59, 59)) == date(2026, 12, 16)
    assert XNYS.last_completed_session(utc(2026, 12, 17, 21, 0)) == date(2026, 12, 17)
    assert XNYS.last_completed_session(utc(2026, 12, 17, 12, 0)) == date(2026, 12, 16)
    assert XNYS.last_completed_session(utc(2026, 12, 18, 3, 0)) == date(2026, 12, 17)
    assert XNYS.last_completed_session(utc(2026, 12, 20, 12, 0)) == date(2026, 12, 18)
    assert XNYS.last_completed_session(utc(2026, 12, 21, 14, 0)) == date(2026, 12, 18)
    # Early close: completed from 18:00 UTC; the following holiday does not change the answer.
    assert XNYS.last_completed_session(utc(2026, 12, 24, 17, 59)) == date(2026, 12, 23)
    assert XNYS.last_completed_session(utc(2026, 12, 24, 18, 0)) == date(2026, 12, 24)
    assert XNYS.last_completed_session(utc(2026, 12, 25, 18, 0)) == date(2026, 12, 24)


def test_lookups_are_fast() -> None:
    import time

    days = [date(1990, 1, 1) + timedelta(days=i) for i in range(0, 14_000, 7)]
    started = time.perf_counter()
    for day in days:
        XNYS.is_session(day)
        XNYS.next_session(day)
        XNYS.add_sessions(day, 20)
    assert time.perf_counter() - started < 0.5


# --------------------------------------------------------------------------- 24x7


def test_always_open_calendar() -> None:
    calendar = AlwaysOpenCalendar()
    saturday = date(2026, 12, 19)
    assert calendar.is_session(saturday)
    info = calendar.session(saturday)
    assert info is not None
    assert (info.open, info.close, info.early_close) == (utc(2026, 12, 19), utc(2026, 12, 20), False)
    assert calendar.sessions_between(date(2026, 12, 30), date(2027, 1, 2)) == [
        date(2026, 12, 30),
        date(2026, 12, 31),
        date(2027, 1, 1),
        date(2027, 1, 2),
    ]
    assert calendar.sessions_between(saturday, saturday - timedelta(days=1)) == []
    assert calendar.next_session(saturday) == date(2026, 12, 20)
    assert calendar.previous_session(saturday) == date(2026, 12, 18)
    assert calendar.session_on_or_after(saturday) == saturday == calendar.session_on_or_before(saturday)
    assert calendar.add_sessions(saturday, 30) == date(2027, 1, 18)
    assert calendar.add_sessions(calendar.add_sessions(saturday, 30), -30) == saturday
    assert calendar.session_position(date(2027, 1, 18)) - calendar.session_position(saturday) == 30


def test_always_open_calendar_instants() -> None:
    calendar = get_calendar("24x7")
    at = utc(2026, 12, 19, 23, 59, 59)
    assert calendar.is_open(at)
    assert calendar.market_state(at) == "regular"
    assert calendar.market_state(utc(2026, 12, 25, 3, 0)) == "regular"
    assert calendar.session_at(at) == calendar.session(date(2026, 12, 19))
    assert calendar.next_open(at) == utc(2026, 12, 20)
    assert calendar.next_open(utc(2026, 12, 20)) == utc(2026, 12, 21)  # strictly after
    assert calendar.last_completed_session(at) == date(2026, 12, 18)
    assert calendar.last_completed_session(utc(2026, 12, 20)) == date(2026, 12, 19)
    # Sessions follow UTC days whatever the zone of the argument.
    eastern = datetime(2026, 12, 19, 20, 0, tzinfo=XNYS.tz)
    info = calendar.session_at(eastern)
    assert info is not None and info.day == date(2026, 12, 20)
