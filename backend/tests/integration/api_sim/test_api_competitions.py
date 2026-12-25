"""Competitions over HTTP: joining, who sees and moves what, the window, and the final standings."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from app.api.state import AppContext
from app.db.models.ai import TradeProposal
from app.db.models.identity import User
from app.db.models.sim import Competition, World
from tests.conftest import API, PASSWORD, ApiClient
from tests.integration.api_sim.support import (
    SYMBOL,
    create_account,
    create_competition,
    create_world,
    join,
    step,
    submit,
)
from tests.integration.api_sim.test_api_sim_access import seed_history

ClientFactory = Callable[..., Awaitable[ApiClient]]
ORDER = {"symbol": SYMBOL, "side": "buy", "qty": "10"}


async def _refused(client: ApiClient, account_id: int, **order: Any) -> str:
    response = await client.post(f"{API}/accounts/{account_id}/orders", json={**ORDER, **order})
    assert response.status_code == 422, response.text
    code: str = response.json()["error"]["code"]
    return code


async def _standings(client: ApiClient, competition_id: int) -> dict[str, Any]:
    response = await client.get(f"{API}/competitions/{competition_id}/standings")
    assert response.status_code == 200, response.text
    document: dict[str, Any] = response.json()
    return document


async def _signed_up(client_factory: ClientFactory, context: AppContext, username: str, **fields: Any) -> ApiClient:
    client = await client_factory()
    await context.identity.create_user(username, PASSWORD, **fields)
    assert (await client.login(username)).status_code == 200
    return client


async def test_a_private_competition_from_the_code_to_the_final_standings(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, client_factory: ClientFactory
) -> None:
    carol = await _signed_up(client_factory, context, "carol")
    created = await create_competition(user_client)
    path = f"{API}/competitions/{created['id']}"
    code = created["join_code"]
    assert re.fullmatch(r"([a-z2-9]{4}-){3}[a-z2-9]{4}", code)
    assert created["state"] == "scheduled" and created["can_manage"] and not created["is_member"]
    assert (created["first_session"], created["final_session"]) == ("2023-03-06", "2023-03-17")
    assert "join_code" not in (await user_client.get(path)).json()
    async with context.db.read_session() as session:
        row = await session.get(Competition, created["id"])
        assert row is not None and code not in repr(row.as_dict())

    # Without the code the competition does not exist.
    assert (await other_client.get(path)).status_code == 404
    assert (await other_client.get(f"{API}/competitions")).json()["items"] == []
    wrong = await other_client.post(f"{API}/competitions/join", json={"code": "aaaa-bbbb-cccc-dddd"})
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (404, "invalid_join_code")

    # With it the rules can be read before joining, which does not open the competition itself.
    unknown = await other_client.post(f"{API}/competitions/find", json={"code": "aaaa-bbbb-cccc-dddd"})
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "invalid_join_code")
    found = await other_client.post(f"{API}/competitions/find", json={"code": code})
    assert found.status_code == 200 and "join_code" not in found.json()
    assert found.json()["rules"] == created["rules"] and not found.json()["is_member"]
    assert (await other_client.get(path)).status_code == 404

    mine = await join(user_client, created["id"])
    # Case, spaces and dashes do not matter.
    theirs = await join(other_client, created["id"], code.upper().replace("-", " "))
    assert theirs["is_member"] and not theirs["can_manage"] and theirs["members"] == 2
    again = await other_client.post(f"{API}/competitions/join", json={"code": code})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_member")

    # Not before the start: the organizer's first step completes the first session.
    assert await _refused(other_client, theirs["account_id"]) == "competition_not_started"
    preview = await other_client.post(f"{API}/accounts/{theirs['account_id']}/orders/preview", json=ORDER)
    assert (preview.json()["accepted"], preview.json()["reject_reason"]) == (False, "competition_not_started")
    world_id = created["world_id"]
    for action, body in (("step", {"steps": 1}), ("play", {}), ("pause", {}), ("run-to", {"date": "2023-03-08"})):
        moved = await other_client.post(f"{API}/worlds/{world_id}/{action}", json=body)
        assert (moved.status_code, moved.json()["error"]["code"]) == (403, "not_world_owner"), action
    first = await step(user_client, world_id)
    assert first["world"]["last_session"] == "2023-03-06"
    assert first["world"]["can_control"] and not first["world"]["owned"]
    assert first["world"]["competition_id"] == created["id"]
    assert (await other_client.get(path)).json()["state"] == "running"
    late = await carol.post(f"{API}/competitions/join", json={"code": code})
    assert (late.status_code, late.json()["error"]["code"]) == (409, "competition_started")

    await submit(user_client, mine["account_id"], qty="10")
    await submit(other_client, theirs["account_id"], qty="30")
    resting = await submit(other_client, theirs["account_id"], type="limit", limit_price="1.00", tif="gtc")
    await step(user_client, world_id, 4)
    standings = await _standings(other_client, created["id"])
    equity = {}
    for client, joined in ((user_client, mine), (other_client, theirs)):
        account = (await client.get(f"{API}/accounts/{joined['account_id']}")).json()
        equity[client.user["username"]] = account["equity"]
    assert {row["name"]: row["equity"] for row in standings["entries"]} == equity
    assert [row["is_me"] for row in standings["entries"]].count(True) == 1
    assert {row["trades"] for row in standings["entries"]} == {1}
    assert not standings["final"] and len(standings["lines"]) == 2
    # Nothing in the document identifies accounts or users beyond the display name.
    assert {key for row in standings["entries"] for key in row} == {
        "rank", "unranked", "trades_missing", "name", "is_me", "withdrawn", "equity", "return_pct", "excess_return",
        "max_drawdown", "trades",
    }  # fmt: skip

    last = await step(user_client, world_id, 50)
    assert last["finished"] and last["world"]["last_session"] == "2023-03-17"
    ended = (await other_client.get(path)).json()
    assert ended["state"] == "finished" and ended["finished_at"] is not None
    assert await _refused(other_client, theirs["account_id"]) == "competition_ended"
    order = (await other_client.get(f"{API}/accounts/{theirs['account_id']}/orders/{resting['id']}")).json()
    assert (order["status"], order["events"][-1]["data"]["reason"]) == ("canceled", "competition_ended")
    final = await _standings(user_client, created["id"])
    assert final["final"]
    assert [line["points"][-1]["equity"] for line in final["lines"]] == [
        float(row["equity"]) for row in final["entries"]
    ]
    renamed = await other_client.patch(f"{API}/auth/me", json={"display_name": "Somebody else"})
    assert renamed.status_code == 200, renamed.text
    assert (await _standings(user_client, created["id"]))["entries"] == final["entries"]
    notices = (await other_client.get(f"{API}/notifications")).json()["items"]
    assert [item["kind"] for item in notices] == ["competition_finished", "competition_started"]
    assert "place" in notices[0]["body"] and notices[0]["ref_id"] == str(created["id"])


async def test_the_result_of_a_deleted_member_stays_without_the_name(
    context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    created = await create_competition(user_client, visibility="public")
    await join(user_client, created["id"])
    joined = await join(other_client, created["id"])
    await step(user_client, created["world_id"])
    await submit(other_client, joined["account_id"], qty="30")
    await step(user_client, created["world_id"], 50)

    async def stored() -> dict[bool, dict[str, Any]]:
        async with context.db.read_session() as session:
            row = await session.get(Competition, created["id"])
            assert row is not None and row.final_standings is not None
            return {entry["account_id"] == joined["account_id"]: entry for entry in row.final_standings}

    before = await stored()
    deleted = await other_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
    assert deleted.status_code == 204, deleted.text
    after = await stored()
    assert after == {True: {**before[True], "name": "Deleted user"}, False: before[False]}
    assert len((await _standings(user_client, created["id"]))["entries"]) == 2


async def test_the_name_of_a_deleted_user_leaves_every_ranking_at_once(
    context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    created = await create_competition(user_client, visibility="public")
    for client in (user_client, other_client):
        await join(client, created["id"])
    public = await create_account(other_client, 1, name="Winner", is_public=True)
    await seed_history(context, public["id"], [100_000, 101_000, 102_000, 103_000, 104_000, 105_000, 106_000])
    path = f"{API}/leaderboard"
    assert len((await _standings(user_client, created["id"]))["entries"]) == 2
    assert [row["trader"] for row in (await user_client.get(path)).json()["entries"]] == ["bob"]

    deleted = await other_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
    assert deleted.status_code == 204, deleted.text
    assert [row["name"] for row in (await _standings(user_client, created["id"]))["entries"]] == ["alice"]
    assert (await user_client.get(path)).json()["entries"] == []


async def test_the_world_is_read_by_those_who_take_part_and_moved_by_its_managers(
    app: FastAPI,
    context: AppContext,
    user_client: ApiClient,
    other_client: ApiClient,
    admin_client: ApiClient,
    client_factory: ClientFactory,
) -> None:
    """Every route that takes a world, for the organizer, a member, a withdrawn member, an administrator and an
    outsider. The world of a competition has no owner: nobody can rename, extend or delete it."""
    withdrawn = await _signed_up(client_factory, context, "walter")
    outsider = await _signed_up(client_factory, context, "oscar")
    created = await create_competition(user_client)
    world_id = created["world_id"]
    for client in (other_client, withdrawn):
        await join(client, created["id"], created["join_code"])
    await step(user_client, world_id)
    assert (await withdrawn.post(f"{API}/competitions/{created['id']}/leave")).status_code == 204

    queries = {
        "/market/search": {"q": "syn"},
        "/market/quotes": {"symbols": SYMBOL},
        "/market/bars": {"symbol": SYMBOL},
    }
    bodies = {
        "/market/indicators": {"symbol": SYMBOL, "expressions": [{"name": "c", "expr": "close"}]},
        "/market/screen": {"universe": {"kind": "symbols", "symbols": [SYMBOL]}, "rank": "close"},
    }
    controls: dict[str, dict[str, Any]] = {
        "step": {"steps": 1}, "play": {"speed": 0.1}, "pause": {}, "run-to": {},
    }  # fmt: skip
    routes = [
        (method.upper(), path.removeprefix(API), operation)
        for path, item in app.openapi()["paths"].items()
        for method, operation in item.items()
    ]
    readers = [user_client, other_client, withdrawn, admin_client]
    checked = 0
    # Here the world only narrows down what the caller owns, and nothing is found in a world of others.
    own_rows = ("/accounts", "/ai/analyses/scorecard")
    for method, path, operation in routes:
        names = {(item["in"], item["name"]) for item in operation.get("parameters", [])}
        reads: tuple[str, dict[str, Any]] | None = None
        if method == "GET" and ("query", "world_id") in names and path not in own_rows:
            reads = (API + path.format(symbol=SYMBOL), {"params": {"world_id": world_id, **queries.get(path, {})}})
        elif path in bodies:
            reads = (API + path, {"json": {"world_id": world_id, **bodies[path]}})
        elif method == "GET" and path == "/worlds/{world_id}":
            reads = (f"{API}/worlds/{world_id}", {})
        if reads is not None:
            for client in readers:
                context.limits.reset()
                answer = await client.request(method, reads[0], **reads[1])
                assert answer.status_code == 200, (method, path, client.user["username"], answer.text)
            hidden = await outsider.request(method, reads[0], **reads[1])
            assert (hidden.status_code, hidden.json()["error"]["code"]) == (404, "world_not_found"), path
            checked += 1
            continue
        if not path.startswith("/worlds/{world_id}"):
            continue
        action = path.rsplit("/", 1)[-1]
        url, body = API + path.format(world_id=world_id), controls.get(action, {"speed": 2.0})
        hidden = await outsider.request(method, url, json={"date": "2023-03-14"} if action == "run-to" else body)
        assert hidden.status_code == 404, (method, path)
        for client in (other_client, withdrawn):
            answer = await client.request(method, url, json={"date": "2023-03-14"} if action == "run-to" else body)
            assert (answer.status_code, answer.json()["error"]["code"]) == (403, "not_world_owner"), (method, path)
        for client, day in ((user_client, "2023-03-14"), (admin_client, "2023-03-16")):
            answer = await client.request(method, url, json={"date": day} if action == "run-to" else body)
            if method == "DELETE":
                assert (answer.status_code, answer.json()["error"]["code"]) == (409, "competition_world")
            else:
                assert answer.status_code == 200, (method, path, answer.text)
            await client.post(f"{API}/worlds/{world_id}/pause")
        checked += 1
    assert checked >= 15
    for change in ({"name": "Mine now"}, {"end": None}, {"end": "2024-01-31"}):
        answer = await user_client.patch(f"{API}/worlds/{world_id}", json=change)
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "competition_world"), change

    # Nobody opens a second account there, not even those who manage it.
    for client in readers:
        extra = await client.post(f"{API}/accounts", json={"name": "Second", "world_id": world_id})
        assert (extra.status_code, extra.json()["error"]["code"]) == (403, "not_world_owner")
    lists = [
        [world["id"] for world in (await client.get(f"{API}/worlds")).json()["items"]]
        for client in (user_client, other_client, withdrawn, outsider)
    ]
    assert [world_id in ids for ids in lists] == [True, True, True, False]


async def test_a_script_cannot_trade_by_changing_orders_or_approving_proposals_where_bots_are_barred(
    context: AppContext, user_client: ApiClient, client_factory: ClientFactory
) -> None:
    """What an API token sends counts as a bot, also when it changes an order placed by hand or approves one."""
    created = await create_competition(user_client, allow_bots=False)
    account_id = (await join(user_client, created["id"]))["account_id"]
    await step(user_client, created["world_id"])
    resting = await submit(user_client, account_id, type="limit", limit_price="1.00", tif="gtc")
    entry = {"action": "submit", "symbol": SYMBOL, "side": "buy", "type": "market", "qty": "1", "tif": "day"}
    async with context.db.write_session() as session:
        proposal = TradeProposal(
            user_id=user_client.user["id"], account_id=account_id, source_type="chat", source_id="1", orders=[entry]
        )
        session.add(proposal)
    token = await user_client.post(
        f"{API}/auth/tokens", json={"current_password": PASSWORD, "name": "script", "scopes": ["trade", "ai"]}
    )
    script = await client_factory(headers={"Authorization": f"Bearer {token.json()['token']}"})

    order, approval = f"{API}/accounts/{account_id}/orders", f"{API}/proposals/{proposal.id}/approve"
    assert await _refused(script, account_id) == "competition_automation_not_allowed"
    preview = await script.post(f"{order}/preview", json=ORDER)
    assert preview.json()["reject_reason"] == "competition_automation_not_allowed"
    changed = await script.patch(f"{order}/{resting['id']}", json={"limit_price": "2.00"})
    assert (changed.status_code, changed.json()["error"]["code"]) == (422, "competition_automation_not_allowed")
    approved = await script.post(approval)
    assert (approved.status_code, approved.json()["error"]["code"]) == (403, "competition_automation_not_allowed")

    # The user themselves can do both; the refused approval has not used up the proposal.
    assert (await user_client.patch(f"{order}/{resting['id']}", json={"limit_price": "2.00"})).status_code == 200
    assert (await user_client.post(approval)).json()["status"] == "executed"


async def test_competition_accounts_keep_their_terms(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await create_competition(user_client, symbols=[SYMBOL], visibility="public", late_join=True)
    account_id = (await join(other_client, created["id"]))["account_id"]
    await step(user_client, created["world_id"])
    account = f"{API}/accounts/{account_id}"
    for method, path, body in (
        ("PATCH", "", {"settings": {"slippage_bps": "1"}}),
        ("PATCH", "", {"is_public": False}),
        ("POST", "/cash", {"action": "deposit", "amount": "1000"}),
        ("POST", "/reset", {}),
        ("DELETE", "", None),
    ):
        answer = await other_client.request(method, account + path, json=body)
        assert (answer.status_code, answer.json()["error"]["code"]) == (403, "competition_account"), (method, path)
    assert await _refused(other_client, account_id, symbol="SYN-BETA") == "competition_symbol_not_allowed"
    await submit(other_client, account_id)


async def test_public_competitions_are_listed_for_all_but_ranked_for_members(
    user_client: ApiClient, other_client: ApiClient, admin_client: ApiClient
) -> None:
    public = await create_competition(user_client, visibility="public", name="Open")
    private = await create_competition(user_client, name="Closed")
    assert public["join_code"] is None
    assert [item["name"] for item in (await other_client.get(f"{API}/competitions")).json()["items"]] == ["Open"]
    assert (await other_client.get(f"{API}/competitions", params={"mine": True})).json()["items"] == []
    first = (await user_client.get(f"{API}/competitions", params={"limit": 1})).json()
    assert [item["name"] for item in first["items"]] == ["Closed"]
    rest = (await user_client.get(f"{API}/competitions", params={"cursor": first["next_cursor"]})).json()
    assert [item["name"] for item in rest["items"]] == ["Open"]
    assert len((await admin_client.get(f"{API}/competitions")).json()["items"]) == 2

    outside = await other_client.get(f"{API}/competitions/{public['id']}/standings")
    assert (outside.status_code, outside.json()["error"]["code"]) == (403, "not_a_member")
    for path in ("", "/join-code"):
        answer = await other_client.request(
            "POST" if path else "PATCH", f"{API}/competitions/{public['id']}{path}", json={"name": "Taken"}
        )
        assert (answer.status_code, answer.json()["error"]["code"]) == (403, "not_organizer")
    assert (await user_client.post(f"{API}/competitions/{public['id']}/join-code")).status_code == 409

    renewed = await user_client.post(f"{API}/competitions/{private['id']}/join-code")
    old = await other_client.post(f"{API}/competitions/join", json={"code": private["join_code"]})
    assert old.status_code == 404
    assert (await join(other_client, private["id"], renewed.json()["join_code"]))["is_member"]


async def test_join_codes_cannot_be_tried_out(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await create_competition(user_client)
    answers = [
        await other_client.post(
            f"{API}/competitions/{'find' if number % 2 else 'join'}", json={"code": f"aaaa-bbbb-cccc-{number:04}"}
        )
        for number in range(11)
    ]
    assert [answer.status_code for answer in answers] == [404] * 10 + [429]
    assert len({answer.text for answer in answers[:10]}) == 1
    # The right code has to wait like the wrong ones.
    blocked = await other_client.post(f"{API}/competitions/join", json={"code": created["join_code"]})
    assert blocked.status_code == 429


async def test_leaving_before_and_after_the_start(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await create_competition(user_client, visibility="public", late_join=True)
    path = f"{API}/competitions/{created['id']}"
    before = await join(other_client, created["id"])
    assert (await other_client.post(f"{path}/leave")).status_code == 204
    assert (await other_client.get(f"{API}/accounts/{before['account_id']}")).status_code == 404
    assert (await other_client.get(path)).json()["members"] == 0

    joined = await join(other_client, created["id"])
    await step(user_client, created["world_id"])
    await submit(other_client, joined["account_id"], qty="100")
    await step(user_client, created["world_id"])
    held = (await other_client.get(f"{API}/accounts/{joined['account_id']}")).json()
    assert (await other_client.post(f"{path}/leave")).status_code == 204
    seen = (await other_client.get(path)).json()
    assert seen["withdrawn"] and seen["members"] == 0
    assert (await other_client.get(f"{API}/accounts/{joined['account_id']}")).json()["status"] == "closed"
    assert await _refused(other_client, joined["account_id"]) == "account_closed"
    for again in (f"{path}/join", f"{path}/leave"):
        answer = await other_client.post(again)
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "competition_withdrawn")
    await step(user_client, created["world_id"], 3)
    [entry] = (await _standings(user_client, created["id"]))["entries"]
    assert (entry["rank"], entry["withdrawn"], entry["equity"]) == (None, True, held["equity"])


async def test_deleting_belongs_to_the_organizer_until_others_have_played(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, admin_client: ApiClient
) -> None:
    scheduled = await create_competition(user_client, visibility="public")
    joined = await join(other_client, scheduled["id"])
    assert (await other_client.delete(f"{API}/competitions/{scheduled['id']}")).status_code == 403
    assert (await user_client.delete(f"{API}/competitions/{scheduled['id']}")).status_code == 204
    assert (await other_client.get(f"{API}/accounts/{joined['account_id']}")).status_code == 404
    assert (await user_client.get(f"{API}/worlds/{scheduled['world_id']}")).status_code == 404
    notices = (await other_client.get(f"{API}/notifications")).json()["items"]
    assert [item["kind"] for item in notices] == ["competition_deleted"]

    played = await create_competition(user_client, visibility="public")
    await join(other_client, played["id"])
    await step(user_client, played["world_id"])
    answer = await user_client.delete(f"{API}/competitions/{played['id']}")
    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "competition_has_members")
    await user_client.post(f"{API}/worlds/{played['world_id']}/play", json={"speed": 0.1})
    assert (await admin_client.delete(f"{API}/competitions/{played['id']}")).status_code == 204
    async with context.db.read_session() as session:
        assert list(await session.scalars(select(Competition.id))) == []
        assert list(await session.scalars(select(World.id).where(World.kind == "replay"))) == []


async def test_the_game_goes_on_without_its_organizer(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, admin_client: ApiClient
) -> None:
    created = await create_competition(user_client, visibility="public")
    joined = await join(other_client, created["id"])
    await step(user_client, created["world_id"])
    target = f"{API}/admin/users/{user_client.user['id']}"
    assert (await admin_client.patch(target, json={"status": "disabled"})).status_code == 200
    await submit(other_client, joined["account_id"])
    assert (await step(admin_client, created["world_id"]))["steps"] == 1

    async with context.db.write_session() as session:
        await session.execute(delete(User).where(User.id == user_client.user["id"]))
    seen = (await other_client.get(f"{API}/competitions/{created['id']}")).json()
    assert (seen["organizer"], seen["members"], seen["state"]) == (None, 1, "running")
    assert (await step(admin_client, created["world_id"], 20))["finished"]
    assert (await _standings(other_client, created["id"]))["final"]


async def test_the_seed_of_a_generated_competition_is_secret(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Its market is one of its own: an ordinary world does not show its prices, nor does it share a cache."""
    ordinary = await create_world(other_client)
    first, second = [await create_competition(user_client, visibility="public") for _ in range(2)]
    async with context.db.read_session() as session:
        seeds = [(await session.get_one(World, item["world_id"])).market_seed for item in (first, second)]
    assert all(seed is not None and re.fullmatch("[0-9a-f]{32}", seed) for seed in seeds) and seeds[0] != seeds[1]

    async def closes(client: ApiClient, world_id: int) -> list[float]:
        response = await client.get(
            f"{API}/market/bars", params={"symbol": SYMBOL, "world_id": world_id, "start": "2023-01-03", "end": "2023-03-01"}
        )  # fmt: skip
        assert response.status_code == 200, response.text
        return [bar["c"] for bar in response.json()["bars"]]

    series = [
        await closes(other_client, ordinary["id"]),
        await closes(user_client, first["world_id"]),
        await closes(user_client, second["world_id"]),
    ]
    assert len(series[0]) == len(series[1]) == 40
    assert series[0] != series[1] != series[2] != series[0]
    assert await closes(other_client, ordinary["id"]) == series[0]
    assert await closes(user_client, first["world_id"]) == series[1]

    await join(other_client, first["id"])
    await step(user_client, first["world_id"])
    texts = [caplog.text]
    for client in (user_client, other_client):
        for path in (
            "/competitions", f"/competitions/{first['id']}", f"/competitions/{first['id']}/standings", "/worlds",
            f"/worlds/{first['world_id']}", f"/market/instruments/{SYMBOL}?world_id={first['world_id']}",
            f"/market/clock?world_id={first['world_id']}", f"/market/overview?world_id={first['world_id']}", "/meta",
        ):  # fmt: skip
            texts.append((await client.get(API + path)).text)
    async with context.db.read_session() as session:
        world = await session.get_one(World, first["world_id"])
        texts += [repr(await context.simulator.worlds.view(user_client.user["id"], world.id)), repr(world)]
    assert all(seed is not None and seed not in text for text in texts for seed in seeds)


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"start": "2020-01-02"}, "invalid_start"),  # prices of that day are known for every seed
        ({"start": None}, "invalid_start"),
        ({"end": None}, "invalid_end"),
        ({"end": "2023-03-01"}, "invalid_end"),
        ({"end": "2099-01-01"}, "invalid_end"),
        ({"start": "2023-03-04", "end": "2023-03-05"}, "invalid_end"),  # a weekend
        ({"market": "history", "start": "1980-01-02"}, "invalid_start"),
        ({"symbols": ["NO SUCH THING"]}, "invalid_symbols"),
        ({"symbols": ["AAPL"]}, "invalid_symbols"),
        ({"settings": {"allow_short": True}}, "invalid_settings"),
        ({"start_at": "2030-01-01T00:00:00Z"}, "validation_failed"),
        ({"market": "live", "start": None, "end": None}, "invalid_start"),
    ],
)  # fmt: skip
async def test_competitions_that_cannot_be_held(user_client: ApiClient, fields: dict[str, Any], code: str) -> None:
    body = {"name": "Cup", "market": "generated", "start": "2023-03-06", "end": "2023-03-17", **fields}
    response = await user_client.post(f"{API}/competitions", json=body)
    assert (response.status_code, response.json()["error"]["code"]) == (422, code), response.text


async def test_the_days_of_a_competition_are_told_before_joining(
    user_client: ApiClient, other_client: ApiClient
) -> None:
    async def told(**fields: Any) -> str | None:
        created = await create_competition(user_client, **fields)
        found = await other_client.post(f"{API}/competitions/find", json={"code": created["join_code"]})
        assert found.json()["calendar"] == created["calendar"]
        calendar: str | None = created["calendar"]
        return calendar

    assert await told() == "XNYS"
    assert await told(calendar="24x7") == "24x7"
    # In the live market every instrument keeps its own hours.
    start = datetime.now(UTC) + timedelta(hours=1)
    window = {"start_at": start.isoformat(), "end_at": (start + timedelta(days=2)).isoformat()}
    assert await told(market="live", start=None, end=None, **window) is None


@pytest.mark.settings(max_competitions_per_user=1, max_competition_members=1)
async def test_limits_per_organizer_and_per_competition(user_client: ApiClient, other_client: ApiClient) -> None:
    created = await create_competition(user_client, visibility="public")
    refused = await user_client.post(
        f"{API}/competitions",
        json={"name": "Second", "market": "generated", "start": "2023-03-06", "end": "2023-03-17"},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "competition_limit_reached")
    await join(user_client, created["id"])
    full = await other_client.post(f"{API}/competitions/{created['id']}/join")
    assert (full.status_code, full.json()["error"]["code"]) == (409, "competition_full")
    await step(user_client, created["world_id"], 20)
    await create_competition(user_client, name="Next")  # a finished one does not count
