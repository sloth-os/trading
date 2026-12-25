"""The Alembic migrations produce exactly the schema the models describe."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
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
from app.core.config import ConfigurationError, Settings
from app.db.base import Base
from app.db.session import Database, make_database
from app.main import create_app
from tests.conftest import ADMIN_NAME, POSTGRES_URL

#: These tests write rows as earlier revisions stored them, in the language of SQLite. A PostgreSQL database holds no such
#: rows: it is created with all revisions up to 0011 at once, and only later ones will find data there.
_sqlite_only = pytest.mark.skipif(bool(POSTGRES_URL), reason="rows of earlier revisions exist on SQLite only")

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


@pytest.mark.parametrize("state", ["newer", "foreign"])
async def test_a_database_that_is_not_ours_is_refused_and_left_alone(settings: Settings, state: str) -> None:
    db = make_database(settings)
    if state == "newer":
        await upgrade_database(db)
        async with db.write_session() as session:
            await session.execute(text("UPDATE alembic_version SET version_num = '9999_later'"))
        reason = "'9999_later', which this version does not know"
    else:
        async with db.write_engine.begin() as connection:
            for table in await connection.run_sync(lambda sync: inspect(sync).get_table_names()):  # on PostgreSQL
                await connection.execute(text(f"DROP TABLE {table} CASCADE"))
            await connection.execute(text("CREATE TABLE users (email VARCHAR(20))"))
            await connection.execute(text("INSERT INTO users VALUES ('somebody@else')"))
        reason = r"tables of another application \(users\)"
    await db.dispose()

    application = create_app(settings)
    with pytest.raises(ConfigurationError, match=reason):
        async with application.router.lifespan_context(application):
            pytest.fail("the server started")
    db = make_database(settings)
    async with db.read_engine.connect() as connection:
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
        if state == "foreign":
            assert tables == ["users"]
            assert await connection.scalar(text("SELECT email FROM users")) == "somebody@else"
    await db.dispose()


@_sqlite_only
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


@_sqlite_only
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


@_sqlite_only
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


@_sqlite_only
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


@_sqlite_only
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


@_sqlite_only
async def test_accounts_learn_the_kind_of_their_prices_from_their_first_order(settings: Settings) -> None:
    """The stored prices are those of the latest mode. The price of the first order tells whether the account was
    opened at the same kind."""

    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0007")

    day = "2026-12-{:02d} 00:00:00.000000"
    #: account id: (symbol id, price of the first order, its status, day), expected kind, expected last price
    cases = {
        1: ((1, "270.50", "filled", 8), "real", None),  # generated bars around 80 are stored now
        2: ((1, "79.10", "filled", 8), "generated", "81.5"),
        3: ((2, "100.00", "filled", 8), "real", "26"),  # before a split of four for one
        4: ((2, "61.00", "filled", 8), "generated", None),
        5: ((3, "5.00", "new", 8), "generated", "5.1"),  # no bars: the source of the quote
        6: ((4, "5.00", "new", 8), "real", None),  # nothing known: the setting of the first start
        7: ((1, "270.50", "rejected", 8), None, None),
        8: ((5, "50.00", "filled", 8), None, "51"),  # generated instruments cost the same in every mode
    }
    instruments = {1: "AAPL", 2: "NVDA", 3: "HOOD", 4: "XYZ", 5: "SYN-ALFA"}
    database = make_database(settings)
    try:
        await upgrade_database(database, "0007")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            await session.execute(
                text(
                    "INSERT INTO worlds (id, kind, name, data_mode, calendar, timeframe, status, phase, speed, seed,"
                    " settings, updated_at, created_at) VALUES (1, 'live', 'Live market', 'market', 'XNYS', '1d',"
                    " 'running', 'idle', 1, 0, '{}', :ts, :ts)"
                ),
                {"ts": day.format(1)},
            )
            for key, symbol in instruments.items():
                await session.execute(
                    text(
                        "INSERT INTO instruments (id, symbol, name, exchange, asset_class, currency, timezone, calendar,"
                        " tradable, shortable, fractionable, provider_symbols, meta, updated_at, created_at) VALUES"
                        " (:id, :symbol, '', '', :kind, 'USD', 'America/New_York', 'XNYS', 1, 1, 1, '{}', '{}', :ts, :ts)"
                    ),
                    {
                        "id": key,
                        "symbol": symbol,
                        "kind": "synthetic" if symbol.startswith("SYN-") else "equity",
                        "ts": day.format(1),
                    },
                )
            for key, source, low, high in ((1, "synthetic", 78, 82), (2, "nasdaq", 24, 27)):
                await session.execute(
                    text("INSERT INTO bar_series (instrument_id, timeframe, source) VALUES (:id, '1d', :source)"),
                    {"id": key, "source": source},
                )
                await session.execute(
                    text(
                        "INSERT INTO bars (instrument_id, timeframe, ts, open, high, low, close, volume)"
                        " VALUES (:id, '1d', :ts, :low, :high, :low, :high, 1)"
                    ),
                    {"id": key, "ts": day.format(7), "low": low, "high": high},
                )
            await session.execute(
                text(
                    "INSERT INTO corporate_actions (instrument_id, ex_date, kind, value, source)"
                    " VALUES (2, '2026-12-10', 'split', 4.0, 'nasdaq')"
                )
            )
            quotes = ((1, "synthetic", 81.5), (2, "nasdaq", 26.0), (3, "synthetic", 5.1), (5, "synthetic", 51.0))
            for key, source, price in quotes:
                await session.execute(
                    text(
                        "INSERT INTO quote_snapshots (instrument_id, ts, price, market_state, source, fetched_at)"
                        " VALUES (:id, :ts, :price, 'closed', :source, :ts)"
                    ),
                    {"id": key, "ts": day.format(11), "price": price, "source": source},
                )
            for account_id, ((instrument_id, price, status, submitted), _, _) in cases.items():
                values = {"account": account_id, "instrument": instrument_id, "symbol": instruments[instrument_id]}
                await session.execute(
                    text(
                        "INSERT INTO accounts (id, user_id, world_id, name, kind, currency, starting_cash, cash,"
                        " realized_pnl, fees_paid, dividends, financing, net_deposits, settings, status, is_public,"
                        " reset_count, blown_up_count, version, updated_at, created_at) VALUES (:account, 1, 1, 'a',"
                        " 'cash', 'USD', '1000', '1000', '0', '0', '0', '0', '1000', '{}', 'active', 0, 0, 0, 0, :ts, :ts)"
                    ),
                    {"account": account_id, "ts": day.format(1)},
                )
                # The next order went out at a price of the other kind, after a restart in the other mode.
                for order_price, order_status, order_day in ((price, status, submitted), ("9999.00", status, 9)):
                    await session.execute(
                        text(
                            "INSERT INTO orders (account_id, user_id, instrument_id, symbol, side, type, qty, tif, status,"
                            " filled_qty, filled_notional, ref_price, triggered, reduce_only, reject_reason, source,"
                            " source_ref, note, meta, submitted_ts, created_at, updated_at) VALUES (:account, 1,"
                            " :instrument, :symbol, 'buy', 'market', '1', 'day', :status, '0', '0', :price, 0, 0, '',"
                            " 'user', '', '', '{}', :ts, :ts, :ts)"
                        ),
                        {**values, "status": order_status, "price": order_price, "ts": day.format(order_day)},
                    )
                await session.execute(
                    text(
                        "INSERT INTO positions (account_id, instrument_id, symbol, qty, cost_basis, realized_pnl,"
                        " opened_ts, updated_at) VALUES (:account, :instrument, :symbol, '1', '10', '0', :ts, :ts)"
                    ),
                    {**values, "ts": day.format(8)},
                )
        await upgrade_database(database)
        async with database.read_session() as session:
            kinds = await session.execute(select(models.Account.id, models.Account.price_kind))
            assert dict(kinds.all()) == {key: kind for key, (_, kind, _) in cases.items()}
            prices = await session.execute(select(models.Position.account_id, models.Position.last_price))
            assert dict(prices.all()) == {
                key: None if price is None else Decimal(price) for key, (_, _, price) in cases.items()
            }

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            for table, count in (("accounts", 8), ("positions", 8), ("orders", 16)):
                assert (await connection.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == count, table
            assert (await connection.execute(text("PRAGMA foreign_key_check"))).all() == []
        assert await upgrade_database(database) is True
    finally:
        await database.dispose()


@_sqlite_only
async def test_walk_forward_reports_move_into_their_own_column_and_back(settings: Settings) -> None:
    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0008")

    report = {"windows": [{"params": {"fast": 5}}], "metrics": {"sharpe": 1.5}}
    plain, analysis = {"grid_size": 4}, {"grid_size": 4, "walk_forward": {"windows": 1}}
    stored = [plain, {**analysis, "walk_forward_report": report}, {}]
    ts = "2026-12-18 00:00:00.000000"
    database = make_database(settings)
    try:
        await upgrade_database(database, "0008")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            await session.execute(
                text(
                    "INSERT INTO invites (code_hash, note, created_by, max_uses, uses, created_at)"
                    " VALUES ('hash', 'kept', 1, 1, 1, :ts)"
                ),
                {"ts": ts},
            )
            for summary in stored:
                await session.execute(
                    text(
                        "INSERT INTO optimizations (user_id, name, spec, config, status, progress, summary, trials,"
                        " error, created_at) VALUES (1, '', '{}', '{}', 'done', 1, :summary, '[]', '', :ts)"
                    ),
                    {"summary": json.dumps(summary), "ts": ts},
                )
        await upgrade_database(database)
        async with database.write_session() as session:
            rows = await session.execute(
                select(models.Optimization.summary, models.Optimization.walk_forward).order_by(models.Optimization.id)
            )
            assert [tuple(row) for row in rows] == [(plain, None), (analysis, report), ({}, None)]
            invite = (await session.scalars(select(models.Invite))).one()
            assert (invite.note, invite.max_uses, invite.uses) == ("kept", 1, 1)
            session.add(models.InviteUse(invite_id=invite.id, user_id=1))

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            texts = (await connection.execute(text("SELECT summary FROM optimizations ORDER BY id"))).scalars().all()
            assert [json.loads(item) for item in texts] == stored
            assert (await connection.execute(text("SELECT note FROM invites"))).scalars().all() == ["kept"]
        assert await upgrade_database(database) is True
    finally:
        await database.dispose()


@_sqlite_only
async def test_trials_learn_their_kind_of_prices_as_far_as_it_is_known(settings: Settings) -> None:
    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0009")

    ts = "2026-12-18 00:00:00.000000"
    database = make_database(settings)
    try:
        await upgrade_database(database, "0009")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            for market in ("history", "generated"):
                await session.execute(
                    text(
                        "INSERT INTO agent_trials (user_id, status, error, current_repetition, current_session,"
                        " agent_name, instructions, provider_name, protocol, model, config, account_kind,"
                        " account_settings, starting_cash, market, calendar, start_ts, end_ts, sessions, decide_every,"
                        " comparison_key, repetitions, usage, created_at) VALUES (1, 'done', '', 1, 2, 'a', '', '', '',"
                        " '', '{}', 'cash', '{}', '1000', :market, 'XNYS', :ts, :ts, 2, 1, 'key', 2, '{}', :ts)"
                    ),
                    {"market": market, "ts": ts},
                )
        await upgrade_database(database)
        async with database.read_session() as session:
            rows = await session.execute(select(models.AgentTrial.market, models.AgentTrial.price_kind))
            assert dict(rows.all()) == {"history": None, "generated": "generated"}

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            assert (await connection.execute(text("SELECT count(*) FROM agent_trials"))).scalar_one() == 2
        assert await upgrade_database(database) is True
    finally:
        await database.dispose()


@_sqlite_only
async def test_bots_count_as_started_when_they_were_created(settings: Settings) -> None:
    def undo(connection: Connection) -> None:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0010")

    ts = "2026-12-18 00:00:00.000000"
    database = make_database(settings)
    try:
        await upgrade_database(database, "0010")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            for statement in (
                "INSERT INTO worlds (kind, name, calendar, timeframe, data_mode, seed, status, phase, speed, settings, updated_at,"
                " created_at) VALUES ('live', 'Live', 'XNYS', '1d', 'synthetic', 1, 'running', 'idle', 0, '{}', :ts, :ts)",
                "INSERT INTO accounts (user_id, world_id, name, kind, currency, starting_cash, cash, realized_pnl,"
                " fees_paid, dividends, financing, net_deposits, settings, status, is_public, reset_count,"
                " blown_up_count, version, updated_at, created_at) VALUES (1, 1, 'a', 'cash', 'USD', '1', '1', '0',"
                " '0', '0', '0', '1', '{}', 'active', 0, 0, 0, 0, :ts, :ts)",
                "INSERT INTO deployments (user_id, spec, account_id, name, symbols, params, status, state,"
                " consecutive_failures, error, updated_at, created_at) VALUES (1, '{}', 1, 'Bot', '[]', '{}',"
                " 'active', '{}', 0, '', :ts, :ts)",
            ):
                await session.execute(text(statement), {"ts": ts})
        await upgrade_database(database)
        async with database.read_session() as session:
            bot = (await session.scalars(select(models.Deployment))).one()
            assert bot.active_since == datetime(2026, 12, 18, tzinfo=UTC)

        engine = create_async_engine(database.url, poolclass=NullPool)
        async with engine.connect() as connection:
            await connection.run_sync(undo)
            await connection.commit()
        await engine.dispose()
        async with database.read_engine.connect() as connection:
            assert (await connection.execute(text("SELECT name FROM deployments"))).scalars().all() == ["Bot"]
        assert await upgrade_database(database) is True
    finally:
        await database.dispose()


@_sqlite_only
async def test_accounts_that_were_on_the_leaderboard_have_begun_a_record(settings: Settings) -> None:
    """Records are counted since revision 0012. An account can have been put there and taken off again before."""
    since = "2026-12-18T00:00:00+00:00"
    earlier = {
        "opened in public": (True, {}),
        "put there later": (True, {"public_since": since}),
        "taken off": (False, {"public_since": since}),
        "counted": (True, {"public_since": since, "public_records": 4}),
        "private": (False, {"slippage_bps": "2"}),
    }
    database = make_database(settings)
    try:
        await upgrade_database(database, "0012")
        async with database.write_session() as session:
            await session.execute(_INSERT_USER_AT_0001, {"username": "first"})
            session.add(models.World(kind="live", name="Live", calendar="XNYS", timeframe="1d", data_mode="live"))
            await session.flush()
            for name, (is_public, document) in earlier.items():
                account = models.Account(user_id=1, world_id=1, name=name, is_public=is_public, settings=document)
                account.starting_cash = account.cash = account.net_deposits = Decimal(1000)
                session.add(account)
        await upgrade_database(database)
        async with database.read_session() as session:
            rows = await session.scalars(select(models.Account).order_by(models.Account.id))
            counted = {row.name: row.settings.get("public_records") for row in rows}
            assert counted == {
                "opened in public": 1,
                "put there later": 1,
                "taken off": 1,
                "counted": 4,
                "private": None,
            }
    finally:
        await database.dispose()


async def test_upgrade_is_idempotent(settings: Settings) -> None:
    database = make_database(settings)
    try:
        if not POSTGRES_URL:  # a test gets a copy of a migrated database there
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
