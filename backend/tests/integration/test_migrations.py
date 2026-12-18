"""The Alembic migrations produce exactly the schema the models describe."""

from __future__ import annotations

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi import FastAPI
from sqlalchemy import inspect, select
from sqlalchemy.engine import Connection

import app.db.models as models
from app.api.migrations import current_revision, head_revision, upgrade_database
from app.api.state import AppContext
from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database, make_database
from app.main import create_app
from tests.conftest import ADMIN_NAME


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
