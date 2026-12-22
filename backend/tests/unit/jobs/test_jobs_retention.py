"""What is deleted after its period, and what stays."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.config import Settings
from app.db.models import AuditLog, NewsItem, Notification, User
from app.db.session import Database
from app.jobs import retention
from app.main import build_registry


async def fill(db: Database) -> None:
    now = utcnow()
    async with db.write_session() as session:
        user = User(username="alice", password_hash="x")
        session.add(user)
        await session.flush()
        for days in (1, 89, 91, 179, 181, 364, 366, 1000):
            then = now - timedelta(days=days)
            session.add(AuditLog(ts=then, action=str(days)))
            session.add(Notification(user_id=user.id, kind="read", title=str(days), created_at=then, read_at=then))
            session.add(Notification(user_id=user.id, kind="unread", title=str(days), created_at=then))
            session.add(NewsItem(uid=f"old-{days}", published_at=then, title="t", fetched_at=then))
        session.add(NewsItem(uid="still-listed", published_at=now - timedelta(days=400), title="t", fetched_at=now))


async def left(db: Database) -> dict[str, list[str]]:
    async with db.read_session() as session:
        notes = (await session.execute(select(Notification.kind, Notification.title).order_by(Notification.id))).all()
        return {
            "audit": list((await session.scalars(select(AuditLog.action).order_by(AuditLog.id))).all()),
            "read": [title for kind, title in notes if kind == "read"],
            "unread": [title for kind, title in notes if kind == "unread"],
            "news": list((await session.scalars(select(NewsItem.uid).order_by(NewsItem.id))).all()),
        }


@pytest.mark.parametrize("batch", [1, 500])
async def test_each_kind_has_its_own_period(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch, batch: int
) -> None:
    monkeypatch.setattr(retention, "_BATCH", batch)
    await fill(db)
    everything = await left(db)
    expected = {"audit_log": 2, "notifications": 4, "news_items": 6}
    assert await retention.delete_outdated(db, settings) == expected
    assert await left(db) == {
        "audit": ["1", "89", "91", "179", "181", "364"],
        "read": ["1", "89", "91", "179"],
        "unread": everything["unread"],
        "news": ["old-1", "old-89", "still-listed"],
    }
    assert await retention.delete_outdated(db, settings) == dict.fromkeys(expected, 0)


@pytest.mark.settings(retention_audit_days=0, retention_notifications_days=0, retention_news_days=0)
async def test_zero_keeps_everything(db: Database, settings: Settings) -> None:
    await fill(db)
    before = await left(db)
    await retention.delete_outdated(db, settings)
    assert await left(db) == before


def test_it_runs_at_the_start_and_once_a_day() -> None:
    task = next(task for task in build_registry(()).periodic if task.name == "system.retention")
    assert task.run_immediately and task.interval_seconds == 86_400
