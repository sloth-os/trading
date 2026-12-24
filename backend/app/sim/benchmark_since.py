"""What the benchmark has returned since each member of a competition started.

A moment is noted as a session and a factor (:class:`BenchmarkMark`): the level of the benchmark at the close of
that session, dividends reinvested, times the factor by which it had moved since. Between sessions, and at every
moment of a replay, the factor is one. Noting the factor instead of a price keeps a mark valid when the history is
restated for a split. Levels are read from the daily bars whenever the standings are computed.

A replay needs no notes, its members start at the session of their first snapshot. In a live competition the start,
later joiners and the end are noted in the document ``competitions.rules`` under ``benchmark``. A start that is not noted,
because its price was not to be had, is the last close before it; until the benchmark has a bar of that session, there is
no figure. The start of an account outside competitions is noted in ``accounts.settings`` (:func:`account_start`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal

import numpy as np

from app.core.clock import ensure_utc
from app.core.errors import NotFound
from app.db.models.sim import Account, Competition
from app.marketdata.api import TradingCalendar
from app.marketdata.types import date_to_epoch, epoch_to_date
from app.sim.closes import CLOSE_HISTORY, TIMELY, quote_is_of_session, trades_on
from app.sim.mapping import BENCHMARK_START_KEY
from app.sim.market_view import WorldMarket

if TYPE_CHECKING:
    from app.sim.standings import MemberBooks

__all__ = ["BenchmarkMark", "account_start", "benchmark_returns", "mark_at", "noted", "with_note"]

#: Entry of ``competitions.rules``: ``{"start": mark, "end": mark, "joined": {account id: mark}}``.
_KEY: Final = "benchmark"


@dataclass(frozen=True, slots=True)
class BenchmarkMark:
    session: date
    factor: float = 1.0
    #: False when the price of the moment was not to be had and an earlier one stands in.
    certain: bool = True
    #: The mode of the market data it was read in: where generated prices stood says nothing about real ones.
    mode: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"session": self.session.isoformat(), "factor": self.factor, "mode": self.mode}

    @staticmethod
    def from_dict(raw: Mapping[str, Any]) -> BenchmarkMark:
        return BenchmarkMark(date.fromisoformat(raw["session"]), float(raw["factor"]), mode=raw.get("mode"))


def noted(competition: Competition, name: Literal["start", "end"]) -> BenchmarkMark | None:
    raw = competition.rules.get(_KEY, {}).get(name)
    return None if raw is None else BenchmarkMark.from_dict(raw)


def _joined(competition: Competition, account_id: int) -> BenchmarkMark | None:
    raw = competition.rules.get(_KEY, {}).get("joined", {}).get(str(account_id))
    return None if raw is None else BenchmarkMark.from_dict(raw)


def with_note(
    rules: Mapping[str, Any], mark: BenchmarkMark, name: Literal["start", "end", "joined"], account_id: int = 0
) -> dict[str, Any]:
    """The document ``rules`` with ``mark`` added; ``joined`` is noted for ``account_id``."""
    notes = dict(rules.get(_KEY, {}))
    if name == "joined":
        notes[name] = {**notes.get(name, {}), str(account_id): mark.to_dict()}
    else:
        notes[name] = mark.to_dict()
    return {**rules, _KEY: notes}


async def mark_at(
    market: WorldMarket, at: datetime, *, otherwise: Literal["before", "after"] = "before"
) -> BenchmarkMark | None:
    """The benchmark at ``at``, a present or past moment of the world; ``None`` without any price.

    A moment within a session is known only while it is the present. When it has passed, the close before it is
    taken, or with ``otherwise="after"`` what the positions are valued at then: the latest price while the session
    goes on, else its close.
    """
    if market.view.is_replay:
        return None if market.view.last_session is None else BenchmarkMark(market.view.last_session)
    symbol = market.benchmark_symbol
    try:
        calendar = market.calendar_for(await market.resolve(symbol))
    except NotFound:
        return None
    session = calendar.session_at(at)
    last = calendar.last_completed_session(at)
    if last is None:
        return None
    now, after = market.view.now, otherwise == "after"
    present = session is not None and (trades_on(calendar, at, now) if after else now - at <= TIMELY)
    target = session.day if session is not None and after and not present else last
    bars = await market.bars(symbol, start=target - CLOSE_HISTORY, end=target)
    if bars.is_empty:
        return None
    known, close = epoch_to_date(int(bars.ts[-1])), float(bars.close[-1])
    if known == target and not present:
        return BenchmarkMark(known, certain=session is None or after)
    if not present and not quote_is_of_session(calendar, target, now):
        return BenchmarkMark(known, certain=False)
    # Either the session is in progress, or the bar of the last one has not arrived yet.
    price = None if present else (await market.closing_marks([symbol])).get(symbol)
    certain = price is not None
    if price is None:
        price = (await market.marks([symbol])).get(symbol)
    if session is not None and present:
        certain = market.answering(symbol)
        if not after and not certain:
            # A start has no second chance: a price of the session that is a little old is nearer to it than the last close.
            quote = await market.quote(symbol)
            certain = quote is not None and ensure_utc(quote.ts) >= session.open
    if price is None or close <= 0:
        return BenchmarkMark(known, certain=False)
    day = session.day if session is not None and present else target
    paid = await market.actions(symbol, start=known + timedelta(days=1), end=day, kinds=("dividend",))
    return BenchmarkMark(known, (float(price) + sum(item.value for item in paid)) / close, certain, market.mode)


def _opened_in_replay(opened: datetime) -> BenchmarkMark:
    return BenchmarkMark(ensure_utc(opened).astimezone(UTC).date())


async def account_start(market: WorldMarket, account: Account, opened: datetime) -> BenchmarkMark | None:
    """Where the benchmark stood when ``account`` was opened or reset, at ``opened``: as noted then, else the last
    close before it. ``None`` without a benchmark."""
    if market.view.is_replay:
        return _opened_in_replay(opened)
    raw = account.settings.get(BENCHMARK_START_KEY)
    start = None if raw is None else BenchmarkMark.from_dict(raw)
    if start is not None and start.mode in (None, market.mode):
        return start
    try:
        calendar = market.calendar_for(await market.resolve(market.benchmark_symbol))
    except NotFound:
        return None
    last = calendar.last_completed_session(ensure_utc(opened))
    return None if last is None else BenchmarkMark(last)


def _start_of(
    competition: Competition, member: MemberBooks, market: WorldMarket, calendar: TradingCalendar
) -> BenchmarkMark | None:
    if market.view.is_replay:
        return None if member.opened_ts is None else _opened_in_replay(member.opened_ts)
    own = _joined(competition, member.member.account_id)
    if own is not None and own.mode in (None, market.mode):
        return own
    if competition.start_at is None:
        return None
    start_at, joined_at = ensure_utc(competition.start_at), ensure_utc(member.member.joined_at)
    start = noted(competition, "start") if joined_at <= start_at else None
    if start is not None and start.mode in (None, market.mode):
        return start
    last = calendar.last_completed_session(max(start_at, joined_at))
    return None if last is None else BenchmarkMark(last, certain=False)


async def benchmark_returns(
    market: WorldMarket, competition: Competition, members: Sequence[MemberBooks], end: BenchmarkMark | None
) -> dict[int, float]:
    """The return of the benchmark from the own start of each member who is still in until ``end``, by account.
    Members for whom it cannot be told are missing."""
    if end is None:
        return {}
    try:
        calendar = market.calendar_for(await market.resolve(market.benchmark_symbol))
    except NotFound:
        return {}
    starts: dict[int, BenchmarkMark] = {}
    for item in members:
        start = _start_of(competition, item, market, calendar) if item.member.withdrawn_at is None else None
        if start is not None:
            starts[item.member.account_id] = start
    if not starts:
        return {}
    for day in {mark.session for mark in starts.values() if not mark.certain}:
        info = calendar.session(day)
        if info is not None and calendar.session_at(info.close) is None:  # its closing price is known before its bar
            close = await mark_at(market, info.close)
            if close is not None and close.certain:
                starts = {key: mark if mark.certain or mark.session != day else close for key, mark in starts.items()}
    sessions = [mark.session for mark in starts.values()]  # one can be later than the bar the end is measured from
    bars = await market.benchmark_total_return(min(sessions), max(end.session, *sessions))

    def level(mark: BenchmarkMark) -> float | None:
        index = int(np.searchsorted(bars.ts, date_to_epoch(mark.session), side="right")) - 1
        if index < 0 or (
            not mark.certain and index == len(bars) - 1 and epoch_to_date(int(bars.ts[index])) < mark.session
        ):
            return None
        return float(bars.close[index]) * mark.factor

    reached = level(end)
    returns: dict[int, float] = {}
    for account_id, start in starts.items():
        base = level(start)
        if reached is not None and base is not None and base > 0:
            returns[account_id] = reached / base - 1.0
    return returns
