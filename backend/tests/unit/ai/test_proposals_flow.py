"""Trade proposals: approval executes through the order service, rejection, expiry, re-validation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.ai.context import TradePermission, build_tool_context
from app.ai.tools import ToolExecutor, tools_for
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import Conflict, NotFound
from app.core.events import Event
from app.db.models import TradeProposal
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.engine.types import OrderRequest, Side
from app.llm.types import ToolCallPart
from tests.unit.ai.agents_support import SESSIONS, Env, make_env, order_args, price
from tests.unit.sim.fakes import received


@pytest.fixture
async def env(db: Database, settings: Settings) -> AsyncIterator[Env]:
    environment = await make_env(db, settings)
    yield environment
    await environment.h.sim.stop()


async def _place(
    env: Env,
    user_id: int,
    account_id: int,
    permission: TradePermission,
    *,
    world_id: int = 1,
    source: str = "thread:7",
    **order: Any,
) -> tuple[bool, dict[str, Any]]:
    """One call of the trade tool, as a turn or a run of its own: whether it was refused, and its answer."""
    ctx = await build_tool_context(
        env.h.sim,
        env.h.db,
        user_id,
        world_id=world_id,
        account_id=account_id,
        permission=permission,
        source_ref=source,
    )
    executor = ToolExecutor(ctx, tools_for("copilot", permission=permission))
    outcome = await executor(ToolCallPart(id="c1", name="place_order", args=order_args(**order)))
    return outcome.is_error, json.loads(outcome.content)


async def _propose(env: Env, user_id: int, account_id: int, **options: Any) -> int:
    """Let the trade tool write a proposal, as it does for a thread in ``propose`` mode."""
    refused, body = await _place(env, user_id, account_id, TradePermission.PROPOSE, **options)
    assert not refused and body["result"] == "proposal_created", body
    return int(body["proposal_id"])


async def test_approval_executes_the_order_in_the_proposals_replay_world(env: Env) -> None:
    alice = env.h.alice
    world = await env.replay_world(alice)
    account_id = await env.account(alice, world.id)
    proposal_id = await _propose(env, alice, account_id, world_id=world.id)
    pending, _next = await env.proposals.list_proposals(alice)
    assert [row.id for row in pending] == [proposal_id] and pending[0].world_ts == world.now
    inbox = env.h.subscribe(alice)

    done = await env.proposals.approve(alice, proposal_id)
    assert done.status == "executed" and done.decided_at is not None
    (entry,) = done.result["entries"]
    assert entry["status"] == "submitted" and done.result["order_ids"] == [entry["order_id"]]
    statuses = [event.data["status"] for event in received(inbox) if event.kind == "proposal"]
    assert statuses == ["approved", "executed"]

    orders, _next = await env.h.sim.orders.list(alice, account_id)
    (order,) = orders
    assert (order.symbol, order.source, order.source_ref) == ("AAA", "copilot", "thread:7")
    assert order.status in ("new", "accepted", "open", "working") and order.note == "Test order."
    await env.h.sim.replay.step(alice, world.id)
    detail = await env.h.sim.orders.detail(alice, account_id, order.id)
    assert detail.order.status == "filled" and len(detail.fills) == 1
    positions = await env.h.sim.accounts.positions(alice, account_id)
    assert [(position.symbol, position.qty) for position in positions] == [("AAA", Decimal(5))]
    # Nothing in the live world was touched, and a second approval is refused.
    with pytest.raises(Conflict) as again:
        await env.proposals.approve(alice, proposal_id)
    assert again.value.code == "proposal_not_pending"


async def test_rejection_trades_nothing_and_decisions_are_private(env: Env) -> None:
    alice, bob = env.h.alice, env.h.bob
    account_id = await env.account(alice)
    proposal_id = await _propose(env, alice, account_id)
    for attempt in (env.proposals.approve(bob, proposal_id), env.proposals.reject(bob, proposal_id)):
        with pytest.raises(NotFound):
            await attempt
    assert (await env.proposals.list_proposals(bob))[0] == []
    inbox = env.h.subscribe(alice)
    rejected = await env.proposals.reject(alice, proposal_id)
    assert rejected.status == "rejected"
    assert Event("proposal", {"proposal_id": proposal_id, "status": "rejected"}, alice) in received(inbox)
    assert (await env.h.sim.orders.list(alice, account_id))[0] == []
    with pytest.raises(Conflict):
        await env.proposals.approve(alice, proposal_id)
    assert (await env.proposals.list_proposals(alice))[0] == []
    everything, _next = await env.proposals.list_proposals(alice, status=None)
    assert [row.status for row in everything] == ["rejected"]


async def test_proposals_are_listed_by_the_place_they_were_made_in(env: Env) -> None:
    alice, bob = env.h.alice, env.h.bob
    account_id = await env.account(alice)
    first = await _propose(env, alice, account_id, source="agent:3:run:1")
    others = [await _propose(env, alice, account_id, source=source) for source in ("thread:7", "agent:3:run:11")]
    found, _next = await env.proposals.list_proposals(alice, status=None, source_id="agent:3:run:1")
    assert [row.id for row in found] == [first]
    assert [row.id for row in (await env.proposals.list_proposals(alice, limit=2))[0]] == others[::-1]
    assert (await env.proposals.list_proposals(bob, status=None, source_id="agent:3:run:1"))[0] == []


async def test_proposals_expire_with_the_wall_clock_and_when_a_replay_world_moves(env: Env) -> None:
    alice = env.h.alice
    live_account = await env.account(alice)
    live_proposal = await _propose(env, alice, live_account)
    world = await env.replay_world(alice)
    replay_account = await env.account(alice, world.id)
    replay_proposal = await _propose(env, alice, replay_account, world_id=world.id)
    assert await env.proposals.expire_due() == 0

    await env.h.sim.replay.step(alice, world.id)
    with pytest.raises(Conflict) as moved:
        await env.proposals.approve(alice, replay_proposal)
    assert moved.value.code == "proposal_expired"
    assert (await env.proposals.get(alice, replay_proposal)).status == "expired"
    assert (await env.h.sim.orders.list(alice, replay_account))[0] == []

    # The lifetime of a proposal is 24 hours of wall time from its creation.
    env.h.clock.set(utcnow() + timedelta(hours=25))
    inbox = env.h.subscribe(alice)
    pending, _next = await env.proposals.list_proposals(alice)
    assert pending == [] and (await env.proposals.get(alice, live_proposal)).status == "expired"
    assert Event("proposal", {"proposal_id": live_proposal, "status": "expired"}, alice) in received(inbox)


async def test_approval_checks_the_order_again_against_the_account_as_it_is_now(env: Env) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    # Three proposals of about 9 % of equity each: every one is fine on a flat account ...
    proposals = [await _propose(env, alice, account_id, quantity=6) for _ in range(3)]
    for proposal_id in proposals[:2]:
        assert (await env.proposals.approve(alice, proposal_id)).status == "executed"
        env.h.clock.advance(60)
        env.h.market.set_quote("AAA", price(SESSIONS - 1))
        await env.h.sim.live.tick()
    positions = await env.h.sim.accounts.positions(alice, account_id)
    assert [(position.symbol, position.qty) for position in positions] == [("AAA", Decimal(12))]
    # ... but the third would lift the position over the 25 % limit, which is checked at approval.
    failed = await env.proposals.approve(alice, proposals[2])
    assert failed.status == "failed" and failed.result["order_ids"] == []
    error = failed.result["entries"][0]["error"]
    assert error["code"] == "risk_limit" and error["details"]["limit"] == "max_position_pct"
    orders, _next = await env.h.sim.orders.list(alice, account_id)
    assert len(orders) == 2


@pytest.mark.parametrize("at_once", [False, True], ids=["one after the other", "at the same time"])
async def test_approved_proposals_stay_within_the_largest_position(env: Env, at_once: bool) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    # 6 shares are about 9 % of the equity and the largest position is 25 %: two proposals fit, a third one does not.
    ids = [await _propose(env, alice, account_id, quantity=6) for _ in range(5)]
    approvals = [env.proposals.approve(alice, proposal_id) for proposal_id in ids]
    rows = await asyncio.gather(*approvals) if at_once else [await approval for approval in approvals]
    assert sorted(row.status for row in rows) == ["executed"] * 2 + ["failed"] * 3
    refused = [entry["error"] for row in rows for entry in row.result["entries"] if entry["status"] == "failed"]
    assert {(error["code"], error["details"]["limit"]) for error in refused} == {("risk_limit", "max_position_pct")}
    orders, _next = await env.h.sim.orders.list(alice, account_id)
    assert len(orders) == 2


async def test_approvals_beside_an_agent_that_trades_stay_within_the_limits(env: Env) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    ids = [await _propose(env, alice, account_id, quantity=6) for _ in range(2)]
    await asyncio.gather(
        *(env.proposals.approve(alice, proposal_id) for proposal_id in ids),
        *(_place(env, alice, account_id, TradePermission.EXECUTE, source=f"run:{n}", quantity=6) for n in range(2)),
    )
    orders, _next = await env.h.sim.orders.list(alice, account_id)
    assert len(orders) == 2


async def test_an_approval_that_is_cancelled_still_records_what_was_traded(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    proposal_id = await _propose(env, alice, account_id)
    submitting = asyncio.Event()
    submit = env.h.sim.orders.submit

    async def slow_submit(*args: Any, **options: Any) -> Any:
        submitting.set()
        await asyncio.sleep(0.05)
        return await submit(*args, **options)

    monkeypatch.setattr(env.h.sim.orders, "submit", slow_submit)
    approval = asyncio.create_task(env.proposals.approve(alice, proposal_id))
    await submitting.wait()
    approval.cancel()
    with pytest.raises(asyncio.CancelledError):
        await approval
    (order,) = (await env.h.sim.orders.list(alice, account_id))[0]
    row = await env.proposals.get(alice, proposal_id)
    assert row.status == "executed" and row.result["order_ids"] == [order.id]


async def test_approvals_interrupted_by_a_restart_are_closed(env: Env) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    traded, untouched = [await _propose(env, alice, account_id, quantity=quantity) for quantity in (2, 3)]
    request = OrderRequest(symbol="AAA", side=Side.BUY, qty=Decimal(2), client_order_id=f"proposal-{traded}-0")
    result = await env.h.sim.orders.submit(alice, account_id, request)
    waiting = await _propose(env, alice, account_id, quantity=4)
    async with env.h.db.write_session() as session:
        for proposal_id in (traded, untouched):
            row = await session.get(TradeProposal, proposal_id)
            assert row is not None
            row.status = "approved"
    assert await env.proposals.recover() == 2
    first = await env.proposals.get(alice, traded)
    assert first.status == "executed" and first.result["order_ids"] == [result.order.id]
    second = await env.proposals.get(alice, untouched)
    assert second.status == "failed" and second.result["entries"][0]["error"]["code"] == "interrupted"
    assert (await env.proposals.get(alice, waiting)).status == "pending"


@pytest.mark.parametrize("placed", [True, False])
async def test_an_approval_that_lost_the_database_says_what_was_traded(
    env: Env, monkeypatch: pytest.MonkeyPatch, placed: bool
) -> None:
    """The connection breaks while the order is stored, and the database is away for a while."""
    alice = env.h.alice
    account_id = await env.account(alice)
    proposal_id = await _propose(env, alice, account_id)
    submit, write_session = env.h.sim.orders.submit, env.h.db.write_session
    refusals = 0

    def away() -> Any:
        nonlocal refusals
        refusals += 1
        if refusals == 3:
            monkeypatch.setattr(env.h.db, "write_session", write_session)
        raise DatabaseUnavailable("away")

    async def broken_submit(*args: Any, **options: Any) -> None:
        if placed:
            await submit(*args, **options)
        monkeypatch.setattr(env.h.db, "write_session", away)
        raise DatabaseUnavailable("lost during the commit")

    monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.01)
    monkeypatch.setattr(env.h.sim.orders, "submit", broken_submit)
    row = await env.proposals.approve(alice, proposal_id)
    orders = (await env.h.sim.orders.list(alice, account_id))[0]
    assert (len(orders), row.status) == ((1, "executed") if placed else (0, "failed"))
    assert row.result["order_ids"] == [order.id for order in orders]


async def test_a_proposal_waits_while_its_account_stands_still(env: Env) -> None:
    alice = env.h.alice
    account_id = await env.account(alice)
    await env.h.sim.orders.submit(alice, account_id, OrderRequest("AAA", Side.BUY, qty=Decimal(1)))
    proposal_id = await _propose(env, alice, account_id)
    env.h.market.mode = "synthetic"
    with pytest.raises(Conflict) as refused:
        await env.proposals.approve(alice, proposal_id)
    assert refused.value.code == "price_kind_mismatch"
    assert (await env.proposals.get(alice, proposal_id)).status == "pending"

    ctx = await build_tool_context(
        env.h.sim, env.h.db, alice, world_id=1, account_id=account_id, permission=TradePermission.PROPOSE
    )
    executor = ToolExecutor(ctx, tools_for("copilot", permission=TradePermission.PROPOSE))
    account = json.loads((await executor(ToolCallPart(id="c1", name="get_account", args={"account_id": None}))).content)
    assert account["stands_still"].startswith("This account trades at real prices")
    order = await executor(ToolCallPart(id="c2", name="place_order", args=order_args()))
    assert order.is_error and "price_kind_mismatch" in order.content

    env.h.market.mode = "live"
    assert (await env.proposals.approve(alice, proposal_id)).status == "executed"
