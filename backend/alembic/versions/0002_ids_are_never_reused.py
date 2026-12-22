"""ids are never reused

Without ``AUTOINCREMENT`` SQLite gives the id of a deleted last row to the next one. Event streams, running
jobs, rate limits and links refer to rows by id, so a new user (or job, backtest, ...) could inherit what was
still open for a deleted one. PostgreSQL sequences never go back: nothing to do there.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22 14:10:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PLAIN_ID = "\tid INTEGER NOT NULL, "
_COUNTED_ID = "\tid INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "
_ID_CONSTRAINT = re.compile(r", \n\tCONSTRAINT \w+ PRIMARY KEY \(id\)")


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        return
    for table, definition in _tables(connection):
        if _PLAIN_ID in definition and _ID_CONSTRAINT.search(definition):
            _rebuild(
                connection, table, _ID_CONSTRAINT.sub("", definition, count=1).replace(_PLAIN_ID, _COUNTED_ID, 1)
            )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        return
    for table, definition in _tables(connection):
        if _COUNTED_ID in definition:
            plain = definition.replace(_COUNTED_ID, _PLAIN_ID, 1).rstrip()
            _rebuild(connection, table, f"{plain[:-1].rstrip()}, \n\tCONSTRAINT pk_{table} PRIMARY KEY (id)\n)")


def _tables(connection: Connection) -> Iterator[tuple[str, str]]:
    rows = connection.execute(sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"))
    for name, definition in rows.all():
        yield name, definition or ""


def _rebuild(connection: Connection, table: str, definition: str) -> None:
    """Replace a table by a copy with another definition (https://sqlite.org/lang_altertable.html#otheralter)."""
    if connection.exec_driver_sql("PRAGMA foreign_keys").scalar():
        raise RuntimeError("foreign key enforcement must be off: dropping a table would delete the rows that refer to it")
    indexes = connection.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :table AND sql IS NOT NULL"),
        {"table": table},
    ).scalars()
    recreate = list(indexes)
    copy = f"_new_{table}"
    connection.exec_driver_sql(re.sub(rf'^CREATE TABLE "?{table}"?', f"CREATE TABLE {copy}", definition, count=1))
    connection.exec_driver_sql(f"INSERT INTO {copy} SELECT * FROM {table}")  # noqa: S608 (names from the schema)
    connection.exec_driver_sql(f"DROP TABLE {table}")
    connection.exec_driver_sql(f"ALTER TABLE {copy} RENAME TO {table}")
    for statement in recreate:
        connection.exec_driver_sql(statement)
