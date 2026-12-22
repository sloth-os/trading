"""The Alembic migrations produce exactly the schema the models describe."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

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
            assert before.items() <= (await connection.run_sync(indexes)).items()  # later tables bring their own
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


async def test_agent_trials_come_and_go_without_touching_other_accounts(settings: Settings) -> None:
    moment = datetime(2026, 1, 2, tzinfo=UTC)

    def account(world: models.World) -> models.Account:
        cash = Decimal("1000.00")
        return models.Account(
            user_id=1, world_id=world.id, name="a", starting_cash=cash, cash=cash, net_deposits=cash, settings={}
        )

    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0004")

    database = make_database(settings)
    try:
        await upgrade_database(database, "0004")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
        async with database.write_session() as session:
            await session.execute(
                text(
                    "INSERT INTO llm_providers (user_id, name, protocol, base_url, api_key_enc, api_key_hint, default_model,"
                    " models, params, capabilities, enabled, is_default, shared, last_error, updated_at, created_at)"
                    " VALUES (1, 'mine', 'openai', 'https://llm.example/v1', '', '', 'm', '[]', '{}', '{}', 1, 1, 0, '',"
                    " '2026-12-18 00:00:00.000000', '2026-12-18 00:00:00.000000')"
                )
            )
        await upgrade_database(database)
        async with database.write_session() as session:
            provider = (await session.scalars(select(models.LLMProvider))).one()
            assert (provider.name, provider.training_until) == ("mine", None)
            worlds = [models.World(kind="replay", name=str(trial_id), trial_id=trial_id) for trial_id in (None, 1)]
            session.add_all(worlds)
            await session.flush()
            for world in worlds:
                row = account(world)
                session.add(row)
                await session.flush()
                agent = models.Agent(user_id=1, account_id=row.id, name="a")
                session.add(agent)
                await session.flush()
                run = {"trigger": "replay", "status": "done", "world_ts": moment, "started_at": moment}
                session.add(models.AgentRun(agent_id=agent.id, user_id=1, account_id=row.id, **run))

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            for table in ("worlds", "accounts", "agents", "agent_runs", "llm_providers"):
                assert (await connection.execute(text(f"SELECT count(*) FROM {table}"))).scalar() == 1, table
            assert (await connection.execute(text("PRAGMA foreign_key_check"))).all() == []
    finally:
        await database.dispose()


async def test_known_browsers_come_and_go_without_touching_users_and_sessions(settings: Settings) -> None:
    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0005")

    session_columns = "id, user_id, token_hash, csrf_token"
    database = make_database(settings)
    try:
        await upgrade_database(database, "0005")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            await session.execute(
                text(
                    "INSERT INTO auth_sessions (user_id, token_hash, csrf_token, expires_at, absolute_expires_at,"
                    " last_seen_at, ip, user_agent, created_at) VALUES (1, 'hash', 'csrf', :ts, :ts, :ts, '', '', :ts)"
                ),
                {"ts": "2026-12-18 00:00:00.000000"},
            )
        await upgrade_database(database)
        async with database.write_session() as session:
            user = (await session.scalars(select(models.User))).one()
            assert (user.username, user.lock_rounds, user.failed_since_login) == ("first", 0, 0)
            assert (await session.scalars(select(models.AuthSession.browser_id))).all() == [None]
            session.add(models.KnownBrowser(user_id=1, token_hash="browser"))

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            rows = await connection.execute(text(f"SELECT {session_columns} FROM auth_sessions"))
            assert [tuple(row) for row in rows] == [(1, 1, "hash", "csrf")]
            assert (await connection.execute(text("SELECT username FROM users"))).scalars().all() == ["first"]
        assert await upgrade_database(database) is True
    finally:
        await database.dispose()


async def test_stored_reports_are_counted_as_tries_in_the_order_they_were_finished(settings: Settings) -> None:
    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0006")

    day = "2026-12-{:02d} 00:00:00.000000"
    valid, invalid = {"params": {"fast": 5}, "error": None}, {"params": {"fast": 0}, "error": "a window of zero bars"}
    database = make_database(settings)
    try:
        await upgrade_database(database, "0006")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            await session.execute(
                text(
                    "INSERT INTO strategies (user_id, name, description, spec, version, visibility, tags, archived,"
                    " updated_at, created_at) VALUES (1, 'mine', '', '{}', 1, 'private', '[]', 0, :ts, :ts)"
                ),
                {"ts": day.format(1)},
            )
            for strategy_id, status, finished in ((1, "done", 5), (1, "failed", 6), (None, "done", 7), (1, "done", 9)):
                await session.execute(
                    text(
                        "INSERT INTO backtests (user_id, strategy_id, name, spec, config, status, progress, metrics,"
                        " error, created_at, finished_at)"
                        " VALUES (1, :strategy, '', '{}', '{}', :status, 1, '{}', '', :created, :finished)"
                    ),
                    {
                        "strategy": strategy_id,
                        "status": status,
                        "created": day.format(2),
                        "finished": day.format(finished),
                    },
                )
            for summary, finished in (({}, 8), ({"walk_forward": {"windows": 3}}, 10)):
                await session.execute(
                    text(
                        "INSERT INTO optimizations (user_id, strategy_id, name, spec, config, status, progress, summary,"
                        " trials, error, created_at, finished_at)"
                        " VALUES (1, 1, '', '{}', '{}', 'done', 1, :summary, :trials, '', :created, :finished)"
                    ),
                    {
                        "summary": json.dumps(summary),
                        "trials": json.dumps([valid, invalid, valid]),
                        "created": day.format(2),
                        "finished": day.format(finished),
                    },
                )
        await upgrade_database(database)
        async with database.read_session() as session:
            assert await session.scalar(select(models.Strategy.tries)) == 10
            backtests = await session.scalars(select(models.Backtest.earlier_tries).order_by(models.Backtest.id))
            assert backtests.all() == [0, None, None, 3]
            searches = await session.execute(
                select(models.Optimization.earlier_tries, models.Optimization.own_tries).order_by(
                    models.Optimization.id
                )
            )
            assert [tuple(row) for row in searches] == [(1, 2), (4, 6)]

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            assert (await connection.execute(text("SELECT name FROM strategies"))).scalars().all() == ["mine"]
            assert (await connection.execute(text("SELECT count(*) FROM backtests"))).scalar_one() == 4
            assert (await connection.execute(text("SELECT count(*) FROM optimizations"))).scalar_one() == 2
        assert await upgrade_database(database) is True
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
