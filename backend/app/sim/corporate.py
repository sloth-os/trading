"""Corporate actions on accounts.

Stored bars are split-adjusted and not dividend-adjusted, so a cash dividend is an explicit cash event in
every world, while a split only has to be applied to the books of the live world (replay worlds read
history that is already adjusted). The engine computes the amounts; this module decides *which* actions
apply and keeps the application idempotent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import D, to_text
from app.db.models.sim import CashTransaction
from app.engine import book
from app.engine.types import CashEntry, Effects
from app.marketdata.types import ActionData
from app.sim.mapping import LoadedAccount

__all__ = ["SPLIT_REF_TYPE", "apply_dividends", "apply_split", "split_already_applied", "split_key"]

#: ``cash_transactions.ref_type`` of the marker row that records a split on an account.
SPLIT_REF_TYPE = "split"
_ZERO_CASH = Decimal("0.00")


def apply_dividends(
    loaded: LoadedAccount,
    actions: Mapping[str, Sequence[ActionData]],
    *,
    after: date,
    upto: date,
    ts: datetime,
    effects: Effects,
) -> Decimal:
    """Pay (long) or charge (short) the cash dividends with an ex-date in ``(after, upto]``.

    Called before the session of ``upto`` is matched, so the position held at the previous close
    receives the dividend. The caller makes the call once per session and account.
    """
    total = _ZERO_CASH
    for symbol in sorted(loaded.state.positions):
        for action in actions.get(symbol, ()):
            if action.kind == "dividend" and after < action.ex_date <= upto and action.value > 0:
                total += book.apply_dividend(loaded.state, symbol, D(action.value), ts, effects)
    return total


def split_key(symbol: str, ex_date: date) -> str:
    return f"{symbol}:{ex_date.isoformat()}"


async def split_already_applied(session: AsyncSession, account_id: int, key: str) -> bool:
    found = await session.scalar(
        select(
            exists().where(
                CashTransaction.account_id == account_id,
                CashTransaction.ref_type == SPLIT_REF_TYPE,
                CashTransaction.ref_id == key,
            )
        )
    )
    return bool(found)


def _predates(stamps: Iterable[datetime], ex_open: datetime) -> bool:
    return all(stamp < ex_open for stamp in stamps)


def apply_split(
    loaded: LoadedAccount,
    action: ActionData,
    *,
    ex_open: datetime,
    ts: datetime,
    effects: Effects,
    cash_in_lieu_price: Decimal | None = None,
) -> bool:
    """Apply a split to the position and the open orders of its symbol (live world).

    Only books that predate the ex-date are adjusted: a position opened or an order accepted at or
    after ``ex_open`` already trades on the new basis. A zero-amount ledger row marks the split as
    applied (see :func:`split_already_applied`). Returns whether anything was adjusted.
    """
    state = loaded.state
    symbol = action.symbol
    instrument = loaded.instruments.get(symbol)
    position = state.positions.get(symbol)
    orders = [order for order in state.orders.values() if order.symbol == symbol and order.is_open]
    if instrument is None or (position is None and not orders):
        return False
    stamps = [order.submitted_ts for order in orders]
    if position is not None:
        stamps.append(position.opened_ts)
    if not _predates(stamps, ex_open):
        return False
    ratio = D(action.value)
    book.apply_split(state, instrument, ratio, ts, effects, cash_in_lieu_price)
    effects.cash.append(
        CashEntry(
            ts,
            "adjustment",
            _ZERO_CASH,
            state.cash,
            SPLIT_REF_TYPE,
            split_key(symbol, action.ex_date),
            f"split of {symbol}: {to_text(ratio)} new shares per old share",
        )
    )
    effects.account_changed = True
    return True
