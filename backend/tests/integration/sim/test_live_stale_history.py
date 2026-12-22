"""The catch-up after downtime when the stored daily bars are old, or on another basis than the books."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from tests.integration.sim.test_live_cycle import listed
from tests.integration.sim.test_live_downtime import (
    BACK,
    MISSED,
    MONDAY,
    MONDAY_EVENING,
    THURSDAY,
    TUESDAY,
    WEDNESDAY,
    closing_values,
    held_since_monday,
    missed_bars,
    restart,
    tick,
)
from tests.unit.sim.fakes import Harness

D = Decimal


@pytest.fixture(autouse=True)
async def monday(h: Harness) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    await h.sim.live.tick()


@pytest.mark.parametrize("quoted", [True, False])
async def test_bars_that_were_not_refreshed_for_days_are_no_closes(h: Harness, quoted: bool) -> None:
    """The daily closes of a running server come from quotes, so nobody may have asked for bars since the purchase.
    After downtime their source has not answered yet: the last stored bar is not the price of the missed days."""
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    h.market._bars["AAA"] = {}
    h.market.set_bars("AAA", date(2024, 11, 18), [55.0] * 5)
    h.market.set_quote("AAA", 104.0, open=104.0)
    await restart(h, BACK)
    if not quoted:
        # Only the price of Monday evening is known, as it was stored; no source has answered.
        h.market.frozen, h.market.sources_answer = True, False
    await h.sim.live.tick()
    assert set(await closing_values(h, account_id)) == {MONDAY}
    h.market.frozen, h.market.sources_answer = False, True
    await missed_bars(h, 101.0, 102.0, 103.0)
    await tick(h)
    values = await closing_values(h, account_id)
    assert [values[day] for day in MISSED] == [10_010.0, 10_020.0, 10_030.0]


async def test_an_instrument_that_has_stopped_trading_keeps_its_last_price(h: Harness) -> None:
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.market.set_quote("AAA", 100.0, open=100.0, ts=MONDAY_EVENING)
    await restart(h, datetime(2024, 12, 20, 16, 0, tzinfo=UTC))
    for _ in range(5):
        await tick(h, 300)
    values = await closing_values(h, account_id)
    assert values[date(2024, 12, 19)] == 10_000.0


async def test_missed_closes_before_the_split_of_today_are_on_the_basis_of_the_books(h: Harness) -> None:
    """Back in the night before the ex-date of a split, hours before the first trade on the new basis. The bars were
    adjusted at midnight already."""
    account_id = await held_since_monday(h)
    h.clock.set(MONDAY_EVENING)
    await h.sim.live.tick()
    h.market.set_bar("AAA", MONDAY, 50.0)
    h.market.set_bar("AAA", TUESDAY, 50.5)
    h.market.set_bar("AAA", WEDNESDAY, 51.0)
    h.market.add_action("AAA", THURSDAY, "split", 2.0)
    h.market.set_quote("AAA", 102.0, open=101.0, ts=datetime(2024, 12, 4, 21, 0, tzinfo=UTC))
    await restart(h, datetime(2024, 12, 5, 7, 0, tzinfo=UTC))  # 02:00 in New York
    await h.sim.live.tick()
    await tick(h)
    assert set(await closing_values(h, account_id)) == {MONDAY}
    h.market.set_quote("AAA", 52.0, open=52.0)
    h.clock.set(datetime(2024, 12, 5, 15, 0, tzinfo=UTC))
    await tick(h)
    detail = await h.sim.accounts.detail(h.alice, account_id)
    assert detail.positions[0].qty == D(20) and detail.valuation.equity == D("10040.00")
    values = await closing_values(h, account_id)
    assert values[TUESDAY] == 10_010.0 and values[WEDNESDAY] == 10_020.0
