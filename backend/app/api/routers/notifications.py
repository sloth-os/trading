"""In-app notifications."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import Context, CurrentUser, Pagination, id_page, require_scope
from app.api.schemas.common import Page
from app.db.models import User
from app.identity.schemas import NotificationOut, NotificationsRead, NotificationsReadResult

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=Page[NotificationOut])
async def list_notifications(
    user: Annotated[User, require_scope("read")],
    ctx: Context,
    page: Pagination,
    unread: Annotated[bool, Query(description="Only notifications that were not read yet.")] = False,
) -> Page[NotificationOut]:
    """The caller's notifications, newest first."""
    rows, next_id = await ctx.identity.list_notifications(
        user.id, limit=page.limit, before_id=page.before_id, unread_only=unread
    )
    return id_page([NotificationOut.model_validate(row) for row in rows], next_id)


@router.post("/read", response_model=NotificationsReadResult)
async def mark_notifications_read(body: NotificationsRead, user: CurrentUser, ctx: Context) -> NotificationsReadResult:
    """Mark the given notifications, or all of them, as read."""
    updated = await ctx.identity.mark_notifications_read(user.id, body.ids)
    return NotificationsReadResult(updated=updated, unread=await ctx.identity.unread_notifications(user.id))
