"""What only a PostgreSQL server can show. With ``TEST_POSTGRES_URL`` the whole suite runs there (see ``conftest``)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from cryptography.fernet import Fernet
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Connection

from alembic import command
from app.api.migrations import alembic_config
from app.core.config import ConfigurationError, Settings
from app.db.base import Base
from app.db.models import AuditLog
from app.db.session import Database
from app.main import create_app
from tests.conftest import POSTGRES_URL

pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="needs a PostgreSQL server in TEST_POSTGRES_URL")


async def test_a_second_server_on_the_same_database_is_refused(tmp_path: Path, database_url: str) -> None:
    first, second = (
        create_app(
            Settings(
                _env_file=None,
                env="production",
                data_dir=tmp_path / name,  # each has its own: the lock in there tells them nothing
                database_url=database_url,
                secret_key=Fernet.generate_key().decode("ascii"),
                public_url="https://quant.example.test",
                registration_mode="closed",
                market_data_mode="synthetic",
                market_poller_enabled=False,
                scheduler_enabled=False,
            )
        )
        for name in ("first", "second")
    )
    async with first.router.lifespan_context(first):
        with pytest.raises(ConfigurationError, match="already works on the database"):
            async with second.router.lifespan_context(second):
                pytest.fail("a second server started on the same database")
    async with second.router.lifespan_context(second):
        assert second.state.context is not None


async def test_the_migrations_can_be_undone_and_repeated(db: Database) -> None:
    def migrate(connection: Connection, revision: str) -> None:
        config = alembic_config()
        config.attributes["connection"] = connection
        (command.upgrade if revision == "head" else command.downgrade)(config, revision)

    async with db.write_engine.begin() as connection:
        await connection.run_sync(migrate, "base")
        assert await connection.run_sync(lambda sync: inspect(sync).get_table_names()) == ["alembic_version"]
        await connection.run_sync(migrate, "head")
        context = await connection.run_sync(lambda sync: MigrationContext.configure(sync, opts={"compare_type": True}))
        assert await connection.run_sync(lambda _sync: compare_metadata(context, Base.metadata)) == []


async def test_a_reader_sees_one_state_and_writers_follow_each_other(db: Database) -> None:
    async def entries() -> int:
        async with db.read_session() as session:
            return int(await session.scalar(select(func.count()).select_from(AuditLog)) or 0)

    async def write(action: str) -> None:
        async with db.write_session() as session:
            before = await session.scalar(select(func.count()).select_from(AuditLog))
            await asyncio.sleep(0)
            session.add(AuditLog(action=action, meta={"before": before}))

    async with db.read_session() as session:
        count = select(func.count()).select_from(AuditLog)
        assert await session.scalar(count) == 0
        await asyncio.gather(*(write(f"test.{number}") for number in range(20)))
        assert await session.scalar(count) == 0
        assert await entries() == 20
    async with db.read_session() as session:
        seen = await session.scalars(select(AuditLog.meta))
        assert sorted(meta["before"] for meta in seen) == list(range(20))


async def test_the_null_character_is_stored_as_the_replacement_character(db: Database) -> None:
    async with db.write_session() as session:
        session.add_all([AuditLog(action="a\0b", meta={"k\0": "v\0", "path": "C:\\u0000"}), AuditLog(action="plain")])
    async with db.read_session() as session:
        entry = await session.scalar(select(AuditLog).where(AuditLog.action == "a\0b"))
    assert entry is not None and entry.action == "a\ufffdb"
    assert entry.meta == {"k\ufffd": "v\ufffd", "path": "C:\\u0000"}


async def test_the_driver_reads_the_parameters_of_the_address(database_url: str) -> None:
    db = Database(f"{database_url}?application_name=quant%20one&sslmode=prefer")
    async with db.read_session() as session:
        assert await session.scalar(text("SHOW application_name")) == "quant one"
    await db.dispose()


async def test_documents_keep_the_order_of_their_keys(db: Database) -> None:
    written = {"schema_version": 1, "name": "x", "params": {"slow": 40, "fast": 10}, "empty": {}}
    async with db.write_session() as session:
        session.add(AuditLog(action="order", meta=written))
    async with db.read_session() as session:
        stored = await session.scalar(select(AuditLog.meta).where(AuditLog.action == "order"))
    assert json.dumps(stored) == json.dumps(written)
