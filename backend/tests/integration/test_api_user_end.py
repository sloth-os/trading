"""Disabling or deleting a user ends what the platform is doing for them at that moment, and nobody else's work."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from sqlalchemy import select

from app.api.state import AppContext
from app.core.config import Settings
from app.db.models import AgentRun, ChatMessage, Job, LLMUsage, Order, User
from app.jobs.runner import JobContext
from app.llm.demo import ScriptStep
from tests.conftest import API, PASSWORD, ApiClient
from tests.integration.api_sim.support import replay_account
from tests.unit.ai.ai_support import FakeFactory

#: Far longer than the test may take: what is waiting for the model only ends when it is ended.
SLOW = 60.0


class SlowFactory(FakeFactory):
    """Every model request is answered with an order, a minute later."""

    def client_for(self, endpoint: Any, **options: Any) -> Any:
        self.steps = [ScriptStep(text="Too late.", delay_s=SLOW)]
        return super().client_for(endpoint, **options)


@pytest.fixture
def context_overrides(settings: Settings) -> dict[str, Any]:
    return {"llm_factory": SlowFactory(settings)}


async def _until(condition: Any) -> None:
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the expected state was not reached")


async def _work(client: ApiClient, context: AppContext) -> tuple[list[asyncio.Task[Any]], int]:
    """An agent run, a copilot turn, a strategy build and a job in progress. Returns the open requests and the
    number of the job."""
    _world, account = await replay_account(client)
    config = {"autonomy": "execute", "universe": {"symbols": ["SYN-ALFA"]}}
    agent = await client.post(f"{API}/agents", json={"name": "A", "account_id": account["id"], "config": config})
    assert agent.status_code == 201, agent.text
    assert (await client.post(f"{API}/agents/{agent.json()['id']}/run")).status_code == 202
    thread = (await client.post(f"{API}/chat/threads", json={})).json()
    streams = [
        asyncio.create_task(client.post(f"{API}/chat/threads/{thread['id']}/messages", json={"text": "Hello"})),
        asyncio.create_task(client.post(f"{API}/ai/strategy", json={"prompt": "Buy when the price rises."})),
    ]
    job = await context.jobs.enqueue("wait", client.user["id"])
    meter = context.services["llm_meter"]
    await _until(lambda: meter.active(client.user["id"]) == 3 and context.jobs.running_count(client.user["id"]) == 1)
    return streams, job.id


@pytest.mark.settings(llm_max_concurrency_per_user=5)
@pytest.mark.parametrize("ending", ["disabled", "deleted"])
async def test_the_work_of_a_disabled_or_deleted_user_ends_at_once(
    context: AppContext,
    admin_client: ApiClient,
    user_client: ApiClient,
    other_client: ApiClient,
    caplog: pytest.LogCaptureFixture,
    ending: str,
) -> None:
    async def wait(ctx: JobContext) -> None:
        await ctx.cancel_event.wait()
        ctx.raise_if_canceled()

    context.jobs.register("wait", wait)
    user_id, other_id = user_client.user["id"], other_client.user["id"]
    streams, job_id = await _work(user_client, context)
    other_streams, _other_job = await _work(other_client, context)
    events = context.bus.subscribe(user_id)

    async with asyncio.timeout(30):
        if ending == "disabled":
            answer = await admin_client.patch(f"{API}/admin/users/{user_id}", json={"status": "disabled"})
            assert answer.status_code == 200, answer.text
        else:
            answer = await user_client.request("DELETE", f"{API}/auth/me", json={"password": PASSWORD})
            assert answer.status_code == 204, answer.text
        await asyncio.gather(*streams)
        await _until(lambda: context.jobs.running_count(user_id) == 0)
        async for _event in events:  # comes to an end: the event stream was closed
            pass

    meter = context.services["llm_meter"]
    assert meter.active(user_id) == 0
    assert meter.active(other_id) == 3 and context.jobs.running_count(other_id) == 1
    assert not any(stream.done() for stream in other_streams)
    async with context.db.read_session() as session:
        runs = {run.user_id: run.status for run in await session.scalars(select(AgentRun))}
        endings = list(await session.scalars(select(ChatMessage.stop_reason).where(ChatMessage.role == "assistant")))
        jobs = {job.id: job.status for job in await session.scalars(select(Job))}
        usage = {(row.user_id, row.feature, row.status) for row in await session.scalars(select(LLMUsage))}
        assert list(await session.scalars(select(Order))) == []
    if ending == "disabled":
        assert runs == {user_id: "canceled", other_id: "running"}
        assert endings == ["canceled"]
        assert jobs[job_id] == "canceled"
        assert usage == {(user_id, feature, "canceled") for feature in ("agent", "chat", "strategy")}
    else:
        assert runs == {other_id: "running"} and endings == [] and job_id not in jobs and usage == set()
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []

    assert (await admin_client.patch(f"{API}/admin/users/{other_id}", json={"status": "disabled"})).status_code == 200
    await asyncio.gather(*other_streams)


async def test_a_request_that_was_under_way_starts_nothing_for_a_disabled_user(
    context: AppContext, user_client: ApiClient
) -> None:
    """Signed in and past the checks of the route when the account is disabled: neither a model nor a job starts."""
    _world, account = await replay_account(user_client)
    config = {"universe": {"symbols": ["SYN-ALFA"]}}
    agent = await user_client.post(f"{API}/agents", json={"name": "A", "account_id": account["id"], "config": config})
    context.jobs.register("wait", lambda _ctx: asyncio.sleep(0))
    user_id = user_client.user["id"]
    async with context.db.write_session() as session:
        user = await session.get(User, user_id)
        assert user is not None
        user.status = "disabled"

    agents = context.services["agents"]
    run = await agents.run_now(user_id, agent.json()["id"])
    await agents.wait_idle()
    ended = await agents.run(user_id, agent.json()["id"], run.id)
    assert ended.status == "canceled" and ended.error == "The account was disabled."
    assert (await agents.get(user_id, agent.json()["id"])).consecutive_failures == 0
    assert context.llm_factory.clients == []
    with pytest.raises(Exception, match="disabled"):
        await context.jobs.enqueue("wait", user_id)
