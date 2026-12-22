"""``GET /stream``: one multiplexed Server-Sent Events connection per browser tab.

Events are small notifications from the in-process bus; the client reacts by re-fetching what changed,
so nothing is replayed after a reconnect. The generator holds no database session: it only waits on a
bounded queue (a slow client loses its oldest events) and sends a comment line as a heartbeat.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Final

from fastapi import APIRouter
from starlette.responses import StreamingResponse

from app.api.deps import Context, principal_with_scope
from app.api.state import AppContext
from app.core.errors import RateLimited
from app.core.events import Event
from app.identity.service import Principal

router = APIRouter(tags=["events"])

MAX_STREAMS_PER_USER: Final = 5
#: How often a stream checks that its session or token is still valid.
REVALIDATE_SECONDS: Final = 60.0


def format_event(event: Event) -> bytes:
    """One SSE frame. The payload is a single line of JSON, so it cannot break the framing."""
    data = json.dumps(event.data, separators=(",", ":"), default=str)
    return f"event: {event.kind}\ndata: {data}\n\n".encode()


async def _events(ctx: AppContext, principal: Principal) -> AsyncIterator[bytes]:
    user_id = principal.user.id

    def accepts_broadcast(event: Event) -> bool:
        return all(accepts(user_id, event) for accepts in ctx.broadcast_filters)

    subscription = ctx.bus.subscribe(user_id, accepts_broadcast)
    loop = asyncio.get_running_loop()
    next_check = loop.time() + REVALIDATE_SECONDS
    try:
        yield b": connected\n\n"
        while True:
            try:
                event = await asyncio.wait_for(subscription.queue.get(), ctx.stream_heartbeat_seconds)
            except TimeoutError:
                yield b": ping\n\n"
            except asyncio.QueueShutDown:
                return  # the server is stopping
            else:
                yield format_event(event)
            if loop.time() >= next_check:
                next_check = loop.time() + REVALIDATE_SECONDS
                if not await ctx.identity.is_principal_valid(principal):
                    return
    finally:
        ctx.bus.unsubscribe(subscription)


@router.get(
    "/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def event_stream(
    principal: Annotated[Principal, principal_with_scope("read")], ctx: Context
) -> StreamingResponse:
    """Server-Sent Events for the caller: `order`, `fill`, `account`, `job`, `notification`, ... (at most
    five concurrent streams per user; a comment line is sent as a heartbeat)."""
    if ctx.bus.subscriber_count(principal.user.id) >= MAX_STREAMS_PER_USER:
        raise RateLimited(
            f"At most {MAX_STREAMS_PER_USER} event streams may be open at the same time.",
            code="too_many_streams",
            retry_after=5,
        )
    return StreamingResponse(
        _events(ctx, principal),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
