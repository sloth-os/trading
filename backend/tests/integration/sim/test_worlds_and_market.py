"""Worlds, their clocks, and the rule that nothing a world shows lies after its clock."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.engine.types import OrderRequest, Side
from app.marketdata.types import NewsData, epoch_to_date
from app.sim.orders import OrderRejected
from app.sim.worlds import WorldCreate, WorldUpdate
from tests.integration.sim.support import D0, assert_books_reconcile, open_account, replay_world
from tests.unit.sim.fakes import Harness, received

D = Decimal


async def test_world_market_never_shows_anything_after_the_world_clock(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0 + i for i in range(10)])
    h.market.add_action("AAA", days[1], "dividend", 0.25)
    h.market.add_action("AAA", days[5], "dividend", 0.25)
    h.market.profiles["AAA"] = {"name": "AAA Inc.", "sector": "Tech", "market_cap": 1e12, "pe_ratio": 30.0}
    h.market.statements["AAA"] = {"periods": [{"period": "2024Q3", "revenue": 1.0}]}
    world = await replay_world(h, h.alice, start=days[2])
    h.market.add_news("AAA", world.now - timedelta(hours=3), "old headline")
    h.market.add_news("AAA", world.now + timedelta(days=2), "headline from the future")
    market = await h.sim.market_for(h.alice, world.id)

    assert world.last_session == days[2] and world.now == datetime(2024, 6, 5, 20, 0, tzinfo=UTC)
    bars = await market.bars("AAA")
    assert bars.last_date == days[2] and len(bars) == 3
    assert (await market.bars("AAA", end=days[8])).last_date == days[2]
    assert (await market.bars("AAA", start=days[4])).is_empty
    assert (await market.bars_many(["AAA"], end=days[9]))["AAA"].last_date == days[2]

    quote = (await market.quotes(["aaa"]))["AAA"]
    assert quote.price == 102.0 and quote.ts == world.now and quote.observed_at == world.now
    assert quote.prev_close == 101.0 and quote.market_state == "closed"
    assert await market.marks(["AAA", "NOPE"]) == {"AAA": D("102")}
    assert await market.avg_daily_volume("AAA") == 1_000_000.0

    assert [action.ex_date for action in await market.actions("AAA")] == [days[1]]
    assert [item.title for item in await market.news("AAA")] == ["old headline"]
    profile = await market.profile("AAA")
    assert profile["sector"] == "Tech" and "market_cap" not in profile
    assert "hidden in replay worlds" in profile["withheld"][0] and "_" not in profile["withheld"][0]
    assert list(await market.financials("AAA")) == ["withheld"]
    clock = market.clock()
    assert clock.state == "closed" and clock.next_open == datetime(2024, 6, 6, 13, 30, tzinfo=UTC)

    await h.sim.replay.step(h.alice, world.id)
    later = await h.sim.market_for(h.alice, world.id)
    assert (await later.bars("AAA")).last_date == days[3]
    assert all(epoch_to_date(int(ts)) <= days[3] for ts in (await later.bars("AAA", end=days[9])).ts)


async def test_a_headline_with_a_date_only_is_not_shown_before_that_day_is_over(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0 + i for i in range(5)])
    world = await replay_world(h, h.alice, start=days[2])
    midnight = datetime(days[2].year, days[2].month, days[2].day, tzinfo=ZoneInfo("America/New_York"))
    h.market.add_news("AAA", (midnight - timedelta(days=1)).astimezone(UTC), "of the day before")
    # The source gives no time of day: this may well be the earnings report of the evening.
    h.market.add_news("AAA", midnight.astimezone(UTC), "some time today")
    market = await h.sim.market_for(h.alice, world.id)
    assert [item.title for item in await market.news("AAA")] == ["of the day before"]
    await h.sim.replay.step(h.alice, world.id)
    later = await h.sim.market_for(h.alice, world.id)
    assert {item.title for item in await later.news("AAA")} == {"of the day before", "some time today"}


async def test_withheld_headlines_of_the_day_do_not_push_out_older_ones(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlimited = h.market.news

    async def news(symbol: str | None = None, *, limit: int = 20, before: datetime | None = None) -> list[NewsData]:
        items = await unlimited(symbol, limit=1_000)
        return [item for item in items if before is None or item.published_at < before][:limit]

    monkeypatch.setattr(h.market, "news", news)  # the test double serves later headlines, too
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0 + i for i in range(5)])
    world = await replay_world(h, h.alice, start=days[2])
    midnight = datetime(days[2].year, days[2].month, days[2].day, tzinfo=ZoneInfo("America/New_York"))
    for n in range(4):
        h.market.add_news("AAA", midnight.astimezone(UTC), f"some time today {n}")
        h.market.add_news("AAA", (midnight - timedelta(hours=n + 1)).astimezone(UTC), f"yesterday {n}")
    h.market.add_news("AAA", (midnight + timedelta(hours=9)).astimezone(UTC), "this morning")
    market = await h.sim.market_for(h.alice, world.id)
    assert [item.title for item in await market.news("AAA", limit=3)] == ["this morning", "yesterday 0", "yesterday 1"]
    assert [item.title for item in await market.news("AAA", limit=1)] == ["this morning"]


async def test_live_market_passes_through_and_synthetic_worlds_hide_real_symbols(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    await h.market.add_instrument("SYN-ALFA", asset_class="synthetic")
    h.market.set_bars("AAA", D0, [100.0, 101.0])
    h.market.set_bars("SYN-ALFA", D0, [50.0, 51.0])
    h.market.statements["AAA"] = {"periods": []}
    live = await h.sim.market_for(h.alice)
    assert live.view.is_live and live.view.now == h.clock()
    assert (await live.bars("AAA")).last_date == date(2024, 6, 4)
    assert await live.financials("AAA") == {"periods": []}
    assert live.benchmark_symbol == "SPY"

    world = await replay_world(h, h.alice, data_mode="synthetic")
    synthetic = await h.sim.market_for(h.alice, world.id)
    assert (await synthetic.resolve("syn-alfa")).symbol == "SYN-ALFA"
    with pytest.raises(NotFound) as hidden:
        await synthetic.resolve("AAA")
    assert hidden.value.code == "unknown_symbol"
    assert list(await synthetic.resolve_many(["AAA", "SYN-ALFA"])) == ["SYN-ALFA"]
    assert [hit.symbol for hit in await synthetic.search("A")] == ["SYN-ALFA"]
    assert await synthetic.news() == [] and synthetic.benchmark_symbol == "SYN-MKTX"
    account_id = (await open_account(h, h.alice, world.id)).account.id
    with pytest.raises(NotFound):
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))


async def test_world_creation_rules_scenarios_and_updates(h: Harness) -> None:
    worlds = h.sim.worlds
    assert {scenario.key for scenario in worlds.scenarios()} >= {"financial_crisis_2008", "pandemic_crash_2020"}
    crisis = await worlds.create(h.alice, WorldCreate(scenario="financial_crisis_2008"))
    assert (crisis.start, crisis.end, crisis.name) == (date(2007, 10, 1), date(2009, 6, 30), "2008 financial crisis")
    weekend = await worlds.create(h.alice, WorldCreate(start=date(2024, 6, 8), calendar="24x7", speed=5))
    assert weekend.last_session == date(2024, 6, 8) and weekend.now == datetime(2024, 6, 8, 23, 59, 59, tzinfo=UTC)
    snapped = await worlds.create(h.alice, WorldCreate(start=date(2024, 6, 8)))
    assert snapped.last_session == date(2024, 6, 7)  # a Saturday start shows Friday's close

    for bad, code in (
        (WorldCreate(start=date(2030, 1, 1)), "invalid_start"),
        (WorldCreate(start=date(1980, 1, 1)), "invalid_start"),
        (WorldCreate(start=D0, end=D0), "invalid_end"),
        (WorldCreate(start=D0, data_mode="real"), "invalid_data_mode"),
        (WorldCreate(start=D0, speed=1000), "invalid_speed"),
        (WorldCreate(scenario="nope"), "unknown_scenario"),
        (WorldCreate(), "invalid_start"),
    ):
        with pytest.raises(ValidationFailed) as invalid:
            await worlds.create(h.alice, bad)
        assert invalid.value.code == code

    listed = await worlds.list(h.alice)
    assert [view.kind for view in listed] == ["live", "replay", "replay", "replay"]
    assert [view.id for view in await worlds.list(h.bob)] == [1]
    renamed = await worlds.update(
        h.alice, snapped.id, WorldUpdate(name="  Summer  2024 ", speed=10, end=date(2024, 6, 14))
    )
    assert (renamed.name, renamed.speed, renamed.end) == ("Summer 2024", 10.0, date(2024, 6, 14))
    with pytest.raises(Forbidden) as live:
        await worlds.update(h.alice, 1, WorldUpdate(name="mine"))
    assert live.value.code == "live_world"
    await worlds.delete(h.alice, crisis.id)
    with pytest.raises(NotFound):
        await worlds.view(h.alice, crisis.id)


async def test_run_to_play_and_finish_at_the_end_date(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    days = h.market.set_bars("AAA", D0, [100.0 + i for i in range(10)])
    world = await replay_world(h, h.alice, end=days[6], speed=50)
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(10)))
    inbox = h.subscribe(h.alice)

    running = await h.sim.replay.run_to(h.alice, world.id, days[3])
    assert running.status == "running"
    with pytest.raises(Conflict) as busy:
        await h.sim.replay.step(h.alice, world.id)
    assert busy.value.code == "world_running"
    await h.sim.replay.wait(world.id)
    reached = await h.sim.worlds.view(h.alice, world.id)
    assert (reached.last_session, reached.status, reached.phase) == (days[3], "paused", "idle")
    assert await assert_books_reconcile(h, account_id) == D("8990.00")
    cursors = [event.data["cursor_ts"] for event in received(inbox) if event.kind == "world"]
    assert cursors[-1] == "2024-06-06T00:00:00Z" and len(set(cursors)) == 4

    await h.sim.replay.play(h.alice, world.id)
    await h.sim.replay.wait(world.id)
    finished = await h.sim.worlds.view(h.alice, world.id)
    assert (finished.last_session, finished.status) == (days[6], "finished")
    assert not h.sim.replay.is_playing(world.id)
    with pytest.raises(Conflict) as over:
        await h.sim.replay.step(h.alice, world.id)
    assert over.value.code == "world_finished"
    with pytest.raises(OrderRejected) as closed:
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.SELL, qty=D(10)))
    assert closed.value.code == "world_finished"
    stored = await h.sim.orders.detail(h.alice, account_id, closed.value.order_id or 0)
    assert stored.order.reject_reason == "world_finished" and stored.events[0].data == {"reason": "world_finished"}

    reopened = await h.sim.worlds.update(h.alice, world.id, WorldUpdate(end=days[8]))
    assert reopened.status == "paused"
    assert (await h.sim.replay.step(h.alice, world.id, 5)).steps == 2


async def test_run_to_a_day_plays_no_session_after_it(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0] * 10)
    world = await replay_world(h, h.alice)
    friday, sunday, monday = date(2024, 6, 7), date(2024, 6, 9), date(2024, 6, 10)

    async def ran_to(target: date) -> tuple[date | None, str]:
        await h.sim.replay.run_to(h.alice, world.id, target)
        await h.sim.replay.wait(world.id)
        view = await h.sim.worlds.view(h.alice, world.id)
        return view.last_session, view.status

    assert await ran_to(sunday) == (friday, "paused")
    for passed in (sunday, friday, D0):
        with pytest.raises(ValidationFailed) as refused:
            await ran_to(passed)
        assert refused.value.code == "invalid_date" and "Jun 10, 2024" in refused.value.message
    assert (await h.sim.worlds.view(h.alice, world.id)).status == "paused"
    assert await ran_to(monday) == (monday, "paused")


async def test_pause_stops_auto_play_and_a_world_stops_at_the_present(h: Harness) -> None:
    await h.market.add_instrument("AAA")
    h.market.set_bars("AAA", D0, [100.0] * 5)
    slow = await replay_world(h, h.alice, speed=0.1)
    await h.sim.replay.play(h.alice, slow.id)
    paused = await h.sim.replay.pause(h.alice, slow.id)  # returns although the next step is 10 s away
    assert paused.status == "paused" and not h.sim.replay.is_playing(slow.id)

    recent = await replay_world(h, h.alice, start=date(2024, 11, 26))
    result = await h.sim.replay.step(h.alice, recent.id, 10)
    assert result.steps == 2 and result.at_present and not result.finished  # 11-27 and 11-29; 12-02 is today
    assert result.world.last_session == date(2024, 11, 29) and result.world.status == "paused"
