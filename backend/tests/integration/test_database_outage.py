"""The database is away for a while and comes back: everything goes on without a restart, nothing is left "running".

The absence is played (``test_postgres_connection.py`` has the real thing), so these tests run on both databases.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.state import AppContext
from app.core.clock import day_start
from app.db.models import AgentRun, Job
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.runner import JobContext
from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import ALWAYS_LONG, create_strategy, spec
from tests.integration.api_quant.test_api_quant_bots import deploy, runs_of
from tests.integration.api_sim.support import replay_account, step
from tests.integration.test_stream import Stream, _cookie, revoke_in_the_database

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


async def test_an_agent_run_that_was_stored_without_an_answer_is_closed_by_the_next_one(
    user_client: ApiClient, context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _world, account = await replay_account(user_client)
    body = {"name": "Agent", "account_id": account["id"], "config": {"universe": {"symbols": ["SYN-ALFA"]}}}
    agent = (await user_client.post(f"{API}/agents", json=body)).json()
    agents = context.service("agents")
    open_run = agents._open_run

    async def lossy(*args: Any, **options: Any) -> Any:
        outage.lose_answer = True
        return await open_run(*args, **options)

    monkeypatch.setattr(agents, "_open_run", lossy)
    assert (await user_client.post(f"{API}/agents/{agent['id']}/run")).status_code == 503
    monkeypatch.setattr(agents, "_open_run", open_run)
    assert (await user_client.post(f"{API}/agents/{agent['id']}/run")).status_code < 300
    await asyncio.wait_for(agents.wait_idle(), LIMIT)
    async with context.db.read_session() as session:
        assert list(await session.scalars(select(AgentRun.status).order_by(AgentRun.id))) == ["canceled", "done"]


@pytest.mark.parametrize("lost", ["reschedule", "_open_run"])
async def test_a_scheduled_run_is_not_missed_because_an_answer_was_lost(
    user_client: ApiClient, context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    account = (await user_client.post(f"{API}/accounts", json={"name": "Live"})).json()
    body = {"name": "Agent", "account_id": account["id"], "config": {"universe": {"symbols": ["SYN-ALFA"]}}}
    agent = (await user_client.post(f"{API}/agents", json=body)).json()
    assert (await user_client.post(f"{API}/agents/{agent['id']}/start")).status_code == 200
    agents, original, calls = context.service("agents"), getattr(context.service("agents"), lost), 0

    async def lossy(*args: Any, **options: Any) -> Any:
        nonlocal calls
        calls += 1
        outage.lose_answer = calls == 1
        return await original(*args, **options)

    monkeypatch.setattr(agents, lost, lossy)
    due = context.simulator._deps.clock() + timedelta(days=14)
    started = await context.service("agent_automation").tick(due)
    await asyncio.wait_for(agents.wait_idle(), LIMIT)
    runs = (await user_client.get(f"{API}/agents/{agent['id']}/runs")).json()["items"]
    assert [run["id"] for run in runs if run["status"] == "done"] == started and len(started) == 1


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


async def test_the_live_automations_are_called_although_the_answer_to_the_marker_was_lost(
    context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = context.simulator.live
    called: list[tuple[date, bool]] = []

    async def run_bar(_view: Any, bar_ts: Any, *, round_the_clock: bool = False) -> None:
        called.append((bar_ts.date(), round_the_clock))

    store, lost = live._update_world_settings, set()

    async def lossy(**changes: Any) -> None:
        outage.lose_answer = not lost.issuperset(changes)
        lost.update(changes)
        await store(**changes)

    now = context.simulator._deps.clock()
    last = context.market_data.calendar("XNYS").last_completed_session(now)
    utc_day = context.market_data.calendar("24x7").last_completed_session(now)
    await store(
        maintained_session=(last - timedelta(days=1)).isoformat(),
        automated_utc_day=(utc_day - timedelta(days=1)).isoformat(),
    )
    live._utc_day = None
    monkeypatch.setattr(live._automation, "run_bar", run_bar)
    monkeypatch.setattr(live, "_update_world_settings", lossy)
    for _ in range(3):
        with contextlib.suppress(DatabaseUnavailable):
            await live.tick()
    await asyncio.wait_for(live.wait_background(), LIMIT)
    assert sorted(called, key=str) == sorted([(last, False), (utc_day, True)], key=str)
    assert lost == {"maintained_session", "automated_utc_day"}


async def test_a_bot_that_does_not_follow_the_bar_is_left_alone_after_an_absence_too(
    user_client: ApiClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await user_client.post(f"{API}/accounts", json={"name": "Live"})).json()
    bot = await deploy(user_client, (await create_strategy(user_client, spec(ALWAYS_LONG)))["id"], account["id"])
    bots = context.service("bots")
    monkeypatch.setattr(bots, "_retry_seconds", 0.01)
    monkeypatch.setattr(bots, "_timetable", once(bots._timetable))
    view = await context.simulator.worlds.view(None, 1)
    yesterday = view.now.date() - timedelta(days=1)
    await bots._live_run(bot["id"], view, day_start(yesterday), round_the_clock=True)  # the bot trades a stock
    if (retry := bots._retries.get(bot["id"])) is not None:
        await asyncio.wait_for(asyncio.wait([retry]), LIMIT)
    assert await runs_of(user_client, bot["id"]) == []


async def test_an_interrupted_job_that_was_put_back_without_an_answer_runs_once_more(
    context: AppContext, outage: Outage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.db.session._REPEAT_SECONDS", 0.3)
    monkeypatch.setattr(context.jobs, "_poll_seconds", 0.01)
    ran: list[int] = []

    async def handler(ctx: JobContext) -> None:
        ran.append(ctx.attempt)
        if ctx.attempt == 1:
            outage.lose_answer = True  # to what stores the interruption
            raise DatabaseUnavailable("away")
        await asyncio.sleep(0.5)

    context.jobs.register("interrupted", handler)
    job = await context.jobs.enqueue("interrupted", None)
    done = await context.jobs.wait(job.id, LIMIT)
    assert (done.status, done.error, ran) == ("done", "", [1, 2])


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
        await revoke_in_the_database(context, user_client.user["id"])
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
