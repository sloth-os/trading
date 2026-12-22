"""the kind of prices of an account and the last price of a position

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-23 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_LIVE_WORLD_ID: Final = 1
_REAL: Final = "real"
_GENERATED: Final = "generated"
_GENERATOR: Final = "synthetic"
#: An order belongs to a price series when its price lies within the range of the bars of these days ...
_DAYS_BEFORE: Final = timedelta(days=7)
#: ... widened by this share.
_MARGIN: Final = 0.02

_WORLDS = sa.table("worlds", sa.column("id", _ID), sa.column("data_mode", sa.String()))
_ACCOUNTS = sa.table("accounts", sa.column("id", _ID), sa.column("price_kind", sa.String()))
_INSTRUMENTS = sa.table("instruments", sa.column("id", _ID), sa.column("asset_class", sa.String()))
_ORDERS = sa.table(
    "orders",
    sa.column("id", _ID),
    sa.column("account_id", _ID),
    sa.column("instrument_id", _ID),
    sa.column("status", sa.String()),
    sa.column("ref_price", sa.String()),
    sa.column("submitted_ts", sa.DateTime(timezone=True)),
)
_POSITIONS = sa.table(
    "positions",
    sa.column("account_id", _ID),
    sa.column("instrument_id", _ID),
    sa.column("last_price", sa.String()),
)
_SERIES = sa.table(
    "bar_series", sa.column("instrument_id", _ID), sa.column("timeframe", sa.String()), sa.column("source", sa.String())
)
_BARS = sa.table(
    "bars",
    sa.column("instrument_id", _ID),
    sa.column("timeframe", sa.String()),
    sa.column("ts", sa.DateTime(timezone=True)),
    sa.column("low", sa.Double()),
    sa.column("high", sa.Double()),
)
_ACTIONS = sa.table(
    "corporate_actions",
    sa.column("instrument_id", _ID),
    sa.column("ex_date", sa.Date()),
    sa.column("kind", sa.String()),
    sa.column("value", sa.Double()),
)
_QUOTES = sa.table(
    "quote_snapshots",
    sa.column("instrument_id", _ID),
    sa.column("source", sa.String()),
    sa.column("price", sa.Double()),
)


def upgrade() -> None:
    op.add_column("accounts", sa.Column("price_kind", sa.String(length=16), nullable=True))
    op.add_column("positions", sa.Column("last_price", sa.String(length=40), nullable=True))
    connection = op.get_bind()
    _recognize_accounts(connection)
    _take_over_quotes(connection)


def _kind(source: str) -> str:
    return _GENERATED if source == _GENERATOR else _REAL


def _recognize_accounts(connection: sa.Connection) -> None:
    """Every account with an accepted order for a real symbol gets the kind of the price of the first one."""
    first = (
        sa.select(sa.func.min(_ORDERS.c.id))
        .join(_INSTRUMENTS, _INSTRUMENTS.c.id == _ORDERS.c.instrument_id)
        .where(_INSTRUMENTS.c.asset_class != "synthetic", _ORDERS.c.status != "rejected")
        .group_by(_ORDERS.c.account_id)
    )
    orders = connection.execute(
        sa.select(_ORDERS.c.account_id, _ORDERS.c.instrument_id, _ORDERS.c.ref_price, _ORDERS.c.submitted_ts).where(
            _ORDERS.c.id.in_(first)
        )
    ).all()
    for account_id, instrument_id, ref_price, submitted_ts in orders:
        kind = _kind_of_order(connection, instrument_id, ref_price, submitted_ts)
        connection.execute(_ACCOUNTS.update().where(_ACCOUNTS.c.id == account_id).values(price_kind=kind))


def _kind_of_order(connection: sa.Connection, instrument_id: int, ref_price: str | None, submitted_ts: datetime) -> str:
    """What is stored of an instrument comes from one source at a time, the latest one in use. A price within the
    range of the stored bars of its days is of the kind of these bars, one outside of the other kind. Without such
    bars the source of the latest quote or series counts, and last the setting of the first start."""
    series = connection.scalar(
        sa.select(_SERIES.c.source).where(_SERIES.c.instrument_id == instrument_id, _SERIES.c.timeframe == "1d")
    )
    if series and ref_price is not None:
        low, high = connection.execute(
            sa.select(sa.func.min(_BARS.c.low), sa.func.max(_BARS.c.high)).where(
                _BARS.c.instrument_id == instrument_id,
                _BARS.c.timeframe == "1d",
                _BARS.c.ts >= submitted_ts - _DAYS_BEFORE,
                _BARS.c.ts <= submitted_ts,
            )
        ).one()
        if low is not None:
            price = float(ref_price) / _later_splits(connection, instrument_id, submitted_ts.date())
            within = low * (1 - _MARGIN) <= price <= high * (1 + _MARGIN)
            kind = _kind(series)
            return kind if within else {_REAL: _GENERATED, _GENERATED: _REAL}[kind]
    quote = connection.scalar(sa.select(_QUOTES.c.source).where(_QUOTES.c.instrument_id == instrument_id))
    if quote or series:
        return _kind(quote or series)
    started_with = connection.scalar(sa.select(_WORLDS.c.data_mode).where(_WORLDS.c.id == _LIVE_WORLD_ID))
    return _GENERATED if started_with == "synthetic" else _REAL


def _later_splits(connection: sa.Connection, instrument_id: int, day: date) -> float:
    """Stored bars are adjusted for the splits after ``day``, the price of an order is not."""
    factor = 1.0
    for ratio in connection.scalars(
        sa.select(_ACTIONS.c.value).where(
            _ACTIONS.c.instrument_id == instrument_id, _ACTIONS.c.kind == "split", _ACTIONS.c.ex_date > day
        )
    ):
        factor *= ratio if ratio > 0 else 1.0
    return factor


def _take_over_quotes(connection: sa.Connection) -> None:
    """The stored quote is the last price of a position when it is of the kind of the account."""
    rows = connection.execute(
        sa.select(
            _POSITIONS.c.account_id,
            _POSITIONS.c.instrument_id,
            _ACCOUNTS.c.price_kind,
            _INSTRUMENTS.c.asset_class,
            _QUOTES.c.source,
            _QUOTES.c.price,
        )
        .join(_ACCOUNTS, _ACCOUNTS.c.id == _POSITIONS.c.account_id)
        .join(_INSTRUMENTS, _INSTRUMENTS.c.id == _POSITIONS.c.instrument_id)
        .join(_QUOTES, _QUOTES.c.instrument_id == _POSITIONS.c.instrument_id)
    ).all()
    for account_id, instrument_id, kind, asset_class, source, price in rows:
        if asset_class != "synthetic" and _kind(source) != kind:
            continue
        connection.execute(
            _POSITIONS.update()
            .where(_POSITIONS.c.account_id == account_id, _POSITIONS.c.instrument_id == instrument_id)
            .values(last_price=format(Decimal(repr(round(price, 6))), "f"))
        )


def downgrade() -> None:
    op.drop_column("positions", "last_price")
    op.drop_column("accounts", "price_kind")
