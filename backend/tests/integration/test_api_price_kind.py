"""An installation in mode ``auto`` keeps every account at the kind of prices it was opened with: through starts with
and without network, sources that come back later, and changes of the setting."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.events import EventBus
from app.db.models.market import Instrument
from app.db.models.sim import Account, Position
from app.db.session import Database
from app.marketdata import registry
from app.marketdata.providers.base import Capability
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from tests.conftest import ADMIN_NAME, ADMIN_PASSWORD
from tests.integration.test_api_first_start import running
from tests.unit.marketdata.fakes import FakeProvider, wait_until

pytestmark = pytest.mark.settings(market_data_mode="auto", market_poller_enabled=True, scheduler_enabled=False)

#: The administrator of the test settings.
LOGIN = {"username": ADMIN_NAME, "password": ADMIN_PASSWORD}
PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]


@dataclasses.dataclass
class Network:
    """The connection of the server to its only real source."""

    source: FakeProvider

    def up(self) -> None:
        assert self.source.gate is not None
        self.source.gate.set()

    def down(self) -> None:
        assert self.source.gate is not None
        self.source.gate.clear()


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Network:
    source = FakeProvider("wire", PRICES, clock=utcnow, asset_classes=("equity", "etf", "index", "crypto"))
    source.gate = asyncio.Event()

    def build(settings: Settings, db: Database, event_bus: EventBus | None = None) -> MarketDataService:
        sources: Any = [source, SyntheticProvider(7)]
        return MarketDataService(
            settings, db, sources, event_bus=event_bus, self_test_timeout=0.2, ask_again=(0.05, 0.1)
        )

    monkeypatch.setattr(registry, "build_market_data", build)
    return Network(source)


async def sign_in(client: httpx2.AsyncClient) -> None:
    answer = await client.post("/auth/login", json=LOGIN)
    assert answer.status_code == 200, answer.text
    client.headers["X-CSRF-Token"] = answer.json()["csrf_token"]


async def opened(client: httpx2.AsyncClient, symbol: str = "AAPL") -> int:
    """An account with a working order for ``symbol``, which binds it at any hour of the day."""
    created = await client.post("/accounts", json={"name": "Mine", "starting_cash": "100000"})
    assert created.status_code == 201, created.text
    account_id: int = created.json()["id"]
    order = {"symbol": symbol, "side": "buy", "type": "limit", "qty": "100", "limit_price": "1", "tif": "gtc"}
    answer = await client.post(f"/accounts/{account_id}/orders", json=order)
    assert answer.status_code == 201, answer.text
    return account_id


async def mode_of(client: httpx2.AsyncClient) -> str:
    return str((await client.get("/meta")).json()["data_mode"])


async def decided(application: FastAPI) -> str:
    return str(await application.state.context.market_data.ready())


async def account(client: httpx2.AsyncClient, account_id: int) -> dict[str, Any]:
    answer = await client.get(f"/accounts/{account_id}")
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


# ------------------------------------------------------------------------------------- the proven defect


async def test_a_restart_without_network_keeps_real_prices(settings: Settings, network: Network) -> None:
    """The defect: an account with 100 AAPL at a real price was worth something else after a reboot that was faster
    than the network, and everything went on at invented prices until the next start."""
    network.up()
    async with running(settings) as (application, client):
        await sign_in(client)
        await decided(application)
        account_id = await opened(client)
        price = (await client.get("/market/quotes", params={"symbols": "AAPL"})).json()["quotes"][0]
        await hold_shares(application, account_id, price["price"])
        before = await account(client, account_id)
        assert price["source"] == "wire" and before["price_kind"] == "real"
        await application.state.context.market_data.flush()

    network.down()
    async with running(settings) as (application, client):
        assert await mode_of(client) == "live"  # at once, nobody was asked
        await sign_in(client)
        await wait_until(lambda: not application.state.context.sources_answering)
        assert (await client.get("/health")).json()["sources_answering"] is False
        after = await account(client, account_id)
        assert after["equity"] == before["equity"] and after["standstill"] is None
        assert after["positions"][0]["mark"] == before["positions"][0]["mark"]
        tick = asyncio.create_task(application.state.context.simulator.live.tick())
        await asyncio.sleep(0.1)  # nothing is filled, valued or invented meanwhile
        assert (await account(client, account_id))["equity"] == before["equity"]

        network.up()
        await tick
        await wait_until(lambda: application.state.context.sources_answering)
        assert (await client.get("/meta")).json()["sources_answering"] is True
        fresh = (await client.get("/market/quotes", params={"symbols": "MSFT"})).json()["quotes"][0]
        assert fresh["source"] == "wire"


async def hold_shares(application: FastAPI, account_id: int, price: float) -> None:
    """100 shares in the books, whatever the hour of the day at which the test runs."""
    async with application.state.context.db.write_session() as session:
        instrument = await session.scalar(select(Instrument).where(Instrument.symbol == "AAPL"))
        row = await session.get(Account, account_id)
        row.cash = Decimal("90000.00")
        session.add(
            Position(
                account_id=account_id,
                instrument_id=instrument.id,
                symbol="AAPL",
                qty=Decimal(100),
                cost_basis=Decimal("10000.00"),
                last_price=Decimal(str(price)),
                opened_ts=utcnow(),
            )
        )


# ------------------------------------------------------------------------------------------- the table

#: What the first start finds and trades -> how a later start runs, whether the account trades then, and the mode after
#: the network has come (back). ``None`` as the symbol: nothing was ever ordered.
CASES = [
    # first network, symbol, later setting, later network, mode at once, trades, mode with network
    pytest.param(True, "AAPL", "auto", True, "live", True, "live", id="real, network"),
    pytest.param(True, "AAPL", "auto", False, "live", True, "live", id="real, no network"),
    pytest.param(True, "AAPL", "synthetic", True, "synthetic", False, "synthetic", id="real, set to generated"),
    pytest.param(True, "AAPL", "hybrid", True, "hybrid", False, "hybrid", id="real, set to hybrid"),
    pytest.param(True, "AAPL", "live", False, "live", True, "live", id="real, set to live, no network"),
    pytest.param(False, "AAPL", "auto", True, "synthetic", True, "synthetic", id="generated, network"),
    pytest.param(False, "AAPL", "auto", False, "synthetic", True, "synthetic", id="generated, no network"),
    pytest.param(False, "AAPL", "live", True, "live", False, "live", id="generated, set to live"),
    pytest.param(True, "SYN-ALFA", "auto", False, "synthetic", True, "live", id="SYN only, no network"),
    pytest.param(False, "SYN-ALFA", "auto", True, "live", True, "live", id="SYN only, network"),
    pytest.param(True, "SYN-ALFA", "synthetic", True, "synthetic", True, "synthetic", id="SYN only, set to generated"),
    pytest.param(True, None, "auto", False, "synthetic", True, "live", id="no order, no network"),
]


@pytest.mark.parametrize(("first", "symbol", "setting", "later", "at_once", "trades", "with_network"), CASES)
async def test_the_table_of_starts(
    settings: Settings,
    network: Network,
    first: bool,
    symbol: str | None,
    setting: str,
    later: bool,
    at_once: str,
    trades: bool,
    with_network: str,
) -> None:
    if first:
        network.up()
    # A first start without network stays on generated prices only while the network is away.
    async with running(settings) as (application, client):
        assert await decided(application) == ("live" if first else "synthetic")
        await sign_in(client)
        if symbol is None:
            created = await client.post("/accounts", json={"name": "Mine"})
            account_id = created.json()["id"]
        else:
            account_id = await opened(client, symbol)

    (network.up if later else network.down)()
    async with running(settings.model_copy(update={"market_data_mode": setting})) as (application, client):
        assert await decided(application) == at_once
        await sign_in(client)
        found = await account(client, account_id)
        assert (found["standstill"] is None) is trades
        order = {"symbol": "AAPL", "side": "buy", "type": "market", "notional": "50"}
        preview = await client.post(f"/accounts/{account_id}/orders/preview", json=order)
        if trades:
            assert preview.status_code == 200 or not later, preview.text
        else:
            assert preview.status_code == 409 and preview.json()["error"]["code"] == "price_kind_mismatch"
            assert found["standstill"]["message"] == preview.json()["error"]["message"]

        network.up()
        ctx = application.state.context
        if with_network == at_once:
            await wait_until(lambda: at_once == "synthetic" or ctx.sources_answering)
            await asyncio.sleep(0.3)  # several rounds of asking again
            assert await mode_of(client) == at_once
        else:
            await wait_until(lambda: ctx.data_mode == with_network)
            assert (await account(client, account_id))["standstill"] is None


# --------------------------------------------------------------------------------- the administrator's action


async def test_an_administrator_changes_to_real_prices(settings: Settings, network: Network) -> None:
    async with running(settings) as (application, client):
        ctx = application.state.context
        await sign_in(client)  # the first user administers the installation
        assert await decided(application) == "synthetic"
        account_id = await opened(client)
        early = await client.post("/admin/market/real-prices")
        assert (early.status_code, early.json()["error"]["code"]) == (409, "real_prices_unavailable")

        network.up()
        await wait_until(lambda: ctx.market_data.real_prices_available)
        await wait_for_notice(client)
        prices = (await client.get("/admin/market/prices")).json()
        assert prices["real_prices_available"] and prices["data_mode"] == "synthetic"
        assert (prices["accounts_real"], prices["accounts_generated"], prices["accounts_standing_still"]) == (0, 1, 0)

        changed = await client.post("/admin/market/real-prices")
        assert changed.status_code == 200, changed.text
        assert changed.json()["data_mode"] == "live" and changed.json()["accounts_standing_still"] == 1
        assert not changed.json()["real_prices_available"]
        still = (await account(client, account_id))["standstill"]
        assert (still["kind"], still["current"]) == ("generated", "real")
        quote = (await client.get("/market/quotes", params={"symbols": "AAPL"})).json()["quotes"][0]
        assert quote["source"] == "wire"

    network.down()  # the decision holds for the following starts
    async with running(settings) as (application, client):
        assert await mode_of(client) == "live"
        await sign_in(client)
        reset = await client.post(f"/accounts/{account_id}/reset", json={})
        assert reset.status_code == 200 and reset.json()["standstill"] is None and reset.json()["price_kind"] is None


async def wait_for_notice(client: httpx2.AsyncClient) -> None:
    for _ in range(100):
        items = (await client.get("/notifications")).json()["items"]
        found = [item for item in items if item["kind"] == "real_prices_available"]
        if found:
            assert len(found) == 1
            assert found[0]["ref_type"] == "market_data"  # it leads to the page where the kind is chosen
            return
        await asyncio.sleep(0.02)
    raise AssertionError("no administrator was told")


async def test_a_configured_mode_is_not_changed_by_the_action(settings: Settings, network: Network) -> None:
    settings = settings.model_copy(update={"market_data_mode": "synthetic"})
    async with running(settings) as (_application, client):
        await sign_in(client)
        refused = await client.post("/admin/market/real-prices")
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "market_mode_configured")


async def test_hybrid_keeps_the_kind_of_a_held_symbol(settings: Settings, network: Network) -> None:
    """KO has no real price when it is bought; when a source has one later, the holding keeps its generated price."""
    settings = settings.model_copy(update={"market_data_mode": "hybrid"})
    network.up()
    network.source.known = {"AAPL"}
    lookup: Callable[..., Any] = network.source.lookup

    async def listed(symbol: str) -> Any:
        network.source.known = None
        try:
            return await lookup(symbol)
        finally:
            network.source.known = {"AAPL"}

    network.source.lookup = listed  # type: ignore[method-assign]

    async def source_of(client: httpx2.AsyncClient) -> str:
        return str((await client.get("/market/quotes", params={"symbols": "KO"})).json()["quotes"][0]["source"])

    async with running(settings) as (application, client):
        await sign_in(client)
        assert await source_of(client) == "synthetic"
        account_id = await opened(client, "KO")
        assert (await account(client, account_id))["price_kind"] == "mixed"
    network.source.known = None
    async with running(settings) as (_application, client):
        await sign_in(client)
        assert await source_of(client) == "synthetic"
