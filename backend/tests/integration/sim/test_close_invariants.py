"""The result of a session close does not depend on when the server computes it.

Every example is a small :class:`Situation`: a few holdings, their prices, splits and dividends near the day under test,
a competition that ends at any time of any day, and a schedule: hours or days without the server, silent sources, closing
prices that are known some time after the bell, late bars, a process that dies between two transactions, a time on
generated prices. The real services run through it on a
frozen clock. The expected closes and final standings come from :func:`expected`, which is plain arithmetic over the
sessions and imports nothing of the code it checks (the same holds for the trading hours here).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import aiosqlite.core
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.migrations import upgrade_database
from app.core.config import Settings
from app.core.errors import Conflict
from app.core.events import EventBus
from app.db.models.sim import CashTransaction, EquitySnapshot, Order, Position
from app.db.session import Database, make_database
from app.engine.types import OrderRequest, Side
from app.marketdata.types import ActionData, BarData, InstrumentRef, QuoteData, date_to_epoch
from app.sim.accounts import AccountCreate
from app.sim.competitions import CompetitionCreate
from app.sim.leaderboard import Leaderboard
from app.sim.service import Simulator
from tests.unit.sim.fakes import FakeClock, FakeMarketData, Harness, make_harness

NEW_YORK: Final = ZoneInfo("America/New_York")
COIN: Final = "COIN-USD"
SYMBOLS: Final = ("AAA", "BBB", COIN)
DAY: Final = timedelta(days=1)
MOMENT: Final = timedelta(seconds=5)
START_CASH: Final = Decimal(10_000)
MARGIN_RATE, BORROW_RATE = Fraction(8, 100), Fraction(1, 100)
#: What the server shows for a real symbol while it runs on generated prices.
INVENTED: Final = 7.0
#: From when on the design goes on without a closing price: 25 minutes after the bell and 15 minutes of patience.
PATIENCE: Final = timedelta(minutes=40)

# --- trading hours ----------------------------------------------------------------------------------

_HOLIDAYS: Final = {date(2024, 11, 28), date(2024, 12, 25), date(2025, 1, 1), date(2025, 1, 9)}
_HALF_DAYS: Final = {date(2024, 11, 29), date(2024, 12, 24)}
SESSIONS: Final = [
    day
    for day in (date(2024, 10, 14) + index * DAY for index in range(110))
    if day.weekday() < 5 and day not in _HOLIDAYS
]


def new_york(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), NEW_YORK).astimezone(UTC)


def local_day(symbol: str, at: datetime) -> date:
    return at.date() if symbol == COIN else at.astimezone(NEW_YORK).date()


def close_of(day: date, symbol: str = "") -> datetime:
    """The end of a session. The day of a coin ends at midnight UTC."""
    if symbol == COIN:
        return datetime.combine(day + DAY, time(0), UTC)
    return new_york(day, 13 if day in _HALF_DAYS else 16)


def new_shares_from(ex_date: date) -> datetime:
    """The first trade of the day, before the regular session."""
    return new_york(ex_date, 4)


def session(day: date, step: int = 0) -> date:
    return SESSIONS[SESSIONS.index(day) + step]


def session_begun(symbol: str, at: datetime) -> date:
    """The last session of the instrument that has begun by ``at``."""
    if symbol == COIN:
        return at.date()
    return max(day for day in SESSIONS if new_york(day, 9, 30) <= at)


def session_ended(symbol: str, at: datetime) -> date:
    if symbol == COIN:
        return at.date() - DAY
    return max(day for day in SESSIONS if close_of(day) <= at)


# --- the situation ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Split:
    symbol: str
    ex_date: date
    ratio: Fraction


@dataclass(frozen=True)
class Dividend:
    symbol: str
    ex_date: date
    #: As paid, per share of the ex-date.
    amount: Fraction


@dataclass(frozen=True)
class Books:
    """An account that bought (or sold short) once, on the first day."""

    margin: bool
    #: Whether it may hold a fraction of a share.
    fractions: bool
    shares: Mapping[str, Fraction]


@dataclass(frozen=True)
class Pause:
    """A time without the server, or without the answers of some sources."""

    start: datetime
    end: datetime
    symbols: tuple[str, ...] = ()


@dataclass(frozen=True)
class Death:
    """The process dies when it is about to begin its next transaction but ``writes``, from ``after`` on."""

    after: datetime
    writes: int
    back: timedelta


@dataclass(frozen=True)
class Situation:
    bought: date
    last: date
    #: Closing prices per share of the first day, by symbol and day. The price of a session, but for its last hour.
    prices: Mapping[str, Mapping[date, Fraction]]
    splits: tuple[Split, ...]
    dividends: tuple[Dividend, ...]
    private: Books
    members: tuple[Books, Books]
    end: datetime
    off: tuple[Pause, ...] = ()
    silent: tuple[Pause, ...] = ()
    invented: Pause | None = None
    death: Death | None = None
    #: The trades of the last hour of a session differ from its closing price by this factor.
    drift: Fraction = Fraction(1)
    #: How long after the bell the closing price is known. The quotes show the last trade until then, and for good when they
    #: do not rest at the closing price: the daily bar alone tells it.
    settles: timedelta = timedelta(0)
    quotes_rest: bool = True
    #: How long after a session its daily bar appears.
    late: Mapping[str, timedelta] = field(default_factory=dict)
    #: Somebody opens a chart: the stored bars are brought up to date.
    charts: tuple[datetime, ...] = ()
    #: Whether shares trade before the regular session, or the source goes on showing the last close.
    early_trades: bool = True
    quotes_survive: bool = True

    def price(self, symbol: str, day: date, basis: date | None = None) -> Fraction:
        """The close of ``day`` per share of the day ``basis`` (of ``day`` itself by default)."""
        level = max(at for at in self.prices[symbol] if at <= day)
        return self.prices[symbol][level] / self.ratio(symbol, self.bought, day if basis is None else basis)

    def ratio(self, symbol: str, after: date, upto: date) -> Fraction:
        ratio = Fraction(1)
        for split in self.splits:
            if split.symbol == symbol and after < split.ex_date <= upto:
                ratio *= split.ratio
        return ratio


# --- the independent calculation --------------------------------------------------------------------


def cents(value: Fraction) -> Fraction:
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return Fraction(exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


@dataclass(frozen=True)
class Expected:
    closes: dict[date, Fraction]
    final: Fraction
    shares: dict[str, Fraction]
    #: With and without the fraction of a share that a split of the same day turns into cash. That cash is less or more
    #: by the difference, depending on which of the two is booked first.
    dividends: dict[str, tuple[Fraction, Fraction]]
    splits: set[str]


def expected(
    situation: Situation,
    books: Books,
    until: datetime,
    *,
    ends: bool,
    stale: Collection[str] = (),
    drifted: Collection[str] = (),
) -> Expected:
    """The books of an account followed session by session up to ``until``; with ``ends`` it stops existing then. The
    last price of the symbols ``stale`` is the one of the session before, that of the symbols ``drifted`` a trade."""
    shares = dict(books.shares)
    cash = Fraction(START_CASH) - sum(
        cents(quantity * situation.price(symbol, situation.bought)) for symbol, quantity in shares.items()
    )
    closes: dict[date, Fraction] = {}
    paid: dict[str, tuple[Fraction, Fraction]] = {}
    applied: set[str] = set()

    def after_split(split: Split, quantity: Fraction) -> tuple[Fraction, Fraction]:
        """The new shares, and the cash for a fraction of one at the close before."""
        exact = quantity * split.ratio
        if books.fractions:
            return exact, Fraction(0)
        kept = Fraction(int(exact))
        previous = situation.price(split.symbol, session(split.ex_date, -1), split.ex_date)
        # That close contains a dividend of the same day, which has been paid for the fraction as well.
        previous -= sum(
            item.amount
            for item in situation.dividends
            if (item.symbol, item.ex_date) == (split.symbol, split.ex_date) and f"{item.symbol}:{item.ex_date}" in paid
        )
        return kept, cents((exact - kept) * previous)

    def take_splits(moment: datetime) -> Fraction:
        extra = Fraction(0)
        for split in sorted(situation.splits, key=lambda item: item.ex_date):
            key = f"{split.symbol}:{split.ex_date}"
            if key in applied or not shares.get(split.symbol) or not new_shares_from(split.ex_date) < moment:
                continue
            applied.add(key)
            shares[split.symbol], in_cash = after_split(split, shares[split.symbol])
            extra += in_cash
        return extra

    def value(symbol: str, day: date, at: datetime, factor: Fraction = Fraction(1)) -> Fraction:
        """``shares`` at the close of ``day``, per share as they are at ``at``."""
        carried = [day, *(s.ex_date for s in situation.splits if new_shares_from(s.ex_date) < at)]
        return cents(shares[symbol] * situation.price(symbol, day, max(carried)) * factor)

    last = session_ended("", until)
    for day in SESSIONS[SESSIONS.index(situation.bought) : SESSIONS.index(last) + 1]:
        cash += take_splits(close_of(day))
        upto = session(day, 1)
        if ends:
            upto = min(upto, session_begun("", until))
        ahead = Fraction(0)  # is on the balance, but belongs to the next day: the close contains it as well
        for dividend in situation.dividends:
            if dividend.symbol in shares and day < dividend.ex_date <= upto:
                entitled = kept = shares[dividend.symbol]
                for split in situation.splits:
                    if split.symbol == dividend.symbol and split.ex_date == dividend.ex_date:
                        entitled *= split.ratio
                        kept = entitled if books.fractions else Fraction(int(entitled))
                amounts = cents(entitled * dividend.amount), cents(kept * dividend.amount)
                paid[f"{dividend.symbol}:{dividend.ex_date}"] = amounts
                ahead += amounts[0]
        cash += ahead
        if books.margin:
            days = (upto - day).days
            borrowed = -sum((value(symbol, day, close_of(day)) for symbol in shares if shares[symbol] < 0), Fraction(0))
            cash -= cents(max(Fraction(0), -cash) * MARGIN_RATE * days / 360)
            cash -= cents(borrowed * BORROW_RATE * days / 360)
        closes[day] = cash - ahead + sum(value(symbol, day, close_of(day)) for symbol in shares)
    cash += take_splits(until)
    final = cash
    for symbol in shares:
        day = session_begun(symbol, until)
        if symbol in stale:
            day = day - DAY if symbol == COIN else session(day, -1)
        final += value(symbol, day, until, situation.drift if symbol in drifted else Fraction(1))
    return Expected(closes, final, shares, paid, applied)


# --- the sources ------------------------------------------------------------------------------------


class Sources(FakeMarketData):
    """Quotes and bars of the situation as a public source would show them, behind stored daily bars like those of
    the real service: they are brought up to date when somebody reads them and a session is missing. They are on the
    basis of the day, New York time, whenever that was; a split that the update reveals is announced."""

    def __init__(
        self, db: Database, clock: FakeClock, instruments: dict[str, InstrumentRef], situation: Situation
    ) -> None:
        super().__init__(db, clock)
        self._instruments = instruments
        self.situation = situation
        self.closes_after = situation.settles if situation.quotes_rest else None
        #: The newest stored bar and the day of the update.
        self._stored: dict[str, tuple[date, date]] = {}

    def _is_silent(self, symbol: str) -> bool:
        now = self._clock()
        return any(symbol in pause.symbols and pause.start <= now < pause.end for pause in self.situation.silent)

    def answering(self, symbol: str | None = None) -> bool:
        return symbol is None or self.mode != "live" or not self._is_silent(symbol)

    def _observe(self, symbol: str) -> QuoteData | None:
        now = self._clock()
        if self.mode != "live":
            return self._quote(symbol, now, now, INVENTED)
        begun = session_begun(symbol, now)
        price, bell = self.situation.price(symbol, begun), close_of(begun)
        if symbol == COIN:
            return self._quote(symbol, now, now, price)
        if now < bell:
            last_hour = now >= bell - timedelta(hours=1)
            return self._quote(symbol, now, now, price * self.situation.drift if last_hour else price)
        today = local_day(symbol, now)
        if self.situation.early_trades and today in SESSIONS and new_shares_from(today) <= now < close_of(today):
            return self._quote(symbol, now, now, self.situation.price(symbol, begun, today))
        if self.situation.quotes_rest and now >= bell + self.situation.settles:
            return self._quote(symbol, bell, now, price)
        return self._quote(symbol, bell, now, price * self.situation.drift)

    def _quote(self, symbol: str, ts: datetime, now: datetime, price: float | Fraction) -> QuoteData:
        state = self.calendar_for(self._instruments[symbol]).market_state(now)
        quote = QuoteData(symbol, ts, now, float(price), open=float(price), market_state=state, source="fake")
        self._quotes[symbol] = quote
        return quote

    async def quotes(
        self, symbols: Sequence[str], *, max_age: float | None = None, at_once: bool = False
    ) -> dict[str, QuoteData]:
        result = {}
        for symbol in sorted(ref.symbol for ref in (await self.resolve_many(symbols)).values()):
            cached = self._quotes.get(symbol)
            quote = self._observe(symbol) if self.answering(symbol) else cached
            if quote is not None:
                result[symbol] = quote
        return result

    def _published(self, symbol: str) -> date:
        """The newest session whose daily bar exists."""
        delay = self.situation.late.get(symbol, timedelta(0))
        return session_ended(symbol, self._clock() - (delay if symbol == COIN else max(delay, self.situation.settles)))

    async def _refresh(self, symbol: str) -> None:
        now = self._clock()
        stored = self._stored.get(symbol)
        if self._is_silent(symbol) or (stored is not None and stored[0] >= session_ended(symbol, now)):
            return
        today = local_day(symbol, now)
        self._stored[symbol] = (self._published(symbol), today)
        for split in self.situation.splits if stored is not None else ():
            if split.symbol == symbol and stored is not None and stored[1] < split.ex_date <= today:
                await self.announce_split(_action(split))

    async def bars(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        timeframe: str = "1d",
        limit: int | None = None,
        allow_fetch: bool = True,
    ) -> BarData:
        ref = await self.resolve(symbol)
        if ref.symbol not in SYMBOLS or self.mode != "live":
            return BarData(symbol=ref.symbol)
        if allow_fetch:
            await self._refresh(ref.symbol)
        if ref.symbol not in self._stored:
            return BarData(symbol=ref.symbol)
        newest, basis = self._stored[ref.symbol][0], local_day(ref.symbol, self._clock())
        days = [newest - index * DAY for index in range(40) if ref.symbol == COIN or newest - index * DAY in SESSIONS]
        rows = [
            (date_to_epoch(day), *(price, price, price, price, 1_000_000.0))
            for day in reversed(days)
            if (start is None or day >= start) and (end is None or day <= end)
            for price in (float(self.situation.price(ref.symbol, max(day, self.situation.bought), basis)),)
        ]
        series = BarData.from_rows(ref.symbol, rows, source="fake")
        return series if limit is None else series.tail(limit)

    async def actions(
        self,
        symbol: str,
        *,
        start: date | None = None,
        end: date | None = None,
        kinds: Sequence[str] = ("split", "dividend"),
    ) -> list[ActionData]:
        if self.mode != "live":
            return []
        today = local_day(symbol, self._clock())
        found = [_action(split) for split in self.situation.splits if split.symbol == symbol]
        found += [
            ActionData(
                symbol,
                item.ex_date,
                "dividend",
                float(item.amount / self.situation.ratio(symbol, item.ex_date, today)),
                "fake",
            )
            for item in self.situation.dividends
            if item.symbol == symbol
        ]
        return sorted(
            (
                action
                for action in found
                if action.kind in kinds
                and (start is None or action.ex_date >= start)
                and (end is None or action.ex_date <= end)
            ),
            key=lambda action: action.ex_date,
        )


def _action(split: Split) -> ActionData:
    return ActionData(split.symbol, split.ex_date, "split", float(split.ratio), "fake")


# --- the driver -------------------------------------------------------------------------------------


class ProcessDied(BaseException):
    """Not an ``Exception``: nothing in the application survives it."""


class DirectQueue:
    """Runs the calls that ``aiosqlite`` hands to a thread of its own at once: the thousands of small statements of an
    example would spend most of their time changing threads."""

    def put_nowait(self, item: tuple[asyncio.Future[Any] | None, Callable[[], Any]]) -> None:
        future, function = item
        try:
            result = function()
        except Exception as exc:
            if future is None:
                raise
            future.set_exception(exc)
        else:
            if future is not None:
                future.set_result(result)


class NoThread:
    def __init__(self, **_: Any) -> None:
        self.daemon = True

    def start(self) -> None:
        return None


class FragileDatabase(Database):
    """A database whose process dies when it begins one more transaction than ``left``."""

    left: int | None = None

    @contextlib.asynccontextmanager
    async def write_session(self) -> AsyncIterator[AsyncSession]:
        if self.left == 0:
            self.left = None
            raise ProcessDied
        if self.left is not None:
            self.left -= 1
        async with super().write_session() as session:
            yield session


@dataclass
class Run:
    """The services on one database, driven through a situation."""

    h: Harness
    situation: Situation
    competition: int = 0
    private: int = 0
    members: tuple[int, ...] = ()

    async def begin(self) -> None:
        """Everybody trades once, during the first session."""
        h, situation = self.h, self.situation
        account_settings: list[dict[str, Any]] = [
            {
                "slippage_bps": "0",
                "crypto_slippage_bps": "0",
                "allow_fractional": books.fractions,
                "allow_short": books.margin,
            }
            for books in (situation.private, situation.members[0])
        ]
        kinds = ["margin" if books.margin else "cash" for books in (situation.private, situation.members[0])]
        self.private = (
            await h.sim.accounts.create(
                h.alice,
                AccountCreate(
                    name="Private",
                    world_id=1,
                    kind=kinds[0],
                    starting_cash=START_CASH,
                    settings=account_settings[0],
                    is_public=True,
                ),
            )
        ).account.id
        view, _ = await h.sim.competitions.create(
            h.alice,
            CompetitionCreate(
                name="Cup",
                market="live",
                start_at=h.clock() + timedelta(minutes=1),
                end_at=situation.end,
                account_kind=kinds[1],
                starting_cash=START_CASH,
                settings=account_settings[1],
            ),
        )
        self.competition = view.competition.id
        members = []
        for user in (h.alice, h.bob):
            joined = await h.sim.competitions.join(user, self.competition)
            assert joined.account_id is not None
            members.append(joined.account_id)
        self.members = tuple(members)
        h.clock.advance(61)
        await self.tick()
        owners = (
            (h.alice, self.private, situation.private),
            *zip((h.alice, h.bob), members, situation.members, strict=True),
        )
        for user, account, books in owners:
            for symbol, quantity in books.shares.items():
                side = Side.BUY if quantity > 0 else Side.SELL
                size = abs(quantity)
                order = OrderRequest(symbol, side, qty=Decimal(size.numerator) / size.denominator)
                await h.sim.orders.submit(user, account, order)
        h.clock.advance(5)
        report = await self.tick()
        assert report.fills == sum(len(books.shares) for _, _, books in owners)

    async def tick(self) -> Any:
        report = await self.h.sim.live.tick()
        await self.h.sim.competitions.clock.sweep()
        return report

    async def restart(self) -> None:
        h = self.h
        await h.sim.stop()
        if not self.situation.quotes_survive:
            h.market._quotes.clear()
        h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
        await h.sim.start(live_loop=False)

    async def switch(self, mode: str) -> None:
        """The server changes the kind of its prices, just while the owner of the private account opens its page and
        sends an order."""
        h = self.h
        if h.market.mode == mode:
            return
        quotes, prepare = h.market.quotes, h.sim.orders._prepare

        def change() -> None:
            h.market.mode = mode
            h.market._quotes.clear()

        async def read(symbols: Sequence[str], **options: Any) -> dict[str, QuoteData]:
            change()
            return await quotes(symbols, **options)

        async def prepared(*args: Any, **options: Any) -> Any:
            change()
            return await prepare(*args, **options)

        if mode != "live":
            before = h.market.mode
            h.market.quotes = read  # type: ignore[method-assign]
            try:
                detail = await h.sim.accounts.detail(h.alice, self.private)
            finally:
                h.market.quotes = quotes  # type: ignore[method-assign]
            assert detail.still is not None or not detail.positions  # without a position no price is read
            assert all(position.mark != Decimal(str(INVENTED)) for position in detail.positions)
            h.market.mode = before
            h.sim.orders._prepare = prepared  # type: ignore[method-assign]
            symbol = next(iter(self.situation.private.shares))
            try:
                with pytest.raises(Conflict) as refused:
                    await h.sim.orders.submit(h.alice, self.private, OrderRequest(symbol, Side.BUY, qty=Decimal(1)))
                assert refused.value.code == "price_kind_mismatch"
            finally:
                h.sim.orders._prepare = prepare  # type: ignore[method-assign]
        change()
        h.sim.live.prices_changed()

    def moments(self) -> list[datetime]:
        """When something may change: the loop of the server is asked then, and a little later again."""
        s = self.situation
        moments: set[datetime] = {self.finish()}
        for day in SESSIONS[SESSIONS.index(s.bought) : SESSIONS.index(s.last) + 1]:
            moments |= {close_of(day) + MOMENT, close_of(day) + s.settles + MOMENT}
        for ex_date in {split.ex_date for split in s.splits}:
            moments |= {new_york(ex_date, 0) + MOMENT, new_shares_from(ex_date) + MOMENT, new_york(ex_date, 9, 31)}
        moments |= {s.end + MOMENT, s.end + timedelta(minutes=20), s.end + timedelta(minutes=40)}
        for pause in (*s.off, *s.silent, *(() if s.invented is None else (s.invented,))):
            moments |= {pause.start + MOMENT}
            moments |= {pause.end + timedelta(minutes=minutes, seconds=1) for minutes in (0, 1, 16, 35)}
        for symbol, delay in s.late.items():
            for day in SESSIONS[SESSIONS.index(s.bought) : SESSIONS.index(s.last) + 1]:
                moments.add(close_of(day, symbol) + delay + MOMENT)
        moments |= set(s.charts)
        return sorted(at for at in moments if new_york(s.bought, 12) < at <= self.finish())

    def finish(self) -> datetime:
        return new_york(self.situation.last, 11)

    async def follow(self) -> None:
        """The schedule. A server that was off since the last moment starts anew."""
        h, s = self.h, self.situation
        off = list(s.off)
        db = h.db
        assert isinstance(db, FragileDatabase)
        previous = h.clock()
        death = s.death
        for at in self.moments():
            if any(pause.start <= at < pause.end for pause in off) and at != self.finish():
                continue
            restarted = any(previous < pause.start < at for pause in off)
            previous = at
            h.clock.set(at)
            if death is not None and at >= death.after:
                db.left, death = death.writes, None
            for _ in range(2):
                try:
                    if restarted:
                        await self.restart()
                    if s.invented is not None:
                        await self.switch("synthetic" if s.invented.start <= at < s.invented.end else "live")
                    if at in s.charts:
                        for symbol in SYMBOLS:
                            await h.market.bars(symbol)
                    await self.tick()
                    break
                except ProcessDied:
                    assert s.death is not None
                    if s.death.back:
                        off.append(Pause(at + timedelta(milliseconds=1), at + s.death.back))
                        break
                    restarted = True
        db.left = None
        await self.tick()
        for minutes in (16, 46) if s.late else ():  # the server may have come back only now: it waits for a late bar
            h.clock.set(self.finish() + timedelta(minutes=minutes))
            await self.tick()

    # ------------------------------------------------------------------ what came out

    async def record(self) -> dict[int, dict[str, Any]]:
        """Everything that is stored about the accounts, except intraday valuations."""
        books: dict[int, dict[str, Any]] = {}
        async with self.h.db.read_session() as session:
            for account in (self.private, *self.members):
                cash = await session.scalars(
                    select(CashTransaction).where(CashTransaction.account_id == account).order_by(CashTransaction.id)
                )
                points = await session.scalars(
                    select(EquitySnapshot)
                    .where(EquitySnapshot.account_id == account, EquitySnapshot.kind == "eod")
                    .order_by(EquitySnapshot.ts)
                )
                held = await session.scalars(select(Position).where(Position.account_id == account))
                orders = await session.scalars(select(Order.id).where(Order.account_id == account))
                books[account] = {
                    "ledger": [(row.kind, row.ref_type, row.ref_id, row.ts, row.amount) for row in cash],
                    "curve": [(row.ts, row.equity) for row in points][1:],
                    "shares": {row.symbol: Fraction(row.qty) for row in held},
                    "orders": len(list(orders)),
                }
        return books

    async def check(self) -> None:
        h, s = self.h, self.situation
        stored = await self.record()
        now = h.clock()
        view = await h.sim.competitions.get(h.alice, self.competition)
        assert view.state == "finished", "all prices are there, but the competition is not settled"
        standings = await h.sim.competitions.standings(h.alice, self.competition)
        by_account = {item.account_id: item for item in standings.entries}
        lines = {standings.entries[line.entry].account_id: line for line in standings.lines}

        for user, account, books in zip((h.alice, h.bob), self.members, s.members, strict=True):
            wanted = expected(s, books, s.end, ends=True)
            self._check_books(stored[account], wanted, s.end, f"member {user}")
            equity = by_account[account].equity
            finals = [
                expected(s, books, s.end, ends=True, stale=stale, drifted=drifted).final
                for stale in subsets(self.tardy())
                for drifted in subsets(self.at_a_trade())
            ]
            assert any(close(equity, final) for final in finals), (
                f"final value of member {user}: {equity}, not {float(wanted.final)}"
            )
            detail = await h.sim.accounts.detail(user, account)
            assert detail.valuation.equity == equity, "the account page shows another final value"
            performance = await h.sim.accounts.performance(user, account)
            assert performance.end_equity == pytest.approx(float(equity))
            assert performance.end == s.end
            assert lines[account].points[-1][1] == pytest.approx(float(equity))

        wanted = expected(s, s.private, now, ends=False)
        self._check_books(stored[self.private], wanted, now, "the private account")
        detail = await h.sim.accounts.detail(h.alice, self.private)
        assert close(detail.valuation.equity, wanted.final), (
            f"the account page shows {detail.valuation.equity}, not {float(wanted.final)}"
        )
        performance = await h.sim.accounts.performance(h.alice, self.private)
        board = await Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock).standings()
        [entry] = board.entries
        last = stored[self.private]["curve"][-1][1]
        assert performance.end_equity == pytest.approx(last)
        assert entry.standing.return_pct == pytest.approx(last / float(START_CASH) - 1.0)
        assert performance.metrics.total_return == pytest.approx(entry.standing.return_pct)

        for _ in range(2):  # doing it again changes nothing
            await self.restart()
            h.clock.advance(20)
            await self.tick()
            assert await self.record() == stored
            again = await h.sim.competitions.standings(h.alice, self.competition)
            assert again.entries == standings.entries

    def _check_books(self, stored: dict[str, Any], wanted: Expected, until: datetime, whose: str) -> None:
        ledger = stored["ledger"]
        dividends = [(ref, amount) for kind, _, ref, _, amount in ledger if kind == "dividend"]
        assert len(dividends) == len({ref for ref, _ in dividends}), f"{whose}: a dividend was booked twice"
        due = {ref for ref, amounts in wanted.dividends.items() if all(amounts)}
        assert due <= set(dict(dividends)) <= {ref for ref, amounts in wanted.dividends.items() if any(amounts)}, whose
        for ref, amount in dividends:
            assert any(close(amount, one, 0.011) for one in wanted.dividends[ref]), (
                f"{whose}: dividend {ref} is {amount}, not {[float(one) for one in wanted.dividends[ref]]}"
            )
        splits = [ref for _, ref_type, ref, _, _ in ledger if ref_type == "split"]
        assert sorted(splits) == sorted(wanted.splits), f"{whose}: splits booked"
        assert stored["shares"] == {symbol: qty for symbol, qty in wanted.shares.items() if qty}, whose
        curve = {ts: equity for ts, equity in stored["curve"] if ts != until}
        found = {day: curve.get(close_of(day)) for day in wanted.closes if close_of(day) != until}
        assert len([value for value in found.values() if value is not None]) == len(curve), f"{whose}: times of closes"
        for day, value in found.items():
            if value is None:
                assert self.may_lack(day), f"{whose}: no close of {day}"
            else:
                assert close(value, wanted.closes[day]), (
                    f"{whose}: close of {day} is {value}, not {float(wanted.closes[day])}"
                )

    def comes_late(self, symbol: str, day: date) -> bool:
        """Whether the bar of ``day`` appears only when the market has traded again, or later than the design waits when
        nothing else tells the closing price."""
        traded_again = close_of(day, COIN) if symbol == COIN else new_shares_from(session(day, 1))
        delay = self.situation.late.get(symbol)
        if delay is None:
            return False
        alone = symbol != COIN and not self.situation.quotes_rest
        return close_of(day, symbol) + delay >= traded_again or (alone and delay >= PATIENCE)

    def may_lack(self, day: date) -> bool:
        """The design gives up on a close when the sources answer but do not tell it for a quarter of an hour."""
        return any(self.comes_late(symbol, day) for symbol in SYMBOLS)

    def tardy(self) -> list[str]:
        """Symbols whose last price before the end may be missing at the settlement: after three quarters of an hour,
        the design takes the latest it has."""
        end = self.situation.end
        return [symbol for symbol in SYMBOLS if self.comes_late(symbol, session_begun(symbol, end))]

    def at_a_trade(self) -> list[str]:
        """Shares that may count at a price of the last hour: the latest one, when the end lies within the session."""
        end, tardy = self.situation.end, self.tardy()
        within = end < close_of(session_begun("", end))
        return [symbol for symbol in ("AAA", "BBB") if self.situation.drift != 1 and (within or symbol in tardy)]


def subsets(symbols: Sequence[str]) -> list[tuple[str, ...]]:
    return [chosen for count in range(len(symbols) + 1) for chosen in itertools.combinations(symbols, count)]


def close(value: Decimal | float, wanted: Fraction, tolerance: float = 0.03) -> bool:
    return abs(float(value) - float(wanted)) <= tolerance


# --- examples ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Template:
    """A server that knows its users and instruments, copied for every example. The examples share the database
    object, which keeps the compiled statements."""

    directory: Path
    config: Settings
    db: FragileDatabase
    instruments: dict[str, InstrumentRef]
    alice: int
    bob: int


def server_settings(directory: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        data_dir=directory,
        market_data_mode="synthetic",
        market_poller_enabled=False,
        scheduler_enabled=False,
    )


def make_template(directory: Path) -> Template:
    directory.mkdir(parents=True)
    return asyncio.run(_filled(directory))


async def _filled(directory: Path) -> Template:
    db = make_database(server_settings(directory))
    await upgrade_database(db)
    harness = await make_harness(db, server_settings(directory), new_york(SESSIONS[0], 10))
    for symbol in ("AAA", "BBB"):
        await harness.market.add_instrument(symbol)
    await harness.market.add_instrument(COIN, asset_class="crypto", calendar="24x7", shortable=False)
    await harness.sim.stop()
    await db.dispose()
    config = server_settings(directory.with_name("example"))
    copy = FragileDatabase(config.resolved_database_url)
    return Template(directory, config, copy, harness.market._instruments, harness.alice, harness.bob)


async def play(template: Template, situation: Situation) -> None:
    """Run the services through the situation and compare every result with the calculation."""
    config, db = template.config, template.db
    shutil.rmtree(config.data_dir, ignore_errors=True)
    shutil.copytree(template.directory, config.data_dir)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(aiosqlite.core, "SimpleQueue", DirectQueue)
        patch.setattr(aiosqlite.core, "Thread", NoThread)
        clock, bus = FakeClock(new_york(situation.bought, 10, 30)), EventBus()
        market = Sources(db, clock, template.instruments, situation)
        simulator = Simulator(config, db, market, bus, clock=clock)  # type: ignore[arg-type]
        await simulator.start(live_loop=False)
        run = Run(Harness(config, db, clock, market, bus, simulator, template.alice, template.bob), situation)
        try:
            await run.tick()
            await run.begin()
            await run.follow()
            await run.check()
        finally:
            db.left = None
            await run.h.sim.stop()
            await db.dispose()


#: Days with something special behind them: a weekend, the end of daylight saving time, a holiday, a half day.
TESTED_DAYS: Final = (
    date(2024, 12, 4),
    date(2024, 11, 1),
    date(2024, 11, 27),
    date(2024, 11, 29),
    date(2024, 12, 6),
    date(2024, 12, 24),
)
RATIOS: Final = (Fraction(2), Fraction(3, 2), Fraction(1, 10))
#: Prices and dividends are multiples of this: they stay whole cents after two of the splits.
_STEP: Final = Fraction(36, 100)
DRIFTS: Final = (Fraction(1), Fraction(37, 36), Fraction(35, 36))
SETTLED: Final = timedelta(minutes=20)
_HOURS: Final = tuple(
    timedelta(minutes=minutes) for minutes in (0, 1, 10, 16, 45, 120, 300, 480, 720, 1080, 1440, 2880, 5760, 8640)
)


@st.composite
def books(draw: st.DrawFn, margin: bool, fractions: bool) -> Books:
    shares = {}
    for symbol in ("AAA", *draw(st.lists(st.sampled_from(("BBB", COIN)), max_size=2, unique=True))):
        size = Fraction(draw(st.integers(1, 40 if margin else 28)))
        if symbol == COIN or fractions:
            size += draw(st.sampled_from((Fraction(0), Fraction(1, 4), Fraction(1, 2))))
        shares[symbol] = -Fraction(int(size)) if margin and symbol != COIN and draw(st.booleans()) else size
    return Books(margin, fractions, shares)


@st.composite
def situations(draw: st.DrawFn) -> Situation:
    tested = draw(st.sampled_from(TESTED_DAYS))
    bought, last = session(tested, -4), session(tested, 6)
    days = [bought + index * DAY for index in range((last - bought).days + 1)]
    prices = {}
    for symbol in SYMBOLS:
        # Few different prices, so that a failing example stays readable.
        levels = {bought: 280 * _STEP}
        for day in draw(st.lists(st.sampled_from(days), max_size=6, unique=True)):
            levels[day] = draw(st.integers(240, 320)) * _STEP
        prices[symbol] = levels
    near = [session(tested, step) for step in range(-3, 6)]
    stocks = st.sampled_from(("AAA", "AAA", "BBB"))

    def several[T](items: st.SearchStrategy[T], key: Callable[[T], Any] | None = None) -> tuple[T, ...]:
        """At most two, most often one."""
        count = draw(st.sampled_from((0, 1, 1, 2)))
        return tuple(draw(st.lists(items, min_size=count, max_size=count, unique_by=key)))

    splits = several(
        st.builds(Split, stocks, st.sampled_from(near), st.sampled_from(RATIOS)),
        lambda split: (split.symbol, split.ex_date),
    )
    dividends = several(
        st.builds(Dividend, stocks, st.sampled_from(near), st.integers(1, 9).map(lambda count: count * _STEP)),
        lambda dividend: (dividend.symbol, dividend.ex_date),
    )
    end_day = tested + draw(st.integers(-1, 6)) * DAY
    end = draw(
        st.sampled_from(
            [new_york(end_day, *at) for at in ((0, 0), (2, 0), (4, 0), (6, 0), (9, 30), (11, 0), (13, 0), (16, 0))]
            + [new_york(end_day, *at) for at in ((16, 10), (18, 59), (19, 0), (22, 0))]
        )
    )
    anchors = [close_of(tested), close_of(session(tested, -1)), end]
    for ex_date in sorted({action.ex_date for action in (*splits, *dividends)}):
        anchors += [new_york(ex_date, 0), new_shares_from(ex_date), close_of(ex_date), close_of(session(ex_date, -1))]
    earliest, latest = new_york(bought, 12, 30), new_york(last, 9)

    @st.composite
    def pauses(draw: st.DrawFn, symbols: tuple[str, ...]) -> Pause:
        anchor = draw(st.sampled_from(anchors))
        until = draw(st.sampled_from([anchor, *(other for other in anchors if other > anchor)]))
        start = max(earliest, anchor - draw(st.sampled_from(_HOURS)))
        stop = min(latest, until + draw(st.sampled_from(_HOURS)))
        return Pause(start, max(stop, start + timedelta(minutes=1)), symbols)

    silent = several(
        st.sampled_from(("all", "AAA", "BBB", COIN)).flatmap(
            lambda which: pauses(SYMBOLS if which == "all" else (which,))
        )
    )
    deaths = st.builds(
        Death,
        st.sampled_from(anchors),
        st.integers(0, 6),
        st.sampled_from([hours for hours in _HOURS if hours < timedelta(days=5)]),
    )
    margin = (draw(st.booleans()), draw(st.booleans()))
    fractions = (draw(st.booleans()), draw(st.booleans()))
    late = draw(
        st.dictionaries(
            st.sampled_from(SYMBOLS), st.sampled_from([timedelta(minutes=5), 3 * _HOURS[6], _HOURS[9]]), max_size=2
        )
    )
    quotes_rest = draw(st.booleans())
    # What a split leaves of a share is paid at the present price when nobody has told the close before it by then.
    told = quotes_rest or all(late.get(split.symbol, timedelta(0)) < DAY / 2 for split in splits)
    return Situation(
        bought=bought,
        last=last,
        prices=prices,
        splits=splits,
        dividends=dividends,
        private=draw(books(margin[0], fractions[0])),
        members=(draw(books(margin[1], fractions[1])), draw(books(margin[1], fractions[1]))),
        end=end,
        off=several(pauses(())),
        silent=silent,
        invented=draw(st.none() | pauses(())),
        death=draw(st.none() | deaths),
        drift=draw(st.sampled_from(DRIFTS)) if told else Fraction(1),
        settles=draw(st.sampled_from((timedelta(0), SETTLED))),
        quotes_rest=quotes_rest,
        late=late,
        charts=tuple(
            draw(
                st.lists(
                    st.builds(lambda at, by: at + by, st.sampled_from(anchors), st.sampled_from(_HOURS)), max_size=2
                )
            )
        ),
        early_trades=draw(st.booleans()),
        quotes_survive=draw(st.booleans()),
    )


def arranged(shares: int, *splits: Split, **changes: Any) -> Situation:
    """A situation written by hand: two weeks around Wednesday, December 4. Every account holds AAA; the private one
    and the competition's in whole shares only."""
    books = Books(margin=False, fractions=False, shares={"AAA": Fraction(shares)})
    rising = {date(2024, 11, 27): Fraction(100), date(2024, 12, 3): Fraction(110), date(2024, 12, 9): Fraction(120)}
    plain = Situation(
        bought=date(2024, 11, 27),
        last=date(2024, 12, 12),
        prices={symbol: rising for symbol in SYMBOLS},
        splits=splits,
        dividends=(),
        private=books,
        members=(books, books),
        end=new_york(date(2024, 12, 11), 11),
    )
    return replace(plain, **changes)


_EX: Final = date(2024, 12, 5)
_ONE_FOR_TEN: Final = Split("AAA", _EX, Fraction(1, 10))
_AWAY: Final = Pause(new_york(date(2024, 12, 4), 12), new_york(date(2024, 12, 9), 12))

#: The situations in which the services once went wrong.
DIVIDEND_AND_SPLIT_ON_ONE_DAY: Final = arranged(
    25, Split("AAA", _EX, Fraction(3, 2)), dividends=(Dividend("AAA", _EX, Fraction(1)),)
)
FRACTION_SETTLED_LATE: Final = arranged(25, _ONE_FOR_TEN, dividends=(Dividend("AAA", _EX, Fraction(1)),), off=(_AWAY,))
LESS_THAN_A_SHARE_LEFT: Final = arranged(8, _ONE_FOR_TEN, off=(_AWAY,))
SPLIT_AT_GENERATED_PRICES: Final = arranged(
    25, _ONE_FOR_TEN, invented=Pause(new_york(date(2024, 12, 4), 20), new_york(date(2024, 12, 9), 12))
)
TWO_SPLITS_IN_SILENCE: Final = arranged(
    25,
    _ONE_FOR_TEN,
    Split("AAA", date(2024, 12, 6), Fraction(2)),
    silent=(Pause(new_york(date(2024, 12, 2), 20), new_york(date(2024, 12, 9), 12), SYMBOLS),),
)
#: The process dies after its first look at the prices and forgets the split that it has seen; what it is told of next is
#: the second split.
TWO_SPLITS_THE_FIRST_FORGOTTEN: Final = arranged(
    25,
    Split("AAA", date(2024, 12, 4), Fraction(1, 10)),
    Split("AAA", date(2024, 12, 6), Fraction(2)),
    off=(Pause(new_york(date(2024, 12, 3), 12), new_york(_EX, 5)),),
    charts=(new_york(_EX, 5),),
    death=Death(new_york(_EX, 5), 2, 3 * DAY),
)
#: Nothing is left of the holding, but the sessions before the first split are closed on the night of the second.
CASHED_ALTOGETHER_BEFORE_THE_NEXT_SPLIT: Final = arranged(
    5,
    Split("AAA", date(2024, 12, 4), Fraction(1, 10)),
    Split("AAA", date(2024, 12, 9), Fraction(3, 2)),
    dividends=(Dividend("AAA", date(2024, 12, 3), Fraction(1)),),
    invented=Pause(new_york(date(2024, 12, 2), 12), new_york(date(2024, 12, 9), 2)),
)
#: With AAA at the generated price beside BBB at the real one, the account could not buy anything; the reason to refuse
#: the order is the kind of prices, not the buying power.
ORDER_WHILE_THE_KIND_CHANGES: Final = replace(
    arranged(25, invented=Pause(new_york(date(2024, 12, 2), 12), new_york(date(2024, 12, 3), 2))),
    private=Books(margin=True, fractions=False, shares={"AAA": Fraction(80), "BBB": Fraction(-80)}),
)
_TWO_FOR_ONE: Final = Split("AAA", _EX, Fraction(2))
MISSED_CLOSE_BEFORE_THE_FIRST_TRADE: Final = arranged(
    25, _TWO_FOR_ONE, off=(Pause(new_york(date(2024, 12, 3), 12), new_york(date(2024, 12, 5), 1)),)
)
ENDED_BEFORE_THE_SPLIT: Final = arranged(
    25, _TWO_FOR_ONE, off=(_AWAY,), end=new_york(date(2024, 12, 4), 14), dividends=(Dividend("AAA", _EX, Fraction(1)),)
)
ENDED_BEFORE_THE_SPLIT_AND_SETTLED_AT_NIGHT: Final = replace(
    ENDED_BEFORE_THE_SPLIT,
    end=new_york(date(2024, 12, 3), 11),
    off=(Pause(new_york(date(2024, 12, 2), 12), new_york(date(2024, 12, 5), 1)),),
)
ENDED_BEFORE_THE_SESSION_OF_THE_SPLIT: Final = arranged(
    25, _TWO_FOR_ONE, off=(_AWAY,), end=new_york(date(2024, 12, 5), 6)
)
ENDED_BEFORE_THE_DIVIDEND: Final = arranged(
    25, end=new_york(date(2024, 12, 4), 17), dividends=(Dividend("AAA", _EX, Fraction(1)),)
)


@pytest.fixture(scope="module")
def template() -> Iterator[Template]:
    with tempfile.TemporaryDirectory(prefix="closes-") as directory:
        yield make_template(Path(directory) / "template")


@example(situation=DIVIDEND_AND_SPLIT_ON_ONE_DAY)
@example(situation=FRACTION_SETTLED_LATE)
@example(situation=LESS_THAN_A_SHARE_LEFT)
@example(situation=SPLIT_AT_GENERATED_PRICES)
@example(situation=TWO_SPLITS_IN_SILENCE)
@example(situation=TWO_SPLITS_THE_FIRST_FORGOTTEN)
@example(situation=CASHED_ALTOGETHER_BEFORE_THE_NEXT_SPLIT)
@example(situation=ORDER_WHILE_THE_KIND_CHANGES)
@example(situation=MISSED_CLOSE_BEFORE_THE_FIRST_TRADE)
@example(situation=ENDED_BEFORE_THE_SPLIT)
@example(situation=ENDED_BEFORE_THE_SPLIT_AND_SETTLED_AT_NIGHT)
@example(situation=ENDED_BEFORE_THE_SESSION_OF_THE_SPLIT)
@example(situation=ENDED_BEFORE_THE_DIVIDEND)
@settings(max_examples=8, derandomize=True, deadline=None, suppress_health_check=list(HealthCheck))
@given(situation=situations())
def test_a_close_does_not_depend_on_when_it_is_computed(template: Template, situation: Situation) -> None:
    asyncio.run(play(template, situation))
