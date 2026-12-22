"""Corporate actions on accounts.

Stored bars are split-adjusted and not dividend-adjusted, so a cash dividend is an explicit cash event in
every world, while a split only has to be applied to the books of the live world (replay worlds read
history that is already adjusted). The engine computes the amounts; this module decides *which* actions
apply and keeps the application idempotent: in the live world each split and each dividend leaves a ledger
row that names its symbol and ex-date.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import D, to_text
from app.db.models.sim import CashTransaction, Fill
from app.engine import book
from app.engine.types import CashEntry, Effects
from app.marketdata.api import TradingCalendar
from app.marketdata.types import ActionData
from app.sim.mapping import LoadedAccount

__all__ = [
    "DIVIDEND_REF_TYPE",
    "SPLIT_REF_TYPE",
    "action_key",
    "already_applied",
    "apply_dividends",
    "apply_split",
    "new_basis_from",
    "pay_dividends",
    "traded_since",
]

#: ``cash_transactions.ref_type`` of the marker row that records a split on an account.
SPLIT_REF_TYPE: Final = "split"
#: ``cash_transactions.ref_type`` of a dividend paid in the live world.
DIVIDEND_REF_TYPE: Final = "dividend"
_ZERO_CASH = Decimal("0.00")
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


async def apply_split(
    session: AsyncSession,
    loaded: LoadedAccount,
    action: ActionData,
    *,
    new_basis: datetime,
    ts: datetime,
    effects: Effects,
    cash_in_lieu_price: Decimal | None = None,
) -> bool:
    """Apply a split to the position and the open orders of its symbol (live world).

    Only what predates ``new_basis`` is adjusted: shares traded and orders accepted since then are on the
    new basis already. A zero-amount ledger row marks the split as applied (see :func:`already_applied`).
    Returns whether anything was adjusted.
    """
    state = loaded.state
    symbol = action.symbol
    instrument = loaded.instruments.get(symbol)
    position = state.positions.get(symbol)
    orders = [order for order in state.orders.values() if order.symbol == symbol and order.is_open]
    stamps = [order.submitted_ts for order in orders]
    if position is not None:
        stamps.append(position.opened_ts)
    if instrument is None or not any(stamp < new_basis for stamp in stamps):
        return False
    ratio = D(action.value)
    book.apply_split(
        state,
        instrument,
        ratio,
        ts,
        effects,
        cash_in_lieu_price,
        effective=new_basis,
        settled_qty=await traded_since(session, loaded.account.id, symbol, new_basis),
    )
    effects.cash.append(
        CashEntry(
            ts,
            "adjustment",
            _ZERO_CASH,
            state.cash,
            SPLIT_REF_TYPE,
            action_key(symbol, action.ex_date),
            f"split of {symbol}: {to_text(ratio)} new shares per old share",
        )
    )
    effects.account_changed = True
    return True
