"""Programmatic schema migrations (Alembic), run at start-up.

The migration scripts live in ``backend/alembic``. :func:`upgrade_database` runs them on the application's
own write connection, so no second engine (and no second SQLite writer) is involved.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection

from alembic import command
from app.db.session import Database

__all__ = ["alembic_config", "current_revision", "head_revision", "upgrade_database"]

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def alembic_config() -> Config:
    """The Alembic configuration, independent of the working directory."""
    script_location = _BACKEND_DIR / "alembic"
    if not script_location.is_dir():
        raise RuntimeError(f"migration scripts not found at {script_location}")
    config = Config()
    config.set_main_option("script_location", str(script_location))
    return config


def head_revision() -> str | None:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


async def current_revision(db: Database) -> str | None:
    """The revision the database is at, ``None`` for a database without migrations."""

    def read(connection: Connection) -> str | None:
        return MigrationContext.configure(connection).get_current_revision()

    async with db.read_engine.connect() as connection:
        return await connection.run_sync(read)


async def upgrade_database(db: Database, revision: str = "head") -> bool:
    """Bring the schema to ``revision``. Returns whether anything had to be done."""
    if revision == "head" and await current_revision(db) == head_revision():
        return False
    config = alembic_config()

    def upgrade(connection: Connection) -> None:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)

    async with db.write_engine.connect() as connection:
        async with _without_foreign_keys(db, connection):
            await connection.run_sync(upgrade)
            await connection.commit()
    return True


@contextlib.asynccontextmanager
async def _without_foreign_keys(db: Database, connection: AsyncConnection) -> AsyncIterator[None]:
    """Suspend SQLite's foreign key enforcement: a migration may replace a table, and dropping the old copy
    would delete every row that refers to it. The switch only works outside a transaction, so it goes to the
    driver before SQLAlchemy begins one."""
    if not db.is_sqlite:
        yield
        return
    raw = await connection.get_raw_connection()
    driver = raw.driver_connection
    assert driver is not None
    await driver.execute("PRAGMA foreign_keys=OFF")
    try:
        yield
    finally:
        await connection.rollback()
        await driver.execute("PRAGMA foreign_keys=ON")
