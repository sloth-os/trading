"""Deleting what is no longer needed: old audit entries, read notifications, stored headlines."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Final

from sqlalchemy import delete, select

from app.core.clock import utcnow
from app.core.config import Settings
from app.db.models import AuditLog, NewsItem, Notification
from app.db.session import Database

__all__ = ["delete_outdated"]

log = logging.getLogger(__name__)

#: Rows of one transaction. SQLite has one writer at a time: between two batches others get their turn.
_BATCH: Final = 500


async def delete_outdated(db: Database, settings: Settings) -> dict[str, int]:
    """Delete everything past its period (0 days = kept). Returns the number of deleted rows per table."""
    rules: Sequence[tuple[type[Any], Any, int]] = (
        (AuditLog, AuditLog.ts, settings.retention_audit_days),
        (Notification, Notification.read_at, settings.retention_notifications_days),
        # By the time a source last listed it: a headline that is still listed would come back at once.
        (NewsItem, NewsItem.fetched_at, settings.retention_news_days),
    )
    deleted: dict[str, int] = {}
    for model, moment, days in rules:
        count = 0
        while days > 0:
            async with db.write_session() as session:
                ids = (
                    await session.scalars(
                        select(model.id)
                        .where(moment < utcnow() - timedelta(days=days))
                        .order_by(model.id)
                        .limit(_BATCH)
                    )
                ).all()
                if ids:
                    await session.execute(delete(model).where(model.id.in_(ids)))
            count += len(ids)
            if len(ids) < _BATCH:
                break
            await asyncio.sleep(0.05)
        deleted[model.__tablename__] = count
    if any(deleted.values()):
        log.info("deleted after their retention period: %s", ", ".join(f"{n} {table}" for table, n in deleted.items()))
    return deleted
