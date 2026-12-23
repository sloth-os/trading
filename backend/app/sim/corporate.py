"""Corporate actions on accounts.

Stored bars are split-adjusted and not dividend-adjusted, so a cash dividend is an explicit cash event in
every world, while a split only has to be applied to the books of the live world (replay worlds read
history that is already adjusted). The engine computes the amounts; this module decides *which* actions
apply and keeps the application idempotent: in the live world each split and each dividend leaves a ledger
row that names its symbol and ex-date.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import day_start, ensure_utc
from app.core.money import D, to_text
from app.db.models.sim import CashTransaction, Fill
from app.engine import book
from app.engine.costs import to_price
from app.engine.types import CashEntry, Effects
from app.marketdata.api import TradingCalendar
from app.marketdata.types import ActionData, InstrumentRef
from app.sim.mapping import LoadedAccount
from app.sim.snapshots import SplitMark

__all__ = [
    "DIVIDEND_REF_TYPE",
    "SPLIT_REF_TYPE",
    "action_key",
    "already_applied",
    "apply_dividends",
    "apply_split",
    "dividends_paid_ahead",
    "new_basis_from",
    "pay_dividends",
    "split_marks",
    "traded_since",
]

#: ``cash_transactions.ref_type`` of the marker row that records a split on an account.
SPLIT_REF_TYPE: Final = "split"
#: ``cash_transactions.ref_type`` of a dividend paid in the live world.
DIVIDEND_REF_TYPE: Final = "dividend"
_ZERO_CASH = Decimal("0.00")
#: Memo of the marker row; :func:`split_marks` reads the figures back.
_SPLIT_MEMO: Final = "split of {symbol}: {ratio} new shares per old share, in units of {quantum}"
_SPLIT_FIGURES: Final = re.compile(r": (\S+) new shares per old share, in units of (\S+)$")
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


def splits_from(
    actions: Mapping[str, Sequence[ActionData]],
    ex_from: Mapping[str, datetime],
    start: datetime,
    *,
    until: Mapping[str, date],
) -> dict[str, Decimal]:
    """By symbol, the ratio of all splits together that take effect from ``start`` on and that the bars carry
    already: those with an ex-date up to the present day (``until``) at the exchange."""
    ratios: dict[str, Decimal] = {}
    for symbol, items in actions.items():
        for action in items:
            if (
                action.kind == "split"
                and action.ex_date <= until[symbol]
                and ex_from[action_key(symbol, action.ex_date)] >= start
            ):
                ratios[symbol] = ratios.get(symbol, Decimal(1)) * D(action.value)
    return ratios


def before_splits(
    actions: Mapping[str, Sequence[ActionData]], ratios: Mapping[str, Decimal]
) -> Mapping[str, Sequence[ActionData]]:
    """``actions`` with the dividends per share as they were before the splits of ``ratios``."""
    return {
        symbol: [
            replace(action, value=action.value * float(ratios[symbol])) if action.kind == "dividend" else action
            for action in items
        ]
        if symbol in ratios
        else items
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


async def split_marks(session: AsyncSession, account_id: int, *, newest: int | None = None) -> list[SplitMark]:
    """The splits applied to the account, oldest first; with ``newest`` only those among that many rows at the end of
    the ledger."""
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
    rows = await session.execute(query.order_by(CashTransaction.ts, CashTransaction.id))
    marks = []
    for ref_id, ts, memo in rows:
        figures = _SPLIT_FIGURES.search(memo)
        if figures is not None:
            symbol = ref_id.rpartition(":")[0]
            marks.append(SplitMark(symbol, ensure_utc(ts), D(figures[1]), D(figures[2])))
    return marks


async def traded_since(session: AsyncSession, account_id: int, symbol: str, since: datetime) -> Decimal:
    """The signed quantity the account's fills from ``since`` on added to its position."""
    rows = await session.execute(
        select(Fill.side, Fill.qty).where(Fill.account_id == account_id, Fill.symbol == symbol, Fill.ts >= since)
    )
    return sum((qty if side == "buy" else -qty for side, qty in rows), Decimal(0))


async def pay_dividends(
    session: AsyncSession,
    loaded: LoadedAccount,
    actions: Mapping[str, Sequence[ActionData]],
    *,
    ex_from: Mapping[str, datetime],
    upto: date,
    ts: datetime,
    effects: Effects,
) -> Decimal:
    """Pay or charge, once each, the dividends of the live world with an ex-date up to ``upto``.

    Sources publish a dividend weeks ahead or only on its ex-date, so the entitled quantity is worked out
    from the books: the present position without what was traded since the shares went ex
    (``ex_from``, by :func:`action_key`).
    """
    due = {
        action_key(symbol, action.ex_date): (symbol, action)
        for symbol in sorted(actions)
        for action in actions[symbol]
        if action.kind == "dividend" and action.ex_date <= upto and action.value > 0
    }
    total = _ZERO_CASH
    if not due:
        return total
    paid = await already_applied(session, loaded.account.id, DIVIDEND_REF_TYPE, due)
    for key, (symbol, action) in due.items():
        if key in paid:
            continue
        position = loaded.state.positions.get(symbol)
        entitled = -await traded_since(session, loaded.account.id, symbol, ex_from[key])
        if position is not None:
            entitled += position.qty
        total += book.apply_dividend(
            loaded.state, symbol, D(action.value), ts, effects, qty=entitled, ref=(DIVIDEND_REF_TYPE, key)
        )
    return total


async def dividends_paid_ahead(session: AsyncSession, account_id: int, day: date) -> Decimal:
    """What the live world has already paid (charged: negative) for ex-dates after ``day``: each session close books
    the dividends of the next one, while the closing prices of ``day`` still contain them."""
    rows = await session.execute(
        select(CashTransaction.ref_id, CashTransaction.amount).where(
            CashTransaction.account_id == account_id,
            CashTransaction.ref_type == DIVIDEND_REF_TYPE,
            CashTransaction.ts >= day_start(day),
        )
    )
    return sum(
        (amount for key, amount in rows if date.fromisoformat(key.rpartition(":")[2]) > day),
        _ZERO_CASH,
    )


async def apply_split(
    session: AsyncSession,
    loaded: LoadedAccount,
    ref: InstrumentRef,
    action: ActionData,
    *,
    new_basis: datetime,
    ts: datetime,
    effects: Effects,
    cash_in_lieu_price: Decimal | None = None,
) -> bool:
    """Apply a split to the position and the open orders of its symbol ``ref`` (live world).

    Only what predates ``new_basis`` is adjusted: shares traded and orders accepted since then are on the
    new basis already. A zero-amount ledger row dated ``new_basis`` marks the split as applied (see
    :func:`already_applied` and :func:`split_marks`).
    Returns whether anything was adjusted.
    """
    state = loaded.state
    symbol = action.symbol
    position = state.positions.get(symbol)
    traded = await traded_since(session, loaded.account.id, symbol, new_basis)
    held_before = (Decimal(0) if position is None else position.qty) - traded
    orders = [order for order in state.orders.values() if order.symbol == symbol and order.is_open]
    if held_before == 0 and not any(order.submitted_ts < new_basis for order in orders):
        return False
    instrument = loaded.instruments.get(symbol) or loaded.add_instrument(ref)
    ratio = D(action.value)
    book.apply_split(
        state,
        instrument,
        ratio,
        ts,
        effects,
        cash_in_lieu_price,
        effective=new_basis,
        settled_qty=traded,
    )
    row = loaded.position_rows.get(symbol)
    if row is not None and row.last_price is not None:
        row.last_price = to_price(float(row.last_price / ratio))
    effects.cash.append(
        CashEntry(
            new_basis,
            "adjustment",
            _ZERO_CASH,
            state.cash,
            SPLIT_REF_TYPE,
            action_key(symbol, action.ex_date),
            _SPLIT_MEMO.format(
                symbol=symbol, ratio=to_text(ratio), quantum=to_text(instrument.qty_quantum(state.settings))
            ),
        )
    )
    effects.account_changed = True
    return True
