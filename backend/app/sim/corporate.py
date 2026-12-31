"""Corporate actions on accounts.

Stored bars are split-adjusted and not dividend-adjusted, so a cash dividend is an explicit cash event in
every world, while a split only has to be applied to the books of the live world (replay worlds read
history that is already adjusted). The engine computes the amounts; this module decides *which* actions
apply and keeps the application idempotent: in the live world each split and each dividend leaves a ledger
row that names its symbol and ex-date.
"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final, NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.errors import AppError
from app.core.money import D, floor_to, money, to_text
from app.db.models.sim import CashTransaction, Fill
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import AccountState, CashEntry, Effects, Position, Side
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.types import ActionData, InstrumentRef
from app.sim.mapping import LOWEST_PRICE, LoadedAccount, paid_ahead, with_paid_ahead
from app.sim.snapshots import SplitMark

__all__ = [
    "ACTION_LOOKBACK",
    "DIVIDEND_REF_TYPE",
    "SPLIT_REF_TYPE",
    "PriceUnknown",
    "action_key",
    "actions_between",
    "already_applied",
    "apply_dividends",
    "apply_split",
    "dividends_paid_ahead",
    "held_before",
    "new_basis_from",
    "on_basis_of_books",
    "pay_dividends",
    "ratio_of",
    "split_into_cash",
    "split_marks",
    "splits_in_effect",
    "with_fractions",
    "with_split",
    "with_unrecorded",
]

log = logging.getLogger(__name__)

#: ``cash_transactions.ref_type`` of the marker row that records a split on an account.
SPLIT_REF_TYPE: Final = "split"
#: ``cash_transactions.ref_type`` of a dividend paid in the live world.
DIVIDEND_REF_TYPE: Final = "dividend"
#: Corporate actions are looked up from this long before a close on: some sources publish them late.
ACTION_LOOKBACK: Final = timedelta(days=10)
_ZERO_CASH = Decimal("0.00")
#: Memo of the marker row; :func:`split_marks` reads the figures back.
_SPLIT_MEMO: Final = "split of {symbol}: {ratio} new shares per old share, in units of {quantum}"
_SPLIT_FRACTION: Final = ", {fraction} of a new share settled for {cash} at the price of {priced}"
_SPLIT_BEYOND: Final = ", {beyond} new shares closed beyond the position settled for {cash}"
_SPLIT_FIGURES: Final = re.compile(
    r": (\S+) new shares per old share, in units of ([^\s,]+)"
    r"(?:, (\S+) of a new share settled for (\S+)(?: at the price of ([^\s,]+))?)?"
    r"(?:, (\S+) new shares closed beyond the position settled for (\S+))?$"
)


class PriceUnknown(Exception):
    """A split leaves a fraction of a share, and the price that it is settled at is not known yet."""


#: An exchange never closes for longer (after 11 September 2001: six days).
_LONGEST_CLOSURE: Final = timedelta(days=7)
#: US pre-market trading starts this long before the regular session.
_PRE_MARKET: Final = timedelta(hours=5, minutes=30)


def new_basis_from(calendar: TradingCalendar, ex_date: date) -> datetime:
    """The instant from which prices are quoted ex: the start of the ex-date's trading, pre-market
    included. Until then every price, order and position is on the old basis."""
    session = calendar.session(calendar.session_on_or_after(ex_date))
    if session is None:
        raise ValueError(f"no session on or after {ex_date}")
    early = session.open - _PRE_MARKET
    return early if calendar.market_state(early) == "pre" else session.open


def apply_dividends(
    loaded: LoadedAccount,
    actions: Mapping[str, Sequence[ActionData]],
    *,
    after: date,
    upto: date,
    ts: datetime,
    effects: Effects,
) -> Decimal:
    """Pay (long) or charge (short) the cash dividends with an ex-date in ``(after, upto]`` (replay).

    Called before the session of ``upto`` is matched, so the position held at the previous close
    receives the dividend. The caller makes the call once per session and account.
    """
    total = _ZERO_CASH
    for symbol in sorted(loaded.state.positions):
        for action in actions.get(symbol, ()):
            if action.kind == "dividend" and after < action.ex_date <= upto and action.value > 0:
                total += book.apply_dividend(loaded.state, symbol, D(action.value), ts, effects)
    return total


def action_key(symbol: str, ex_date: date) -> str:
    return f"{symbol}:{ex_date.isoformat()}"


async def actions_between(
    market_data: MarketData, start: date, end: date, symbols: Iterable[str]
) -> tuple[dict[str, list[ActionData]], dict[str, datetime]]:
    """The corporate actions of ``symbols`` and, by :func:`action_key`, when they take effect. A symbol whose sources
    fail is left out."""
    actions: dict[str, list[ActionData]] = {}
    ex_from: dict[str, datetime] = {}
    for symbol in sorted(symbols):
        try:
            own = market_data.calendar_for(await market_data.resolve(symbol))
            actions[symbol] = await market_data.actions(symbol, start=start, end=end)
        except AppError as exc:
            log.warning("corporate actions of %s are unavailable: %s", symbol, exc.code)
            continue
        for action in actions[symbol]:
            ex_from[action_key(symbol, action.ex_date)] = new_basis_from(own, action.ex_date)
    return actions, ex_from


def ratio_of(symbol: str, actions: Iterable[ActionData], unbooked: Container[str], upto: date) -> Decimal:
    """The splits of ``symbol`` among ``unbooked`` (by :func:`action_key`) with an ex-date up to ``upto``, together."""
    ratio = Decimal(1)
    for action in actions:
        if action.kind == "split" and action.ex_date <= upto and action_key(symbol, action.ex_date) in unbooked:
            ratio *= D(action.value)
    return ratio


def on_basis_of_books(
    actions: Mapping[str, Sequence[ActionData]], unbooked: Container[str], today: Mapping[str, date]
) -> Mapping[str, Sequence[ActionData]]:
    """``actions`` with the dividends per share as the books count them, without the splits ``unbooked``. A dividend
    is stated per share as from its ex-date on, and after the splits with an ex-date up to ``today``."""
    return {
        symbol: [
            replace(
                action,
                value=action.value * float(ratio_of(symbol, items, unbooked, max(today[symbol], action.ex_date))),
            )
            if action.kind == "dividend"
            else action
            for action in items
        ]
        for symbol, items in actions.items()
    }


async def already_applied(session: AsyncSession, account_id: int, ref_type: str, keys: Iterable[str]) -> set[str]:
    """Those of ``keys`` (see :func:`action_key`) for which the account's ledger has a row."""
    return set(
        await session.scalars(
            select(CashTransaction.ref_id).where(
                CashTransaction.account_id == account_id,
                CashTransaction.ref_type == ref_type,
                CashTransaction.ref_id.in_(list(keys)),
            )
        )
    )


async def with_split(session: AsyncSession, key: str, account_ids: Iterable[int]) -> set[int]:
    """Those of ``account_ids`` whose books carry the split ``key``."""
    return set(
        await session.scalars(
            select(CashTransaction.account_id).where(
                CashTransaction.account_id.in_(list(account_ids)),
                CashTransaction.ref_type == SPLIT_REF_TYPE,
                CashTransaction.ref_id == key,
            )
        )
    )


async def split_marks(
    session: AsyncSession, account_id: int, *, newest: int | None = None, after: datetime | None = None
) -> list[SplitMark]:
    """The splits applied to the account, oldest first; with ``newest`` only those among that many rows at the end of
    the ledger, with ``after`` only those in effect since later than that."""
    query = select(CashTransaction.ref_id, CashTransaction.ts, CashTransaction.memo).where(
        CashTransaction.account_id == account_id, CashTransaction.ref_type == SPLIT_REF_TYPE
    )
    if newest is not None:
        oldest = (
            select(CashTransaction.id)
            .where(CashTransaction.account_id == account_id)
            .order_by(CashTransaction.id.desc())
            .offset(newest - 1)
            .limit(1)
            .scalar_subquery()
        )
        query = query.where(CashTransaction.id >= func.coalesce(oldest, 0))
    if after is not None:
        query = query.where(CashTransaction.ts > after)
    rows = await session.execute(query.order_by(CashTransaction.ts, CashTransaction.id))
    return [mark for row in rows if (mark := _mark_of(*row)) is not None]


def _mark_of(ref_id: str, ts: datetime, memo: str) -> SplitMark | None:
    figures = _SPLIT_FIGURES.search(memo)
    if figures is None:
        return None
    *numbers, priced, beyond, returned = figures.groups()
    ratio, quantum, fraction, cash = (D(number or 0) for number in numbers)
    made = None if priced is None else date.fromisoformat(priced)
    symbol, ts = ref_id.rpartition(":")[0], ensure_utc(ts)
    return SplitMark(symbol, ts, ratio, quantum, fraction, cash, made, D(beyond or 0), D(returned or 0))


async def split_into_cash(
    session: AsyncSession, account_ids: Iterable[int], *, after: datetime
) -> dict[int, dict[str, datetime]]:
    """By account, the symbols of which a split in effect since later than ``after`` has turned a part of the holding
    into cash, or all that was left of it, and since when. One query, whatever the number of accounts."""
    rows = await session.execute(
        select(CashTransaction.account_id, CashTransaction.ref_id, CashTransaction.ts, CashTransaction.memo)
        .where(
            CashTransaction.account_id.in_(list(account_ids)),
            CashTransaction.ref_type == SPLIT_REF_TYPE,
            CashTransaction.ts > after,
        )
        .order_by(CashTransaction.ts, CashTransaction.id)
    )
    found: dict[int, dict[str, datetime]] = {}
    for account_id, ref_id, ts, memo in rows:
        mark = _mark_of(ref_id, ts, memo)
        if mark is not None and mark.fraction:
            found.setdefault(account_id, {})[mark.symbol] = mark.ts
    return found


def splits_in_effect(
    actions: Mapping[str, Sequence[ActionData]], ex_from: Mapping[str, datetime], unbooked: Container[str]
) -> list[SplitMark]:
    """The splits among ``actions`` that the books follow: all but those ``unbooked`` (by :func:`action_key`)."""
    return [
        SplitMark(symbol, ex_from[key], D(action.value), Decimal(1))
        for symbol, items in actions.items()
        for action in items
        if action.kind == "split" and (key := action_key(symbol, action.ex_date)) not in unbooked
    ]


def with_unrecorded(marks: Iterable[SplitMark], in_effect: Iterable[SplitMark]) -> list[SplitMark]:
    """``marks`` of an account and those ``in_effect`` that it has no row of, because it held nothing when they came.
    What it held before counts in shares of the present basis nevertheless, like prices and dividends."""
    known = list(marks)
    recorded = {(mark.symbol, mark.ts) for mark in known}
    missing = [mark for mark in in_effect if (mark.symbol, mark.ts) not in recorded]
    return sorted((*known, *missing), key=lambda mark: mark.ts)


async def held_before(
    session: AsyncSession,
    loaded: LoadedAccount,
    symbol: str,
    moment: datetime,
    in_effect: Iterable[SplitMark] = (),
    *,
    ex_date: date | None = None,
) -> Decimal:
    """The signed quantity the account held just before ``moment``, in shares of the present basis: the position
    without the later fills, and with what later splits have turned into cash.
    ``ex_date``: that of a dividend the quantity is entitled to. A fraction that was settled at a price from before that
    day has got the dividend with it.
    ``in_effect`` are splits that the account may have no row of (:func:`with_unrecorded`)."""
    account_id = loaded.account.id

    def settled(mark: SplitMark) -> Decimal:
        if ex_date is not None and mark.priced is not None:
            contained = mark.priced < ex_date
        else:
            contained = mark.ts <= moment
        return mark.beyond if contained else mark.beyond + mark.fraction

    fills = await session.execute(
        select(Fill.ts, Fill.side, Fill.qty).where(
            Fill.account_id == account_id, Fill.symbol == symbol, Fill.ts >= moment
        )
    )
    events: list[tuple[datetime, int, Decimal, Decimal]] = [
        (ensure_utc(ts), 1, -qty if side == "buy" else qty, Decimal(1)) for ts, side, qty in fills
    ]
    # A split takes effect before the first trade on the new basis. What it leaves of a share is gone by then.
    events += [
        (mark.ts, 0, settled(mark), mark.ratio)
        for mark in with_unrecorded(await split_marks(session, account_id), in_effect)
        if mark.symbol == symbol and mark.ts >= moment
    ]
    position = loaded.state.positions.get(symbol)
    held, scale = Decimal(0) if position is None else position.qty, Decimal(1)
    for _, _, undone, ratio in sorted(events, key=lambda event: event[:2], reverse=True):
        held += undone * scale
        scale *= ratio
    return held


@contextlib.contextmanager
def with_fractions(state: AccountState, marks: Iterable[SplitMark]) -> Iterator[None]:
    """``state`` with the fractions of a share that the splits of ``marks`` (ascending) have turned into cash. The
    cash stays in it as well: the caller has to leave out its sum."""
    before = dict(state.positions)
    fractions: dict[str, Decimal] = {}
    for mark in marks:
        fractions[mark.symbol] = fractions.get(mark.symbol, Decimal(0)) * mark.ratio + mark.fraction
        state.positions.setdefault(
            mark.symbol, Position(mark.symbol, Decimal(0), _ZERO_CASH, _ZERO_CASH, opened_ts=mark.ts)
        )
    for symbol, fraction in fractions.items():
        position = state.positions[symbol]
        if position.qty + fraction:
            state.positions[symbol] = replace(position, qty=position.qty + fraction)
        else:
            del state.positions[symbol]
    try:
        yield
    finally:
        state.positions.clear()
        state.positions.update(before)


async def pay_dividends(
    session: AsyncSession,
    loaded: LoadedAccount,
    actions: Mapping[str, Sequence[ActionData]],
    *,
    ex_from: Mapping[str, datetime],
    in_effect: Sequence[SplitMark],
    upto: date,
    ts: datetime,
    effects: Effects,
) -> list[tuple[str, date, Decimal]]:
    """Pay or charge, once each, the dividends of the live world with an ex-date up to ``upto``. Returns the symbol,
    the ex-date and the signed amount of each.

    Sources publish a dividend weeks ahead or only on its ex-date, so the entitled quantity is worked out
    from the books: what was held when the shares went ex (``ex_from``, by :func:`action_key`). The amounts are per
    share of the books (:func:`on_basis_of_books`), which follow the splits ``in_effect``.
    """
    due = {
        action_key(symbol, action.ex_date): (symbol, action)
        for symbol in sorted(actions)
        for action in actions[symbol]
        if action.kind == "dividend" and action.ex_date <= upto and action.value > 0
    }
    paid: list[tuple[str, date, Decimal]] = []
    if not due:
        return paid
    booked = await already_applied(session, loaded.account.id, DIVIDEND_REF_TYPE, due)
    for key, (symbol, action) in due.items():
        if key in booked:
            continue
        entitled = await held_before(session, loaded, symbol, ex_from[key], in_effect, ex_date=action.ex_date)
        amount = book.apply_dividend(
            loaded.state, symbol, D(action.value), ts, effects, qty=entitled, ref=(DIVIDEND_REF_TYPE, key)
        )
        paid.append((symbol, action.ex_date, amount))
    return paid


async def dividends_paid_ahead(session: AsyncSession, account_id: int, day: date) -> dict[str, Decimal]:
    """By symbol, what the live world has already paid (charged: negative) for ex-dates after ``day``: each session
    close books the dividends of the next one, while the closing prices of ``day`` still contain them. On a day without
    a session that close was days ago."""
    rows = await session.execute(
        select(CashTransaction.ref_id, CashTransaction.amount).where(
            CashTransaction.account_id == account_id,
            CashTransaction.ref_type == DIVIDEND_REF_TYPE,
            CashTransaction.ts >= day_start(day - _LONGEST_CLOSURE),
        )
    )
    paid: dict[str, Decimal] = {}
    for key, amount in rows:
        symbol, _, ex_date = key.rpartition(":")
        if date.fromisoformat(ex_date) > day:
            paid[symbol] = paid.get(symbol, _ZERO_CASH) + amount
    return paid


class _Dividend(NamedTuple):
    """A dividend on the ledger of an account."""

    row: int
    ex_date: date
    per_share: Decimal
    amount: Decimal


async def _dividends_of(session: AsyncSession, account_id: int, symbol: str) -> list[_Dividend]:
    rows = await session.execute(
        select(CashTransaction.id, CashTransaction.ref_id, CashTransaction.memo, CashTransaction.amount)
        .where(
            CashTransaction.account_id == account_id,
            CashTransaction.ref_type == DIVIDEND_REF_TYPE,
            CashTransaction.ref_id.startswith(f"{symbol}:", autoescape=True),
        )
        .order_by(CashTransaction.id)
    )
    return [
        _Dividend(row, date.fromisoformat(ref_id.rpartition(":")[2]), D(memo.partition(" ")[0]), amount)
        for row, ref_id, memo, amount in rows
    ]


async def _closed_since(
    session: AsyncSession, account_id: int, symbol: str, side: Side, since: datetime
) -> tuple[Decimal | None, Decimal]:
    """The average price at which the account traded ``symbol`` on this side, and the debt that it was relieved of."""
    fills = await session.execute(
        select(Fill.qty, Fill.notional).where(
            Fill.account_id == account_id, Fill.symbol == symbol, Fill.side == side.value, Fill.ts >= since
        )
    )
    qty = notional = Decimal(0)
    for traded, value in fills:
        qty, notional = qty + traded, notional + value
    debts = await session.scalars(
        select(CashTransaction.amount).where(
            CashTransaction.account_id == account_id,
            CashTransaction.kind == "adjustment",
            CashTransaction.memo.in_((book.WRITTEN_OFF, book.WRITE_OFF_REVERSED)),
            CashTransaction.ts >= since,
        )
    )
    return (notional / qty if qty else None), sum(debts, _ZERO_CASH)


async def apply_split(
    session: AsyncSession,
    loaded: LoadedAccount,
    ref: InstrumentRef,
    action: ActionData,
    calendar: TradingCalendar,
    *,
    new_basis: datetime,
    ordered_before: datetime,
    ts: datetime,
    effects: Effects,
    last_price: tuple[Decimal, date] | None = None,
    untold: int = 0,
) -> bool:
    """Apply a split to the position and the open orders of its symbol ``ref`` (live world).

    Only what predates ``new_basis`` is adjusted, and the orders accepted before ``ordered_before``: shares traded
    and orders accepted since then are on the new basis already. A zero-amount ledger row dated ``new_basis`` marks
    the split as applied (see :func:`already_applied` and :func:`split_marks`). The rows up to ``untold`` were written
    before anybody knew of the split: dividends from its ex-date on, which are stated per new share, were paid on the
    old number of shares. The rest of them is booked first.
    Returns whether anything was adjusted. Raises :class:`PriceUnknown`, before anything is changed, when a fraction
    of a share would have to be settled without ``last_price``: the one before the split per new share, and its day.
    """
    state = loaded.state
    symbol = action.symbol
    position = state.positions.get(symbol)
    held = await held_before(session, loaded, symbol, new_basis)
    traded = (Decimal(0) if position is None else position.qty) - held
    orders = [order for order in state.orders.values() if order.symbol == symbol and order.is_open]
    if held == 0 and not any(order.submitted_ts < ordered_before for order in orders):
        return False
    instrument = loaded.instruments.get(symbol) or loaded.add_instrument(ref)
    ratio = D(action.value)
    quantum = instrument.qty_quantum(state.settings)
    after = held * ratio
    if last_price is None and after != floor_to(after, quantum):
        raise PriceUnknown(symbol)
    key = action_key(symbol, action.ex_date)
    paid = await _dividends_of(session, loaded.account.id, symbol)
    rests: dict[datetime, Decimal] = {}
    for item in paid:
        ex_from, reference = new_basis_from(calendar, item.ex_date), action_key(symbol, item.ex_date)
        if item.row <= untold and item.ex_date >= action.ex_date and ex_from not in rests:
            rests[ex_from] = book.apply_dividend(
                state, symbol, item.per_share, ts, effects, qty=after - held, ref=(DIVIDEND_REF_TYPE, reference)
            )
    price, priced = last_price or (None, action.ex_date)
    if price is not None and after:
        # It contains the dividends since its day. Those that are on the balance already have been paid.
        contained = [item.amount for item in paid if item.ex_date > priced]
        price = max(price - sum(contained, sum(rests.values(), _ZERO_CASH)) / after, LOWEST_PRICE)
    beyond = book.closed_beyond(held + traded, traded, ratio)
    closed_at, written_off = None, _ZERO_CASH
    if beyond:
        side = Side.SELL if held > 0 else Side.BUY
        closed_at, written_off = await _closed_since(session, loaded.account.id, symbol, side, new_basis)
    fraction, cash = book.apply_split(
        state,
        instrument,
        ratio,
        ts,
        effects,
        price,
        effective=new_basis,
        ordered_before=ordered_before,
        settled_qty=traded,
        closed_at=closed_at,
        written_off=written_off,
    )
    noted = paid_ahead(loaded.account.settings)
    if symbol in noted and after:
        kept = (after - fraction) / after
        present = [replace(item, amount=(item.amount + rests.get(item.ex_from, 0)) * kept) for item in noted[symbol]]
        loaded.account.settings = with_paid_ahead(loaded.account.settings, {**noted, symbol: present})
    row = loaded.position_rows.get(symbol)
    if row is not None and row.last_price is not None:
        row.last_price = to_price(float(row.last_price / ratio))
    memo = _SPLIT_MEMO.format(symbol=symbol, ratio=to_text(ratio), quantum=to_text(quantum))
    if fraction:
        memo += _SPLIT_FRACTION.format(fraction=to_text(fraction), cash=to_text(cash), priced=priced.isoformat())
    if beyond and closed_at is not None:
        memo += _SPLIT_BEYOND.format(beyond=to_text(beyond), cash=to_text(money(beyond * closed_at)))
    effects.cash.append(
        CashEntry(
            new_basis,
            "adjustment",
            _ZERO_CASH,
            state.cash,
            SPLIT_REF_TYPE,
            key,
            memo,
        )
    )
    effects.account_changed = True
    return True
