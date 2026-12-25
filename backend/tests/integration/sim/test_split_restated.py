"""The hours in which a price does not say on which side of a split it is: a source shows the row of Friday per new share
while the ex-date is still to come, the server comes back when the ex-date is over, or the split cannot be noted at once.
Nobody is worth more or less by it, and no order means something else than when it was given."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models.sim import CashTransaction, EquitySnapshot
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.marketdata.providers.base import UnavailableError
from app.marketdata.types import ActionData, InstrumentRef
from app.sim.competitions import CompetitionCreate
from tests.integration.sim.support import NO_COSTS
from tests.integration.sim.test_split_day import EX_DATE, FRIDAY, OPENING
from tests.integration.sim.test_split_night import CLOSED, EARLY, SATURDAY, SOON, Server, serve  # noqa: F401
from tests.unit.marketdata.fakes import price_on
from tests.unit.sim.fakes import make_user

D = Decimal
SUNDAY = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
#: The bell of the ex-date.
BELL = datetime(2026, 12, 21, 21, 0, tzinfo=UTC)
NOBODY = OPENING + timedelta(days=30)


async def holder_since_friday(server: Server, db: Database) -> tuple[int, float]:
    """An account that has bought 40 shares on Friday and was closed for the day, and its value."""
    server.user = await make_user(db, "alice")
    await server.start()
    account = await server.account()
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(account, Side.BUY, 40)
    for moment in (FRIDAY + timedelta(seconds=16), *(FRIDAY + timedelta(minutes=minutes) for minutes in (61, 81))):
        await server.tick(moment)
    await server.tick(CLOSED)
    return account, (await server.worth(account))[1]


def noted_from(server: Server, moment: datetime, ratio: float) -> None:
    """The history of the source lists the split from ``moment`` on."""
    ask = server.vendor.splits

    async def splits(instrument: InstrumentRef, *args: Any, **kwargs: Any) -> list[ActionData]:
        listed = server.clock.now >= moment
        server.vendor.split_list = [ActionData("AAPL", EX_DATE, "split", ratio, "vendor")] if listed else []
        return await ask(instrument, *args, **kwargs)

    server.vendor.splits = splits  # type: ignore[method-assign]


@pytest.mark.parametrize("ratio", [10.0, 0.1])
@pytest.mark.parametrize("told", ["for a week", "on saturday", "at the opening", "by nobody"])
@pytest.mark.parametrize("restates", [EARLY, SUNDAY], ids=["restated at four", "restated on sunday"])
@pytest.mark.parametrize("off", [False, True], ids=["", "after a restart"])
async def test_the_row_of_friday_per_new_share(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    off: bool,
    restates: datetime,
    told: str,
    ratio: float,
) -> None:
    server = serve(ratio)
    server.vendor.restates = restates
    server.calendar.listed_from = {"for a week": FRIDAY - timedelta(days=9), "on saturday": SATURDAY}.get(told, NOBODY)
    if told == "at the opening":
        noted_from(server, OPENING, ratio)
    account, worth = await holder_since_friday(server, db)
    if off:
        await server.stop()
        server.clock.now = SUNDAY + timedelta(minutes=1)
        await server.start()
    server.clock.now = SUNDAY + timedelta(minutes=2)
    if told == "on saturday":
        await server.market.actions("AAPL")  # somebody looks at the chart

    moments = [SUNDAY + timedelta(minutes=minutes) for minutes in (3, 10, 18, 19, 45)]
    moments += [EARLY + timedelta(minutes=minutes) for minutes in (-60, 1, 2, 10, 17, 18, 120)]
    moments += [OPENING + timedelta(minutes=minutes) for minutes in (0, 1, 2, 7, 12, 15, 16, 17, 60, 391, 411, 416)]
    pages = []
    for moment in moments:
        await server.tick(moment)
        pages.append((f"{moment:%a %H:%M}", *await server.worth(account)))
    assert [equity for *_, equity in pages] == [pytest.approx(worth, rel=0.03)] * len(pages), pages
    assert pages[-1][1] == 40 * ratio
    splits = [(split.ex_date, split.value) for split in await server.market.actions("AAPL", kinds=("split",))]
    assert splits == [(EX_DATE, pytest.approx(ratio))]


@pytest.mark.parametrize("ratio", [10.0, 0.1])
@pytest.mark.parametrize("told", ["at once", "after ten minutes", "by nobody"])
@pytest.mark.parametrize("minutes", [5, 21, 300])
async def test_back_when_the_ex_date_is_over(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    minutes: int,
    told: str,
    ratio: float,
) -> None:
    """The quotes and the bars show the crash of that day. Until somebody tells what it was, or the wait is over, the day
    is not closed and the pages show the price of Friday."""
    server = serve(ratio)
    server.calendar.listed_from = NOBODY
    account, worth = await holder_since_friday(server, db)
    await server.stop()

    server.clock.now = began = BELL + timedelta(minutes=minutes)
    if told != "by nobody":
        noted_from(server, began + timedelta(minutes=0 if told == "at once" else 10), ratio)
    await server.start()
    pages = [("start", *await server.worth(account))]
    for passed in (1, 16, 31, 120, 400, 700, 900, 1300, 1800, 3600):
        await server.tick(began + timedelta(seconds=passed))
        pages.append((f"+{passed}", *await server.worth(account)))
    assert [equity for *_, equity in pages] == [pytest.approx(worth, rel=0.03)] * len(pages), pages
    assert pages[-1][1] == 40 * ratio
    async with db.read_session() as session:
        curve = [
            (row.ts, float(row.equity))
            for row in await session.scalars(
                select(EquitySnapshot).where(EquitySnapshot.account_id == account, EquitySnapshot.kind == "eod")
            )
        ]
    assert [ts for ts, _ in curve][-1] == BELL
    assert [equity for _, equity in curve] == [pytest.approx(worth, rel=0.03)] * len(curve), curve


@pytest.mark.parametrize("ratio", [10.0, 0.1])
async def test_a_competition_that_ended_with_the_ex_date(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    ratio: float,
) -> None:
    """The server was off on that day. The settlement waits for word of the split like the closes."""
    server = serve(ratio)
    server.calendar.listed_from = NOBODY
    server.user = await make_user(db, "alice")
    await server.start()
    cup = CompetitionCreate(
        name="Cup",
        market="live",
        start_at=FRIDAY + timedelta(minutes=1),
        end_at=BELL,
        starting_cash=D(10_000),
        settings=dict(NO_COSTS),
    )
    view, _ = await server.sim.competitions.create(server.user, cup)
    joined = await server.sim.competitions.join(server.user, view.competition.id)
    assert joined.account_id is not None
    account = joined.account_id
    await server.tick(FRIDAY + timedelta(minutes=2))
    await server.sim.orders.submit(server.user, account, OrderRequest("AAPL", Side.BUY, qty=D(40)))
    for minutes in (3, 61, 81, 90):
        await server.tick(FRIDAY + timedelta(minutes=minutes))
    _, worth = await server.worth(account)
    await server.stop()

    server.clock.now = began = BELL + timedelta(minutes=50)
    await server.start()
    for passed in (1, 16, 400, 700, 900, 1000, 1015, 1030):
        await server.tick(began + timedelta(seconds=passed))
        await server.sim.competitions.clock.sweep()
    table = await server.sim.competitions.standings(server.user, view.competition.id)
    assert table.state == "finished"
    assert [float(entry.equity) for entry in table.entries] == [pytest.approx(worth, rel=0.03)]


async def orders_of_the_morning(server: Server, db: Database) -> tuple[int, float, int, dict[str, int]]:
    """The holder of 40 shares and its value, and an account with orders given for shares at Friday's price, far from it
    for every day but one on another basis. Nobody knows of the split yet."""
    server.calendar.listed_from = OPENING
    holder, worth = await holder_since_friday(server, db)
    account = await server.account(kind="margin")
    await server.tick(OPENING - timedelta(minutes=50))
    orders = {
        "sell": await server.order(account, Side.SELL, 20, limit=150),
        "buy": await server.order(account, Side.BUY, 20, limit=60),
        "stop": await server.order(account, Side.SELL, 20, stop=60),
        "up": await server.order(account, Side.BUY, 20, stop=150),
    }
    return holder, worth, account, orders


def carried(orders: dict[str, int], ratio: float) -> dict[int, tuple[str, Any, Any]]:
    prices = {"sell": 150, "buy": 60, "stop": 60, "up": 150}
    return {
        number: ("new", 20 * ratio, pytest.approx(prices[name] / ratio, abs=0.01)) for name, number in orders.items()
    }


@pytest.mark.parametrize("ratio", [10.0, 0.1])
@pytest.mark.parametrize("fails", [1, 3])
async def test_the_split_cannot_be_noted_at_once(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    fails: int,
    ratio: float,
) -> None:
    server = serve(ratio)
    holder, worth, account, orders = await orders_of_the_morning(server, db)
    note, left = server.sim.live._note_split, [fails]

    async def busy(split: ActionData) -> Any:
        if left[0]:
            left[0] -= 1
            raise OSError("the database is locked")
        return await note(split)

    monkeypatch.setattr(server.sim.live, "_note_split", busy)
    server.clock.now = OPENING + SOON
    pages = []
    for seconds in (6, 21, 36, 51, 66, 81):
        await server.market.quotes(["AAPL"])  # somebody opens a page before the live cycle has its turn
        pages.append(await server.worth(holder))
        with contextlib.suppress(OSError):
            await server.tick(OPENING + timedelta(seconds=seconds))
        pages.append(await server.worth(holder))
    assert not left[0]
    assert [equity for _, equity in pages] == [pytest.approx(worth, rel=0.03)] * len(pages), pages
    assert pages[-1][0] == 40 * ratio
    assert await server.orders(account) == carried(orders, ratio)


@pytest.mark.parametrize("ratio", [10.0, 0.1])
async def test_an_order_is_accepted_while_the_note_waits_for_its_turn(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
    ratio: float,
) -> None:
    """There is one writer at a time. The split has come to light, and before it is noted somebody orders at the price of
    Friday."""
    server = serve(ratio)
    holder, worth, account, orders = await orders_of_the_morning(server, db)
    live, write, note = server.sim.live, db.write_session, server.sim.live._note_split
    late: list[int] = []
    noting = [False]

    async def marked(split: ActionData) -> Any:
        noting[0] = True
        try:
            return await note(split)
        finally:
            noting[0] = False

    @contextlib.asynccontextmanager
    async def queued() -> AsyncIterator[Any]:
        if noting[0] and not late:
            late.append(0)
            server.clock.now += timedelta(seconds=1)
            late[0] = await server.order(account, Side.SELL, 20, stop=60)
            server.clock.now += timedelta(milliseconds=1)
        async with write() as session:
            yield session

    await server.tick(OPENING - timedelta(seconds=10))
    monkeypatch.setattr(live, "_note_split", marked)
    monkeypatch.setattr(db, "write_session", queued)
    for seconds in (5, 20, 35, 50, 65):
        await server.tick(OPENING + timedelta(seconds=seconds))
    assert late
    assert (await server.orders(account)).pop(late[0]) == ("new", 20 * ratio, pytest.approx(60 / ratio, abs=0.01))
    assert {number: row for number, row in (await server.orders(account)).items() if number != late[0]} == carried(
        orders, ratio
    )
    assert (await server.worth(holder))[1] == pytest.approx(worth, rel=0.03)


async def test_a_server_starts_although_a_split_cannot_be_noted(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = serve(2.0)
    account, worth = await holder_since_friday(server, db)
    server.clock.now = SUNDAY
    await server.market.actions("AAPL")
    await server.stop()

    from app.sim.live import LiveCycle

    async def busy(_live: LiveCycle, _split: ActionData) -> Any:
        raise OSError("the database is locked")

    server.clock.now = OPENING + timedelta(hours=2)
    with monkeypatch.context() as broken:
        broken.setattr(LiveCycle, "_note_split", busy)
        await server.start()
    for seconds in (1, 16, 31):
        await server.tick(OPENING + timedelta(hours=2, seconds=seconds))
        qty, equity = await server.worth(account)
        assert (qty, equity) == (80, pytest.approx(worth, rel=0.03))


@pytest.mark.parametrize("ratio", [0.03, 1.33])
@pytest.mark.parametrize("told", ["for a week", "at the opening"])
@pytest.mark.parametrize("rewritten", [SUNDAY, OPENING + timedelta(hours=1)], ids=["before", "after the opening"])
async def test_what_is_left_of_a_share_is_paid_out_at_its_price(
    serve: Callable[[float], Server],  # noqa: F811
    db: Database,
    rewritten: datetime,
    told: str,
    ratio: float,
) -> None:
    """The split looks up the last close, and until then nobody has got the history of the share. The source rewrites it
    for the split days before the ex-date, or hours after it has begun."""
    server = serve(ratio)
    server.vendor.errors["daily_bars"] = UnavailableError("no history today")
    server.vendor.rewrites_history(rewritten)
    server.vendor.closes_after = timedelta(minutes=20)  # type: ignore[misc]
    server.calendar.listed_from = FRIDAY - timedelta(days=9) if told == "for a week" else OPENING
    server.user = await make_user(db, "alice")
    await server.start()
    account = await server.account(allow_fractional=False)
    await server.tick(FRIDAY + timedelta(seconds=1))
    await server.order(account, Side.BUY, 40)
    for moment in (FRIDAY + timedelta(seconds=16), *(FRIDAY + timedelta(minutes=minutes) for minutes in (61, 81))):
        await server.tick(moment)
    await server.tick(CLOSED)
    worth = (await server.worth(account))[1]
    moments = [EARLY + timedelta(minutes=minutes) for minutes in (-60, 1, 2, 17)]
    moments += [OPENING + timedelta(minutes=minutes) for minutes in (0, 1, 2, 7, 16, 61, 62, 391, 411, 416)]
    pages = []
    for moment in moments:
        if moment > EARLY:
            server.vendor.errors.clear()
        await server.tick(moment)
        pages.append((f"{moment:%a %H:%M}", *await server.worth(account)))
    assert [equity for *_, equity in pages] == [pytest.approx(worth, rel=0.03)] * len(pages), pages
    assert pages[-1][1] == int(40 * ratio)
    async with db.read_session() as session:
        rows = await session.scalars(select(CashTransaction).where(CashTransaction.ref_type == "split"))
        memos = [row.memo for row in rows]
    last = price_on(FRIDAY.date()) / ratio
    [cash] = [float(memo.split(" settled for ")[1].split(" ")[0]) for memo in memos if " settled for " in memo]
    assert cash == pytest.approx((40 * ratio) % 1 * last, rel=0.001)
