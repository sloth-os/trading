"""Column types shared by all models."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

from app.core.money import to_text

#: Integer primary key that autoincrements on both SQLite and PostgreSQL.
PK = BigInteger().with_variant(Integer, "sqlite")

#: A JSON document as it was written. JSONB of PostgreSQL would sort its keys: a strategy came back with its parameters
#: in another order than its author gave them.
JSONType = JSON()


class DecimalText(TypeDecorator[Decimal]):
    """An exact ``Decimal`` stored as its canonical plain string.

    Portable (SQLite has no exact numeric type) and lossless. Never use these columns in SQL arithmetic
    or ordering; do the math in Python.
    """

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, Decimal):
            value = Decimal(str(value))
        if not value.is_finite():
            raise ValueError("non-finite decimal cannot be stored")
        return to_text(value)

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetime. Naive values are rejected on write; reads are always aware UTC.

    SQLite stores the naive UTC wall time (its text format sorts chronologically); PostgreSQL uses
    ``timestamptz``.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime: every timestamp must be timezone-aware")
        aware: datetime = value.astimezone(UTC)
        return aware.replace(tzinfo=None) if dialect.name == "sqlite" else aware

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        stored: datetime = value
        return stored.replace(tzinfo=UTC) if stored.tzinfo is None else stored.astimezone(UTC)
