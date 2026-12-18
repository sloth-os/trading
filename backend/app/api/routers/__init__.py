"""All API routers.

A package adds its router by appending one line to :data:`ROUTERS`. Every router is mounted under
``/api/v1`` and inherits the documented error envelope.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI

from app.api.errors import ERROR_RESPONSES
from app.api.routers import admin, auth, jobs, notifications, stream, system

__all__ = ["API_V1_PREFIX", "ROUTERS", "include_routers"]

API_V1_PREFIX = "/api/v1"

#: Routers in the order they appear in the OpenAPI document.
ROUTERS: list[APIRouter] = [
    system.router,
    auth.router,
    notifications.router,
    jobs.router,
    stream.router,
    admin.router,
]


def include_routers(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router, prefix=API_V1_PREFIX, responses=ERROR_RESPONSES)
