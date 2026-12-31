"""What the open pages of a class cost after each session of its competition.

Every page asks for the same things again when the clock moves, and there are many of them. These tests count SQL
statements, which do not depend on the machine: seconds do. The figures measured with thirty open pages are in
docs/design/10-operations.md.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.api.state import AppContext
from app.core.events import Event
from app.db.models.sim import World
from app.db.session import Database
from tests.conftest import API, ApiClient
from tests.integration.api_sim.support import create_competition, join, replay_account, step, submit
from tests.unit.sim.fakes import received


@contextlib.contextmanager
def statements() -> Iterator[list[str]]:
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.startswith("BEGIN") and "FROM jobs" not in statement:  # the job worker asks at any time
            seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


async def _get(client: ApiClient, path: str) -> dict[str, Any]:
    response = await client.get(f"{API}{path}")
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


@pytest.fixture
async def lesson(user_client: ApiClient, other_client: ApiClient) -> dict[str, Any]:
    """A competition after a session. ``other_client`` holds a position in it and has an account of its own besides."""
    await replay_account(other_client)
    created = await create_competition(user_client)
    member = await join(other_client, created["id"], created["join_code"])
    await step(user_client, created["world_id"])  # the competition starts with its first session
    await submit(other_client, member["account_id"], qty="5")
    await step(user_client, created["world_id"])
    await submit(other_client, member["account_id"], qty="5", type="limit", limit_price="0.01", tif="gtc")
    return {"id": created["id"], "world": created["world_id"], "account": member["account_id"]}


#: The most statements each request may need, the one that recognizes the session included.
MOST = {
    "/competitions/{id}": 2,
    "/competitions/{id}/standings": 3,
    "/accounts/{account}": 4,
    "/accounts/{account}/positions": 4,
    "/accounts?limit=200": 4,
    "/worlds/{world}": 2,
    "/market/quotes?symbols=SYN-ALFA&world_id={world}": 2,
    "/market/clock?world_id={world}": 2,
}


async def test_the_requests_of_an_open_page_need_few_statements(
    user_client: ApiClient, other_client: ApiClient, lesson: dict[str, Any]
) -> None:
    for _ in range(2):  # the second time nothing is new to the process, but the clock has moved
        for template, most in MOST.items():
            path = template.format(**lesson)
            await _get(user_client, "/competitions/{id}/standings".format(**lesson))
            with statements() as seen:
                await _get(other_client, path)
            assert len(seen) <= most, f"{path} needed {len(seen)} statements:\n" + "\n".join(seen)
        await step(user_client, lesson["world"])


async def test_more_accounts_and_competitions_need_no_more_statements(
    user_client: ApiClient, other_client: ApiClient, lesson: dict[str, Any]
) -> None:
    async def counted(client: ApiClient, path: str) -> int:
        await _get(client, path)
        with statements() as seen:
            await _get(client, path)
        return len(seen)

    lists = ("/accounts?limit=200&include_closed=true", "/competitions?limit=25")
    before = [await counted(other_client, path) for path in lists]
    for index in range(4):
        await other_client.post(
            f"{API}/accounts", json={"name": f"More {index}", "world_id": 1, "starting_cash": "1000", "settings": {}}
        )
        created = await create_competition(user_client, name=f"Cup {index}")
        await join(other_client, created["id"], created["join_code"])
    assert len((await _get(other_client, lists[0]))["items"]) == 10
    assert [await counted(other_client, path) for path in lists] == before


async def test_the_standings_of_a_session_are_computed_once_for_all_who_ask(
    context: AppContext,
    user_client: ApiClient,
    other_client: ApiClient,
    lesson: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = context.simulator.competitions
    computed, compute = [], service._compute

    async def noted(competition_id: int) -> Any:
        computed.append(competition_id)
        return await compute(competition_id)

    monkeypatch.setattr(service, "_compute", noted)
    path = "/competitions/{id}/standings".format(**lesson)
    for _ in range(3):
        now = (await step(user_client, lesson["world"]))["world"]["now_ts"]
        computed.clear()
        answers = await asyncio.gather(*(_get(client, path) for client in (user_client, other_client) * 5))
        assert {answer["as_of_ts"] for answer in answers} == {now}
        assert len(computed) == 1


async def test_a_world_event_carries_what_a_request_for_the_world_would_answer(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, lesson: dict[str, Any]
) -> None:
    inbox = context.bus.subscribe(int(other_client.user["id"]))
    before = await _get(other_client, "/worlds/{world}".format(**lesson))
    await step(user_client, lesson["world"])
    response = await user_client.post(f"{API}/worlds/{lesson['world']}/play", json={"speed": 0.25})
    assert response.status_code == 200, response.text
    assert (await user_client.post(f"{API}/worlds/{lesson['world']}/pause")).status_code == 200
    told = [item.data for item in received(inbox) if item.kind == "world"]
    assert len(told) >= 2
    after = await _get(other_client, "/worlds/{world}".format(**lesson))
    last = dict(told[-1])
    assert last.pop("world_id") == lesson["world"]
    assert last.pop("cursor_ts")[:10] == after["last_session"]
    changed = {key: value for key, value in after.items() if value != before[key]}
    assert set(changed) == {"now_ts", "last_session", "speed"}
    assert {**before, **last} == after


async def test_the_events_of_a_session_come_when_its_prices_are_there(
    context: AppContext,
    user_client: ApiClient,
    other_client: ApiClient,
    lesson: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page that read after an earlier event would show a fill next to the prices of the session before."""
    await submit(other_client, lesson["account"], qty="1")
    publish, told = context.bus.publish, []

    async def day_for_another_reader() -> str:
        db = Database(context.db.url)
        async with db.read_session() as session:
            world = await session.get_one(World, lesson["world"])
        await db.dispose()
        assert world.cursor_ts is not None
        return world.cursor_ts.date().isoformat()

    def noted(item: Event) -> None:
        with ThreadPoolExecutor(1) as pool:  # this thread belongs to the server, which waits meanwhile
            told.append((item.kind, pool.submit(asyncio.run, day_for_another_reader()).result()))
        publish(item)

    monkeypatch.setattr(context.bus, "publish", noted)
    session = (await step(user_client, lesson["world"]))["world"]["last_session"]
    assert {kind for kind, _ in told} >= {"order", "fill", "account", "world"}
    assert {day for _, day in told} == {session}
    assert [kind for kind, _ in told].index("world") > [kind for kind, _ in told].index("account")


async def test_other_windows_learn_which_worlds_and_competitions_there_are(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, admin_client: ApiClient
) -> None:
    clients = (user_client, other_client, admin_client)
    inboxes = [context.bus.subscribe(int(client.user["id"])) for client in clients]

    def told() -> tuple[bool, bool]:
        organizer, member, stranger = (any(event.kind == "lists" for event in received(inbox)) for inbox in inboxes)
        assert not stranger
        return organizer, member

    async def send(client: ApiClient, method: str, path: str, **body: Any) -> dict[str, Any]:
        response = await client.request(method, f"{API}{path}", json=body or None)
        assert response.status_code < 300, response.text
        answer: dict[str, Any] = response.json() if response.content else {}
        return answer

    world = await send(other_client, "POST", "/worlds", start="2023-03-06", data_mode="synthetic")
    assert told() == (False, True)
    await send(other_client, "PATCH", f"/worlds/{world['id']}", name="Bank run")
    assert told() == (False, True)
    await send(other_client, "DELETE", f"/worlds/{world['id']}")
    assert told() == (False, True)

    game = await create_competition(user_client)
    assert told() == (True, False)
    await join(other_client, game["id"], game["join_code"])
    assert told() == (True, True)
    await send(user_client, "PATCH", f"/competitions/{game['id']}", name="Summer cup")
    assert told() == (True, True)
    await send(other_client, "POST", f"/competitions/{game['id']}/leave")
    assert told() == (True, True)
    await send(user_client, "DELETE", f"/competitions/{game['id']}")
    assert told() == (True, False)


async def test_open_pages_learn_that_an_account_went_with_its_world_or_its_competition(
    context: AppContext, user_client: ApiClient, other_client: ApiClient
) -> None:
    clients = (user_client, other_client)
    inboxes = [context.bus.subscribe(int(client.user["id"])) for client in clients]

    def told() -> list[list[dict[str, Any]]]:
        return [[event.data for event in received(inbox) if event.kind == "account"] for inbox in inboxes]

    world, account = await replay_account(other_client)
    game = await create_competition(user_client)
    own, others = [(await join(client, game["id"], game["join_code"]))["account_id"] for client in clients]
    told()
    assert (await other_client.delete(f"{API}/worlds/{world['id']}")).status_code == 200
    assert told() == [[], [{"account_id": account["id"], "listed": True}]]
    assert (await user_client.delete(f"{API}/competitions/{game['id']}")).status_code == 204
    assert told() == [[{"account_id": own, "listed": True}], [{"account_id": others, "listed": True}]]


async def test_all_members_hear_of_a_new_ranking_when_somebody_comes_or_leaves_while_the_clock_stands(
    context: AppContext, user_client: ApiClient, other_client: ApiClient, admin_client: ApiClient
) -> None:
    game = await create_competition(admin_client, late_join=True)
    await join(user_client, game["id"], game["join_code"])
    looking_on = context.bus.subscribe(int(user_client.user["id"]))

    def told() -> bool:
        return any(event.kind == "lists" for event in received(looking_on))

    async def ranking() -> list[tuple[int | None, bool]]:
        entries = (await _get(user_client, f"/competitions/{game['id']}/standings"))["entries"]
        return [(entry["rank"], entry["withdrawn"]) for entry in entries]

    await step(admin_client, game["world_id"])
    received(looking_on)
    await join(other_client, game["id"], game["join_code"])
    assert told()
    assert await ranking() == [(1, False), (1, False)]
    response = await other_client.post(f"{API}/competitions/{game['id']}/leave")
    assert response.status_code == 204, response.text
    assert told()
    assert await ranking() == [(1, False), (None, True)]
