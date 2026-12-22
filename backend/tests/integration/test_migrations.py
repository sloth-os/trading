"""The Alembic migrations produce exactly the schema the models describe."""

from __future__ import annotations

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi import FastAPI
from sqlalchemy import NullPool, inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import app.db.models as models
from alembic import command
from app.api.migrations import alembic_config, current_revision, head_revision, upgrade_database
from app.api.state import AppContext
from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database, make_database
from app.main import create_app
from tests.conftest import ADMIN_NAME

_INSERT_USER_AT_0001 = text(
    "INSERT INTO users (username, display_name, password_hash, role, status, locale, settings, failed_logins,"
    " updated_at, created_at) VALUES (:username, '', 'x', 'user', 'active', 'en', '{}', 0,"
    " '2026-12-18 00:00:00.000000', '2026-12-18 00:00:00.000000')"
)


async def test_migrated_database_matches_the_models(db: Database) -> None:
    def differences(connection: Connection) -> list[object]:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        return list(compare_metadata(context, Base.metadata))

    def tables(connection: Connection) -> set[str]:
        return set(inspect(connection).get_table_names())

    async with db.read_engine.connect() as connection:
        diff = await connection.run_sync(differences)
        existing = await connection.run_sync(tables)

    assert diff == []
    assert existing == set(Base.metadata.tables) | {"alembic_version"}


async def test_ids_are_never_reused_and_existing_rows_survive_the_change(settings: Settings) -> None:
    def table_definitions(connection: Connection) -> dict[str, str]:
        rows = connection.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
        return {name: sql for name, sql in rows if name in Base.metadata.tables}

    def indexes(connection: Connection) -> dict[str, str]:
        rows = connection.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"))
        return {name: sql for name, sql in rows}

    database = make_database(settings)
    try:
        await upgrade_database(database, "0001")
        async with database.write_session() as session:
            for name in ("first", "last"):  # not through the model, which has columns of later revisions
                await session.execute(_INSERT_USER_AT_0001, {"username": name})
            session.add(models.ChatThread(user_id=1, title="Kept", context={}))
        async with database.read_engine.connect() as connection:
            before = await connection.run_sync(indexes)
        assert await upgrade_database(database) is True

        async with database.read_engine.connect() as connection:
            definitions = await connection.run_sync(table_definitions)
            assert await connection.run_sync(indexes) == before
            assert (await connection.execute(text("PRAGMA foreign_key_check"))).all() == []
        for name, table in Base.metadata.tables.items():
            expected = [column.name for column in table.primary_key] == ["id"]
            assert ("AUTOINCREMENT" in definitions[name]) is expected, name

        async with database.write_session() as session:
            assert (await session.scalars(select(models.ChatThread.title))).all() == ["Kept"]
            users = (await session.scalars(select(models.User))).all()
            assert [(user.must_change_password, user.temporary_password_expires_at) for user in users] == [
                (False, None),
                (False, None),
            ]
            last = await session.get(models.User, 2)
            await session.delete(last)
            await session.flush()
            newcomer = models.User(username="newcomer", password_hash="x")
            session.add(newcomer)
            await session.flush()
            assert newcomer.id == 3
        async with database.write_session() as session:  # foreign keys are enforced again
            await session.delete(await session.get(models.User, 1))
        async with database.read_session() as session:
            assert (await session.scalars(select(models.ChatThread))).all() == []
    finally:
        await database.dispose()


async def test_the_id_change_can_be_undone(settings: Settings) -> None:
    database = make_database(settings)
    try:
        await upgrade_database(database, "0001")
        async with database.read_engine.connect() as connection:
            before = dict((await connection.execute(text("SELECT name, sql FROM sqlite_master"))).all())  # type: ignore[arg-type]
        await upgrade_database(database)
        config = alembic_config()

        def undo(connection: Connection) -> None:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            config.attributes["connection"] = connection
            command.downgrade(config, "0001")

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        assert await current_revision(database) == "0001"
        async with database.read_engine.connect() as connection:
            after = dict((await connection.execute(text("SELECT name, sql FROM sqlite_master"))).all())  # type: ignore[arg-type]
        assert set(before) == set(after) - {"sqlite_sequence"}
        assert not any("AUTOINCREMENT" in (sql or "") for sql in after.values())
    finally:
        await database.dispose()


async def test_upgrade_is_idempotent(settings: Settings) -> None:
    database = make_database(settings)
    try:
        assert await current_revision(database) is None
        assert await upgrade_database(database) is True
        assert await current_revision(database) == head_revision() is not None
        assert await upgrade_database(database) is False
    finally:
        await database.dispose()


async def test_startup_prepares_the_database_and_restarts_cleanly(
    settings: Settings, app: FastAPI, context: AppContext
) -> None:
    async with context.db.read_session() as session:
        world = await session.get(models.World, models.LIVE_WORLD_ID)
        admins = (await session.scalars(select(models.User).where(models.User.role == "admin"))).all()
    assert world is not None and (world.kind, world.data_mode, world.owner_user_id) == ("live", "synthetic", None)
    assert [admin.username for admin in admins] == [ADMIN_NAME]
    assert (settings.data_dir / "secret.key").exists()
    assert context.jobs.started and not context.scheduler.running  # the scheduler is off in tests

    # A second application on the same data directory starts without duplicating anything.
    again = create_app(settings)
    async with again.router.lifespan_context(again):
        second: AppContext = again.state.context
        async with second.db.read_session() as session:
            assert len((await session.scalars(select(models.World))).all()) == 1
            assert len((await session.scalars(select(models.User))).all()) == 1
    assert again.state.context is None
