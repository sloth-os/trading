"""The application answers before its data sources do, and starts nothing that depends on them until then."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.events import EventBus
from app.db.session import Database
from app.main import create_app
from app.marketdata import registry
from app.marketdata.providers.base import Capability
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from tests.unit.marketdata.fakes import FakeProvider, wait_until

pytestmark = pytest.mark.settings(market_data_mode="auto", market_poller_enabled=True, scheduler_enabled=True)

PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """The only source of the application: it answers when the test opens its gate."""
    provider = FakeProvider("silent", PRICES, clock=utcnow, asset_classes=("equity", "etf", "index", "crypto"))
    provider.gate = asyncio.Event()

    def build(settings: Settings, db: Database, event_bus: EventBus | None = None) -> MarketDataService:
        sources: Any = [provider, SyntheticProvider(7)]
        return MarketDataService(settings, db, sources, event_bus=event_bus)

    monkeypatch.setattr(registry, "build_market_data", build)
    return provider


@contextlib.asynccontextmanager
async def running(settings: Settings) -> AsyncIterator[tuple[FastAPI, httpx2.AsyncClient]]:
    application = create_app(settings)
    async with asyncio.timeout(20), application.router.lifespan_context(application):
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
            yield application, client


async def test_the_server_answers_while_the_sources_are_silent(settings: Settings, silent: FakeProvider) -> None:
    async with running(settings) as (application, client):
        ctx = application.state.context
        health = await client.get("/health")
        assert health.status_code == 200 and health.json()["market_data"] == "connecting"
        assert (await client.get("/meta")).json()["data_mode"] == "connecting"
        assert not ctx.jobs.started and not any(task.runs for task in ctx.scheduler.status())

        account = {"username": "early", "password": "correct horse battery staple"}
        assert (await client.post("/auth/register", json=account)).status_code == 201
        overview = await client.get("/market/overview")
        assert overview.status_code == 200 and overview.json()["loading"] > 0
        quotes = asyncio.create_task(client.get("/market/quotes", params={"symbols": "AAPL"}))
        await asyncio.sleep(0.1)
        assert not quotes.done()  # a price is never invented while it is unknown whether prices are real

        assert silent.gate is not None
        silent.gate.set()
        assert (await quotes).json()["quotes"][0]["source"] == "silent"
        await wait_until(lambda: ctx.jobs.started)
        assert (await client.get("/meta")).json()["data_mode"] == "live"
        assert (await client.get("/health")).json()["market_data"] == "live"


async def test_the_symbol_page_does_not_wait_for_the_history(settings: Settings, silent: FakeProvider) -> None:
    settings = settings.model_copy(update={"market_data_mode": "live"})
    async with running(settings) as (_application, client):
        account = {"username": "early", "password": "correct horse battery staple"}
        assert (await client.post("/auth/register", json=account)).status_code == 201
        assert silent.gate is not None
        silent.gate.set()
        detail = (await client.get("/market/instruments/AAPL")).json()
        assert detail["name"] == "AAPL Inc" and detail["tradable"] and detail["coverage"] is None
        assert not detail["synthetic"] and silent.count("daily_bars") == 0
        params = {"symbol": "AAPL", "limit": 5, "preliminary": True}
        chart = (await client.get("/market/bars", params=params)).json()
        assert (chart["preliminary"], chart["loading"], len(chart["bars"])) == (False, False, 5)
        assert (await client.get("/market/instruments/AAPL")).json()["coverage"]["bars"] > 200


async def test_the_server_can_be_stopped_while_the_sources_are_silent(settings: Settings, silent: FakeProvider) -> None:
    async with running(settings) as (application, _client):
        jobs = application.state.context.jobs
    assert not jobs.started
