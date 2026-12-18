"""How other packages plug in: services, job handlers, periodic tasks, context overrides."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI

import app.main as main
from app.api.registry import Registry
from app.api.routers import include_routers
from app.api.state import AppContext
from app.core.config import Settings
from app.jobs.runner import JobContext


async def test_plugins_register_services_jobs_and_periodic_tasks(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def register(registry: Registry) -> None:
        async def start_market(ctx: AppContext) -> None:
            calls.append(f"start market (fake injected: {ctx.market_data})")
            ctx.market_data = "real market data"
            ctx.features["news"] = True

        async def stop_market(ctx: AppContext) -> None:
            calls.append("stop market")

        async def start_sim(ctx: AppContext) -> None:
            calls.append("start sim")
            ctx.services["sim.helper"] = object()

        async def stop_sim(ctx: AppContext) -> None:
            calls.append("stop sim")
            raise RuntimeError("a failing stop hook must not prevent the others")

        async def handler(ctx: JobContext) -> dict[str, Any]:
            return {"market": ctx.app.market_data}

        async def tick(ctx: AppContext) -> None:
            calls.append("tick")

        registry.add_service("market", start_market, stop_market)
        registry.add_service("sim", start_sim, stop_sim)
        registry.add_job_handler("probe", handler, timeout_seconds=5)
        registry.add_periodic("probe.tick", tick, interval_seconds=3600)

    plugin = types.ModuleType("sq_test_plugin")
    plugin.register = register  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sq_test_plugin", plugin)
    monkeypatch.setattr(main, "PLUGIN_MODULES", ("sq_test_plugin",))

    application = main.create_app(settings, context_overrides={"market_data": "fake market data", "quant": "fake"})
    assert calls == []  # nothing starts before the lifespan
    async with application.router.lifespan_context(application):
        ctx: AppContext = application.state.context
        assert ctx.market_data == "fake market data"  # overrides win over start-up hooks
        assert ctx.service("quant") == "fake" and "sim.helper" in ctx.services
        with pytest.raises(RuntimeError, match="not available"):
            ctx.service("missing")
        assert ctx.features == {"news": True}
        job = await ctx.jobs.wait((await ctx.jobs.enqueue("probe", None)).id)
        assert job.result == {"market": "fake market data"}
        assert await ctx.scheduler.run_now("probe.tick")

    assert calls == ["start market (fake injected: fake market data)", "start sim", "tick", "stop sim", "stop market"]


def test_registry_rejects_duplicates() -> None:
    registry = Registry()

    async def hook(ctx: AppContext) -> None:
        return None

    async def handler(ctx: JobContext) -> None:
        return None

    registry.add_service("a", hook)
    registry.add_job_handler("k", handler)
    with pytest.raises(ValueError):
        registry.add_service("a", hook)
    with pytest.raises(ValueError):
        registry.add_job_handler("k", handler)


def test_operation_ids_must_be_unique_across_routers() -> None:
    first, second = APIRouter(prefix="/a"), APIRouter(prefix="/b")

    @first.get("/items")
    async def list_items() -> list[int]:
        return []

    async def duplicate() -> list[int]:
        return []

    duplicate.__name__ = "list_items"
    second.add_api_route("/items", duplicate, methods=["GET"])

    include_routers(FastAPI(), [first])
    with pytest.raises(RuntimeError, match="list_items"):
        include_routers(FastAPI(), [first, second])
