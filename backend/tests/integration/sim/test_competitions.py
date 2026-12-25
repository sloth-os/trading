"""Competitions at the edges of their window, and settlements that are late or interrupted."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import pytest
from sqlalchemy import select

from app.core.errors import AppError, Conflict, Forbidden
from app.db.models.identity import User
from app.db.models.sim import Competition, CompetitionMember, EquitySnapshot
from app.db.postgres import DatabaseUnavailable
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.sim import competition_clock
from app.sim.automation import AutomationContext
from app.sim.competitions import CompetitionCreate, CompetitionUpdate, CompetitionView, Standings
from app.sim.orders import ORDER_SOURCES, OrderRejected, OrderReplace
from app.sim.service import Simulator
from tests.integration.sim.support import D0, NO_COSTS, WALL_NOW, assert_books_reconcile
from tests.integration.sim.test_live_cycle import CLOSE, listed
from tests.unit.sim.fakes import Harness

D = Decimal
#: Monday, during the session, which lasts from 14:30 to 21:00 UTC.
START = datetime(2024, 12, 2, 16, 0, tzinfo=UTC)
END = datetime(2024, 12, 2, 18, 0, tzinfo=UTC)
MOMENT = timedelta(milliseconds=1)
MONDAY, WEDNESDAY, THURSDAY = date(2024, 12, 2), date(2024, 12, 4), date(2024, 12, 5)
FRIDAY_SESSION = datetime(2024, 12, 6, 16, 0, tzinfo=UTC)
REPLAY = {"market": "history", "start": D0, "end": date(2024, 6, 7)}


async def compete(h: Harness, **fields: Any) -> int:
    data = CompetitionCreate(
        **{
            "name": "Cup",
            "market": "live",
            "start_at": None if fields.get("market", "live") != "live" else START,
            "end_at": None if fields.get("market", "live") != "live" else END,
            "starting_cash": D(10_000),
            "settings": NO_COSTS,
            **fields,
        }
    )
    view, code = await h.sim.competitions.create(h.alice, data)
    assert code is None
    return view.competition.id


async def enter(h: Harness, competition_id: int, user_id: int) -> int:
    view = await h.sim.competitions.join(user_id, competition_id)
    assert view.account_id is not None
    return view.account_id


async def live_tick(h: Harness) -> None:
    """What the loop of the live cycle does."""
    await h.sim.live.tick()
    await h.sim.competitions.clock.sweep()


async def restart(h: Harness, at: datetime) -> None:
    await h.sim.stop()
    h.clock.set(at)
    h.market._quotes.clear()
    h.sim = Simulator(h.settings, h.db, h.market, h.bus, clock=h.clock)  # type: ignore[arg-type]
    await h.sim.start(live_loop=False)


def buy(qty: int = 10, **fields: Any) -> OrderRequest:
    return OrderRequest("AAA", Side.BUY, fields.pop("type", OrderType.MARKET), qty=D(qty), **fields)


async def refused(call: Awaitable[Any]) -> str:
    with pytest.raises(OrderRejected) as failure:
        await call
    return failure.value.code


async def results(h: Harness, competition_id: int) -> dict[int, tuple[int | None, Decimal]]:
    standings: Standings = await h.sim.competitions.standings(h.alice, competition_id)
    return {item.user_id: (item.rank, item.equity) for item in standings.entries}


async def seen(h: Harness, competition_id: int) -> CompetitionView:
    return await h.sim.competitions.get(h.alice, competition_id)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    await h.sim.live.tick()


# --- the window -------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ORDER_SOURCES)
async def test_orders_of_every_source_are_accepted_from_the_start_until_before_the_end(h: Harness, source: str) -> None:
    """The clock alone decides, not the background work: nothing here runs a tick or a sweep in between."""
    competition = await compete(h)
    account = await enter(h, competition, h.bob)
    request = dataclasses.replace(buy(1, type=OrderType.LIMIT, limit_price=D(50)), source=source)

    async def submit() -> Any:
        return await h.sim.orders.submit(h.bob, account, request)

    for moment, reason in (
        (START - MOMENT, "competition_not_started"),
        (START, None),
        (END - MOMENT, None),
        (END, "competition_ended"),
        (END + timedelta(days=3), "competition_ended"),
    ):
        h.clock.set(moment)
        if reason is None:
            await submit()
        else:
            assert await refused(submit()) == reason, moment
            preview = await h.sim.orders.preview(h.bob, account, request)
            assert (preview.accepted, preview.reject_reason) == (False, reason)


async def test_nothing_that_happens_after_the_end_touches_an_account(h: Harness) -> None:
    competition = await compete(h)
    account, idle = await enter(h, competition, h.bob), await enter(h, competition, h.alice)
    h.clock.set(START)
    await live_tick(h)
    assert (await seen(h, competition)).state == "running"
    await h.sim.orders.submit(h.bob, account, buy(50))
    h.clock.advance(20)
    await live_tick(h)
    resting = await h.sim.orders.submit(
        h.bob, account, buy(10, type=OrderType.LIMIT, limit_price=D(95), tif=TimeInForce.GTC)
    )
    h.clock.set(END)
    h.market.set_quote("AAA", 90.0, open=100.0)  # would fill the limit order
    changed = h.sim.orders.replace(h.bob, account, resting.order.id, OrderReplace(limit_price=D(96)))
    assert await refused(changed) == "competition_ended"
    assert (await h.sim.live.tick()).fills == 0
    assert (await seen(h, competition)).state == "settling"
    await h.sim.competitions.clock.sweep()

    order = await h.sim.orders.detail(h.bob, account, resting.order.id)
    assert (order.order.status, order.events[-1].data["reason"]) == ("canceled", "competition_ended")
    final = {h.alice: (1, D("10000.00")), h.bob: (2, D("9500.00"))}
    assert (await seen(h, competition)).state == "finished"
    assert await results(h, competition) == final
    h.market.set_quote("AAA", 200.0, open=100.0)
    h.clock.set(datetime(2024, 12, 3, 16, 0, tzinfo=UTC))
    await live_tick(h)
    assert await results(h, competition) == final
    # The books stay at the closing prices of the competition.
    assert (await h.sim.accounts.detail(h.bob, account)).valuation.equity == D("9500.00")
    for account_id in (account, idle):
        await assert_books_reconcile(h, account_id)
    assert [notice[1] for notice in h.notices] == []  # members are told through the notifier of competitions


async def test_a_competition_that_ends_at_a_close_includes_that_session(h: Harness) -> None:
    close = datetime(2024, 12, 2, 21, 0, tzinfo=UTC)
    competition = await compete(h, end_at=close)
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(10))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 110.0, open=100.0)
    h.clock.set(close + timedelta(seconds=5))
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10100.00"))}
    async with h.db.read_session() as session:
        snapshot = await session.get(EquitySnapshot, (account, close))
    assert snapshot is not None and (snapshot.kind, snapshot.equity) == ("eod", 10_100.0)


@pytest.mark.parametrize("after_the_close", [timedelta(0), timedelta(minutes=30), timedelta(hours=10)])
async def test_a_dividend_counts_only_when_its_ex_date_is_part_of_the_competition(
    h: Harness, after_the_close: timedelta
) -> None:
    """The closing price is still the one with the dividend: paid in addition, it would count twice."""
    close = datetime(2024, 12, 2, 21, 0, tzinfo=UTC)
    h.market.add_action("AAA", date(2024, 12, 3), "dividend", 5.0)
    competition = await compete(h, end_at=close + after_the_close)
    account = await enter(h, competition, h.bob)
    late = await compete(h, end_at=datetime(2024, 12, 3, 16, 0, tzinfo=UTC))
    longer = await enter(h, late, h.bob)
    h.clock.set(START)
    await live_tick(h)
    for account_id in (account, longer):
        await h.sim.orders.submit(h.bob, account_id, buy(10))
    h.clock.advance(20)
    await live_tick(h)
    for moment in (close, close + after_the_close):
        h.clock.set(moment + timedelta(seconds=5))
        await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10000.00"))}
    h.clock.set(datetime(2024, 12, 3, 16, 0, 5, tzinfo=UTC))
    h.market.set_quote("AAA", 95.0, open=95.0)
    await live_tick(h)
    assert await results(h, late) == {h.bob: (1, D("10000.00"))}


async def test_the_window_of_a_live_competition_moves_until_it_starts(h: Harness) -> None:
    competition = await compete(h)
    later = START + timedelta(hours=1)
    moved = await h.sim.competitions.update(h.alice, competition, CompetitionUpdate(start_at=later))
    assert moved.competition.start_at == later
    for change in (CompetitionUpdate(start_at=WALL_NOW), CompetitionUpdate(end_at=later + timedelta(minutes=5))):
        with pytest.raises(AppError) as failure:
            await h.sim.competitions.update(h.alice, competition, change)
        assert failure.value.code in {"invalid_start", "invalid_end"}
    h.clock.set(later)
    with pytest.raises(Conflict) as late:
        await h.sim.competitions.update(h.alice, competition, CompetitionUpdate(end_at=END + timedelta(days=1)))
    assert late.value.code == "window_fixed"
    with pytest.raises(Conflict) as closed:
        await h.sim.competitions.join(h.bob, competition)
    assert closed.value.code == "competition_started"


# --- rules ------------------------------------------------------------------------------------------


class Idle:
    mode: Literal["sync", "async"] = "sync"

    async def on_bar(self, ctx: AutomationContext) -> None:
        return None


@pytest.mark.parametrize(
    ("allowed", "kind", "barred"),
    [("allow_agents", "bot", {"bot", "api"}), ("allow_bots", "agent", {"agent"})],
)
async def test_bots_and_agents_trade_only_where_the_rules_allow_them(
    h: Harness, allowed: str, kind: str, barred: set[str]
) -> None:
    competition = await compete(h, **{"allow_bots": False, "allow_agents": False, allowed: True})
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    for source in ORDER_SOURCES:
        call = h.sim.orders.submit(h.bob, account, dataclasses.replace(buy(1), source=source))
        if source in barred:
            assert await refused(call) == "competition_automation_not_allowed", source
        else:
            await call
    with pytest.raises(Forbidden) as failure:
        await h.sim.automation.claim(account, kind, 1)
    assert failure.value.code == "competition_automation_not_allowed"


async def test_the_live_world_has_the_guard_and_keeps_generated_instruments_out(h: Harness) -> None:
    """The prices of generated instruments follow from the configuration of the server, so somebody may know the
    coming ones: only the organizer's list lets them in."""
    await listed(h, "SYN-AAA")
    h.market.set_quote("SYN-AAA", 100.0, open=100.0)
    anything = await compete(h)
    account = await enter(h, anything, h.bob)
    assert (await h.sim.accounts.detail(h.bob, account)).account.settings["liquidity_guard"] is True
    chosen = await compete(h, symbols=["syn-aaa"])
    other = await enter(h, chosen, h.bob)
    h.clock.set(START)
    generated = dataclasses.replace(buy(1), symbol="SYN-AAA")
    assert await refused(h.sim.orders.submit(h.bob, account, generated)) == "competition_symbol_not_allowed"
    assert await refused(h.sim.orders.submit(h.bob, other, buy(1))) == "competition_symbol_not_allowed"
    await h.sim.orders.submit(h.bob, other, generated)


async def test_the_end_stops_the_automation_of_an_account(h: Harness) -> None:
    stopped: list[tuple[int, str]] = []

    async def stop(user_id: int, ref_id: str) -> None:
        stopped.append((user_id, ref_id))

    h.sim.automation.register("bot", Idle(), stop=stop)
    competition = await compete(h, **REPLAY)
    account = await enter(h, competition, h.bob)
    await h.sim.automation.claim(account, "bot", 7)
    world_id = (await seen(h, competition)).world.id
    await h.sim.replay.step(h.alice, world_id, 4)
    assert stopped == []
    await h.sim.replay.step(h.alice, world_id)
    assert stopped == [(h.bob, "7")]
    assert await h.sim.automation.holder(account) is None


async def test_automation_ends_with_the_competition_and_not_with_its_settlement(h: Harness) -> None:
    stopped: list[str] = []

    async def stop(_user_id: int, ref_id: str) -> None:
        stopped.append(ref_id)

    h.sim.automation.register("bot", Idle(), stop=stop)
    competition, held_by_bot, other = await held(h)
    await h.sim.automation.claim(held_by_bot, "bot", 7)
    h.market.frozen, h.market.sources_answer = True, False
    h.clock.set(END)
    with pytest.raises(Conflict) as failure:
        await h.sim.automation.claim(other, "bot", 8)
    assert failure.value.code == "competition_ended"
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling" and stopped == ["7"]
    assert await h.sim.automation.holder(held_by_bot) is None


# --- the end: late and interrupted ------------------------------------------------------------------


async def held(h: Harness, **fields: Any) -> tuple[int, int, int]:
    """A live competition in which bob holds 50 shares bought at 100 and alice 20."""
    competition = await compete(h, **fields)
    bob, alice = await enter(h, competition, h.bob), await enter(h, competition, h.alice)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, bob, buy(50))
    await h.sim.orders.submit(h.alice, alice, buy(20))
    h.clock.advance(20)
    await live_tick(h)
    return competition, bob, alice


@pytest.mark.parametrize(
    "back",
    [
        pytest.param(FRIDAY_SESSION, id="friday"),
        # The bars carry the split since midnight in New York, two hours ago; nobody has traded on it yet.
        pytest.param(datetime(2024, 12, 4, 7, 0, tzinfo=UTC), id="night before the first trade of the split"),
    ],
)
async def test_a_server_that_was_off_settles_at_the_close_of_the_last_session(h: Harness, back: datetime) -> None:
    """Monday's stored close counts, although the instrument has split since and trades higher."""
    competition, bob, _ = await held(h)
    h.market.set_bar("AAA", MONDAY, 55.0)  # 110 before the split
    for day in (date(2024, 12, 3), WEDNESDAY, THURSDAY):
        h.market.set_bar("AAA", day, 70.0)
    h.market.add_action("AAA", WEDNESDAY, "split", 2.0)
    h.market.set_quote("AAA", 80.0, open=70.0)
    await restart(h, back)
    await live_tick(h)
    assert (await seen(h, competition)).state == "finished"
    assert await results(h, competition) == {h.bob: (1, D("10500.00")), h.alice: (2, D("10200.00"))}
    [position] = (await h.sim.accounts.detail(h.bob, bob)).positions
    assert position.qty == D(50), "the split came after the end"


@pytest.mark.parametrize(
    "back",
    [
        pytest.param(FRIDAY_SESSION, id="friday"),
        pytest.param(datetime(2024, 12, 4, 7, 0, tzinfo=UTC), id="night before the first trade of the split"),
    ],
)
async def test_missed_sessions_are_closed_as_they_were_before_a_split_after_the_end(h: Harness, back: datetime) -> None:
    """The accounts keep their old shares: the bars and the dividend, stated per new share, go back to those. The
    dividend belongs to its ex-date, although it is booked at the close before."""
    tuesday = date(2024, 12, 3)
    competition, bob, _ = await held(h, end_at=datetime(2024, 12, 3, 21, 5, tzinfo=UTC))
    h.market.add_action("AAA", tuesday, "dividend", 1.0)  # 2 on a share before the split
    h.market.add_action("AAA", WEDNESDAY, "split", 2.0)
    for day, price in ((MONDAY, 50.5), (tuesday, 50.0), (WEDNESDAY, 52.0), (THURSDAY, 52.0)):
        h.market.set_bar("AAA", day, price)
    await restart(h, back)
    price, at = (52.0, back) if back == FRIDAY_SESSION else (100.0, datetime(2024, 12, 3, 21, 0, tzinfo=UTC))
    h.market.set_quote("AAA", price, open=price, ts=at)
    await live_tick(h)
    assert (await seen(h, competition)).state == "finished"
    assert await results(h, competition) == {h.bob: (1, D("10100.00")), h.alice: (2, D("10040.00"))}
    async with h.db.read_session() as session:
        rows = await session.scalars(
            select(EquitySnapshot).where(EquitySnapshot.account_id == bob, EquitySnapshot.kind == "eod")
        )
        values = {row.ts.date(): row.equity for row in rows}
    assert values[MONDAY] == 10_050.0 and values[tuesday] == 10_100.0


@pytest.mark.parametrize("back", [None, FRIDAY_SESSION], ids=["at once", "friday"])
async def test_an_end_before_the_opening_of_the_day_of_a_split(h: Harness, back: datetime | None) -> None:
    """The new shares trade from 4:00 in New York on: at 6:00 the accounts hold them, and the last closing price is
    one of them."""
    tuesday = date(2024, 12, 3)
    competition, bob, _ = await held(h, end_at=datetime(2024, 12, 4, 11, 0, tzinfo=UTC))
    for day, price in ((MONDAY, 50.5), (tuesday, 51.0)):
        h.market.set_bar("AAA", day, price)
    h.market.set_quote("AAA", 102.0, open=101.0, ts=datetime(2024, 12, 3, 21, 0, tzinfo=UTC))
    h.clock.set(datetime(2024, 12, 3, 21, 1, tzinfo=UTC))
    await live_tick(h)
    h.market.add_action("AAA", WEDNESDAY, "split", 2.0)
    h.clock.set(datetime(2024, 12, 4, 9, 30, tzinfo=UTC))
    await h.sim.live.apply_split((await h.market.actions("AAA", kinds=("split",)))[0])
    await live_tick(h)
    [position] = (await h.sim.accounts.detail(h.bob, bob)).positions
    assert position.qty == D(100)
    if back is None:
        h.clock.set(datetime(2024, 12, 4, 11, 0, 5, tzinfo=UTC))
    else:
        for day in (WEDNESDAY, THURSDAY):
            h.market.set_bar("AAA", day, 70.0)
        await restart(h, back)
        h.market.set_quote("AAA", 70.0, open=70.0, ts=back)
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10100.00")), h.alice: (2, D("10040.00"))}


async def test_missing_closing_prices_are_waited_for(h: Harness) -> None:
    competition, _, _ = await held(h)
    h.market.set_quote("AAA", 80.0, open=70.0)
    await restart(h, FRIDAY_SESSION)
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling"
    h.market.set_bar("AAA", MONDAY, 110.0)
    h.clock.advance(60)
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10500.00")), h.alice: (2, D("10200.00"))}


@pytest.mark.parametrize(("fails", "successes"), [("_freeze", 0), ("_freeze", 1), ("rank", 0)])
async def test_an_interrupted_settlement_is_completed_at_the_same_prices(
    h: Harness, monkeypatch: pytest.MonkeyPatch, fails: str, successes: int
) -> None:
    """The process dies after the prices were stored, before or after the first account, or before the standings."""
    competition, bob, alice = await held(h)
    h.clock.set(END + timedelta(seconds=5))
    h.market.set_quote("AAA", 110.0, open=100.0)
    await h.sim.live.tick()
    done = 0

    def interrupted(original: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            nonlocal done
            if done == successes:
                raise RuntimeError("power failure")
            done += 1
            return original(*args, **kwargs)

        return call

    with monkeypatch.context() as patch:
        owner = competition_clock.CompetitionClock if fails == "_freeze" else competition_clock
        patch.setattr(owner, fails, interrupted(getattr(owner, fails)))
        await h.sim.competitions.clock.sweep()
    assert (await seen(h, competition)).state == "settling"

    h.market.set_quote("AAA", 300.0, open=100.0)
    await restart(h, END + timedelta(minutes=20))
    await live_tick(h)
    final = {h.bob: (1, D("10500.00")), h.alice: (2, D("10200.00"))}
    assert await results(h, competition) == final
    await live_tick(h)
    assert await results(h, competition) == final
    for account_id in (bob, alice):
        assert (await h.sim.accounts.detail(None, account_id)).account.status == "closed"  # type: ignore[arg-type]


async def test_who_deletes_the_account_during_the_settlement_is_not_named_in_the_final_standings(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The final standings never change again: a name that gets into them after the deletion would stay for good."""
    competition, _, _ = await held(h)
    h.clock.set(END)
    original = competition_clock.benchmark_returns

    async def slow(*args: Any, **kwargs: Any) -> dict[int, float]:
        async with h.db.write_session() as session:
            await session.delete(await session.get_one(User, h.alice))
        return await original(*args, **kwargs)

    monkeypatch.setattr(competition_clock, "benchmark_returns", slow)
    await live_tick(h)
    async with h.db.read_session() as session:
        row = await session.get_one(Competition, competition)
        assert row.status == "finished" and row.final_standings is not None
        assert [(entry["user_id"], entry["rank"]) for entry in row.final_standings] == [(h.bob, 1)]


async def test_a_replay_that_ended_without_its_settlement_is_settled_after_the_next_start(h: Harness) -> None:
    h.market.set_bars("AAA", date(2024, 5, 31), [100, 100, 100, 110, 120, 130])
    competition = await compete(h, **REPLAY)
    account = await enter(h, competition, h.bob)
    world_id = (await seen(h, competition)).world.id
    assert await refused(h.sim.orders.submit(h.bob, account, buy())) == "competition_not_started"
    await h.sim.replay.step(h.alice, world_id)
    await h.sim.orders.submit(h.bob, account, buy(10))
    h.sim.replay.on_competition_step = None  # the process ends between the last step and the settlement
    assert (await h.sim.replay.step(h.alice, world_id, 10)).finished
    assert (await seen(h, competition)).state == "settling"
    assert await refused(h.sim.orders.submit(h.bob, account, buy())) == "competition_ended"
    await restart(h, h.clock())
    await live_tick(h)
    view = await seen(h, competition)
    assert (view.state, view.members) == ("finished", 1)
    assert await results(h, competition) == {h.bob: (1, D("10300.00"))}


async def test_equal_results_share_a_rank(h: Harness) -> None:
    competition, _, _ = await held(h, late_join=True)
    h.clock.set(END)
    await live_tick(h)
    assert await results(h, competition) == {h.bob: (1, D("10000.00")), h.alice: (1, D("10000.00"))}


@pytest.mark.parametrize(
    ("ends", "drawdown"),
    [
        pytest.param(END, 10_250 / 10_500 - 1, id="a short window counts the valuations within the day"),
        pytest.param(START + timedelta(days=15), 0.0, id="a long one the closes"),
    ],
)
async def test_the_drawdown_is_the_deepest_fall_of_the_equity_line(h: Harness, ends: datetime, drawdown: float) -> None:
    competition, _, _ = await held(h, end_at=ends)
    for price in (110.0, 105.0, 120.0):
        h.market.set_quote("AAA", price, open=100.0)
        h.clock.advance(301)
        await live_tick(h)
    h.market.frozen = True
    standings: Standings = await h.sim.competitions.standings(h.alice, competition)
    bob, line = standings.entries[0], standings.lines[0]
    assert (bob.user_id, bob.equity, bob.max_drawdown) == (h.bob, D("11000.00"), pytest.approx(drawdown))
    peak = lowest = 1.0
    for _, equity in line.points:
        peak = max(peak, equity)
        lowest = min(lowest, equity / peak)
    assert bob.max_drawdown == pytest.approx(lowest - 1.0)


# --- the largest position, the lowest price, the number of trades ---------------------------------------


async def limited(h: Harness, **fields: Any) -> tuple[int, int]:
    """A running live competition with a largest position of a quarter, and bob's account in it."""
    competition = await compete(h, **{"max_position_pct": D("0.25"), **fields})
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    return competition, account


@pytest.mark.parametrize("source", ORDER_SOURCES)
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"type": OrderType.LIMIT, "limit_price": D(100)},
        {"type": OrderType.STOP, "stop_price": D(100)},
        {"type": OrderType.STOP_LIMIT, "stop_price": D(100), "limit_price": D(100)},
        {"type": OrderType.TRAILING_STOP, "trail_amount": D("0.01")},
    ],
)
async def test_the_largest_position_holds_for_every_source_and_order_type(
    h: Harness, source: str, fields: dict[str, Any]
) -> None:
    _, account = await limited(h)
    order = dataclasses.replace(buy(26, **fields), source=source)
    with pytest.raises(OrderRejected) as failure:
        await h.sim.orders.submit(h.bob, account, order)
    assert failure.value.code == "competition_position_too_large"
    assert D(failure.value.details["max_qty"]) <= 25 and failure.value.details["max_position_pct"] == "0.25"
    preview = await h.sim.orders.preview(h.bob, account, order)
    assert (preview.accepted, preview.reject_reason) == (False, "competition_position_too_large")
    assert preview.reject_details["max_value"] == "2500.00"
    assert preview.position_limit is not None and preview.position_limit.max_value == D("2500.00")
    accepted = await h.sim.orders.submit(h.bob, account, dataclasses.replace(order, qty=D(24)))
    changed = h.sim.orders.replace(h.bob, account, accepted.order.id, OrderReplace(qty=D(26)))
    assert await refused(changed) == "competition_position_too_large"
    assert (await h.sim.orders.replace(h.bob, account, accepted.order.id, OrderReplace(qty=D(20)))).qty == D(20)


async def test_the_largest_position_on_the_evening_before_an_ex_date(h: Harness) -> None:
    """The dividend of Tuesday, 20 dollars a share, is on the balance already, and the price of 100 contains it still. The
    account is worth what its page says, and so are its shares."""
    _, account = await limited(h, end_at=datetime(2024, 12, 6, 21, 0, tzinfo=UTC))
    await h.sim.orders.submit(h.bob, account, buy(20))
    h.clock.advance(20)
    await live_tick(h)
    h.market.closes_after = timedelta(minutes=20)
    h.market.add_action("AAA", date(2024, 12, 3), "dividend", 20.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    h.clock.set(CLOSE + timedelta(minutes=20, seconds=5))
    await live_tick(h)
    detail = await h.sim.accounts.detail(h.bob, account)
    assert (detail.valuation.equity, detail.valuation.long_value) == (D(10_000), D(1_600))
    limit = (await h.sim.orders.preview(h.bob, account, buy(1))).position_limit
    assert limit is not None and (limit.max_value, limit.max_qty) == (D(2_500), D(9))


async def test_two_orders_at_the_same_moment_do_not_pass_together(h: Harness) -> None:
    _, account = await limited(h)
    answers = await asyncio.gather(
        *(h.sim.orders.submit(h.bob, account, buy(15)) for _ in range(6)), return_exceptions=True
    )
    codes = [getattr(item, "code", "accepted") for item in answers]
    assert sorted(codes) == ["accepted"] + ["competition_position_too_large"] * 5


async def test_a_position_that_outgrows_the_limit_stays_and_can_be_sold(h: Harness) -> None:
    _, account = await limited(h, min_price=D(50))
    await h.sim.orders.submit(h.bob, account, buy(25))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 300.0, open=100.0)
    h.clock.advance(20)
    await live_tick(h)
    [position] = (await h.sim.accounts.detail(h.bob, account)).positions
    assert position.qty == D(25)
    preview = await h.sim.orders.preview(h.bob, account, buy(1))
    assert preview.position_limit is not None and preview.position_limit.max_qty == 0
    # Below the lowest price only the way out is open.
    h.market.set_quote("AAA", 49.0, open=100.0)
    h.clock.advance(20)
    await live_tick(h)
    assert await refused(h.sim.orders.submit(h.bob, account, buy(1))) == "competition_price_too_low"
    await h.sim.orders.close_position(h.bob, account, "AAA", qty=D(5))
    await h.sim.orders.submit(h.bob, account, OrderRequest("AAA", Side.SELL, qty=D(20)))


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"max_position_pct": D("0.04")}, "invalid_max_position"),
        ({"max_position_pct": D("1.01")}, "invalid_max_position"),
        ({"min_price": D(0)}, "invalid_min_price"),
        ({"min_trades": 101}, "invalid_min_trades"),
        ({"rank_by": "excess_return"}, "invalid_rank_by"),
    ],
)
async def test_rules_that_make_no_sense_are_refused(h: Harness, fields: dict[str, Any], code: str) -> None:
    with pytest.raises(AppError) as failure:
        await compete(h, **fields)
    assert failure.value.code == code


async def test_members_with_too_few_trades_follow_the_others_without_a_rank(h: Harness) -> None:
    """Alice trades once at a loss and is ranked; bob, who did nothing and has more, is not."""
    competition = await compete(h, min_trades=1)
    alice, _ = await enter(h, competition, h.alice), await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    before = (await h.sim.competitions.standings(h.alice, competition)).entries
    assert [(row.rank, row.unranked, row.trades_missing) for row in before] == [(None, "too_few_trades", 1)] * 2
    await h.sim.orders.submit(h.alice, alice, buy(10))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 90.0, open=100.0)
    told: list[tuple[int, str]] = []

    async def notify(user_id: int, kind: str, title: str, body: str, competition_id: int) -> None:
        told.append((user_id, body))

    h.sim.competitions.clock.notify = notify
    h.clock.set(END)
    await live_tick(h)
    final = await h.sim.competitions.standings(h.alice, competition)
    assert [(row.user_id, row.rank, row.trades_missing) for row in final.entries] == [(h.alice, 1, 0), (h.bob, None, 1)]
    assert dict(told) == {
        h.alice: "You finished in place 1 of 1 with a return of -1.00%.",
        h.bob: "The final standings are in. You have no rank: 1 more executed order was needed.",
    }


async def test_the_sale_of_a_margin_call_is_no_trade_of_the_member(h: Harness) -> None:
    competition = await compete(h, min_trades=2, account_kind="margin")
    account = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account, buy(150))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 40.0, open=100.0)
    for seconds in (300, 3600, 20):  # the margin call, the end of the time to act, the sale
        h.clock.advance(seconds)
        await live_tick(h)
    fills, _ = await h.sim.orders.fills(h.bob, account)
    assert [fill.side for fill in fills] == ["sell", "buy"]
    [entry] = (await h.sim.competitions.standings(h.bob, competition)).entries
    assert (entry.trades, entry.trades_missing, entry.unranked) == (1, 1, "too_few_trades")


async def test_a_competition_from_before_these_rules_goes_on(h: Harness) -> None:
    """Its stored rules and final standings lack the newer entries."""
    competition, account = await limited(h, max_position_pct=None)

    async def strip(table: str) -> None:
        async with h.db.write_session() as session:
            row = await session.get(Competition, competition)
            assert row is not None
            if table == "rules":
                newer = {"max_position_pct", "min_price", "min_trades", "rank_by", "benchmark"}
                row.rules = {key: value for key, value in row.rules.items() if key not in newer}
            else:
                assert row.final_standings is not None
                newer = {"benchmark_return", "trades_missing"}
                row.final_standings = [
                    {key: value for key, value in item.items() if key not in newer} for item in row.final_standings
                ]

    await strip("rules")
    await h.sim.orders.submit(h.bob, account, buy(90))
    h.clock.set(END)
    await live_tick(h)
    await strip("standings")
    h.sim.competitions._cache.clear()
    standings = await h.sim.competitions.standings(h.alice, competition)
    assert [(row.rank, row.excess_return) for row in standings.entries] == [(1, None)]
    assert standings.ranked_by == "return"


# --- the difference to the benchmark ----------------------------------------------------------------


async def differences(h: Harness, competition_id: int) -> dict[int, tuple[int | None, float | None]]:
    h.sim.competitions._cache.clear()
    standings = await h.sim.competitions.standings(h.alice, competition_id)
    assert standings.benchmark == "SPY"
    return {
        row.user_id: (row.rank, None if row.excess_return is None else round(row.excess_return, 6))
        for row in standings.entries
    }


async def test_the_difference_counts_from_the_own_start_and_can_decide_the_ranking(h: Harness) -> None:
    """The index stands at 400 at the start, 380 when bob joins and 418 at the end: alice faces +4.5 %, bob +10 %.
    Alice loses 1 %, bob gains 3 %: he has the better return, she the better difference."""
    await listed(h, "SPY", 390.0)
    h.market.set_quote("SPY", 400.0, open=395.0)
    competition = await compete(h, late_join=True, rank_by="excess_return")
    alice = await enter(h, competition, h.alice)
    h.clock.set(START)
    await live_tick(h)
    assert await differences(h, competition) == {h.alice: (1, 0.0)}
    await h.sim.orders.submit(h.alice, alice, buy(10))
    h.clock.advance(600)
    h.market.set_quote("SPY", 380.0, open=395.0)
    await live_tick(h)
    assert await differences(h, competition) == {h.alice: (1, 0.05)}
    bob = await enter(h, competition, h.bob)
    assert await differences(h, competition) == {h.alice: (1, 0.05), h.bob: (2, 0.0)}
    h.market.set_quote("AAA", 90.0, open=100.0)
    h.clock.advance(20)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, bob, buy(30))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.set_quote("SPY", 418.0, open=395.0)
    await h.sim.orders.submit(h.alice, alice, buy(1, type=OrderType.LIMIT, limit_price=D(1)))
    h.clock.set(END)
    await live_tick(h)
    # Alice bought at 100 and is back at 0 %, bob gained 30 * 10 = 3 %.
    final = {h.alice: (1, -0.045), h.bob: (2, -0.07)}
    assert await differences(h, competition) == final
    h.market.set_quote("SPY", 800.0, open=395.0)
    h.clock.set(datetime(2024, 12, 3, 16, 0, tzinfo=UTC))
    await live_tick(h)
    assert await differences(h, competition) == final


async def test_the_difference_in_a_replay_includes_dividends_and_starts_at_the_session_of_joining(h: Harness) -> None:
    """Closes of the index from the day before the first session on: 100, 100, 110, 99 with 1.10 paid, 110."""
    h.market.set_bars("AAA", date(2024, 5, 31), [100] * 6)
    await h.market.add_instrument("SPY")
    days = h.market.set_bars("SPY", date(2024, 5, 31), [100, 100, 110, 99, 110, 121])
    h.market.add_action("SPY", days[3], "dividend", 1.1)
    competition = await compete(h, **REPLAY, late_join=True)
    await enter(h, competition, h.alice)
    world_id = (await seen(h, competition)).world.id
    await h.sim.replay.step(h.alice, world_id, 2)
    assert await differences(h, competition) == {h.alice: (1, -0.1)}
    await enter(h, competition, h.bob)
    await h.sim.replay.step(h.alice, world_id, 2)
    # (99 + 1.10) / 110 = 0.91 and 110 / 99 = 1.111111 since bob joined at 110.
    assert await differences(h, competition) == {
        h.alice: (1, round(1 - 1.1 * 0.91 * 110 / 99, 6)),
        h.bob: (1, round(1 - 0.91 * 110 / 99, 6)),
    }
    await h.sim.replay.step(h.alice, world_id, 5)
    assert await differences(h, competition) == {
        h.alice: (1, round(1 - 1.1 * 0.91 * 121 / 99, 6)),
        h.bob: (1, round(1 - 0.91 * 121 / 99, 6)),
    }


async def test_without_a_price_of_the_benchmark_the_return_decides(h: Harness) -> None:
    competition = await compete(h, late_join=True, rank_by="excess_return")
    await enter(h, competition, h.alice)
    h.clock.set(START)
    await live_tick(h)
    assert (await differences(h, competition)) == {h.alice: (1, None)}
    assert (await h.sim.competitions.standings(h.alice, competition)).ranked_by == "return"


async def test_while_nobody_could_trade_the_benchmark_has_not_moved(h: Harness) -> None:
    """The server is off from before the start until days after the end. The index has gained 5 percent meanwhile."""
    await listed(h, "SPY", 400.0)
    competition = await compete(h, late_join=True, rank_by="excess_return")
    await enter(h, competition, h.alice)
    h.market.set_quote("SPY", 500.0, open=495.0)
    await restart(h, FRIDAY_SESSION)
    await live_tick(h)
    assert (await seen(h, competition)).state == "settling", "waits for Monday's close of the benchmark"
    for day, price in ((MONDAY, 420.0), (date(2024, 12, 3), 430.0), (WEDNESDAY, 440.0), (THURSDAY, 450.0)):
        h.market.set_bar("SPY", day, price)
    h.clock.advance(60)
    await live_tick(h)
    assert (await seen(h, competition)).state == "finished"
    assert await differences(h, competition) == {h.alice: (1, 0.0)}


async def test_who_withdraws_is_valued_at_a_price_that_was_waited_for(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The figure stays in the standings for good: the price in memory, up to a minute old, is not enough."""
    h.clock.set(START - timedelta(hours=1))
    competition_id = await compete(h)
    account_id = await enter(h, competition_id, h.bob)
    h.clock.set(START + timedelta(minutes=1))
    await live_tick(h)
    await h.sim.orders.submit(h.bob, account_id, buy(10))
    h.clock.advance(20)
    await live_tick(h)
    h.market.set_quote("AAA", 50.0, open=100.0)
    h.clock.advance(20)
    assert (await h.sim.accounts.detail(h.bob, account_id)).valuation.equity == D(10_000)  # as its page shows it
    await h.sim.competitions.leave(h.bob, competition_id)
    async with h.db.read_session() as session:
        member = await session.get(CompetitionMember, (competition_id, h.bob))
    assert member is not None and member.withdrawn_equity == D(9500)


async def test_the_result_is_told_although_the_answer_to_its_commit_was_lost(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.clock.set(START - timedelta(hours=1))
    competition_id = await compete(h)
    await enter(h, competition_id, h.bob)
    h.clock.set(START + timedelta(minutes=1))
    await live_tick(h)
    told: list[tuple[int, str]] = []

    async def notify(user_id: int, kind: str, _title: str, _body: str, _ref: int | None) -> None:
        told.append((user_id, kind))

    write_session, lost = h.db.write_session, False

    @contextlib.asynccontextmanager
    async def lossy() -> AsyncIterator[Any]:
        nonlocal lost
        async with write_session() as session:
            yield session
        async with h.db.read_session() as session:
            row = await session.get(Competition, competition_id)
        if row is not None and row.status == "finished" and not lost:
            lost = True
            raise DatabaseUnavailable("lost during the commit")

    monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.01)
    monkeypatch.setattr(h.sim.competitions.clock, "notify", notify)
    monkeypatch.setattr(h.db, "write_session", lossy)
    h.clock.set(END + timedelta(minutes=1))
    await live_tick(h)
    await live_tick(h)
    assert lost
    assert sorted(told) == [(user_id, "competition_finished") for user_id in sorted((h.alice, h.bob))]
