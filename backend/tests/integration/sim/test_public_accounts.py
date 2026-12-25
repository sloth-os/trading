"""Accounts on the public leaderboard: what counts there is trading that everybody could follow from the publication on, and
how many records a trader has begun is shown next to the result."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.errors import AppError, Conflict, ValidationFailed
from app.db.models.sim import Account
from app.engine.types import OrderRequest, OrderType, Side, TimeInForce
from app.marketdata.types import CALENDAR_24X7
from app.sim.accounts import AccountCreate, AccountUpdate
from app.sim.leaderboard import MIN_SESSIONS, Leaderboard, Standings
from app.sim.mapping import AUTOMATION_KEY, PUBLIC_SINCE_KEY, RECORDS_KEY
from app.sim.orders import OrderRejected, OrderReplace
from tests.integration.sim.support import NO_COSTS, open_account
from tests.integration.sim.test_live_cycle import LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness

D = Decimal
COIN = "CCC-USD"
SETTLED = timedelta(minutes=20, seconds=5)
MONDAY = date(2024, 12, 2)
WEEKS = [date(2024, 12, day) for day in (2, 3, 4, 5, 6, 9, 10, 11, 12)]


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    await h.market.add_instrument(COIN, asset_class="crypto", calendar=CALENDAR_24X7)
    h.market.set_bars(COIN, date(2024, 11, 25), [(50.0, 50.0, 50.0, 50.0, 1e9)] * 7)
    h.market.set_quote(COIN, 50.0, open=50.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()


async def bought(h: Harness, account: int, qty: int, symbol: str = "AAA") -> None:
    await h.sim.orders.submit(h.alice, account, market_buy(qty, symbol))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1


async def close(h: Harness, day: date, price: float) -> None:
    h.market.set_quote("AAA", price, open=price)
    h.clock.set(datetime(day.year, day.month, day.day, 21, tzinfo=UTC) + SETTLED)
    assert (await h.sim.live.tick()).session_closed == day


async def opened(h: Harness, name: str = "Open", *, cash: int = 10_000, public: bool = True, **fields: Any) -> int:
    data = AccountCreate(
        name=name, world_id=LIVE, starting_cash=D(cash), is_public=public, **{"settings": NO_COSTS, **fields}
    )
    return (await h.sim.accounts.create(h.alice, data)).account.id


async def ranking(h: Harness) -> Standings:
    return await Leaderboard(h.db, risk_free_rate=h.market.risk_free_rate, clock=h.clock).standings("all")


async def publish(h: Harness, account: int, public: bool = True) -> None:
    await h.sim.accounts.update(h.alice, account, AccountUpdate(is_public=public))


# ---------------------------------------------------------------------- the record


async def test_the_record_begins_with_the_first_close_after_the_publication(h: Harness) -> None:
    """90 shares gain ten dollars each in private. In public they gain one more, and that is what counts."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account, 90)
    await close(h, MONDAY, 110.0)
    await publish(h, account)
    for number, day in enumerate(WEEKS[1:]):
        await close(h, day, 110.0 if number == 0 else 111.0)
        board = await ranking(h)
        if number < MIN_SESSIONS:
            assert (board.entries, board.pending) == ((), ((account, h.alice),)), day
    [entry] = board.entries
    assert entry.standing.return_pct == pytest.approx(10_990 / 10_900 - 1)
    assert entry.standing.age_sessions == len(WEEKS) - 2
    assert entry.standing.since_ts == datetime(2024, 12, 3, 21, 0, tzinfo=UTC)
    # The page of the account goes on telling all of it.
    assert (await h.sim.accounts.performance(h.alice, account)).metrics.total_return == pytest.approx(0.099)


async def test_who_leaves_the_leaderboard_and_comes_back_starts_over(h: Harness) -> None:
    account = (await open_account(h, h.alice, LIVE)).account.id
    await publish(h, account)
    await bought(h, account, 90)
    for day in WEEKS[:7]:
        await close(h, day, 90.0)
    assert [entry.account_id for entry in (await ranking(h)).entries] == [account]
    await publish(h, account)  # it is public already: nothing changes
    assert [entry.account_id for entry in (await ranking(h)).entries] == [account]
    await publish(h, account, False)
    await publish(h, account)
    board = await ranking(h)
    assert (board.entries, board.pending) == ((), ((account, h.alice),))


async def test_an_account_that_is_opened_in_public_counts_from_its_opening(h: Harness) -> None:
    account = await opened(h)
    await bought(h, account, 90)
    for day in WEEKS[:5]:
        await close(h, day, 105.0)
    [entry] = (await ranking(h)).entries
    assert entry.standing.return_pct == pytest.approx(0.045)


async def test_a_reset_begins_a_new_record_and_only_the_service_writes_its_notes(h: Harness) -> None:
    account = (await open_account(h, h.alice, LIVE)).account.id
    await publish(h, account)

    async def notes() -> dict[str, object]:
        async with h.db.write_session() as session:
            row = await session.get(Account, account)
            assert row is not None
            row.settings = {**row.settings, AUTOMATION_KEY: {"kind": "bot", "ref_id": "7"}}
            return dict(row.settings)

    since = (await notes())[PUBLIC_SINCE_KEY]
    h.clock.advance(60)
    await h.sim.accounts.update(h.alice, account, AccountUpdate(name="Other", settings={"spread_bps": "3"}))
    changed = await notes()
    assert (changed[PUBLIC_SINCE_KEY], changed["spread_bps"]) == (since, "3")
    with pytest.raises(AppError) as failure:
        await h.sim.accounts.update(h.alice, account, AccountUpdate(settings={PUBLIC_SINCE_KEY: "2000-01-01T00:00:00"}))
    assert failure.value.code == "invalid_settings"
    detail = await h.sim.accounts.reset(h.alice, account)
    assert detail.account.is_public and PUBLIC_SINCE_KEY not in detail.account.settings
    assert detail.automation is not None and detail.automation.ref_id == "7"


# ---------------------------------------------------------------------- the attempts

OTHERS = {
    "reset": 2,
    "private and public again": 2,
    "closed and another one opened": 2,
    "another one that was closed while nobody saw it": 2,
    "another one that is private": 1,
    "a private one that was reset": 1,
    "refused": 1,
}


@pytest.mark.parametrize("way", OTHERS)
async def test_the_ranking_tells_how_many_records_a_trader_has_begun(h: Harness, way: str) -> None:
    """Whoever starts over again and again, or tries many accounts, has a good one among them by chance."""
    account = await opened(h)
    match way:
        case "reset":
            await h.sim.accounts.reset(h.alice, account)
        case "private and public again":
            await publish(h, account, False)
            await publish(h, account)
        case "closed and another one opened":
            await h.sim.accounts.close(h.alice, account)
            account = await opened(h, "Second")
        case "another one that was closed while nobody saw it":
            await h.sim.accounts.close(h.alice, await opened(h, "Second"))
        case "another one that is private":
            await opened(h, "Second", public=False)
        case "a private one that was reset":
            await h.sim.accounts.reset(h.alice, await opened(h, "Second", public=False))
        case "refused":
            with pytest.raises(ValidationFailed):
                await h.sim.accounts.reset(h.alice, account, starting_cash=D(999))
            with pytest.raises(ValidationFailed):
                await opened(h, "Second", cash=999)
    for day in WEEKS[:5]:
        await close(h, day, 100.0)
    [entry] = (await ranking(h)).entries
    assert (entry.account_id, entry.attempts) == (account, OTHERS[way])


async def test_accounts_from_before_the_count_have_begun_one_record(h: Harness) -> None:
    shown, left, never = [await opened(h, name) for name in ("A", "B", "C")]
    async with h.db.write_session() as session:
        for account in (shown, left, never):
            row = await session.get(Account, account)
            assert row is not None
            row.is_public = account == shown
            since = {PUBLIC_SINCE_KEY: h.clock.now.isoformat()} if account == left else {}
            row.settings = {**{key: value for key, value in row.settings.items() if key != RECORDS_KEY}, **since}
    for day in WEEKS[:6]:
        await close(h, day, 100.0)
    assert [entry.attempts for entry in (await ranking(h)).entries] == [2]
    await publish(h, left)
    await h.sim.accounts.reset(h.alice, shown)
    for day in WEEKS[6:]:
        await close(h, day, 100.0)
    for day in (13, 16, 17):
        await close(h, date(2024, 12, day), 100.0)
    assert [entry.attempts for entry in (await ranking(h)).entries] == [4, 4]


# ---------------------------------------------------------------------- what it may be and hold


async def test_an_account_begins_there_with_at_least_a_thousand_dollars(h: Harness) -> None:
    """Rounding to cents alone earns something on an account of a few dollars."""
    small = await opened(h, cash=999, public=False)
    for refused in (opened(h, cash=999), publish(h, small)):
        with pytest.raises(ValidationFailed) as failure:
            await refused
        assert failure.value.code == "leaderboard_equity" and "1,000 dollars" in str(failure.value)
    await h.sim.accounts.deposit(h.alice, small, D(1))
    await publish(h, small)
    await bought(h, small, 1)
    with pytest.raises(ValidationFailed):
        await h.sim.accounts.reset(h.alice, small, starting_cash=D(999))  # would leave it in public with less
    with pytest.raises(ValidationFailed):
        await h.sim.accounts.reset(h.alice, small)  # it was opened with 999
    assert len((await h.sim.accounts.detail(h.alice, small)).positions) == 1
    await h.sim.accounts.reset(h.alice, small, starting_cash=D(1000))
    assert (await h.sim.accounts.detail(h.alice, small)).valuation.cash == D(1000)


async def test_generated_instruments_have_no_place_beside_real_prices(h: Harness) -> None:
    """Whoever knows the configuration of the server can compute their coming prices."""
    await h.market.add_instrument("SYN-ALFA", asset_class="synthetic")
    h.market.set_bars("SYN-ALFA", date(2024, 11, 25), [(10.0, 10.0, 10.0, 10.0, 1e9)] * 4)
    h.market.set_quote("SYN-ALFA", 10.0, open=10.0)
    private, public = await opened(h, "Private", public=False), await opened(h)
    await bought(h, private, 5, "SYN-ALFA")
    with pytest.raises(Conflict) as failure:
        await publish(h, private)
    assert failure.value.code == "not_for_leaderboard" and "SYN-ALFA (generated prices)" in str(failure.value)
    with pytest.raises(OrderRejected) as rejected:
        await h.sim.orders.submit(h.alice, public, market_buy(5, "SYN-ALFA"))
    assert rejected.value.code == "leaderboard_symbol_not_allowed"
    # Where all prices are generated they are the same for everybody; what an account has from there it can sell.
    h.market.mode = "synthetic"
    await bought(h, public, 5, "SYN-ALFA")
    waiting = OrderRequest("SYN-ALFA", Side.BUY, OrderType.LIMIT, qty=D(1), limit_price=D(5), tif=TimeInForce.GTC)
    order = (await h.sim.orders.submit(h.alice, public, waiting)).order.id
    h.market.mode = "live"
    with pytest.raises(OrderRejected) as rejected:
        await h.sim.orders.replace(h.alice, public, order, OrderReplace(limit_price=D(9)))
    assert rejected.value.code == "leaderboard_symbol_not_allowed"
    await h.sim.orders.close_position(h.alice, public, "SYN-ALFA")
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1


async def test_what_the_liquidity_guard_refuses_does_not_get_there_from_before(h: Harness) -> None:
    """A price is only one as long as the simulated trade is small against the real ones."""
    await h.market.add_instrument("PENNY")
    h.market.set_bars("PENNY", date(2024, 11, 25), [(0.5, 0.5, 0.5, 0.5, 1e9)] * 4)
    h.market.set_quote("PENNY", 0.5, open=0.5)
    h.market.set_bars("AAA", date(2024, 11, 25), [(100.0, 100.0, 100.0, 100.0, 500.0)] * 4)
    account = (await open_account(h, h.alice, LIVE)).account.id
    await bought(h, account, 10, "PENNY")
    await bought(h, account, 45)
    order = await h.sim.orders.submit(
        h.alice, account, OrderRequest("AAA", Side.BUY, OrderType.LIMIT, qty=D(6), limit_price=D(50))
    )
    with pytest.raises(Conflict) as failure:
        await publish(h, account)
    assert failure.value.details["symbols"] == {
        "AAA": "position above 10% of the average daily volume",
        "PENNY": "price below 1.00",
    }
    detail = await h.sim.accounts.detail(h.alice, account)
    assert not detail.account.is_public and RECORDS_KEY not in detail.account.settings
    await h.sim.orders.close_position(h.alice, account, "PENNY")
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    await h.sim.orders.replace(h.alice, account, order.order.id, OrderReplace(qty=D(5)))
    await publish(h, account)
    # There, neither a new order nor a changed one makes more of it.
    with pytest.raises(OrderRejected) as rejected:
        await h.sim.orders.submit(h.alice, account, market_buy(1))
    assert rejected.value.code == "liquidity_guard"
    with pytest.raises(OrderRejected) as rejected:
        await h.sim.orders.replace(h.alice, account, order.order.id, OrderReplace(qty=D(6)))
    assert rejected.value.code == "liquidity_guard"
    await h.sim.orders.replace(h.alice, account, order.order.id, OrderReplace(qty=D(4)))
    await h.sim.orders.submit(h.alice, account, market_buy(1))


async def test_an_order_from_the_moment_of_the_publication_is_not_accepted_unseen(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was prepared for the private account, without the volume that the guard has to know."""
    h.market.set_bars("AAA", date(2024, 11, 25), [(100.0, 100.0, 100.0, 100.0, 10.0)] * 4)
    account = (await open_account(h, h.alice, LIVE)).account.id
    prepare = h.sim.orders._prepare

    async def published_meanwhile(*args: Any) -> Any:
        prepared = await prepare(*args)
        await publish(h, account)
        return prepared

    monkeypatch.setattr(h.sim.orders, "_prepare", published_meanwhile)
    with pytest.raises(Conflict) as failure:
        await h.sim.orders.submit(h.alice, account, market_buy(50))
    assert failure.value.code == "account_changed"
    assert (await h.sim.accounts.detail(h.alice, account)).open_orders == 0


# ---------------------------------------------------------------------- payments


@pytest.mark.parametrize("held", ["AAA", COIN, None])
async def test_no_money_moves_while_an_account_is_public(h: Harness, held: str | None) -> None:
    """The price that counts here follows the real one with a delay: a payment in between would spread or concentrate a
    result that is known already. A thousand small ones a day would add up."""
    account = await opened(h)
    if held is not None:
        await bought(h, account, 10, held)
    before = (await h.sim.accounts.detail(h.alice, account)).valuation.cash
    for pay in (h.sim.accounts.deposit, h.sim.accounts.withdraw):
        with pytest.raises(Conflict) as failure:
            await pay(h.alice, account, D(100))
        assert failure.value.code == "public_account" and "off the leaderboard first" in str(failure.value)
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.cash == before
    await publish(h, account, False)
    await h.sim.accounts.deposit(h.alice, account, D(100))
    await publish(h, account)
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.cash == before + 100
    assert (await ranking(h)).pending == ((account, h.alice),)


async def test_a_margin_call_is_paid_off_the_leaderboard(h: Harness) -> None:
    """Nobody is held there: the account leaves with one click, takes the money and may come back with a new record."""
    rules = {**NO_COSTS, "allow_short": True}
    account = await opened(h, kind="margin", settings=rules)
    await bought(h, account, 190)
    h.market.set_quote("AAA", 60.0, open=100.0)
    h.clock.advance(300)
    await h.sim.live.tick()
    assert (await h.sim.accounts.detail(h.alice, account)).in_margin_call
    await publish(h, account, False)
    await h.sim.accounts.deposit(h.alice, account, D(5_000))
    assert not (await h.sim.accounts.detail(h.alice, account)).in_margin_call
    await publish(h, account)
    h.clock.advance(20)
    await h.sim.live.tick()
    [position] = (await h.sim.accounts.detail(h.alice, account)).positions
    assert position.qty == 190
