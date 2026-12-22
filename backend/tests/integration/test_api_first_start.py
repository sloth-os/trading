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
from app.sim.price_kind import PriceKinds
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


async def test_a_decision_that_could_not_be_stored_is_repeated(
    settings: Settings, silent: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that is busy for a moment must not leave a server that takes orders and never matches them."""
    decided, failures = PriceKinds._rule, 1

    async def rule(self: PriceKinds, answered: bool | None, apply: Any) -> None:
        nonlocal failures
        if answered is not None and failures:
            failures -= 1
            raise OSError("database is locked")
        await decided(self, answered, apply)

    monkeypatch.setattr(PriceKinds, "_rule", rule)
    monkeypatch.setattr("app.marketdata.service._DECISION_RETRY", 0.01)
    async with running(settings) as (application, client):
        ctx = application.state.context
        await asyncio.sleep(0)
        assert silent.gate is not None
        silent.gate.set()
        await wait_until(lambda: ctx.jobs.started)
        assert (await client.get("/meta")).json()["data_mode"] == "live"
        assert not ctx.simulator.live._loop_task.done()
