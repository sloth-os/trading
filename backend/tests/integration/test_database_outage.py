"""The database is away for a while and comes back: everything goes on without a restart, nothing is left "running".

The absence is played (``test_postgres_connection.py`` has the real thing), so these tests run on both databases.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.state import AppContext
from app.db.models import AgentRun, Job
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.runner import JobContext
from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, create_strategy, spec
from tests.integration.api_quant.test_api_quant_bots import deploy, runs_of
from tests.integration.api_sim.support import replay_account, step
from tests.integration.test_stream import Stream, _cookie

LIMIT = 10.0


class Outage:
    """While ``away`` is set no unit of work begins; ``lose_answer`` loses the answer to the next COMMIT."""

    def __init__(self, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
        self.away = False
        self.lose_answer = False
        self._refusals: asyncio.Queue[None] = asyncio.Queue()
        self._read, self._write = db.read_session, db.write_session
        monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.01)
        monkeypatch.setattr(db, "read_session", self._read_session)
        monkeypatch.setattr(db, "write_session", self._write_session)

    def _check(self) -> None:
        if self.away:
            self._refusals.put_nowait(None)
            raise DatabaseUnavailable("away")

    @contextlib.asynccontextmanager
    async def _read_session(self) -> AsyncIterator[AsyncSession]:
        self._check()
        async with self._read() as session:
            yield session

    @contextlib.asynccontextmanager
    async def _write_session(self) -> AsyncIterator[AsyncSession]:
        self._check()
        async with self._write() as session:
            yield session
        if self.lose_answer:
            self.lose_answer = False
            raise DatabaseUnavailable("the connection was lost during the commit")

    async def noticed(self, times: int = 1) -> None:
        """Until ``times`` more units of work have been refused."""
        while not self._refusals.empty():
            self._refusals.get_nowait()
        for _ in range(times):
            await asyncio.wait_for(self._refusals.get(), LIMIT)


@pytest.fixture
def outage(context: AppContext, monkeypatch: pytest.MonkeyPatch) -> Outage:
    return Outage(context.db, monkeypatch)


def once(method: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """``method``, whose first call finds no database."""
    calls = 0

    async def call(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise DatabaseUnavailable("away")
        return await method(*args, **kwargs)

    return call


async def test_requests_say_that_the_database_is_away_and_nobody_is_signed_out(
    user_client: ApiClient, outage: Outage
) -> None:
    outage.away = True
    for path in ("/auth/me", "/accounts", "/market/overview"):
        answer = await user_client.get(f"{API}{path}")
        assert (answer.status_code, answer.json()["error"]["code"]) == (503, "database_unavailable"), path
        assert answer.headers["Retry-After"] == "5" and "set-cookie" not in answer.headers
    health = await user_client.get(f"{API}/health")
    assert (health.status_code, health.json()["error"]["code"]) == (503, "database_unavailable")
    outage.away = False
    assert (await user_client.get(f"{API}/auth/me")).status_code == 200
    assert (await user_client.get(f"{API}/health")).status_code == 200


async def test_a_job_that_ends_during_the_absence_is_stored_as_done(context: AppContext, outage: Outage) -> None:
    async def handler(_ctx: JobContext) -> dict[str, int]:
        outage.away = True
        return {"rows": 3}

    context.jobs.register("ends", handler)
    job = await context.jobs.enqueue("ends", None)
    await outage.noticed(3)
    outage.away = False
    done = await context.jobs.wait(job.id, LIMIT)
    assert (done.status, done.result, done.attempts) == ("done", {"rows": 3}, 1)


async def test_a_job_that_the_absence_interrupted_starts_again(context: AppContext) -> None:
    async def handler(ctx: JobContext) -> dict[str, int]:
        if ctx.attempt == 1:
            raise DatabaseUnavailable("away")
        return {"attempt": ctx.attempt}

    context.jobs.register("interrupted", handler)
    job = await context.jobs.enqueue("interrupted", None)
    done = await context.jobs.wait(job.id, LIMIT)
    assert (done.status, done.result, done.error) == ("done", {"attempt": 2}, "")


async def test_a_job_whose_claim_was_stored_without_an_answer_runs_once(context: AppContext, outage: Outage) -> None:
    ran: list[int] = []

    async def handler(ctx: JobContext) -> None:
        ran.append(ctx.attempt)

    context.jobs.register("claimed", handler)
    async with context.db.write_session() as session:
        session.add(job := Job(kind="claimed", user_id=None, payload={}))
    outage.lose_answer = True  # of the dispatcher's next look at the queue
    done = await context.jobs.wait(job.id, LIMIT)
    assert (done.status, ran, outage.lose_answer) == ("done", [1], False)


async def test_a_playing_world_plays_on(user_client: ApiClient, outage: Outage) -> None:
    world, _account = await replay_account(user_client)
    path = f"{API}/worlds/{world['id']}"
    assert (await user_client.post(f"{path}/play", json={"speed": 50})).status_code == 200
    for _ in range(3):
        outage.away = True
        await outage.noticed(3)
        outage.away = False
        before = (await user_client.get(path)).json()
        assert before["status"] == "running"
        deadline = asyncio.get_running_loop().time() + LIMIT
        while (await user_client.get(path)).json()["now_ts"] <= before["now_ts"]:
            assert asyncio.get_running_loop().time() < deadline, "the world stands still"
    paused = (await user_client.post(f"{path}/pause")).json()
    assert (paused["status"], paused["phase"]) == ("paused", "idle")


async def test_a_bot_and_an_agent_decide_on_the_bar_of_the_absence_later(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, account = await replay_account(user_client)
    bot = await deploy(user_client, (await create_strategy(user_client, spec(ALWAYS_LONG)))["id"], account["id"])
    second = await user_client.post(f"{API}/accounts", json={"name": "Agent", "world_id": world["id"]})
    config = {"universe": {"symbols": ["SYN-ALFA"]}}
    body = {"name": "Agent", "account_id": second.json()["id"], "config": config}
    agent = (await user_client.post(f"{API}/agents", json=body)).json()
    assert (await user_client.post(f"{API}/agents/{agent['id']}/start")).status_code == 200

    async def refused_step() -> None:
        answer = await user_client.post(f"{API}/worlds/{world['id']}/step", json={"steps": 1})
        assert answer.json()["error"]["code"] == "database_unavailable"

    bots, agents = context.service("bots"), context.service("agents")
    monkeypatch.setattr(bots, "_evaluate", once(bots._evaluate))
    await refused_step()
    monkeypatch.setattr(agents, "_open_run", once(agents._open_run))
    await refused_step()  # completes the bar for the bot, not for the agent
    await step(user_client, world["id"])

    decided = [run["world_ts"][:10] for run in await runs_of(user_client, bot["id"])]
    assert decided == ["2023-03-03", "2023-03-02"]
    runs = (await user_client.get(f"{API}/agents/{agent['id']}/runs")).json()["items"]
    assert [(run["world_ts"][:10], run["status"]) for run in runs] == [("2023-03-03", "done"), ("2023-03-02", "done")]


async def test_an_agent_that_works_during_the_absence_is_not_left_running(
    user_client: ApiClient, context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _world, account = await replay_account(user_client)
    body = {"name": "Agent", "account_id": account["id"], "config": {"universe": {"symbols": ["SYN-ALFA"]}}}
    agent = (await user_client.post(f"{API}/agents", json=body)).json()
    agents = context.service("agents")

    async def perform(*_args: Any) -> None:
        outage.away = True
        raise DatabaseUnavailable("away")

    monkeypatch.setattr(agents, "_perform", perform)
    assert (await user_client.post(f"{API}/agents/{agent['id']}/run")).status_code < 300
    await outage.noticed(3)
    outage.away = False
    await asyncio.wait_for(agents.wait_idle(), LIMIT)
    async with context.db.read_session() as session:
        assert list(await session.scalars(select(AgentRun.status))) == ["failed"]
    # The slot of the account was given back: another automation can have it.
    assert (await user_client.get(f"{API}/accounts/{account['id']}")).json()["automation"] is None


async def test_the_automations_of_the_live_world_are_called_when_the_database_is_back(
    context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = context.simulator.live
    days: list[Any] = []

    async def run_bar(_view: Any, bar_ts: Any, **_fields: Any) -> None:
        async with context.db.read_session():
            days.append(bar_ts.date())

    monkeypatch.setattr(live._automation, "run_bar", run_bar)
    view = await context.simulator.worlds.view(None, 1)
    outage.away = True
    live._run_automations(view, date(2026, 12, 22))
    await outage.noticed(2)
    outage.away = False
    await asyncio.wait_for(live.wait_background(), LIMIT)
    assert days == [date(2026, 12, 22)]


async def test_an_open_page_stays_connected(
    app: FastAPI, context: AppContext, user_client: ApiClient, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    context.stream_heartbeat_seconds = 0.01
    monkeypatch.setattr("app.api.routers.stream.REVALIDATE_SECONDS", 0.02)
    async with Stream(app, _cookie(user_client)) as stream:
        assert await stream.chunk() == ": connected\n\n"
        outage.away = True
        await outage.noticed(3)
        outage.away = False
        assert await stream.chunk() == ": ping\n\n"
        await context.identity.revoke_all_sessions(user_client.user["id"])
        async with asyncio.timeout(LIMIT):  # and still ends with its session
            while await stream.chunk() != "":
                pass


async def test_a_stop_during_the_absence_does_not_wait_for_the_database(context: AppContext, outage: Outage) -> None:
    async def handler(_ctx: JobContext) -> None:
        outage.away = True

    context.jobs.register("ends", handler)
    job = await context.jobs.enqueue("ends", None)
    await outage.noticed(2)
    context.db.stop_waiting()
    await asyncio.wait_for(context.jobs.stop(), LIMIT)
    outage.away = False
    async with context.db.read_session() as session:  # the next start finds it and runs it again
        assert await session.scalar(select(func.count()).where(Job.id == job.id, Job.status == "running")) == 1
