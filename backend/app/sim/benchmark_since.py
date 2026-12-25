"""What the benchmark has returned since each member of a competition started.

A moment is noted as a session and a factor (:class:`BenchmarkMark`): the level of the benchmark at the close of
that session, dividends reinvested, times the factor by which it had moved since. Between sessions, and at every
moment of a replay, the factor is one. Noting the factor instead of a price keeps a mark valid when the history is
restated for a split. Levels are read from the daily bars whenever the standings are computed.

A replay needs no notes, its members start at the session of their first snapshot. In a live competition the start,
later joiners and the end are noted in the document ``competitions.rules`` under ``benchmark``. A start is noted with the
first price of a session that is asked for after it (:func:`first_mark`), as an order placed at that moment would fill.
Until then the benchmark has not moved for the member: what everybody can see coming while it is not traded here is no
part of the comparison. The start of an account outside competitions is noted in ``accounts.settings``
(:func:`account_start`).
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
from app.marketdata.types import date_to_epoch, epoch_to_date
from app.sim.closes import CLOSE_HISTORY, quote_is_of_session, trades_on
from app.sim.mapping import BENCHMARK_START_KEY
from app.sim.market_view import WorldMarket
from app.sim.offers import is_offer

if TYPE_CHECKING:
    from app.sim.standings import MemberBooks

__all__ = [
    "BenchmarkMark",
    "account_start",
    "benchmark_returns",
    "first_mark",
    "mark_at",
    "noted",
    "with_note",
    "without_start",
]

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


def _start_of(competition: Competition, account_id: int, joined_at: datetime, mode: str) -> BenchmarkMark | None:
    """The start of a member of a live competition at prices of ``mode``; ``None`` while it is not noted."""
    start_at = competition.start_at
    began_with_it = start_at is not None and ensure_utc(joined_at) <= ensure_utc(start_at)
    mark = noted(competition, "start") if began_with_it else _joined(competition, account_id)
    return mark if mark is not None and mark.mode in (None, mode) else None


def without_start(
    competition: Competition, members: Mapping[int, datetime], mode: str
) -> list[tuple[Literal["start", "joined"], int]]:
    """What has to be noted for :func:`with_note`, given the accounts of the members and when they joined."""
    start_at = competition.start_at
    waiting: set[tuple[Literal["start", "joined"], int]] = set()
    for account_id, joined_at in members.items():
        if _start_of(competition, account_id, joined_at, mode) is None:
            began_with_it = start_at is not None and ensure_utc(joined_at) <= ensure_utc(start_at)
            waiting.add(("start", 0) if began_with_it else ("joined", account_id))
    return sorted(waiting)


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


async def mark_at(market: WorldMarket, at: datetime, *, start: bool = False) -> BenchmarkMark | None:
    """The benchmark at ``at``, a present or past moment of the world: the latest price while the session of that moment
    goes on, afterwards its close, and between two sessions the close before it. ``None`` without any price.

    ``start``: a price of the session in progress is good enough although its source is silent. The start of an account
    has no second chance, and that price is nearer to it than the last close.
    """
    if market.view.is_replay:
        return None if market.view.last_session is None else BenchmarkMark(market.view.last_session)
    symbol = market.benchmark_symbol
    try:
        calendar = market.calendar_for(await market.resolve(symbol))
    except NotFound:
        return None
    session, last = calendar.session_at(at), calendar.last_completed_session(at)
    if last is None:
        return None
    now = market.view.now
    in_progress = session if trades_on(calendar, at, now) else None
    target = last if session is None or in_progress else session.day
    bars = await market.bars(symbol, start=target - CLOSE_HISTORY, end=target)
    if bars.is_empty:
        return None
    known, close = epoch_to_date(int(bars.ts[-1])), float(bars.close[-1])
    if in_progress is not None:
        price = (await market.marks([symbol])).get(symbol)
        certain = market.answering(symbol)
        if start and not certain:
            quote = await market.quote(symbol)
            certain = quote is not None and ensure_utc(quote.ts) >= in_progress.open
    elif known == target:
        return BenchmarkMark(known)
    elif quote_is_of_session(calendar, target, now):  # its bar has not arrived yet
        price = (await market.closing_marks([symbol])).get(symbol)
        certain = price is not None
        if price is None:
            price = (await market.marks([symbol])).get(symbol)
    else:
        price = None
    if price is None or close <= 0:
        return BenchmarkMark(known, certain=False)
    day = target if in_progress is None else in_progress.day
    paid = await market.actions(symbol, start=known + timedelta(days=1), end=day, kinds=("dividend",))
    return BenchmarkMark(known, (float(price) + sum(item.value for item in paid)) / close, certain, market.mode)


def _opened_in_replay(opened: datetime) -> BenchmarkMark:
    return BenchmarkMark(ensure_utc(opened).astimezone(UTC).date())


async def first_mark(market: WorldMarket) -> BenchmarkMark | None:
    """The benchmark at a price that is asked for now, as an order that waits would fill at. ``None`` while it is not
    traded or its source is silent."""
    now, mode = market.view.now, market.mode
    try:
        instrument = await market.resolve(market.benchmark_symbol)
    except NotFound:
        return None
    calendar = market.calendar_for(instrument)
    if not calendar.is_open(now):
        return None
    quote = (await market.quotes([instrument.symbol], max_age=0)).get(instrument.symbol)
    if quote is None or quote.observed_at < now or not is_offer(quote, calendar, quote.observed_at):
        return None
    mark = await mark_at(market, now, start=True)
    return mark if mark is not None and mark.certain and mark.mode == mode else None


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


async def benchmark_returns(
    market: WorldMarket, competition: Competition, members: Sequence[MemberBooks], end: BenchmarkMark | None
) -> dict[int, float]:
    """The return of the benchmark from the own start of each member who is still in until ``end``, by account: nothing
    while the start waits for a price. Members for whom it cannot be told are missing."""
    if end is None:
        return {}
    try:
        await market.resolve(market.benchmark_symbol)
    except NotFound:
        return {}
    starts: dict[int, BenchmarkMark] = {}
    returns: dict[int, float] = {}
    for item in members:
        account_id, member = item.member.account_id, item.member
        if member.withdrawn_at is not None:
            continue
        if market.view.is_replay:
            start = None if item.opened_ts is None else _opened_in_replay(item.opened_ts)
        elif (start := _start_of(competition, account_id, member.joined_at, market.mode)) is None:
            returns[account_id] = 0.0
        if start is not None:
            starts[account_id] = start
    if not starts:
        return returns
    sessions = [mark.session for mark in starts.values()]  # one can be later than the bar the end is measured from
    bars = await market.benchmark_total_return(min(sessions), max(end.session, *sessions))

    def level(mark: BenchmarkMark) -> float | None:
        index = int(np.searchsorted(bars.ts, date_to_epoch(mark.session), side="right")) - 1
        return float(bars.close[index]) * mark.factor if index >= 0 else None

    reached = level(end)
    for account_id, start in starts.items():
        base = level(start)
        if reached is not None and base is not None and base > 0:
            returns[account_id] = reached / base - 1.0
    return returns
