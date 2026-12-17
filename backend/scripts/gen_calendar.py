"""Regenerates ``app/marketdata/data/xnys.json`` from the ``exchange_calendars`` package.

The platform ships NYSE session data as a compact static file so that neither ``exchange_calendars``
nor pandas is needed at runtime. Run this script once a year (holiday tables for year N+1 are
published during year N) in a throwaway environment::

    uv venv /tmp/calvenv && uv pip install --python /tmp/calvenv/bin/python exchange_calendars
    /tmp/calvenv/bin/python backend/scripts/gen_calendar.py

The file lists only what cannot be derived from the weekday: full-day closures that fall on a weekday
and sessions with a shortened close. ``exchange_calendars`` has no upper bound for XNYS (dates beyond
its holiday tables are extrapolated from rules), so the default range ends with the calendar year of the
library's own default horizon (one year ahead of the generation date).

When an existing file is replaced, the script reports every session that changed. The synthetic market
generator numbers sessions with this calendar: a change to a day **that already lies in the past**
(typically an unscheduled closure since the last run) alters the synthetic prices from that day on,
which may already have been served, and requires bumping ``SYNTH_VERSION`` in
``app/marketdata/synthetic.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

CALENDAR = "XNYS"
TIMEZONE = "America/New_York"
FIRST_DAY = date(1990, 1, 1)
REGULAR_OPEN = "09:30"
REGULAR_CLOSE = "16:00"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "app" / "marketdata" / "data" / "xnys.json"


def build(first_day: date, last_day: date | None) -> dict[str, Any]:
    import exchange_calendars as xcals  # type: ignore[import-not-found, unused-ignore]

    if last_day is None:
        horizon = xcals.get_calendar(CALENDAR).last_session.date()
        last_day = date(horizon.year, 12, 31)
    calendar = xcals.get_calendar(CALENDAR, start=first_day.isoformat(), end=last_day.isoformat())
    schedule = calendar.schedule
    if schedule["break_start"].notna().any():
        raise SystemExit("unexpected lunch breaks in the XNYS schedule")

    sessions: set[date] = set()
    early_closes: dict[str, list[str]] = {}
    for session, row in schedule.iterrows():
        day = session.date()
        if day.weekday() >= 5:
            raise SystemExit(f"unexpected weekend session {day}")
        opens = row["open"].tz_convert(TIMEZONE).strftime("%H:%M")
        closes = row["close"].tz_convert(TIMEZONE).strftime("%H:%M")
        if opens != REGULAR_OPEN:
            raise SystemExit(f"unexpected open {opens} on {day}: the file format has no late opens")
        if closes != REGULAR_CLOSE:
            early_closes.setdefault(closes, []).append(day.isoformat())
        sessions.add(day)

    closures = [
        day.isoformat()
        for day in (first_day + timedelta(days=offset) for offset in range((last_day - first_day).days + 1))
        if day.weekday() < 5 and day not in sessions
    ]
    return {
        "calendar": CALENDAR,
        "timezone": TIMEZONE,
        "generated_on": date.today().isoformat(),
        "library": "exchange_calendars",
        "library_version": xcals.__version__,
        "first_day": first_day.isoformat(),
        "last_day": last_day.isoformat(),
        "regular_open": REGULAR_OPEN,
        "regular_close": REGULAR_CLOSE,
        "session_count": len(sessions),
        "closures": closures,
        "early_closes": {close: early_closes[close] for close in sorted(early_closes)},
    }


def _special_days(data: dict[str, Any]) -> dict[str, str]:
    """``{iso date: "closed" | close time}`` of every weekday that is not a regular full session."""
    special = dict.fromkeys(data["closures"], "closed")
    for close, days in data["early_closes"].items():
        special.update(dict.fromkeys(days, close))
    return special


def report_changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Differences between two data files inside the range both of them cover."""
    lo = max(old["first_day"], new["first_day"])
    hi = min(old["last_day"], new["last_day"])
    before, after = _special_days(old), _special_days(new)
    lines = []
    for day in sorted(set(before) | set(after)):
        if lo <= day <= hi and before.get(day) != after.get(day):
            frozen = " (in the past: bump SYNTH_VERSION)" if day <= new["generated_on"] else ""
            lines.append(f"{day}: {before.get(day, 'regular')} -> {after.get(day, 'regular')}{frozen}")
    return lines


def render(data: dict[str, Any]) -> str:
    """JSON with one line per top-level key: compact, yet reviewable in a diff."""
    body = ",\n".join(f"  {json.dumps(key)}: {json.dumps(value, separators=(',', ':'))}" for key, value in data.items())
    return "{\n" + body + "\n}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--start", type=date.fromisoformat, default=FIRST_DAY)
    parser.add_argument(
        "--end", type=date.fromisoformat, default=None, help="default: end of the library's horizon year"
    )
    args = parser.parse_args(argv)

    data = build(args.start, args.end)
    output: Path = args.output
    if output.exists():
        changes = report_changes(json.loads(output.read_text(encoding="utf-8")), data)
        for line in changes:
            print("changed:", line)
        if not changes:
            print("no session changed inside the previously covered range")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render(data), encoding="utf-8")
    print(
        f"wrote {output}: {data['session_count']} sessions {data['first_day']}..{data['last_day']}, "
        f"{len(data['closures'])} weekday closures, "
        f"{sum(len(days) for days in data['early_closes'].values())} early closes "
        f"({data['library']} {data['library_version']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
