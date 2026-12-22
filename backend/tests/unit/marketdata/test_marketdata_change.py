"""From generated to real prices at run time: nothing of the stand-ins stays in use or visible."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

import pytest

from app.core.errors import NotFound
from app.marketdata.providers.base import Capability, UnavailableError
from app.marketdata.synthetic import SyntheticProvider
from app.marketdata.types import ActionData
from tests.unit.marketdata.fakes import FakeClock, FakeProvider
from tests.unit.marketdata.test_marketdata_mode import PRICES, Build, build, clock

__all__ = ["build", "clock"]

SOURCES = [*PRICES, Capability.DIVIDENDS, Capability.SPLITS, Capability.SEARCH]


@pytest.fixture
def source(clock: FakeClock) -> FakeProvider:
    provider = FakeProvider("one", SOURCES, clock=clock, known=["NFLX", "KO"])
    provider.errors["quotes"] = UnavailableError("down")
    return provider


async def generated(build: Build, clock: FakeClock, source: FakeProvider) -> Any:
    """A service that serves generated prices because the source is down; it answers from now on."""
    service = build([source, SyntheticProvider(7, clock)])
    assert await service.ready() == "synthetic"
    return service


async def test_a_generated_quote_on_its_way_into_the_cache_is_dropped(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """The change happens while the quote is being completed from the database."""
    service = await generated(build, clock, source)
    await service.resolve("KO")
    gate, reached, read = asyncio.Event(), asyncio.Event(), service._store.get_series

    async def slow(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await gate.wait()
        return await read(*args, **kwargs)

    service._store.get_series = slow
    late = asyncio.create_task(service.quotes(["KO"]))
    await reached.wait()
    del source.errors["quotes"]
    assert await service._decide_again(True)
    gate.set()
    await late
    cached = service.cached_quote("KO")
    assert cached is None or cached.source == "one"


async def test_no_name_of_a_stand_in_survives_the_change(build: Build, clock: FakeClock, source: FakeProvider) -> None:
    service = await generated(build, clock, source)
    assert (await service.resolve("NFLX")).name == "NFLX (synthetic stand-in)"
    del source.errors["quotes"]
    source.errors["lookup"] = UnavailableError("no listings at the moment")
    assert await service._decide_again(True)

    assert [hit.name for hit in await service.search("NFLX")] == ["NFLX"]
    assert (await service._store.get_instrument("NFLX")).name == "NFLX"  # what lists read
    assert (await service.resolve("NFLX")).name == "NFLX"
    # The name is asked for again, not only at the next start.
    del source.errors["lookup"]
    clock.advance(3600)
    assert (await service.resolve("NFLX")).name == "NFLX Inc"
    asked = source.count("lookup")
    await service.resolve("NFLX")
    assert source.count("lookup") == asked


async def test_a_stand_in_without_a_real_instrument_is_unknown_after_the_change(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    service = await generated(build, clock, source)
    await service.resolve("QQZZ")
    del source.errors["quotes"]
    assert await service._decide_again(True)
    with pytest.raises(NotFound):
        await service.resolve("QQZZ")


async def test_stand_ins_are_labelled_again_when_generated_prices_return(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    service = await generated(build, clock, source)
    await service.resolve("NFLX")
    del source.errors["quotes"]
    source.errors["lookup"] = UnavailableError("no listings at the moment")
    assert await service._decide_again(True)
    later = build([source, SyntheticProvider(7, clock)], mode="synthetic")
    await later.start()
    assert (await later.resolve("NFLX")).name == "NFLX (synthetic stand-in)"


async def test_the_actions_of_generated_bars_do_not_count_as_checked(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    service = await generated(build, clock, source)
    await service.bars("KO")
    await service.actions("KO")
    del source.errors["quotes"]
    source.dividend_list = [ActionData("KO", date(2026, 11, 30), "dividend", 0.51, "one")]
    assert await service._decide_again(True)
    assert [action.value for action in await service.actions("KO")] == [0.51]
