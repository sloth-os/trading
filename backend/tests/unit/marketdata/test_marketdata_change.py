"""From generated to real prices at run time: nothing of the stand-ins stays in use or visible."""

from __future__ import annotations

import asyncio
from dataclasses import replace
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


async def test_a_generated_previous_close_is_not_kept_for_the_real_quotes(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """The change happens while the previous close of a generated quote is being read."""
    service = await generated(build, clock, source)
    await service.bars("KO", limit=5)
    gate, reached, read = asyncio.Event(), asyncio.Event(), service._store.read_bars
    generated_quote = (await service.quotes(["KO"]))["KO"]
    service._prev_close.clear()

    async def slow(*args: Any, **kwargs: Any) -> Any:
        bars = await read(*args, **kwargs)
        reached.set()
        await gate.wait()
        return bars

    service._store.read_bars = slow
    instrument = await service.resolve("KO")
    late = asyncio.create_task(service._ingest_quotes([(instrument, replace(generated_quote, prev_close=None))]))
    await reached.wait()
    del source.errors["quotes"]
    assert await service._decide_again(True)
    gate.set()
    await late
    assert service._prev_close.get("KO") is None


async def test_the_change_is_told_although_the_stored_data_could_not_be_read(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """Accounts, bots and clients act on the mode: they have to hear of it whatever else fails."""
    service = await generated(build, clock, source)
    told: list[str] = []

    async def listener() -> None:
        told.append(service.mode)

    async def locked(*_args: Any) -> None:
        raise OSError("database is locked")

    service.add_mode_listener(listener)
    service._store.name_stand_ins = locked
    del source.errors["quotes"]
    assert await service._decide_again(True)
    assert told == ["live"]


async def test_actions_are_asked_for_once_a_day_while_the_real_bars_are_missing(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """The stored series stays the generated one until a source of histories answers."""
    service = await generated(build, clock, source)
    await service.bars("KO")
    del source.errors["quotes"]
    source.errors["daily_bars"] = UnavailableError("no histories at the moment")
    assert await service._decide_again(True)
    await service.actions("KO")
    asked = source.count("splits"), source.count("dividends")
    for _ in range(3):
        await service.actions("KO")
    assert (source.count("splits"), source.count("dividends")) == asked
    clock.advance(25 * 3600)
    await service.actions("KO")
    assert source.count("dividends") > asked[1]


async def test_a_change_whose_record_could_not_be_stored_is_told(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """The mode is in effect as soon as the rule has applied it, also when its transaction fails at the end."""
    service = await generated(build, clock, source)
    told: list[str] = []
    decide_alone = service._mode_rule

    async def listener() -> None:
        told.append(service.mode)

    async def busy(answered: bool | None, apply: Any) -> None:
        await decide_alone(answered, apply)
        raise OSError("database is locked")

    service.add_mode_listener(listener)
    service.set_mode_rule(busy)
    del source.errors["quotes"]
    assert await service._decide_again(True)
    assert service.mode == "live" and told == ["live"]


async def test_what_a_search_found_among_the_stand_ins_is_not_kept(
    build: Build, clock: FakeClock, source: FakeProvider
) -> None:
    """The change happens while the search looks up which of its hits are known here."""
    service = await generated(build, clock, source)
    gate, reached, read = asyncio.Event(), asyncio.Event(), service._store.get_instruments

    async def slow(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await gate.wait()
        return await read(*args, **kwargs)

    service._store.get_instruments = slow
    late = asyncio.create_task(service.search("KO"))
    await reached.wait()
    del source.errors["quotes"]
    change = asyncio.create_task(service._decide_again(True))
    while service.mode == "synthetic":
        await asyncio.sleep(0)
    gate.set()
    await late
    assert await change
    assert [hit.name for hit in await service.search("KO")] == ["KO Inc"]
