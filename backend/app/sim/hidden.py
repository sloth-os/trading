"""Worlds that exist for the platform's own work, such as one repetition of an agent trial.

``worlds.trial_id`` marks a hidden world. It, its account and the agent in it are ordinary rows that the replay
clock, the order service and the agents work on as usual, but nobody is meant to see them: outside a block opened
with :func:`inside` they answer 404 like rows that do not exist, also to their own user, and no list or quota
counts them. The block is bound to the task that opened it and to the tasks started from there, so a request from
the outside can never be in one. What happens inside is not announced on the event stream or by a notification.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

from sqlalchemy import ColumnElement, Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.sim import LIVE_WORLD_ID, Account, World

__all__ = [
    "HiddenPlace",
    "account_visible",
    "hidden_accounts",
    "inside",
    "is_hidden_account",
    "is_hidden_agent",
    "known_accounts",
    "world_visible",
]


@dataclass(frozen=True, slots=True)
class HiddenPlace:
    """A hidden world with the one account and the one agent in it."""

    world_id: int
    account_id: int
    agent_id: int


_place: Final[ContextVar[HiddenPlace | None]] = ContextVar("hidden_place", default=None)


@contextlib.contextmanager
def inside(place: HiddenPlace) -> Iterator[None]:
    """Work in ``place``: within the block its world, account and agent can be reached."""
    token = _place.set(place)
    try:
        yield
    finally:
        _place.reset(token)


def world_visible(world: World) -> bool:
    """Whether the current task may know that ``world`` exists."""
    if world.trial_id is None:
        return True
    place = _place.get()
    return place is not None and place.world_id == world.id


async def account_visible(session: AsyncSession, account_id: int, world_id: int | None = None) -> bool:
    """Whether the current task may know that the account exists. ``world_id`` saves a look at the account."""
    if is_hidden_account(account_id) or world_id == LIVE_WORLD_ID:
        return True
    if world_id is None:
        account = await session.get(Account, account_id)
        if account is None:
            return True
        world_id = account.world_id
    world = await session.get(World, world_id)
    return world is None or world_visible(world)


def hidden_accounts() -> Select[int]:
    """The ids of all accounts in hidden worlds, for the conditions of lists and counts."""
    return select(Account.id).join(World, World.id == Account.world_id).where(World.trial_id.is_not(None))


def known_accounts() -> ColumnElement[bool]:
    """The condition for the accounts the current task may know: all that are not hidden, and the one it works on."""
    known = Account.id.not_in(hidden_accounts())
    place = _place.get()
    return known if place is None else or_(known, Account.id == place.account_id)


def is_hidden_account(account_id: int) -> bool:
    """Whether the current task works in a hidden world and ``account_id`` is the account there."""
    place = _place.get()
    return place is not None and place.account_id == account_id


def is_hidden_agent(agent_id: int) -> bool:
    place = _place.get()
    return place is not None and place.agent_id == agent_id
