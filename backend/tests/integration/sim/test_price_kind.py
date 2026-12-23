"""Accounts keep the kind of prices they were opened with: what stands still, and what goes on afterwards."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.errors import Conflict
from app.db.models.sim import LIVE_WORLD_ID, Account, EquitySnapshot, Position, World
from app.engine.types import OrderRequest, Side, TimeInForce
from app.sim.accounts import AccountUpdate
from app.sim.leaderboard import Leaderboard
from app.sim.price_kind import standstill
from tests.integration.sim.support import assert_books_reconcile, open_account, replay_world
from tests.integration.sim.test_competitions import END, START, compete, enter, live_tick, results
from tests.integration.sim.test_live_cycle import LIVE, bought, listed, market_buy
from tests.integration.sim.test_live_downtime import (
    BACK,
    MONDAY,
    MONDAY_EVENING,
    THURSDAY,
    TUESDAY,
    WEDNESDAY,
    close_of,
    closing_values,
    missed_bars,
    tick,
)
from tests.unit.sim.fakes import Harness

D = Decimal


@pytest.fixture(autouse=True)
async def monday(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    await h.sim.live.tick()


async def kind_of(h: Harness, account_id: int) -> str | None:
    async with h.db.read_session() as session:
        account = await session.get(Account, account_id)
        assert account is not None
        return account.price_kind


def switch(h: Harness, mode: str) -> None:
    """The mode of the market data changes while the simulator runs."""
    h.market.mode = mode
    h.sim.live.prices_changed()


@pytest.mark.parametrize(
    ("kind", "mode", "still"),
    [
        (None, "live", False),
        (None, "synthetic", False),
        (None, "hybrid", False),
        ("real", "live", False),
        ("real", "synthetic", True),
        ("real", "hybrid", True),
        ("generated", "synthetic", False),
        ("generated", "live", True),
        ("generated", "hybrid", True),
        ("mixed", "hybrid", False),
        ("mixed", "live", True),
        ("mixed", "synthetic", True),
    ],
)
def test_which_accounts_stand_still(kind: str | None, mode: str, still: bool) -> None:
    found = standstill(kind, mode)
    assert (found is not None) is still
    if found is not None:
        assert found.message.startswith("This account trades at")


async def test_the_first_accepted_order_binds_an_account(h: Harness) -> None:
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    assert await kind_of(h, account_id) is None
    with pytest.raises(Exception, match="buying power"):
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(100_000)))
    assert await kind_of(h, account_id) is None  # a rejected order holds nothing
    await bought(h, account_id, 1)
    assert await kind_of(h, account_id) == "real"
    await h.sim.accounts.reset(h.alice, account_id)
    h.market.mode = "synthetic"
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    assert await kind_of(h, account_id) == "generated"


async def test_generated_instruments_bind_nobody(h: Harness) -> None:
    await h.market.add_instrument("SYN-ALFA", asset_class="synthetic")
    h.market.set_quote("SYN-ALFA", 10.0, open=10.0)
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("SYN-ALFA", Side.BUY, qty=D(10)))
    await tick(h)
    assert await kind_of(h, account_id) is None
    for mode in ("synthetic", "hybrid", "live"):
        switch(h, mode)
        await tick(h)
        detail = await h.sim.accounts.detail(h.alice, account_id)
        assert detail.still is None and detail.positions[0].mark == D(10)


async def test_prices_of_two_kinds_never_meet_in_one_order(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mode changes between reading the price of an order and storing it."""
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    submit = h.sim.orders._engine_submit

    def changed_meanwhile(*args: object, **kwargs: object) -> object:
        h.market.mode = "synthetic"
        return submit(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(h.sim.orders, "_engine_submit", changed_meanwhile)
    with pytest.raises(Conflict) as refused:
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    assert refused.value.code == "prices_changed"
    orders, _ = await h.sim.orders.list(h.alice, account_id)
    assert orders == [] and await kind_of(h, account_id) is None


async def test_an_order_that_crosses_the_change_is_not_taken_by_a_bound_account(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mode changes after the account was found to trade and before the price of its order is read."""
    h.market.mode = "synthetic"
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 1)
    assert await kind_of(h, account_id) == "generated"
    prepare = h.sim.orders._prepare

    async def changed_meanwhile(*args: object, **kwargs: object) -> object:
        h.market.mode = "live"
        return await prepare(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(h.sim.orders, "_prepare", changed_meanwhile)
    with pytest.raises(Conflict) as refused:
        await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    assert refused.value.code == "price_kind_mismatch"
    assert len((await h.sim.orders.list(h.alice, account_id))[0]) == 1


@pytest.mark.parametrize("action", ["submit", "preview", "close_position"])
async def test_an_order_is_not_judged_by_prices_of_two_kinds(
    h: Harness, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """The mode changes after the holdings were priced: neither a refusal for want of buying power nor a stored
    order may come from the price of the other kind."""
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 10)
    prepare = h.sim.orders._prepare

    async def changed_meanwhile(*args: object, **kwargs: object) -> object:
        h.market.mode = "synthetic"
        h.market.set_quote("AAA", 1_000_000.0, open=1_000_000.0)
        h.market._quotes.clear()
        return await prepare(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(h.sim.orders, "_prepare", changed_meanwhile)
    wanted = "AAA" if action == "close_position" else OrderRequest("AAA", Side.BUY, qty=D(1))
    with pytest.raises(Conflict) as refused:
        await getattr(h.sim.orders, action)(h.alice, account_id, wanted)
    assert refused.value.code == "price_kind_mismatch"
    assert len((await h.sim.orders.list(h.alice, account_id))[0]) == 1


async def test_an_account_is_not_valued_at_prices_read_during_the_change(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 10)
    h.market.set_quote("AAA", 103.0, open=100.0)
    await tick(h, 301)
    quotes = h.market.quotes

    async def changed_meanwhile(symbols: list[str], **kwargs: object) -> object:
        h.market.mode = "synthetic"
        h.market.set_quote("AAA", 7.0, open=7.0)
        return await quotes(symbols, max_age=0.0)

    monkeypatch.setattr(h.market, "quotes", changed_meanwhile)
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.still is not None and detail.valuation.equity == D("10030.00")
    h.market.mode = "live"
    with pytest.raises(Conflict) as refused:
        await h.sim.accounts.deposit(h.alice, account_id, D(100))
    assert refused.value.code == "price_kind_mismatch"


async def test_an_account_stands_still_and_goes_on(h: Harness) -> None:
    account_id = (await open_account(h, h.alice, LIVE, kind="margin")).account.id
    await bought(h, account_id, 10)
    h.market.set_quote("AAA", 103.0, open=100.0)
    await tick(h, 301)
    waiting = OrderRequest("AAA", Side.SELL, qty=D(1), tif=TimeInForce.GTC)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    order_id = (await h.sim.orders.submit(h.alice, account_id, waiting)).order.id
    before = await h.sim.accounts.detail(h.alice, account_id)
    assert before.valuation.equity == D("10030.00")

    # From Tuesday on the prices are invented: far lower, which would be a margin call and fills.
    switch(h, "synthetic")
    h.market.set_quote("AAA", 7.0, open=7.0)
    h.clock.set(close_of(TUESDAY).replace(hour=15))
    for _ in range(3):
        report = await tick(h, 301)
        assert (report.symbols, report.fills, report.snapshots) == (0, 0, 0)
    h.clock.set(close_of(WEDNESDAY).replace(hour=22))
    await h.sim.live.tick()
    still = await h.sim.accounts.detail(h.alice, account_id)
    assert still.still is not None and (still.still.kind, still.still.current) == ("real", "generated")
    assert still.still.as_of == close_of(MONDAY)
    assert still.valuation.equity == before.valuation.equity and still.positions[0].mark == D(103)
    assert not still.in_margin_call and still.open_orders == 1
    assert (await h.sim.accounts.performance(h.alice, account_id)).benchmark is None

    refused = [
        h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1))),
        h.sim.orders.preview(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1))),
        h.sim.orders.cancel(h.alice, account_id, order_id),
        h.sim.orders.close_position(h.alice, account_id, "AAA"),
        h.sim.accounts.deposit(h.alice, account_id, D(100)),
        h.sim.accounts.update(h.alice, account_id, AccountUpdate(name="Other")),
        h.sim.automation.claim(account_id, "bot", 1),
    ]
    for call in refused:
        with pytest.raises(Conflict) as error:
            await call
        assert error.value.code == "price_kind_mismatch"

    # Real prices are back on Friday: the sessions in between are closed at their real prices, then it trades.
    h.market.set_bar("AAA", MONDAY, 103.0)
    await missed_bars(h, 104.0, 105.0, 106.0)
    h.market.set_quote("AAA", 107.0, open=106.5)
    h.clock.set(BACK)
    switch(h, "live")
    await tick(h)
    assert await closing_values(h, account_id) == {
        MONDAY: 10_030.0,
        TUESDAY: 10_040.0,
        WEDNESDAY: 10_050.0,
        THURSDAY: 10_060.0,
    }
    await tick(h)
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.still is None and detail.positions[0].qty == D(9)
    await assert_books_reconcile(h, account_id)


@pytest.mark.parametrize("way", ["close", "reset"])
async def test_the_owner_can_end_a_standstill(h: Harness, way: str) -> None:
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 10)
    h.market.set_quote("AAA", 103.0, open=100.0)
    await tick(h, 301)
    switch(h, "synthetic")
    h.market.set_quote("AAA", 7.0, open=7.0)
    await tick(h, 301)
    if way == "close":
        detail = await h.sim.accounts.close(h.alice, account_id)
        assert detail.account.status == "closed" and detail.valuation.equity == D("10030.00")
        return
    detail = await h.sim.accounts.reset(h.alice, account_id)
    assert detail.still is None and detail.valuation.equity == D("10000.00")
    await bought(h, account_id, 1)
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.positions[0].mark == D(7) and await kind_of(h, account_id) == "generated"


async def test_only_comparable_accounts_are_ranked(h: Harness) -> None:
    real = (await open_account(h, h.alice, LIVE, name="real")).account.id
    free = (await open_account(h, h.bob, LIVE, name="cash only")).account.id
    await bought(h, real, 1)
    async with h.db.write_session() as session:
        for account_id in (real, free):
            account = await session.get(Account, account_id)
            assert account is not None
            account.is_public = True
            for day in range(1, 8):
                stamp = close_of(date(2024, 11, day))
                session.add(EquitySnapshot(account_id=account_id, ts=stamp, kind="eod", equity=1.0, cash=1.0))
    board = Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock, mode=lambda: h.market.mode)
    assert {entry.account_id for entry in (await board.standings()).entries} == {real, free}
    h.market.mode = "synthetic"  # no invalidation is needed
    assert {entry.account_id for entry in (await board.standings()).entries} == {free}


async def test_automations_do_not_run_on_a_still_account(h: Harness) -> None:
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 1)
    await h.sim.automation.claim(account_id, "bot", 7)

    async def claims() -> dict[str, list[int]]:
        async with h.db.read_session() as session:
            return await h.sim.automation.claims_in(session, LIVE_WORLD_ID)

    assert await claims() == {"bot": [account_id]}
    h.market.mode = "synthetic"
    assert await claims() == {}
    # Stopping the bot needs no price, and closing the account needs the bot stopped.
    assert await h.sim.automation.cancel_automation_orders(account_id, user_id=h.alice) == 0
    assert await h.sim.automation.release(account_id, "bot", 7)
    await h.sim.accounts.close(h.alice, account_id)


async def test_a_silent_source_closes_and_values_nothing(h: Harness) -> None:
    """The latest quote is hours old when the session ends: it is not the close, however long that takes."""
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account_id, 10)
    h.market.sources_answer, h.market.frozen = False, True
    await tick(h, 301)
    assert (await tick(h, 301)).snapshots == 0
    h.clock.set(MONDAY_EVENING)
    for _ in range(4):
        await tick(h, 1200)
    assert await closing_values(h, account_id) == {}
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.still is None and detail.positions[0].mark == D(100)

    h.market.set_bar("AAA", MONDAY, 98.0)
    h.market.set_quote("AAA", 97.0, open=97.0)
    h.market.sources_answer, h.market.frozen = True, False
    h.clock.set(close_of(TUESDAY).replace(hour=16))
    await tick(h)
    assert await closing_values(h, account_id) == {MONDAY: 9_980.0}


async def test_a_real_split_reaches_a_still_account(h: Harness) -> None:
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    generated = (await open_account(h, h.bob, LIVE)).account.id
    await bought(h, account_id, 10)
    switch(h, "hybrid")
    async with h.db.write_session() as session:
        account = await session.get(Account, generated)
        assert account is not None
        account.price_kind = "generated"
        held = await session.scalar(select(Position).where(Position.account_id == account_id))
        assert held is not None
        session.add(
            Position(
                account_id=generated,
                instrument_id=held.instrument_id,
                symbol="AAA",
                qty=D(4),
                cost_basis=D(40),
                opened_ts=held.opened_ts,
            )
        )
    h.clock.set(close_of(TUESDAY).replace(hour=16))
    assert await h.sim.live.apply_split(h.market.add_action("AAA", TUESDAY, "split", 2.0)) == 1
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.positions[0].qty == D(20) and detail.positions[0].mark == D(50)
    assert detail.valuation.equity == D("10000.00")
    assert (await h.sim.accounts.detail(h.bob, generated)).positions[0].qty == D(4)


async def test_a_replay_with_a_still_account_does_not_move(h: Harness) -> None:
    h.market.set_bars("AAA", date(2024, 11, 1), [100.0] * 20)
    world = await replay_world(h, h.alice, start=date(2024, 11, 4))
    account_id = (await open_account(h, h.alice, world.id)).account.id
    await h.sim.orders.submit(h.alice, account_id, OrderRequest("AAA", Side.BUY, qty=D(1)))
    await h.sim.replay.step(h.alice, world.id)
    h.market.mode = "synthetic"
    for call in (h.sim.replay.step(h.alice, world.id), h.sim.replay.play(h.alice, world.id)):
        with pytest.raises(Conflict) as refused:
            await call
        assert refused.value.code == "price_kind_mismatch"
    h.market.mode = "live"
    await h.sim.replay.play(h.alice, world.id, speed=50)
    h.market.mode = "synthetic"  # auto-play stops by itself
    await h.sim.replay.wait(world.id)
    assert (await h.sim.worlds.view(h.alice, world.id)).status == "paused"


async def test_hybrid_records_the_kind_of_what_is_held(h: Harness) -> None:
    h.market.mode = "hybrid"
    account_id = (await open_account(h, h.alice, LIVE)).account.id
    await h.sim.orders.submit(h.alice, account_id, market_buy(1))
    assert await kind_of(h, account_id) == "mixed"
    async with h.db.read_session() as session:
        world = await session.get(World, LIVE_WORLD_ID)
        assert world is not None and world.settings["held_kinds"] == {"AAA": "real"}


async def test_a_competition_is_settled_at_its_own_kind_of_prices(h: Harness) -> None:
    """It ends while the server runs on invented prices: the standings are the last real ones, and the settlement
    waits for real closing prices however long that takes."""
    competition = await compete(h, late_join=True)
    trader, idle = await enter(h, competition, h.bob), await enter(h, competition, h.alice)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, trader, market_buy(50))
    assert await kind_of(h, idle) == "real"  # everybody plays at the same prices
    h.market.set_quote("AAA", 110.0, open=100.0)
    h.clock.advance(301)
    await live_tick(h)
    h.market.set_quote("AAA", 112.0, open=100.0)
    h.clock.advance(301)
    await live_tick(h)
    expected = {h.bob: (1, D("10100.00")), h.alice: (2, D("10000.00"))}
    assert await results(h, competition) == expected

    switch(h, "synthetic")
    h.market.set_quote("AAA", 7.0, open=7.0)
    h.clock.advance(60)
    await live_tick(h)
    shown = await h.sim.competitions.standings(h.alice, competition)
    assert shown.still is not None and shown.as_of < h.clock() and await results(h, competition) == expected
    for hours in range(1, 4):
        h.clock.set(END.replace(hour=END.hour + hours))
        await live_tick(h)
    assert (await h.sim.competitions.get(h.alice, competition)).state == "settling"
    assert await results(h, competition) == expected

    h.market.set_bar("AAA", MONDAY, 120.0)
    h.market.set_quote("AAA", 130.0, open=125.0)
    h.clock.set(close_of(TUESDAY).replace(hour=16))
    switch(h, "live")
    await live_tick(h)
    await live_tick(h)
    assert (await h.sim.competitions.get(h.alice, competition)).state == "finished"
    assert await results(h, competition) == {h.bob: (1, D("10500.00")), h.alice: (2, D("10000.00"))}


@pytest.mark.parametrize(
    ("step", "equity"),
    [
        ("_note_present", "10100.00"),  # nothing was noted at the end: the latest price after the return counts
        ("_live_prices", "10000.00"),
    ],
)
async def test_closing_prices_read_during_the_change_are_not_kept(
    h: Harness, monkeypatch: pytest.MonkeyPatch, step: str, equity: str
) -> None:
    """They are determined once, so prices of the other kind would decide the competition for good."""
    competition = await compete(h, late_join=True)
    trader = await enter(h, competition, h.bob)
    h.clock.set(START)
    await live_tick(h)
    await h.sim.orders.submit(h.bob, trader, market_buy(50))
    h.market.set_quote("AAA", 110.0, open=100.0)
    h.clock.advance(301)
    await live_tick(h)
    clock = h.sim.competitions.clock
    read = getattr(clock, step)

    async def changed_meanwhile(*args: object) -> object:
        h.market.mode = "synthetic"
        h.market.set_quote("AAA", 7.0, open=7.0)
        return await read(*args)

    monkeypatch.setattr(clock, step, changed_meanwhile)
    h.clock.set(END)
    await live_tick(h)
    assert (await h.sim.competitions.get(h.bob, competition)).state == "settling"
    monkeypatch.setattr(clock, step, read)
    h.market.set_quote("AAA", 112.0, open=100.0)
    h.clock.advance(60)
    switch(h, "live")
    await live_tick(h)
    assert (await h.sim.competitions.get(h.bob, competition)).state == "finished"
    assert await results(h, competition) == {h.bob: (1, D(equity))}
