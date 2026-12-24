"""Accounts on the public leaderboard: what counts there is what everybody could follow from the publication on, and money
that is paid in or out cannot be timed by what is known about prices that do not count yet."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.errors import AppError, Conflict
from app.db.models.sim import Account
from app.engine.types import OrderRequest, Side
from app.marketdata.types import CALENDAR_24X7
from app.sim.accounts import AccountCreate, AccountUpdate
from app.sim.leaderboard import MIN_SESSIONS, Leaderboard, Standings
from app.sim.mapping import AUTOMATION_KEY, PUBLIC_SINCE_KEY
from tests.integration.sim.support import NO_COSTS, open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed, market_buy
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
    data = AccountCreate(name="Open", world_id=LIVE, starting_cash=D(10_000), settings=NO_COSTS, is_public=True)
    account = (await h.sim.accounts.create(h.alice, data)).account.id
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


# ---------------------------------------------------------------------- payments

#: What has moved a share since its last price here is known to everybody, or will be before it counts here.
CLOSED = {
    "before the closing price is known": CLOSE + timedelta(minutes=5),
    "evening": CLOSE + SETTLED + timedelta(minutes=5),
    "night": datetime(2024, 12, 3, 7, 0, tzinfo=UTC),
    "before the opening": datetime(2024, 12, 3, 14, 25, tzinfo=UTC),
    "weekend": datetime(2024, 12, 7, 15, 0, tzinfo=UTC),
}


@pytest.mark.parametrize("moment", CLOSED.values(), ids=CLOSED.keys())
async def test_money_moves_only_while_the_shares_of_a_public_account_are_traded(h: Harness, moment: datetime) -> None:
    public, private = [(await open_account(h, h.alice, LIVE, name=name)).account.id for name in ("A", "B")]
    await publish(h, public)
    for account in (public, private):
        await bought(h, account, 10)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    h.clock.set(moment)
    await h.sim.live.tick()
    for pay in (h.sim.accounts.deposit, h.sim.accounts.withdraw):
        with pytest.raises(Conflict) as failure:
            await pay(h.alice, public, D(100))
        assert failure.value.code == "market_closed" and "while the exchanges are open" in str(failure.value)
        await pay(h.alice, private, D(100))
    assert (await h.sim.accounts.detail(h.alice, public)).valuation.cash == D(9_000)


async def test_the_first_price_of_the_session_has_to_be_there(h: Harness) -> None:
    """The exchange has opened, but the last price of the share is that of the evening before."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    await publish(h, account)
    await bought(h, account, 10)
    await h.sim.accounts.deposit(h.alice, account, D(100))  # in the session of Monday
    h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    h.clock.set(datetime(2024, 12, 3, 14, 30, 5, tzinfo=UTC))
    await h.sim.live.tick()
    with pytest.raises(Conflict):
        await h.sim.accounts.deposit(h.alice, account, D(100))
    h.market.set_quote("AAA", 97.0, open=97.0)
    h.clock.advance(60)
    await h.sim.live.tick()
    await h.sim.accounts.deposit(h.alice, account, D(100))
    assert (await h.sim.accounts.detail(h.alice, account)).valuation.cash == D(9_200)


async def test_a_public_account_without_shares_is_paid_at_any_time(h: Harness) -> None:
    """A coin has its price of the moment at night as well."""
    account = (await open_account(h, h.alice, LIVE)).account.id
    await publish(h, account)
    await bought(h, account, 10, COIN)
    for moment in CLOSED.values():
        h.clock.set(moment)
        await h.sim.live.tick()
        await h.sim.accounts.deposit(h.alice, account, D(100))
        await h.sim.accounts.withdraw(h.alice, account, D(100))
    await h.sim.orders.submit(h.alice, account, OrderRequest(COIN, Side.SELL, qty=D(10)))
