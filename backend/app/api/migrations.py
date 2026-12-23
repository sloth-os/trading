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
from sqlalchemy import NullPool, inspect
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection

from alembic import command
from app.core.config import ConfigurationError, Settings
from app.db.base import Base
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database, make_engine

__all__ = [
    "UnusableDatabase",
    "alembic_config",
    "current_revision",
    "head_revision",
    "open_existing_database",
    "upgrade_database",
]

_BACKEND_DIR = Path(__file__).resolve().parents[2]


class UnusableDatabase(Exception):
    """A command line tool cannot work on the configured database; the message says why."""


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


def _require_file(settings: Settings) -> None:
    """Opening a SQLite file that does not exist would create it."""
    path = make_url(settings.resolved_database_url).database
    if settings.is_sqlite and not Path(path or "").is_file():
        raise UnusableDatabase(f"no database at {path}: check SQ_DATA_DIR")


async def open_existing_database(settings: Settings) -> Database:
    """The server's database for a command line tool, which neither creates nor migrates it."""
    try:
        _require_file(settings)
        db = Database(settings.resolved_database_url)
    except ConfigurationError as exc:
        raise UnusableDatabase(str(exc)) from None
    try:
        if await current_revision(db) != head_revision():
            raise UnusableDatabase(
                "the database belongs to another version: start this version of the server once first"
            )
    except DatabaseUnavailable as exc:
        await db.dispose()
        raise UnusableDatabase(str(exc)) from None
    except BaseException:
        await db.dispose()
        raise
    return db


async def _refuse_foreign(db: Database, revision: str | None) -> None:
    """Never migrate what is not ours: the first statement that fails would not say what is wrong."""
    if revision is not None:
        if revision not in {
            script.revision for script in ScriptDirectory.from_config(alembic_config()).walk_revisions()
        }:
            raise ConfigurationError(
                f"the database is at the schema revision {revision!r}, which this version does not know: it belongs to a "
                "newer version of the server or to another application"
            )
        return
    async with db.read_engine.connect() as connection:
        present = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
    if foreign := sorted(present & Base.metadata.tables.keys()):
        raise ConfigurationError(
            f"the database already holds tables of another application ({', '.join(foreign[:5])}): the server needs a "
            "database of its own"
        )


async def upgrade_database(db: Database, revision: str = "head") -> bool:
    """Bring the schema to ``revision``. Returns whether anything had to be done."""
    current = await current_revision(db)
    if revision == "head" and current == head_revision():
        return False
    await _refuse_foreign(db, current)
    config = alembic_config()

    def upgrade(connection: Connection) -> None:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)

    # On PostgreSQL a connection of its own: a migration may take longer than any statement of the application.
    engine = db.write_engine if db.is_sqlite else make_engine(db.url, poolclass=NullPool, hide_parameters=True)
    try:
        async with engine.connect() as connection, _without_foreign_keys(db, connection):
            await connection.run_sync(upgrade)
            await connection.commit()
    except ProgrammingError as exc:
        if getattr(exc.orig, "sqlstate", None) == "42501":
            raise ConfigurationError(
                f"the database user may not create tables ({str(exc.orig).rpartition(': ')[2]}): make it the owner of "
                "the database"
            ) from None
        raise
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
