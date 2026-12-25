"""Copilot chat: threads and the streamed assistant turn."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from starlette.responses import StreamingResponse

from app.ai.copilot import ChatService, ChatTurn, ThreadCreate, ThreadDetail, ThreadUpdate, visible_text
from app.api.deps import Context, Pagination, id_page, rate_limit_user, require_scope
from app.api.routers.llm import ai_service
from app.api.routers.stream import format_event
from app.api.schemas.ai import (
    ChatMessageIn,
    ChatMessageOut,
    ThreadDetailOut,
    ThreadIn,
    ThreadOut,
    ThreadPatch,
)
from app.api.schemas.common import Page
from app.core.events import Event
from app.db.models import ChatMessage, ChatThread, User

__all__ = ["router"]

log = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])

Chat = Annotated[ChatService, ai_service("chat")]

_STREAM_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
_MAX_RESULT_CHARS = 4000


def _thread_fields(row: ChatThread) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "context": ChatService.selection(row),
        "trade_permission": ChatService.trade_permission(row).value,
        "provider_id": row.provider_id,
        "model": row.model,
        "archived": row.archived,
        "compacted": row.summary_upto_seq > 0,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _message(row: ChatMessage) -> ChatMessageOut:
    parts: list[dict[str, Any]] = []
    for raw in row.parts:
        if not isinstance(raw, dict):
            continue
        part = dict(raw)
        content = part.get("content")
        if part.get("type") == "tool_result" and isinstance(content, str) and len(content) > _MAX_RESULT_CHARS:
            part["content"] = content[:_MAX_RESULT_CHARS] + "…"
            part["shortened"] = True
        parts.append(part)
    return ChatMessageOut(
        id=row.id,
        seq=row.seq,
        role=row.role,
        text=visible_text(row.parts),
        parts=parts,
        stop_reason=row.stop_reason,
        usage=row.usage,
        error=row.error,
        created_at=row.created_at,
    )


def _detail(detail: ThreadDetail) -> ThreadDetailOut:
    thread = detail.thread
    return ThreadDetailOut(
        **_thread_fields(thread),
        summary=thread.summary,
        summary_upto_seq=thread.summary_upto_seq,
        messages=[_message(row) for row in detail.messages],
    )


@router.get("/threads", response_model=Page[ThreadOut])
async def list_chat_threads(
    user: Annotated[User, require_scope("read")],
    chat: Chat,
    page: Pagination,
    archived: Annotated[bool, Query(description="List archived threads instead of the current ones.")] = False,
) -> Page[ThreadOut]:
    """The caller's copilot threads, newest first."""
    rows, next_id = await chat.list_threads(user.id, archived=archived, limit=page.limit, before_id=page.before_id)
    return id_page([ThreadOut(**_thread_fields(row)) for row in rows], next_id)


@router.post(
    "/threads",
    response_model=ThreadOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_chat_thread(body: ThreadIn, user: Annotated[User, require_scope("ai")], chat: Chat) -> ThreadOut:
    """Start a thread. Its system prompt and tool list are fixed from here on; the selection and the
    trade permission can be changed later."""
    row = await chat.create_thread(
        user.id,
        ThreadCreate(
            title=body.title,
            context=body.context,
            provider_id=body.provider_id,
            model=body.model or "",
            trade_permission=body.trade_permission,
        ),
    )
    return ThreadOut(**_thread_fields(row))


@router.get("/threads/{thread_id}", response_model=ThreadDetailOut)
async def get_chat_thread(thread_id: int, user: Annotated[User, require_scope("read")], chat: Chat) -> ThreadDetailOut:
    """A thread with all its messages in order."""
    return _detail(await chat.get_thread(user.id, thread_id))


@router.patch("/threads/{thread_id}", response_model=ThreadOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_chat_thread(
    thread_id: int, body: ThreadPatch, user: Annotated[User, require_scope("ai")], chat: Chat
) -> ThreadOut:
    """Rename or archive a thread, change what it looks at, its provider or its trade permission."""
    row = await chat.update_thread(
        user.id,
        thread_id,
        ThreadUpdate(
            title=body.title,
            archived=body.archived,
            context=body.context,
            trade_permission=body.trade_permission,
            provider_id=body.provider_id,
            model=body.model,
            default_provider=body.default_provider,
        ),
    )
    return ThreadOut(**_thread_fields(row))


@router.delete(
    "/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_chat_thread(thread_id: int, user: Annotated[User, require_scope("ai")], chat: Chat) -> Response:
    await chat.delete_thread(user.id, thread_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _turn_events(turn: ChatTurn, heartbeat_seconds: float) -> AsyncIterator[bytes]:
    """The response body of a chat turn.

    The turn runs in its own task and reports through a queue, so no database session is held while
    streaming. When the client goes away the generator is closed and the turn is cancelled; the turn
    stores its completed tool rounds before the cancellation takes effect.
    """
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def run() -> None:
        try:
            await turn.run(queue.put_nowait)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), heartbeat_seconds)
            except TimeoutError:
                yield b": ping\n\n"
                continue
            if event is None:
                break
            yield format_event(event)
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.post(
    "/threads/{thread_id}/messages",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    dependencies=[Depends(rate_limit_user("model"))],
)
async def send_chat_message(
    thread_id: int, body: ChatMessageIn, user: Annotated[User, require_scope("ai")], chat: Chat, ctx: Context
) -> StreamingResponse:
    """Send a message and stream the assistant's turn as Server-Sent Events: `message.start`
    `{message_id, thread_id, provider, model}`, `status` `{stage}` (`compacting`, `calling_model`),
    `text.delta` `{text}`, `tool.start` `{call_id, name, arguments}`, `tool.end` `{call_id, name, ok,
    summary}`, `proposal.created` (the trade proposal), `usage`, `message.end` `{stop_reason,
    message_id, model}` with `stop_reason` `end_turn`, `max_tokens`, `refusal`, `tool_budget`,
    `timeout` or `canceled`; or `error` with the standard error object, after which the stream ends.

    Problems known before the model is called (unknown thread, thread busy, no provider, another provider
    than `expected_provider_id`, quota used up) answer with a normal JSON error. Closing the connection
    cancels the model request; tool rounds that were completed stay in the thread.
    """
    turn = await chat.begin_turn(
        user.id, thread_id, body.text, context=body.context, expected_provider_id=body.expected_provider_id
    )
    return StreamingResponse(
        _turn_events(turn, ctx.stream_heartbeat_seconds), media_type="text/event-stream", headers=_STREAM_HEADERS
    )
