"""Random evenings of several accounts at once, compared with plain arithmetic.

The accounts trade two shares and a coin in three sessions, and their owners pay money in and out at any time: in the
session, right after the bell, before and after the booking, at night and before the next opening. Meanwhile the server is
restarted or off, its sources are silent, its database fails, or closing prices come late. The model knows nothing but the
fills, the payments and what the market has shown; it says what the ledger, the value of each day, the page of an account
and its time-weighted return have to be."""

from __future__ import annotations

import contextlib
import random
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.core.money import money
from app.db.models.sim import Account, CashTransaction, EquitySnapshot, Fill, Position
from app.engine.costs import to_price
from app.engine.types import OrderRequest, Side
from app.marketdata.types import CALENDAR_24X7
from app.sim import snapshots
from tests.integration.sim.support import open_account
from tests.integration.sim.test_live_cycle import LIVE
from tests.integration.sim.test_live_downtime import restart
from tests.unit.sim.fakes import Harness

D = Decimal
SHARES, COIN = ("AAA", "BBB"), "CCC-USD"
CENT = D("0.01")
SETTLED = timedelta(minutes=20)
#: The sessions of a Thursday, a Friday and a Monday, each with the one after it.
FOLLOWING = {
    date(2024, 12, 5): date(2024, 12, 6),
    date(2024, 12, 6): date(2024, 12, 9),
    date(2024, 12, 9): date(2024, 12, 10),
}
LAST = date(2024, 12, 9)
PLANS = (
    "ordinary",
    "restarts",
    "off at the bell",
    "off at night",
    "off until noon",
    "silent sources",
    "late prices",
    "one price missing",
    "failing database",
)


def at(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=UTC)


def bell(day: date) -> datetime:
    return at(day, 21)


def ex_from(day: date) -> datetime:
    """4:00 in New York: from then on a share is without its dividend and carries its split."""
    return at(day, 9)


def opening(day: date) -> datetime:
    return at(day, 14, 30)


# ---------------------------------------------------------------------- the model


@dataclass
class Tape:
    """What everybody could see, and the official closing prices."""

    shown: defaultdict[str, list[tuple[datetime, Decimal]]] = field(default_factory=lambda: defaultdict(list))
    closes: dict[tuple[str, date], Decimal] = field(default_factory=dict)
    dividends: dict[tuple[str, date], Decimal] = field(default_factory=dict)
    splits: dict[tuple[str, date], Decimal] = field(default_factory=dict)

    def price(self, symbol: str, when: datetime) -> Decimal:
        """A coin has a price at any time, a share rests at its closing price until the next session."""
        for day, following in FOLLOWING.items():
            if symbol in SHARES and bell(day) <= when < opening(following):
                carried = self.splits.get((symbol, following), D(1)) if when >= ex_from(following) else D(1)
                return to_price(self.closes[symbol, day] / carried)
        return [price for shown_at, price in self.shown[symbol] if shown_at <= when][-1]


@dataclass
class Case:
    """An account and what its owner has done."""

    account: int
    rng: random.Random
    kind: str
    cash: Decimal
    opened: datetime
    #: Whether it trades the coin as well. Then the value of a day is that of the time of its booking.
    coins: bool
    payments: list[tuple[datetime, Decimal]] = field(default_factory=list)
    #: What its page showed after the booking of a day and before the next opening.
    pages: list[tuple[datetime, Decimal]] = field(default_factory=list)

    @property
    def sessions(self) -> list[date]:
        return [day for day in FOLLOWING if bell(day) > self.opened]


class Model:
    """The books of an account, worked out from its payments and fills alone."""

    INTEREST, BORROWED = D("0.08"), D("0.01")

    def __init__(self, case: Case, tape: Tape, fills: Sequence[Fill]) -> None:
        self.case, self.tape, self.fills = case, tape, fills
        self.dividends: dict[tuple[str, date], Decimal] = {}
        self.fees: dict[date, tuple[Decimal, Decimal]] = {}
        for day in case.sessions:
            following = FOLLOWING[day]
            for symbol in SHARES:
                if per_share := tape.dividends.get((symbol, following)):
                    amount = money(self.quantity(symbol, ex_from(following)) * per_share)
                    self.dividends[symbol, following] = amount
            if case.kind == "margin":
                year = D(360) / (following - day).days
                debt = max(D(0), -self.booked(bell(day), following))
                held = {symbol: self.quantity(symbol, bell(day)) for symbol in SHARES}
                short = sum((money(-qty * tape.closes[symbol, day]) for symbol, qty in held.items() if qty < 0), D(0))
                self.fees[day] = money(debt * self.INTEREST / year), money(short * self.BORROWED / year)

    def quantity(self, symbol: str, when: datetime) -> Decimal:
        held = D(0)
        ratios = {ex_from(day): ratio for (name, day), ratio in self.tape.splits.items() if name == symbol}
        trades = [
            (fill.ts, fill.qty if fill.side == "buy" else -fill.qty) for fill in self.fills if fill.symbol == symbol
        ]
        for ts, traded in sorted([*trades, *((moment, D(0)) for moment in ratios)], key=lambda event: event[0]):
            if ts <= when:
                held = held * ratios[ts] if ts in ratios else held + traded
        return held

    def cash(self, when: datetime, payments: Iterable[tuple[datetime, Decimal]] | None = None) -> Decimal:
        """A dividend belongs to its ex-date here, interest to the day at whose close it is due."""
        trades = [fill for fill in self.fills if fill.ts <= when]
        return (
            self.case.cash
            + sum(amount for ts, amount in (self.case.payments if payments is None else payments) if ts <= when)
            + sum((-fill.notional if fill.side == "buy" else fill.notional) - fill.commission for fill in trades)
            + sum(amount for (_, day), amount in self.dividends.items() if ex_from(day) <= when)
            - sum(sum(fees) for day, fees in self.fees.items() if bell(day) <= when)
        )

    def booked(self, when: datetime, following: date) -> Decimal:
        """The balance after a close, which has booked the dividends of the ``following`` session as well."""
        return self.cash(when) + sum(amount for (_, day), amount in self.dividends.items() if day == following)

    def value(self, when: datetime, payments: Iterable[tuple[datetime, Decimal]] | None = None) -> Decimal:
        total = self.cash(when, payments)
        for symbol in (*SHARES, COIN):
            if quantity := self.quantity(symbol, when):
                total += quantity * self.tape.price(symbol, when)
        for (_, day), amount in self.dividends.items():
            if ex_from(day) <= when < opening(day):
                total -= amount  # nobody has traded the share without it yet
        return total

    def total_return(self, end: EquitySnapshot) -> float | None:
        """Time-weighted, up to the value ``end``; ``None`` if there was next to nothing to earn with at some time."""
        growth, base = 1.0, float(self.case.cash)
        for index, (ts, amount) in enumerate(self.case.payments):
            if ts > end.ts:
                break
            worth = float(self.value(ts, self.case.payments[:index]))
            if min(base, worth) < 1:
                return None
            growth, base = growth * worth / base, worth + float(amount)
        return None if base < 1 else growth * end.equity / base - 1.0


# ---------------------------------------------------------------------- the play


class Play:
    def __init__(self, h: Harness, seed: int, plan: str) -> None:
        self.h, self.rng, self.plan, self.tape = h, random.Random(seed), plan, Tape()
        self.now = {"AAA": D(100), "BBB": D(100), COIN: D(50)}
        self.cases: list[Case] = []

    async def run(self) -> None:
        await self._prepare()
        for day in FOLLOWING:
            await self._session(day)
            await self._evening(day, self.plan if day == list(FOLLOWING)[1] else self.rng.choice(PLANS))
            await self._night(day)

    def show(self, symbol: str, price: Decimal, **fields: Any) -> None:
        self.now[symbol] = price
        self.h.market.set_quote(symbol, float(price), open=float(price), **fields)
        self.tape.shown[symbol].append((self.h.clock(), price))

    def drift(self, symbol: str, size: float) -> None:
        self.show(symbol, (self.now[symbol] * D(str(round(1 + self.rng.uniform(-size, size), 5)))).quantize(CENT))

    async def tick(self, when: datetime) -> None:
        self.h.clock.set(when)
        await self.h.sim.live.tick()

    async def _prepare(self) -> None:
        h, rng = self.h, self.rng
        h.settings.max_accounts_per_user = 100
        for symbol in SHARES:
            await h.market.add_instrument(symbol)
            h.market.set_bars(symbol, date(2024, 11, 27), [(100.0, 100.0, 100.0, 100.0, 1e9)] * 5)
            for day in FOLLOWING.values():
                if rng.random() < 0.4:
                    self.tape.dividends[symbol, day] = amount = D(rng.choice(["0.25", "1", "3.17"]))
                    h.market.add_action(symbol, day, "dividend", float(amount))
            if rng.random() < 0.4:
                day, ratio = rng.choice(list(FOLLOWING.values())[:2]), D(rng.choice([2, 3, 10]))
                self.tape.splits[symbol, day] = ratio
                h.market.add_action(symbol, day, "split", float(ratio))
        await h.market.add_instrument(COIN, asset_class="crypto", calendar=CALENDAR_24X7)
        h.market.set_bars(COIN, date(2024, 11, 25), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 10)
        h.market.closes_after = SETTLED
        h.clock.set(at(date(2024, 12, 5), 14, 31))
        for symbol, price in self.now.items():
            self.show(symbol, price)
        await h.sim.live.tick()
        for _ in range(8):
            await self._join()

    async def _join(self) -> None:
        own = random.Random(self.rng.random())
        kind = own.choice(["margin", "margin", "cash"])
        cash = D(own.choice([500, 1_000, 20_000]))
        settings = {"allow_short": True} if kind == "margin" else {}
        name = f"No. {len(self.cases)}"
        detail = await open_account(self.h, self.h.alice, LIVE, kind=kind, cash=str(cash), settings=settings, name=name)
        self.cases.append(Case(detail.account.id, own, kind, cash, self.h.clock(), coins=own.random() < 0.6))

    # ------------------------------------------------------------------ what the owners do

    async def _order(self, case: Case, side: Side, symbol: str, qty: Decimal) -> None:
        if qty > 0:
            with contextlib.suppress(AppError):  # an order that the account cannot pay
                await self.h.sim.orders.submit(self.h.alice, case.account, OrderRequest(symbol, side, qty=qty))

    async def _pay(self, case: Case) -> None:
        accounts, alice = self.h.sim.accounts, self.h.alice
        amount = D(case.rng.choice(["0.01", "25", "700", "5000", "250000"]))
        try:
            if case.rng.random() < 0.55:
                await accounts.deposit(alice, case.account, amount)
            else:
                if case.rng.random() < 0.3:
                    amount = max(CENT, (await accounts.detail(alice, case.account)).valuation.cash)
                await accounts.withdraw(alice, case.account, amount)
                amount = -amount
        except AppError:
            return
        case.payments.append((self.h.clock(), amount))

    async def _trade_coins(self, case: Case) -> None:
        detail = await self.h.sim.accounts.detail(self.h.alice, case.account)
        held = {item.symbol: item.qty for item in detail.positions}.get(COIN, D(0))
        if held and case.rng.random() < 0.5:
            part = held if case.rng.random() < 0.5 else (held / 3).quantize(D("0.0001"))
            await self._order(case, Side.SELL, COIN, part)
        else:
            spent = max(detail.valuation.cash, D(0)) * D(case.rng.choice(["0.00001", "0.2", "0.7"]))
            await self._order(case, Side.BUY, COIN, (spent / self.now[COIN]).quantize(D("0.0001")))

    async def _trade_shares(self, case: Case, part: float = 1.0) -> None:
        detail = await self.h.sim.accounts.detail(self.h.alice, case.account)
        held = {item.symbol: item.qty for item in detail.positions}
        for symbol in SHARES:
            what, qty = case.rng.random() / part, held.get(symbol, D(0))
            worth = detail.valuation.equity / self.now[symbol]
            if what < 0.35 and qty >= 0:
                size = case.rng.choice(["0.15", "0.4", "0.6"] if case.kind == "margin" else ["0.1", "0.45"])
                await self._order(case, Side.BUY, symbol, (worth * D(size)).quantize(CENT))
            elif what < 0.5 and qty:
                await self._order(case, Side.SELL if qty > 0 else Side.BUY, symbol, abs(qty))
            elif what < 0.7 and case.kind == "margin" and not qty:
                await self._order(case, Side.SELL, symbol, D(int(worth / 5)))

    async def _busy(self, when: datetime, pays: float = 0.15, trades: float = 0.15) -> None:
        """A new price of the coin, payments and orders at ``when``, and the tick that fills these."""
        self.h.clock.set(when)
        self.drift(COIN, 0.03)
        await self.h.sim.live.tick()
        for case in self.cases:
            if case.rng.random() < pays:
                await self._pay(case)
                if case.rng.random() < 0.15:
                    await self._pay(case)  # in the same instant
            if case.coins and case.rng.random() < trades:
                await self._trade_coins(case)
        await self.tick(when + timedelta(seconds=20))

    # ------------------------------------------------------------------ what happens

    async def _session(self, day: date) -> None:
        h, tape = self.h, self.tape
        h.clock.set(at(day, 14, 45))
        for symbol in SHARES:
            self.now[symbol] /= tape.splits.get((symbol, day), D(1))
            self.now[symbol] -= tape.dividends.get((symbol, day), D(0))
            self.drift(symbol, 0.03)
        await h.sim.live.tick()
        for case in self.cases:
            await self._trade_shares(case)
        await self._busy(at(day, 15), pays=0.1, trades=0.4)
        for symbol in SHARES:
            self.drift(symbol, 0.03)
        await self._busy(at(day, 20, 58))
        h.clock.set(at(day, 20, 59, 50))
        for case in self.cases:
            if case.rng.random() < 0.15:
                await self._trade_shares(case, 0.5)
        h.clock.set(at(day, 20, 59, 58))
        for symbol in SHARES:
            self.drift(symbol, 0.002)
        if self.rng.random() < 0.5:
            await h.sim.live.tick()
        h.clock.set(bell(day) + timedelta(microseconds=1))
        for case in self.cases:
            if case.rng.random() < 0.1:
                await self._pay(case)
        for symbol in SHARES:  # the closing auction
            tape.closes[symbol, day] = (self.now[symbol] * D(str(self.rng.uniform(0.99, 1.01)))).quantize(CENT)

    def _tell(self, day: date, *symbols: str) -> None:
        """The official closing prices of ``day`` are published, on the basis of the time in which they are read."""
        now, following = self.h.clock(), FOLLOWING[day]
        for symbol in symbols or SHARES:
            close = self.tape.closes[symbol, day]
            carried = self.tape.splits.get((symbol, following), D(1)) if now >= at(following, 5) else D(1)
            self.h.market.set_bar(symbol, day, float(close / carried))
            if now < opening(following):
                self.show(symbol, close, ts=bell(day))
            else:
                self.show(symbol, close / carried)
                self.now[symbol] = close

    async def _back(self, day: date, when: datetime) -> None:
        """The server was off until ``when``. What the coin did until midnight is in its bar."""
        self.h.clock.set(when)
        self._tell(day)
        self.drift(COIN, 0.1)
        self.h.market.set_bar(COIN, day, float(self.now[COIN]))
        await restart(self.h, when)
        await self.h.sim.live.tick()

    async def _evening(self, day: date, plan: str) -> None:
        market, known = self.h.market, bell(day) + SETTLED
        if plan == "silent sources":
            await self._silence(day)
            return
        market.closes_after = timedelta(hours=9) if plan == "late prices" else SETTLED
        first = 7 if plan == "off at the bell" else 0.1
        for minute in (first, 2, 5, 9, 13, 17, 19):
            if minute >= first and not (plan.startswith("off ") and plan != "off at the bell" and minute > 5):
                if plan == "restarts" and self.rng.random() < 0.4:
                    await restart(self.h, self.h.clock())
                await self._busy(bell(day) + timedelta(minutes=minute))
        if day != LAST and plan == "ordinary":
            await self._join()  # an account that is opened between the bell and the booking
        if plan == "off at night":
            await self._back(day, at(FOLLOWING[day], 7))
        elif plan == "off until noon":
            await self._back(day, at(FOLLOWING[day], 14, 40))
        elif plan == "late prices":
            await self._busy(known + timedelta(minutes=3))
            self.h.clock.set(known + timedelta(minutes=9))
            self._tell(day)
            await self.h.sim.live.tick()
        elif plan == "one price missing":
            self.h.clock.set(known + timedelta(seconds=5))
            self._tell(day, "BBB")
            market.closes_after = timedelta(hours=9)
            for minute in (1, 9, 23, 30):
                await self._busy(known + timedelta(minutes=minute))
            self._tell(day, "AAA")
        else:
            self.h.clock.set(known + timedelta(seconds=5))
            self._tell(day)
            await self._fail(known) if plan == "failing database" else await self.h.sim.live.tick()
            await self._busy(known + timedelta(minutes=8))
        market.closes_after = SETTLED

    async def _silence(self, day: date) -> None:
        market = self.h.market
        market.frozen, market.sources_answer = True, False
        for minute in (0.1, 5, 19, 40):
            await self.tick(bell(day) + timedelta(minutes=minute))
            for case in self.cases:
                if case.rng.random() < 0.2:
                    await self._pay(case)
        self.h.clock.set(at(FOLLOWING[day], self.rng.choice([1, 8])))
        market.frozen, market.sources_answer = False, True
        self._tell(day)
        market.set_bar(COIN, day, float(self.now[COIN]))
        await self.h.sim.live.tick()

    async def _fail(self, known: datetime) -> None:
        """The disk is full once or twice, after the snapshot of some accounts was written."""
        genuine, left = snapshots.write_snapshot, {case.account: self.rng.choice([0, 1, 2]) for case in self.cases}

        async def failing(session: Any, account: Account, *args: Any, **fields: Any) -> EquitySnapshot:
            row = await genuine(session, account, *args, **fields)
            if row.kind == "eod" and left.get(account.id, 0):
                left[account.id] -= 1
                await session.flush()
                raise OSError("the disk is full")
            return row

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(snapshots, "write_snapshot", failing)
            await self.h.sim.live.tick()
            for minute in (2, 4, 6):
                await self._busy(known + timedelta(minutes=minute))

    async def _night(self, day: date) -> None:
        following = FOLLOWING[day]
        moments: list[tuple[datetime, Callable[[datetime], Awaitable[None]]]] = [
            *(
                (at(day + timedelta(days=ahead), 0, 1), self._midnight)
                for ahead in range(1, (following - day).days + 1)
            ),
            (at(following, 8, 55), self._busy),
            (at(following, 9, 5), self.tick),
            (at(following, 14, 25), self._busy),
        ]
        for moment, happens in moments:
            if moment > self.h.clock():
                await happens(moment)
                if day != LAST or moment < at(following, 5):
                    for case in self.cases:
                        page = await self.h.sim.accounts.detail(self.h.alice, case.account)
                        # A day that was missed is not booked in the first hours of the date of a split.
                        if page.account.last_bar_ts == at(day, 0):
                            case.pages.append((self.h.clock(), page.valuation.equity))

    async def _midnight(self, when: datetime) -> None:
        self.h.market.set_bar(COIN, (when - timedelta(minutes=2)).date(), float(self.now[COIN]))
        await self.tick(when)


# ---------------------------------------------------------------------- the comparison


@pytest.mark.parametrize(("seed", "plan"), list(enumerate(PLANS)), ids=PLANS)
async def test_the_books_agree_with_plain_arithmetic(
    h: Harness, monkeypatch: pytest.MonkeyPatch, seed: int, plan: str
) -> None:
    observed = h.market.quotes

    async def quotes(symbols: Sequence[str], **_: Any) -> Any:
        return await observed(symbols, max_age=0)

    monkeypatch.setattr(h.market, "quotes", quotes)  # the platform sees the same price as the model
    play = Play(h, seed, plan)
    await play.run()
    compared = 0
    for case in play.cases:
        async with h.db.read_session() as session:
            account = await session.get(Account, case.account)
            fills = list(await session.scalars(select(Fill).where(Fill.account_id == case.account).order_by(Fill.id)))
            entries = list(
                await session.scalars(select(CashTransaction).where(CashTransaction.account_id == case.account))
            )
            positions = list(await session.scalars(select(Position).where(Position.account_id == case.account)))
            rows = select(EquitySnapshot).where(EquitySnapshot.account_id == case.account, EquitySnapshot.kind == "eod")
            closes = list(await session.scalars(rows.order_by(EquitySnapshot.ts)))[1:]
        assert account is not None
        if len(closes) != len(case.sessions):
            continue  # a day whose closing price came too late has no value
        compared += 1
        model, end = Model(case, play.tape, fills), h.clock()
        held = {symbol: qty for symbol in (*SHARES, COIN) if (qty := model.quantity(symbol, end))}
        assert {item.symbol: item.qty for item in positions} == held
        assert account.cash == model.cash(end)
        due = [sum(kind) for kind in zip(*model.fees.values(), strict=True)] or [D(0), D(0)]
        charged = [-sum(item.amount for item in entries if item.kind == kind) for kind in ("interest", "borrow_fee")]
        assert charged == due
        for moment, equity in case.pages:
            assert float(equity) == pytest.approx(float(model.value(moment)), abs=0.02), moment
        if not case.coins:
            assert [row.ts for row in closes] == [bell(day) for day in case.sessions]
            assert [row.equity for row in closes] == [pytest.approx(float(model.value(row.ts))) for row in closes]
        assert sum(row.net_flow for row in closes) == pytest.approx(
            sum(float(amount) for ts, amount in case.payments if ts <= closes[-1].ts)
        )
        expected = model.total_return(closes[-1])
        if expected is not None:
            report = await h.sim.accounts.performance(h.alice, case.account)
            # Prices have four decimals, those that were restated for a split as well.
            assert report.metrics.total_return == pytest.approx(expected, abs=1e-6)
    assert compared
