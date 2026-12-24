"""The dividend of the next session. It is on the balance from the close on, and prices contain it until the share goes ex:
nobody is worth more in between, wherever the value is shown, and no day, no payment and no limit takes it for a gain or
a loss."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.risk import _day_start_equity
from app.engine.types import OrderRequest, Side
from tests.integration.sim.support import assert_books_reconcile, open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed, market_buy
from tests.integration.sim.test_live_downtime import closing_values, restart
from tests.unit.sim.fakes import Harness

D = Decimal
MONDAY, TUESDAY = date(2024, 12, 2), date(2024, 12, 3)
SETTLED = timedelta(minutes=20)
EVENING = CLOSE + SETTLED + timedelta(seconds=5)
NIGHT = datetime(2024, 12, 3, 6, 0, tzinfo=UTC)
#: After 4:00 in New York, when the share goes ex, but before anybody has traded it.
MORNING = datetime(2024, 12, 3, 14, 29, tzinfo=UTC)
OPENED = datetime(2024, 12, 3, 15, 0, tzinfo=UTC)
TUESDAY_EVENING = datetime(2024, 12, 3, 21, 20, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def market(h: Harness) -> None:
    """A share at 100 that pays 2 dollars on Tuesday."""
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.add_action("AAA", TUESDAY, "dividend", 2.0)
    h.market.closes_after = SETTLED
    await h.sim.live.tick()


async def holding(h: Harness, qty: int, cash: str = "1000") -> int:
    """A margin account that has bought ``qty`` shares at 100, or sold them short."""
    settings = {"allow_short": True, "borrow_rate_apr": "0"}
    account = (await open_account(h, h.alice, LIVE, cash=cash, kind="margin", settings=settings)).account.id
    side = Side.BUY if qty > 0 else Side.SELL
    await h.sim.orders.submit(h.alice, account, OrderRequest("AAA", side, qty=D(abs(qty))))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 1
    return account


async def at(h: Harness, moment: datetime, price: float | None = None) -> None:
    """``price`` is that of the first trade of a session; without one the share rests at its closing price."""
    h.clock.set(moment)
    if price is None:
        h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
    else:
        h.market.set_quote("AAA", price, open=price)
    await h.sim.live.tick()


@pytest.mark.parametrize("off", [False, True], ids=["running", "off for the night"])
@pytest.mark.parametrize("qty", [5, -5])
async def test_no_day_gains_or_loses_by_it(h: Harness, qty: int, off: bool) -> None:
    account = await holding(h, qty)
    if off:
        h.market.set_bar("AAA", MONDAY, 100.0)
        h.market.set_quote("AAA", 98.0, open=98.0)
        await restart(h, OPENED)
    else:
        await at(h, EVENING)
    await at(h, OPENED, 98.0)
    await at(h, TUESDAY_EVENING, 98.0)
    assert await closing_values(h, account) == {MONDAY: 1_000.0, TUESDAY: 1_000.0}
    metrics = (await h.sim.accounts.performance(h.alice, account)).metrics
    assert (metrics.total_return, metrics.max_drawdown) == (0.0, 0.0)
    detail = await h.sim.accounts.detail(h.alice, account)
    assert detail.valuation.cash == 1_000 - 100 * qty + 2 * qty
    await assert_books_reconcile(h, account)


@pytest.mark.parametrize("qty", [5, -5])
async def test_every_page_shows_the_same_value_until_and_after_the_share_goes_ex(h: Harness, qty: int) -> None:
    account = await holding(h, qty)
    for moment, first_trade in ((EVENING, None), (NIGHT, None), (MORNING, None), (OPENED, 98.0)):
        await at(h, moment, first_trade)
        page = await h.sim.accounts.detail(h.alice, account)
        [listed_] = await h.sim.accounts.list(h.alice)
        ticket = await h.sim.orders.preview(h.alice, account, market_buy(1))
        assert page.valuation.equity == listed_.valuation.equity == D("1000.00"), moment
        assert page.valuation.buying_power == ticket.buying_power_before, moment
        [position] = page.positions
        assert (position.mark, position.market_value) == (D(98), D(98 * qty)), moment
        # The page can say why its price is not that of the quote.
        assert position.dividend_ahead == (D(2 * qty) if first_trade is None else None), moment
    chart = await h.sim.accounts.equity(h.alice, account, range_="1d")
    assert {point.equity for point in chart if point.ts > CLOSE} == {1_000.0}


@pytest.mark.parametrize("paid", [9_000, 100_000_000])
@pytest.mark.parametrize("moment", [CLOSE + timedelta(minutes=5), EVENING + timedelta(minutes=5), NIGHT, MORNING])
async def test_money_for_the_time_in_between_earns_nothing(h: Harness, moment: datetime, paid: int) -> None:
    account = await holding(h, 5)
    await at(h, CLOSE + timedelta(minutes=1))
    if moment > EVENING:
        await at(h, EVENING)
    await at(h, moment)
    await h.sim.accounts.deposit(h.alice, account, D(paid))
    await at(h, max(moment, EVENING) + timedelta(seconds=30))
    await at(h, OPENED, 98.0)
    await h.sim.accounts.withdraw(h.alice, account, D(paid))
    await at(h, TUESDAY_EVENING, 98.0)
    report = await h.sim.accounts.performance(h.alice, account)
    assert report.metrics.total_return == pytest.approx(0.0, abs=1e-9)


async def test_it_is_no_loss_of_the_day_for_an_agent(h: Harness) -> None:
    """A special dividend of ten percent: the agent that stops at a loss of five percent a day goes on."""
    h.market._actions["AAA"].clear()
    h.market.add_action("AAA", TUESDAY, "dividend", 10.0)
    account = await holding(h, 95, cash="10000")
    await at(h, EVENING)
    await at(h, OPENED, 90.0)
    ctx: Any = SimpleNamespace(simulator=h.sim, user_id=h.alice, as_of=OPENED)
    present = (await h.sim.accounts.detail(h.alice, account)).valuation.equity
    assert await _day_start_equity(ctx, account) == float(present) == 10_000.0
