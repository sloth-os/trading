"""Payloads of the simulator's events on the event stream (``docs/design/07-api.md`` section 3).

Events are small notifications; clients re-fetch the affected resources. ``order``, ``fill`` and
``account`` go to the account owner only, ``world`` to each user with an account in the world (and its
owner), ``quote`` is a broadcast that the stream filters by interest.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.core.clock import iso_z
from app.core.events import Event, EventBus
from app.core.money import to_text
from app.db.models.sim import LIVE_WORLD_ID, Fill, Order, World
from app.marketdata.types import QuoteData
from app.sim.mapping import Persisted

__all__ = [
    "account_event",
    "fill_event",
    "order_event",
    "publish_persisted",
    "publish_world",
    "quote_event",
    "world_event",
]


def order_event(user_id: int, order: Order) -> Event:
    return Event(
        "order",
        {"account_id": order.account_id, "order_id": order.id, "status": order.status, "symbol": order.symbol},
        user_id,
    )


def fill_event(user_id: int, fill: Fill) -> Event:
    return Event(
        "fill",
        {
            "account_id": fill.account_id,
            "order_id": fill.order_id,
            "fill_id": fill.id,
            "symbol": fill.symbol,
            "side": fill.side,
            "qty": to_text(fill.qty),
            "price": to_text(fill.price),
        },
        user_id,
    )


def account_event(user_id: int, account_id: int) -> Event:
    return Event("account", {"account_id": account_id}, user_id)


def world_event(user_id: int, world: World) -> Event:
    return Event(
        "world",
        {
            "world_id": world.id,
            "cursor_ts": None if world.cursor_ts is None else iso_z(world.cursor_ts),
            "status": world.status,
            "phase": world.phase,
        },
        user_id,
    )


def quote_event(quote: QuoteData, world_id: int = LIVE_WORLD_ID) -> Event:
    """A broadcast; the stream delivers it to users who recently requested the symbol or hold it."""
    return Event(
        "quote",
        {
            "symbol": quote.symbol,
            "price": quote.price,
            "change_pct": quote.change_pct,
            "ts": iso_z(quote.ts),
            "world_id": world_id,
        },
    )


def publish_persisted(bus: EventBus, persisted: Persisted) -> None:
    """Publish what one committed account mutation changed, to the account owner."""
    user_id = persisted.user_id
    for order in persisted.orders:
        bus.publish(order_event(user_id, order))
    for fill in persisted.fills:
        bus.publish(fill_event(user_id, fill))
    if persisted.account_changed:
        bus.publish(account_event(user_id, persisted.account_id))


def publish_world(bus: EventBus, world: World, user_ids: Iterable[int]) -> None:
    if world.trial_id is not None:  # nobody is meant to know this world
        return
    for user_id in sorted(set(user_ids)):
        bus.publish(world_event(user_id, world))
