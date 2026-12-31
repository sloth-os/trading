"""A split becomes known while the accounts are being closed one after the other. What was booked before counts with the
old number of shares and is made right later, what is booked afterwards has to know the split already."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.engine.types import OrderRequest, Side
from app.sim import live
from tests.integration.sim.support import open_account
from tests.integration.sim.test_live_cycle import CLOSE, LIVE, listed
from tests.unit.sim.fakes import Harness

TUESDAY = date(2024, 12, 3)
EVENING = CLOSE + timedelta(minutes=20, seconds=5)
EARLY = datetime(2024, 12, 3, 9, 0, 5, tzinfo=UTC)
OPENED = datetime(2024, 12, 3, 15, 0, tzinfo=UTC)
#: What a closing pass over three accounts awaits, and a little more.
STEPS = 26


class Moment:
    """Runs ``event`` beside the live cycle when that comes to the n-th of the awaits that are watched."""

    def __init__(self, step: int, event: Callable[[], Any]) -> None:
        self._left, self._event = step, event
        self.task: asyncio.Task[Any] | None = None
        self.where = ""

    async def pass_by(self, name: str) -> None:
        self._left -= 1
        if self._left == -1:
            self.where, self.task = name, asyncio.create_task(self._event())
            for _ in range(3):  # it comes as far as it can without what the cycle holds
                await asyncio.sleep(0)

    def watch(self, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
        original = getattr(owner, name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            await self.pass_by(name)
            result = await original(*args, **kwargs)
            await self.pass_by(f"{name}, answered")
            return result

        monkeypatch.setattr(owner, name, call)

    def watch_sessions(self, monkeypatch: pytest.MonkeyPatch, db: Any) -> None:
        for name in ("write_session", "read_session"):
            original = getattr(db, name)

            @contextlib.asynccontextmanager
            async def session(original: Any = original, name: str = name) -> AsyncIterator[Any]:
                await self.pass_by(name)
                async with original() as found:
                    yield found

            monkeypatch.setattr(db, name, session)


@pytest.mark.parametrize("step", range(STEPS))
async def test_every_account_gets_the_dividend_of_its_old_shares(
    h: Harness, monkeypatch: pytest.MonkeyPatch, step: int
) -> None:
    """Fifty shares pay one dollar each on the ex-date of a split. Until that is known the dividend, stated per new
    share, is taken for one per old share. Whenever it is told, everybody ends up with what the day has earned."""
    ratio = 2.0 if step % 2 else 0.1
    await listed(h)
    h.market.set_quote("AAA", 100.0, open=100.0)
    h.market.closes_after = timedelta(minutes=20)
    await h.sim.live.tick()
    accounts = []
    for side in (Side.BUY, Side.SELL, Side.BUY):
        settings = {"allow_short": True, "borrow_rate_apr": "0"}
        opened = await open_account(h, h.alice, LIVE, cash="10000", kind="margin", settings=settings)
        accounts.append(opened.account.id)
        await h.sim.orders.submit(h.alice, accounts[-1], OrderRequest("AAA", side, qty=Decimal(50)))
    h.clock.advance(20)
    assert (await h.sim.live.tick()).fills == 3
    h.market.add_action("AAA", TUESDAY, "dividend", 1.0 / ratio)

    async def tell() -> None:
        await h.market.announce_split(h.market.add_action("AAA", TUESDAY, "split", ratio))

    moment = Moment(step, tell)
    with monkeypatch.context() as patch:
        moment.watch_sessions(patch, h.db)
        for owner, names in ((h.market, ("quotes", "closing_quotes", "bars", "actions")), (live, ("load_state",))):
            for name in names:
                moment.watch(patch, owner, name)
        h.clock.set(EVENING)
        h.market.set_quote("AAA", 100.0, open=100.0, ts=CLOSE)
        await h.sim.live.tick()
    await (moment.task or tell())

    for now, price, made in (
        (EVENING + timedelta(seconds=15), 100.0, CLOSE),
        (EARLY, 100.0, CLOSE),
        (OPENED, 99.0 / ratio, OPENED),
    ):
        h.clock.set(now)
        h.market.set_quote("AAA", price, open=price, ts=made)
        await h.sim.live.tick()
        await h.sim.live.tick()
        found = [await h.sim.accounts.detail(h.alice, account) for account in accounts]
        assert [item.valuation.equity for item in found] == [Decimal(10_000)] * 3, (now, moment.where)
    curves = [[point.equity for point in await h.sim.accounts.equity(h.alice, account)] for account in accounts]
    assert all(set(curve) == {Decimal(10_000)} for curve in curves), moment.where
