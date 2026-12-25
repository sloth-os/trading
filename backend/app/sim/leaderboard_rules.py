"""What an account has to be to take part in the public leaderboard.

The ranking compares returns in percent, and it shows them to people who cannot look into the accounts. So no return may
come from anything but trading:

* An account begins there with at least :data:`MIN_EQUITY`. Cents are rounded per position: on a few dollars that alone
  makes a return.
* It holds and orders only what the liquidity guard accepts, which always applies to it (:func:`check_books`).
* It does not trade generated instruments beside real prices: whoever knows the configuration of the server can compute
  the coming ones (:func:`refusal`).
* Nobody pays money in or out (:mod:`app.sim.accounts`). The time-weighted return is neutral to payments only as long as
  the prices of that moment are known here; a halt, a silent source or a few seconds make a difference that can be used.
* Every start of a record is counted (:func:`with_new_record`), and the ranking shows how many a trader has begun: with
  many accounts, or one that starts over again and again, chance alone makes a good one.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from app.core.errors import Conflict, ValidationFailed
from app.db.models.sim import Account
from app.engine import book
from app.engine.types import RejectReason, Side
from app.marketdata.mode import MODE_SYNTHETIC
from app.marketdata.symbols import is_synthetic_symbol
from app.sim.mapping import PUBLIC_SINCE_KEY, RECORDS_KEY, LoadedAccount

__all__ = ["MIN_EQUITY", "check_books", "check_equity", "records_of", "refusal", "with_new_record"]

MIN_EQUITY: Final = Decimal("1000")
#: Longer than the exchanges ever rest: what has had no price for this time is not traded any more.
_LAPSES_AFTER: Final = timedelta(days=7)


def check_equity(equity: Decimal, *, field: str) -> None:
    if equity < MIN_EQUITY:
        message = f"An account on the leaderboard has to begin with at least {MIN_EQUITY:,} dollars."
        fields = [{"field": field, "message": message, "type": "leaderboard_equity"}]
        raise ValidationFailed(message, code="leaderboard_equity", details={"fields": fields})


def _generated(symbol: str, mode: str) -> bool:
    return mode != MODE_SYNTHETIC and is_synthetic_symbol(symbol)


def refusal(account: Account, symbol: str, mode: str) -> RejectReason | None:
    """Why ``account`` cannot open a position in ``symbol`` while the market data are in ``mode``."""
    return RejectReason.LEADERBOARD_SYMBOL if account.is_public and _generated(symbol, mode) else None


def check_books(
    loaded: LoadedAccount,
    marks: Mapping[str, Decimal],
    made: Mapping[str, datetime],
    volumes: Mapping[str, float | None],
    mode: str,
    now: datetime,
) -> None:
    """Refuse the publication of an account with positions or open orders that it could not have on the leaderboard, at
    the prices ``marks``, ``made`` at these times."""
    state = loaded.state
    if loaded.symbols() - volumes.keys():
        raise Conflict("The account has changed in this moment. Try again.", code="account_changed")
    objections: dict[str, str] = {}
    for symbol in sorted(loaded.symbols()):
        price = marks.get(symbol)
        objection: str | None = "no present price"
        if _generated(symbol, mode):
            objection = "generated prices"
        elif price is not None and now - made.get(symbol, now) < _LAPSES_AFTER:
            resulting = max(book.side_exposure(state, symbol, side, price) for side in Side)
            objection = book.guard_objection(loaded.instruments[symbol], resulting, price, volumes[symbol])
        if objection is not None:
            objections[symbol] = objection
    if objections:
        raise Conflict(
            "The account has positions or open orders that are not allowed on the leaderboard: "
            + ", ".join(f"{symbol} ({objection})" for symbol, objection in objections.items())
            + ".",
            code="not_for_leaderboard",
            details={"symbols": objections},
        )


def records_of(settings: Mapping[str, Any], is_public: bool) -> int:
    """How many records of an account with the document ``settings`` have begun on the leaderboard."""
    # Accounts from before the count have begun one if they are there, or were once put there.
    return int(settings.get(RECORDS_KEY, is_public or PUBLIC_SINCE_KEY in settings))


def with_new_record(settings: Mapping[str, Any], records: int, *, since: datetime | None = None) -> dict[str, Any]:
    """The document ``settings`` of an account whose record begins, after ``records`` earlier ones: at the first close
    after ``since``, or without it at the opening or reset."""
    others = {key: value for key, value in settings.items() if key != PUBLIC_SINCE_KEY}
    begins = {} if since is None else {PUBLIC_SINCE_KEY: since.isoformat()}
    return {**others, **begins, RECORDS_KEY: records + 1}
