"""Replay worlds that were playing when the application stopped go on when it starts, and competitions follow
their clocks again.

Listed last in ``app.main.PLUGIN_MODULES``: a step calls the automations of the world, so the bots and agents
must be registered and recovered first. At shutdown the worlds stop before them for the same reason.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.sim.service import Simulator

if TYPE_CHECKING:
    from app.api.registry import Registry
    from app.api.state import AppContext

__all__ = ["register"]


async def _start(ctx: AppContext) -> None:
    """Nothing to prepare: worlds and competitions go on with :func:`_begin`."""


async def _begin(ctx: AppContext) -> None:
    if isinstance(ctx.simulator, Simulator):
        ctx.simulator.follow_competitions()
        await ctx.simulator.replay.resume()


async def _stop(ctx: AppContext) -> None:
    if isinstance(ctx.simulator, Simulator):
        await ctx.simulator.replay.stop()


def register(registry: Registry) -> None:
    registry.add_service("replay_worlds", _start, _stop, begin=_begin)
