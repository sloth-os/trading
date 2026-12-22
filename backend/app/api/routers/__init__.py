"""All API routers.

A package adds its router by appending one line to :data:`ROUTERS`. Every router is mounted under
``/api/v1`` and inherits the documented error envelope.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

from app.api.errors import ERROR_RESPONSES
from app.api.routers import (
    accounts,
    admin,
    agents,
    ai,
    auth,
    backtests,
    chat,
    competitions,
    deployments,
    jobs,
    leaderboard,
    llm,
    market,
    notifications,
    optimizations,
    proposals,
    quant,
    strategies,
    stream,
    system,
    trading,
    trials,
    watchlists,
    worlds,
)

__all__ = ["API_V1_PREFIX", "ROUTERS", "include_routers"]

API_V1_PREFIX = "/api/v1"

#: Routers in the order they appear in the OpenAPI document.
ROUTERS: list[APIRouter] = [
    system.router,
    auth.router,
    notifications.router,
    jobs.router,
    market.router,
    watchlists.router,
    worlds.router,
    accounts.router,
    trading.router,
    leaderboard.router,
    competitions.router,
    quant.router,
    strategies.router,
    backtests.router,
    optimizations.router,
    deployments.router,
    llm.router,
    ai.router,
    chat.router,
    proposals.router,
    agents.router,
    trials.router,
    stream.router,
    admin.router,
    llm.admin_router,
]


def _api_routes(router: APIRouter) -> Iterator[APIRoute]:
    for route in router.routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            nested = getattr(route, "original_router", None)
            if isinstance(nested, APIRouter):
                yield from _api_routes(nested)


def include_routers(app: FastAPI, routers: Sequence[APIRouter] | None = None) -> None:
    """Mount the routers under ``/api/v1``.

    Operation ids in the OpenAPI document are the endpoint function names (the generated TypeScript
    client is named after them), so they must be unique across all routers.
    """
    owners: dict[str, str] = {}
    for router in ROUTERS if routers is None else routers:
        for route in _api_routes(router):
            if not route.include_in_schema:
                continue
            if route.name in owners:
                raise RuntimeError(
                    f"operation id {route.name!r} is used by both {owners[route.name]} and {route.path}: "
                    "endpoint function names must be unique"
                )
            owners[route.name] = route.path
        app.include_router(router, prefix=API_V1_PREFIX, responses=ERROR_RESPONSES)
