"""Real or generated prices: the decision, asking the sources again, and what a change at run time takes along."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.base import Base
from app.db.session import Database
from app.marketdata.mode import Decision, KindsInUse, decide, kind_of_mode
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider
from tests.unit.marketdata.fakes import FakeClock, FakeProvider, settle, wait_until

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
PRICES = [Capability.QUOTES, Capability.DAILY_BARS, Capability.LOOKUP]
SOON = (0.02, 0.05)
NOBODY, REAL, GENERATED = KindsInUse(), KindsInUse(real=1), KindsInUse(generated=1)
BOTH = KindsInUse(real=1, generated=1)

type Build = Callable[..., MarketDataService]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
async def build(tmp_path: Path, clock: FakeClock, database_url: str | None) -> AsyncIterator[Build]:
    database = Database(database_url or f"sqlite+aiosqlite:///{tmp_path / 'market.db'}")
    async with database.write_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    services: list[MarketDataService] = []

    def make(providers: Sequence[object], *, mode: str = "auto", in_use: KindsInUse | None = None) -> MarketDataService:
        values = {"market_data_mode": mode, "market_poller_enabled": False, "market_backfill_years": 1}
        service = MarketDataService(
            Settings(_env_file=None, **values),  # type: ignore[arg-type]
            database,
            providers,  # type: ignore[arg-type]
            clock=clock,
            self_test_timeout=0.05,
            ask_again=SOON,
        )
        if in_use is not None:

            async def rule(answered: bool | None, apply: Callable[[Decision], None]) -> None:
                decision = decide(mode, in_use, answered=answered)
                if decision is not None:
                    apply(decision)

            service.set_mode_rule(rule)
        services.append(service)
        return service

    yield make
    for service in services:
        await service.stop()
    await database.dispose()


@pytest.mark.parametrize(
    ("configured", "in_use", "real_chosen", "answered", "mode"),
    [
        # a first start: the sources decide
        ("auto", NOBODY, False, None, None),
        ("auto", NOBODY, False, True, "live"),
        ("auto", NOBODY, False, False, "synthetic"),
        # accounts at real prices: live, whatever the sources say
        ("auto", REAL, False, None, "live"),
        ("auto", REAL, False, False, "live"),
        ("auto", BOTH, False, None, "live"),
        # accounts at generated prices: they keep them until an administrator decides
        ("auto", GENERATED, False, None, "synthetic"),
        ("auto", GENERATED, False, True, "synthetic"),
        ("auto", GENERATED, True, None, "live"),
        ("auto", NOBODY, True, False, "live"),
        # a configured mode is not questioned
        ("live", GENERATED, False, False, "live"),
        ("synthetic", REAL, True, True, "synthetic"),
        ("hybrid", REAL, False, None, "hybrid"),
    ],
)
def test_the_decision(
    configured: str, in_use: KindsInUse, real_chosen: bool, answered: bool | None, mode: str | None
) -> None:
    decision = decide(configured, in_use, real_chosen=real_chosen, answered=answered)
    assert (None if decision is None else decision.mode) == mode


def test_the_kind_of_a_mode() -> None:
    assert [kind_of_mode(mode) for mode in ("live", "synthetic", "hybrid")] == ["real", "generated", "mixed"]


def silent_source(clock: FakeClock) -> FakeProvider:
    source = FakeProvider("one", PRICES, clock=clock)
    source.gate = asyncio.Event()
    return source


async def test_the_sources_are_asked_again_until_they_answer(clock: FakeClock, build: Build) -> None:
    source = silent_source(clock)
    service = build([source, SyntheticProvider(7, clock)])
    told: list[str] = []

    async def listener() -> None:
        told.append(service.mode)

    service.add_mode_listener(listener)
    await service.start()
    assert await service.ready() == "synthetic"
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "synthetic"
    assert (await service.bars("AAPL")).source == "synthetic"
    await wait_until(lambda: source.count("quotes") >= 3)
    assert told == [] and service.mode == "synthetic"

    assert source.gate is not None
    source.gate.set()
    await wait_until(lambda: told == ["live"])
    # Nothing generated survives the change.
    assert service.cached_quote("AAPL") is None
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "one"
    assert (await service.bars("AAPL")).source == "one"
    # Sources that answer are left alone.
    asked = source.count("quotes")
    await asyncio.sleep(0.2)
    assert source.count("quotes") == asked and not service.real_prices_available


async def test_accounts_at_generated_prices_keep_them_and_the_offer_is_told(clock: FakeClock, build: Build) -> None:
    source = silent_source(clock)
    service = build([source, SyntheticProvider(7, clock)], in_use=GENERATED)
    told: list[tuple[str, bool]] = []

    async def listener() -> None:
        told.append((service.mode, service.real_prices_available))

    service.add_mode_listener(listener)
    async with asyncio.timeout(30):
        await service.start()
    assert service.mode == "synthetic" and source.calls == {}  # decided without asking anybody
    assert source.gate is not None
    source.gate.set()
    await wait_until(lambda: len(told) == 1)
    asked = source.count("quotes")
    await wait_until(lambda: source.count("quotes") > asked + 1)
    assert told == [("synthetic", True)]  # once, not with every answer


async def test_accounts_at_real_prices_are_never_given_generated_ones(clock: FakeClock, build: Build) -> None:
    source = silent_source(clock)
    service = build([source, SyntheticProvider(7, clock)], in_use=REAL)
    async with asyncio.timeout(30):
        await service.start()
        assert await service.ready() == "live"
    assert service.answering()  # nobody has been asked yet
    source.errors["quotes"] = UnavailableError("down")
    assert source.gate is not None
    source.gate.set()
    assert await service.quotes(["AAPL"]) == {}
    assert not service.answering() and not service.answering("AAPL") and service.answering("SYN-ALFA")
    del source.errors["quotes"]
    await wait_until(service.answering)  # found out without a request of a user
    assert (await service.quotes(["AAPL"]))["AAPL"].source == "one"


async def test_an_answer_that_arrives_after_the_change_is_dropped(clock: FakeClock, build: Build) -> None:
    class Slow(SyntheticProvider):
        gate: asyncio.Event | None = None

        async def quotes(self, *args: object, **kwargs: object) -> dict[str, object]:  # type: ignore[override]
            found = await super().quotes(*args, **kwargs)  # type: ignore[arg-type]
            if self.gate is not None:
                await self.gate.wait()
            return dict(found)

    generator = Slow(7, clock)
    source = FakeProvider("one", PRICES, clock=clock)
    source.errors["quotes"] = UnavailableError("down")
    service = build([source, generator])
    assert await service.ready() == "synthetic"
    generator.gate = asyncio.Event()
    late = asyncio.create_task(service.quotes(["AAPL"]))
    await wait_until(lambda: bool(service._quote_flights))
    await settle()
    del source.errors["quotes"]
    assert await service._decide_again(True)
    generator.gate.set()
    await late
    cached = service.cached_quote("AAPL")
    assert cached is None or cached.source == "one"


async def test_a_held_symbol_keeps_the_kind_of_its_prices_in_hybrid_mode(clock: FakeClock, build: Build) -> None:
    listings = FakeProvider("listings", [Capability.LOOKUP], clock=clock)
    source = FakeProvider("one", [Capability.QUOTES, Capability.DAILY_BARS], clock=clock, known=["AAPL"])
    service = build([listings, source, SyntheticProvider(7, clock)], mode="hybrid")
    assert (await service.quotes(["AAPL", "KO"]))["KO"].source == "synthetic"
    service.hold_kinds({"KO": "generated", "AAPL": "real"})
    source.known = {"KO"}
    clock.advance(3600)
    service._skip.clear()
    quotes = await service.quotes(["AAPL", "KO"])
    assert quotes["KO"].source == "synthetic" and quotes["AAPL"].source == "one"
    assert not (await service.bars("KO")).is_empty and (await service.bars("KO")).source == "synthetic"
