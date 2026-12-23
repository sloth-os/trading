"""The caller's jobs over HTTP."""

from __future__ import annotations

import asyncio

from app.api.state import AppContext
from app.jobs.runner import JobContext
from tests.conftest import API, ApiClient


async def test_list_detail_and_cancel_only_own_jobs(
    user_client: ApiClient, other_client: ApiClient, context: AppContext
) -> None:
    started = asyncio.Event()

    async def waits(ctx: JobContext) -> None:
        assert ctx.app is context  # handlers reach the application through the job context
        started.set()
        while True:
            ctx.raise_if_canceled()
            await asyncio.sleep(0.005)

    async def quick(ctx: JobContext) -> dict[str, int]:
        return {"rows": 3}

    context.jobs.register("waits", waits)
    context.jobs.register("quick", quick)
    done = await context.jobs.enqueue("quick", user_client.user["id"], ref_type="backtest", ref_id=11)
    await context.jobs.wait(done.id)
    running = await context.jobs.enqueue("waits", user_client.user["id"])
    await asyncio.wait_for(started.wait(), 30)

    listed = (await user_client.get(f"{API}/jobs")).json()
    assert [row["id"] for row in listed["items"]] == [running.id, done.id]
    assert listed["next_cursor"] is None
    detail = (await user_client.get(f"{API}/jobs/{done.id}")).json()
    assert detail["status"] == "done" and detail["result"] == {"rows": 3} and detail["progress"] == 1.0
    assert (detail["ref_type"], detail["ref_id"]) == ("backtest", 11)
    assert "user_id" not in detail and "payload" not in detail
    filtered = (await user_client.get(f"{API}/jobs", params={"status": "running"})).json()["items"]
    assert [row["id"] for row in filtered] == [running.id]

    assert (await other_client.get(f"{API}/jobs")).json()["items"] == []
    assert (await other_client.get(f"{API}/jobs/{done.id}")).status_code == 404
    assert (await other_client.post(f"{API}/jobs/{running.id}/cancel")).status_code == 404

    canceled = await user_client.post(f"{API}/jobs/{running.id}/cancel")
    assert canceled.status_code == 200 and canceled.json()["cancel_requested"] is True
    assert (await context.jobs.wait(running.id, 5)).status == "canceled"
    assert (await user_client.get(f"{API}/jobs/{running.id}")).json()["status"] == "canceled"
