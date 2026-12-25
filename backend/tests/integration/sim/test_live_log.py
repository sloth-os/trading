"""What the live cycle writes into the log while it has to wait: the operator is told once, not with every tick and not
for every account."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.identity import User
from app.db.models.sim import Account
from app.db.postgres import DatabaseUnavailable
from tests.integration.sim.support import open_account
from tests.integration.sim.test_competitions import compete, enter, live_tick
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed, market_buy
from tests.unit.sim.fakes import Harness

SETTLED = CLOSE + timedelta(minutes=20, seconds=5)
MONDAY = date(2024, 12, 2)


@pytest.fixture(autouse=True)
async def market(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    caplog.set_level("INFO", logger="app.sim")


def said(caplog: pytest.LogCaptureFixture, what: str = "") -> list[str]:
    return [text for record in caplog.records if what in (text := record.getMessage())]


async def holders(h: Harness, number: int) -> list[int]:
    accounts = []
    for _ in range(number):
        accounts.append((await open_account(h, h.alice, LIVE)).account.id)
        await h.sim.orders.submit(h.alice, accounts[-1], market_buy(5))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == number
    return accounts


async def test_a_night_with_silent_sources_is_one_line(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    competition = await compete(h, start_at=h.clock.now + timedelta(seconds=10), end_at=CLOSE)
    account = await enter(h, competition, h.alice)
    h.clock.advance(20)
    await live_tick(h)
    await h.sim.orders.submit(h.alice, account, market_buy(5))
    h.clock.advance(20)
    await live_tick(h)
    [own] = await holders(h, 1)
    h.market.frozen, h.market.sources_answer = True, False
    for minutes in range(21, 81):
        h.clock.set(CLOSE + timedelta(minutes=minutes))
        await live_tick(h)
    assert len(said(caplog, "wait for the closing prices")) == 1
    assert len(said(caplog, "waits for its settlement")) == 1
    # The next evening is another matter.
    h.market.frozen, h.market.sources_answer = False, True
    h.market.set_bar("AAA", MONDAY, 100.0)
    h.clock.set(datetime(2024, 12, 3, 15, 0, tzinfo=UTC))
    h.market.set_quote("AAA", 100.0, open=100.0)
    await live_tick(h)
    async with h.db.read_session() as session:
        assert (await session.get_one(Account, own)).last_bar_ts == datetime(2024, 12, 2, tzinfo=UTC)
    h.market.frozen, h.market.sources_answer = True, False
    for minutes in (26, 27, 28):
        h.clock.set(CLOSE + timedelta(days=1, minutes=minutes))
        await live_tick(h)
    assert len(said(caplog, "wait for the closing prices")) == 2


async def test_an_absent_database_is_one_line(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    accounts = await holders(h, 8)
    write, calls = h.db.write_session, 0

    @contextlib.asynccontextmanager
    async def away_after_the_third() -> AsyncIterator[AsyncSession]:
        nonlocal calls
        calls += 1
        if 3 < calls <= 20:  # what has to be stored is tried again until it is
            raise DatabaseUnavailable("no connection")
        async with write() as session:
            yield session

    monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.01)
    monkeypatch.setattr(h.db, "write_session", away_after_the_third)
    h.clock.set(SETTLED)
    with contextlib.suppress(DatabaseUnavailable):
        await h.sim.live.tick()
    assert said(caplog) == ["live session close waits for the database: no connection"]
    h.clock.advance(20)
    await h.sim.live.tick()
    async with h.db.read_session() as session:
        rows = await session.scalars(select(Account.last_bar_ts).where(Account.id.in_(accounts)))
        assert set(rows) == {datetime(2024, 12, 2, tzinfo=UTC)}


async def test_a_user_who_is_deleted_during_the_close_is_no_error(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await holders(h, 1)
    read = h.sim.live._actions_between

    async def deleted_meanwhile(*args: Any, **options: Any) -> Any:
        found = await read(*args, **options)
        async with h.db.write_session() as session:
            await session.execute(delete(User).where(User.id == h.alice))
        return found

    monkeypatch.setattr(h.sim.live, "_actions_between", deleted_meanwhile)
    h.clock.set(SETTLED)
    await h.sim.live.tick()
    h.clock.advance(20)
    await h.sim.live.tick()
    assert said(caplog) == []
