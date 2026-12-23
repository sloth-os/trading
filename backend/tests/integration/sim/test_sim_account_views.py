"""The short way in which accounts and worlds are read for a page gives what the way of the mutations gives."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, select

from app.core.errors import NotFound
from app.db.models.identity import User
from app.db.models.sim import LIVE_WORLD_ID, Account, Competition, CompetitionMember, EquitySnapshot, Position, World
from app.db.models.sim import Order as OrderRow
from app.engine import book
from app.sim import hidden
from app.sim.access import open_account
from app.sim.account_views import AccountDetail, position_views
from app.sim.mapping import automation_claim, load_state
from tests.integration.sim.support import D0, replay_world
from tests.unit.sim.fakes import Harness, make_user

SYMBOLS = ("AAA", "BBB", "CCC", "DDD", "EEE")
#: Has no price at all: its position is valued at cost.
UNPRICED = "ZZZ"
CURSOR = datetime(2024, 6, 5, tzinfo=UTC)


async def by_way_of_a_mutation(h: Harness, user_id: int | None, account_id: int) -> AccountDetail:
    context = await open_account(h.sim._deps, user_id, account_id)
    async with h.db.read_session() as session:
        loaded = await load_state(session, account_id)
    state = loaded.state
    return AccountDetail(
        account=loaded.account,
        world=context.world,
        valuation=book.valuation(state, context.marks),
        positions=position_views(state, context.marks),
        settings=state.settings,
        automation=automation_claim(loaded.account.settings),
        open_orders=sum(1 for order in state.orders.values() if order.is_open),
        still=context.still,
    )


def shown(detail: AccountDetail) -> dict[str, Any]:
    row = {column.key: getattr(detail.account, column.key) for column in Account.__table__.columns}
    return {
        **row,
        "world": detail.world,
        "valuation": detail.valuation,
        "positions": detail.positions,
        "settings": detail.settings,
        "automation": detail.automation,
        "open_orders": detail.open_orders,
        "still": detail.still,
        "total_return": detail.total_return,
    }


class School:
    """Many accounts of three users with random books: in the live world, in replay worlds at different dates, in a
    competition that goes on, in one whose books are closed, and in a hidden world."""

    def __init__(self, h: Harness, seed: int) -> None:
        self.h = h
        self.random = random.Random(seed)
        self.users: list[int] = []
        self.accounts: dict[int, int] = {}
        self.hidden: hidden.HiddenPlace

    async def build(self) -> None:
        h, rnd = self.h, self.random
        refs = []
        for index, symbol in enumerate((*SYMBOLS, UNPRICED)):
            refs.append(await h.market.add_instrument(symbol))
            if symbol != UNPRICED:
                h.market.set_bars(symbol, D0, [round(20 + 15 * index + rnd.uniform(-5, 5), 2) for _ in range(20)])
                h.market.set_quote(symbol, round(30 + 15 * index + rnd.uniform(-5, 5), 2))
        self.users = [await make_user(h.db, name) for name in ("ada", "ben", "cyd")]
        worlds = [LIVE_WORLD_ID]
        for index in range(3):
            view = await replay_world(h, self.users[0], start=D0 + timedelta(days=3 * index), name=f"World {index}")
            worlds.append(view.id)
        async with h.db.write_session() as session:
            secret = World(
                kind="replay",
                name="Trial",
                owner_user_id=self.users[0],
                cursor_ts=CURSOR,
                trial_id=1,
            )
            going, over = (
                Competition(
                    name=name,
                    world_id=worlds[index],
                    created_by=self.users[0],
                    starting_cash=Decimal(10_000),
                    closing_prices=closing,
                )
                for index, name, closing in ((1, "Going on", None), (0, "Over", {"AAA": "11.25", "CCC": "44.5"}))
            )
            session.add_all([secret, going, over])
            await session.flush()
            for index in range(60):
                competition = rnd.choice([None, None, going, over])
                world_id = competition.world_id if competition else rnd.choice(worlds)
                await self._account(session, refs, index, self.users[index % 3], world_id, competition)
            concealed = await self._account(session, refs, 99, self.users[0], secret.id, None)
            self.hidden = hidden.HiddenPlace(world_id=secret.id, account_id=concealed, agent_id=1)

    async def _account(
        self, session: Any, refs: list[Any], index: int, user_id: int, world_id: int, competition: Competition | None
    ) -> int:
        rnd, now = self.random, self.h.clock()
        cash = Decimal(rnd.randrange(0, 2_000_000)) / 100
        kind = rnd.choice(["cash", "margin"])
        account = Account(
            user_id=user_id,
            world_id=world_id,
            name=f"Account {index}",
            kind=kind,
            starting_cash=cash,
            cash=cash if kind == "cash" else cash - Decimal(rnd.randrange(0, 5_000)),
            net_deposits=rnd.choice([cash, Decimal(0), Decimal(10_000)]),
            settings=rnd.choice([{}, {"slippage_bps": "3"}, {"automation": {"kind": "bot", "ref_id": "4"}}]),
            status=rnd.choice(["active", "active", "active", "closed"]),
            price_kind=rnd.choice([None, "real", "generated"]) if world_id == LIVE_WORLD_ID else None,
            competition_id=competition.id if competition else None,
            margin_call_since_ts=rnd.choice([None, now]),
        )
        session.add(account)
        await session.flush()
        for ref in rnd.sample(refs, rnd.randrange(0, len(refs) + 1)):
            short = kind == "margin" and rnd.random() < 0.4
            quantity = Decimal(rnd.randrange(1, 50_000)) / 1000
            session.add(
                Position(
                    account_id=account.id,
                    instrument_id=ref.id,
                    symbol=ref.symbol,
                    qty=-quantity if short else quantity,
                    cost_basis=Decimal(rnd.randrange(100, 500_000)) / 100,
                    realized_pnl=Decimal(rnd.randrange(-9_000, 9_000)) / 100,
                    last_price=rnd.choice([None, Decimal(rnd.randrange(100, 9_000)) / 100]),
                    opened_ts=now,
                )
            )
        for number in range(rnd.randrange(0, 5)):
            ref = rnd.choice(refs)
            limit = Decimal(rnd.randrange(100, 9_000)) / 100
            session.add(
                OrderRow(
                    account_id=account.id,
                    user_id=user_id,
                    instrument_id=ref.id,
                    symbol=ref.symbol,
                    client_order_id=f"{index}-{number}",
                    side=rnd.choice(["buy", "sell"]),
                    type="limit",
                    qty=Decimal(rnd.randrange(1, 40)),
                    limit_price=limit,
                    ref_price=limit,
                    tif="gtc",
                    status=rnd.choice(["new", "partially_filled", "held", "filled", "canceled"]),
                    submitted_ts=now,
                )
            )
        for days in rnd.sample(range(1, 30), rnd.randrange(0, 3)):
            session.add(EquitySnapshot(account_id=account.id, ts=now - timedelta(days=days), equity=1.0, cash=1.0))
        self.accounts[account.id] = user_id
        return account.id


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("mode", ["live", "synthetic"])
async def test_the_accounts_of_a_page_are_valued_like_those_of_a_mutation(h: Harness, seed: int, mode: str) -> None:
    school = School(h, seed)
    await school.build()
    h.market.mode = mode
    accounts = h.sim.accounts
    expected: dict[int, dict[str, Any]] = {}
    for account_id, user_id in school.accounts.items():
        if account_id == school.hidden.account_id:
            continue
        expected[account_id] = shown(await by_way_of_a_mutation(h, user_id, account_id))
        assert shown(await accounts.detail(user_id, account_id)) == expected[account_id]
        assert await accounts.positions(user_id, account_id) == expected[account_id]["positions"]
    assert any(item["still"] for item in expected.values())
    assert any(not item["still"] and item["positions"] for item in expected.values())

    for user_id in school.users:
        for closed in (False, True):
            for world_id in (None, LIVE_WORLD_ID, 2):
                listed = await accounts.list(user_id, world_id=world_id, include_closed=closed)
                assert [shown(item) for item in listed] == [
                    item
                    for item in expected.values()
                    if item["user_id"] == user_id
                    and (closed or item["status"] == "active")
                    and world_id in (None, item["world_id"])
                ]


async def test_nobody_reads_the_account_of_somebody_else_or_of_a_hidden_world(h: Harness) -> None:
    school = School(h, 7)
    await school.build()
    accounts, place = h.sim.accounts, school.hidden
    for account_id, owner in school.accounts.items():
        for user_id in school.users:
            if user_id != owner or account_id == place.account_id:
                for read in (accounts.detail, accounts.positions):
                    with pytest.raises(NotFound) as refused:
                        await read(user_id, account_id)
                    assert refused.value.code == "account_not_found"
    with hidden.inside(place):
        owner = school.accounts[place.account_id]
        concealed = await accounts.detail(owner, place.account_id)
        assert shown(concealed) == shown(await by_way_of_a_mutation(h, owner, place.account_id))
        assert place.account_id in {item.account.id for item in await accounts.list(owner, include_closed=True)}
    assert place.account_id not in {item.account.id for item in await accounts.list(owner, include_closed=True)}


async def test_prices_that_change_their_kind_while_they_are_read_are_read_again(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    school = School(h, 1)
    await school.build()
    async with h.db.read_session() as session:
        account_id = await session.scalar(
            select(Account.id)
            .join(Position, Position.account_id == Account.id)
            .where(Account.price_kind == "real", Account.status == "active", Account.competition_id.is_(None))
        )
    assert account_id is not None
    quotes = h.market.quotes

    async def switched(symbols: Any, **options: Any) -> Any:
        h.market.mode = "synthetic"  # the sources fall silent in the middle of the read
        return await quotes(symbols, **options)

    monkeypatch.setattr(h.market, "quotes", switched)
    detail = await h.sim.accounts.detail(school.accounts[account_id], account_id)
    assert detail.still is not None
    assert {item.mark for item in detail.positions} <= {None} | await _stored_prices(h, account_id)


async def _stored_prices(h: Harness, account_id: int) -> set[Decimal | None]:
    async with h.db.read_session() as session:
        return set(await session.scalars(select(Position.last_price).where(Position.account_id == account_id)))


async def test_a_reader_gets_a_world_exactly_when_the_rules_give_it(h: Harness) -> None:
    school = School(h, 3)
    await school.build()
    owner, member, stranger = school.users
    async with h.db.write_session() as session:
        organized = World(kind="replay", name="Cup", cursor_ts=CURSOR)
        session.add(organized)
        await session.flush()
        cup = Competition(name="Cup", world_id=organized.id, created_by=owner, starting_cash=Decimal(1000))
        account = Account(
            user_id=member, world_id=organized.id, name="Cup", starting_cash=1000, cash=1000, net_deposits=1000
        )
        session.add_all([cup, account])
        await session.flush()
        session.add(CompetitionMember(competition_id=cup.id, user_id=member, account_id=account.id))
        worlds = list(await session.scalars(select(World.id)))
    admin, former = await make_user(h.db, "admin"), await make_user(h.db, "former")
    async with h.db.write_session() as session:
        for user_id, status in ((admin, "active"), (former, "disabled")):
            user = await session.get(User, user_id)
            assert user is not None
            user.role, user.status = "admin", status

    async def answer(read: Any) -> Any:
        try:
            return await read
        except NotFound as exc:
            return exc.code

    seen: dict[tuple[int | None, int], Any] = {}
    readers: list[int | None] = [owner, member, stranger, admin, former, None]
    for reader in readers:
        for world_id in (*worlds, 9999):
            for place in (None, hidden.HiddenPlace(school.hidden.world_id, school.hidden.account_id, 1)):
                if place is None:
                    got = seen[reader, world_id] = await answer(h.sim.world(reader, world_id))
                    assert got == await answer(h.sim.worlds.view(reader, world_id))
                else:
                    with hidden.inside(place):
                        got = await answer(h.sim.world(reader, world_id))
                        assert got == await answer(h.sim.worlds.view(reader, world_id))
    refused = "world_not_found"
    assert [seen[user, organized.id] == refused for user in (owner, member, admin, stranger, former)] == [
        False,
        False,
        False,
        True,
        True,
    ]


async def test_the_accounts_of_a_user_are_read_with_the_same_statements_however_many_there_are(h: Harness) -> None:
    school = School(h, 5)
    await school.build()
    statements: list[str] = []

    @event.listens_for(h.db.read_engine.sync_engine, "before_cursor_execute")
    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement != "BEGIN":
            statements.append(statement)

    # One world, so that its prices are asked for once: the accounts, their positions and their open orders.
    assert len(await h.sim.accounts.list(school.users[0], world_id=2, include_closed=True)) > 3
    assert len(statements) == 3
