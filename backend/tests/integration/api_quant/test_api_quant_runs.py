"""Backtest and optimization jobs over HTTP, on generated market data and real worker processes."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import update

from app.api.state import AppContext
from app.db.models import Job
from app.db.models.quant import Backtest, Optimization
from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import BACKTEST_CONFIG, create_strategy, spec, wait_done


async def test_backtest_job_end_to_end(user_client: ApiClient) -> None:
    strategy = await create_strategy(user_client)
    response = await user_client.post(
        f"{API}/backtests", json={"strategy_id": strategy["id"], "config": BACKTEST_CONFIG, "name": "Two years"}
    )
    assert response.status_code == 202, response.text
    queued = response.json()
    assert queued["status"] == "queued" and queued["progress"] == 0 and queued["metrics"] == {}
    assert queued["strategy_version"] == 1 and queued["job_id"] is not None and queued["name"] == "Two years"
    backtest_id = queued["id"]

    early = (
        await user_client.get(f"{API}/backtests/{backtest_id}/artifacts", params={"parts": "equity,trades"})
    ).json()
    assert early["trades"] == [] and early["equity"]["t"] == [] and early["orders"] is None

    done = await wait_done(user_client, f"/backtests/{backtest_id}")
    assert done["status"] == "done", done["error"]
    assert done["progress"] == 1 and done["finished_at"] is not None and done["error"] == ""
    metrics = done["metrics"]
    assert metrics["bars"] > 400 and metrics["trades"] > 0
    assert isinstance(metrics["total_return"], float) and metrics["benchmark_return"] is not None

    job = (await user_client.get(f"{API}/jobs/{done['job_id']}")).json()
    assert (job["kind"], job["status"], job["ref_type"], job["ref_id"]) == ("backtest", "done", "backtest", backtest_id)
    assert job["progress"] == 1 and job["result"] == {"backtest_id": backtest_id}

    parts = "equity,trades,orders,fills,per_symbol,monthly_returns,series,warnings,logs"
    artifacts = (await user_client.get(f"{API}/backtests/{backtest_id}/artifacts", params={"parts": parts})).json()
    equity = artifacts["equity"]
    assert set(equity) == {"t", "equity", "cash", "exposure", "drawdown", "benchmark"}
    assert len(equity["t"]) == len(equity["equity"]) == metrics["bars"]
    assert equity["equity"][0] == pytest.approx(100000, rel=0.02) and equity["benchmark"][-1] is not None
    assert len(artifacts["trades"]) >= metrics["trades"] and {"symbol", "exit_reason"} <= set(artifacts["trades"][0])
    assert artifacts["orders"] and artifacts["fills"] and artifacts["per_symbol"] and artifacts["monthly_returns"]
    assert "fast_ma" in artifacts["series"]["SYN-ALFA"]["indicators"]
    assert any("generated" in warning for warning in artifacts["warnings"])

    only = (await user_client.get(f"{API}/backtests/{backtest_id}/artifacts", params={"parts": "trades"})).json()
    assert only["equity"] is None and only["trades"] == artifacts["trades"]
    bad = await user_client.get(f"{API}/backtests/{backtest_id}/artifacts", params={"parts": "equity,secrets"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_parts"

    listed = (
        await user_client.get(f"{API}/backtests", params={"strategy_id": strategy["id"], "status": "done"})
    ).json()
    assert [item["id"] for item in listed["items"]] == [backtest_id]
    assert (await user_client.delete(f"{API}/backtests/{backtest_id}")).status_code == 204
    assert (await user_client.get(f"{API}/backtests/{backtest_id}")).status_code == 404
    assert (await user_client.get(f"{API}/backtests/{backtest_id}/artifacts")).status_code == 404


async def test_backtest_requests_are_checked_before_queueing(user_client: ApiClient) -> None:
    async def post(body: dict[str, object]) -> tuple[int, str]:
        response = await user_client.post(f"{API}/backtests", json=body)
        return response.status_code, response.json()["error"]["code"]

    assert await post({"spec": spec(universe=[]), "config": BACKTEST_CONFIG}) == (422, "invalid_strategy")
    assert await post({"spec": spec(), "config": {**BACKTEST_CONFIG, "params": {"nope": 1}}}) == (
        422,
        "invalid_strategy",
    )
    assert await post({"spec": spec(), "config": {**BACKTEST_CONFIG, "start": "1980-01-01"}}) == (
        422,
        "window_too_long",
    )
    assert await post({"spec": spec(), "config": {**BACKTEST_CONFIG, "start": "2999-01-01", "end": None}}) == (
        422,
        "invalid_window",
    )
    assert await post({"strategy_id": 999, "config": BACKTEST_CONFIG}) == (404, "strategy_not_found")
    assert (await post({"config": BACKTEST_CONFIG}))[0] == 422
    assert (await user_client.get(f"{API}/backtests")).json()["items"] == []
    assert (await user_client.get(f"{API}/jobs")).json()["items"] == []


@pytest.mark.settings(max_concurrent_jobs_per_user=1)
async def test_cancelling_a_running_and_a_queued_backtest(user_client: ApiClient, context: AppContext) -> None:
    body = {"spec": spec(), "config": BACKTEST_CONFIG}
    first = (await user_client.post(f"{API}/backtests", json=body)).json()
    second = (await user_client.post(f"{API}/backtests", json=body)).json()

    # The second run waits for the user's only job slot: cancelling it never starts a process.
    canceled = await user_client.post(f"{API}/backtests/{second['id']}/cancel")
    assert canceled.status_code == 200 and canceled.json()["status"] == "canceled"

    # The first is loading data or starting its worker process: it stops cooperatively.
    response = await user_client.post(f"{API}/backtests/{first['id']}/cancel")
    assert response.status_code == 200 and response.json()["status"] in ("running", "queued", "canceled")
    ended = await wait_done(user_client, f"/backtests/{first['id']}")
    assert ended["status"] == "canceled" and ended["metrics"] == {} and ended["finished_at"] is not None
    job = await context.jobs.wait(first["job_id"])
    assert job.status == "canceled"
    assert context.processes.active == 0

    again = await user_client.post(f"{API}/backtests/{first['id']}/cancel")
    assert again.status_code == 200 and again.json()["status"] == "canceled"


async def test_optimization_job_with_out_of_sample_table_and_apply(user_client: ApiClient) -> None:
    strategy = await create_strategy(user_client)
    config = {"backtest": BACKTEST_CONFIG, "min_trades": 0, "oos_fraction": 0.3}
    response = await user_client.post(f"{API}/optimizations", json={"strategy_id": strategy["id"], "config": config})
    assert response.status_code == 202, response.text
    queued = response.json()
    assert queued["status"] == "queued" and queued["summary"] == {"grid_size": 9}
    optimization_id = queued["id"]
    early = await user_client.post(f"{API}/optimizations/{optimization_id}/apply")
    assert early.status_code == 409 and early.json()["error"]["code"] == "optimization_not_done"

    done = await wait_done(user_client, f"/optimizations/{optimization_id}")
    assert done["status"] == "done", done["error"]
    summary, trials = done["summary"], done["trials"]
    assert summary["method"] == "grid" and summary["grid_size"] == 9 and len(trials) == 9
    assert summary["ranges"] == {"fast": [5, 10, 15], "slow": [20, 30, 40]}
    assert summary["in_sample"][1] < summary["out_of_sample"][0]
    table = summary["top"]
    assert table and all(row["in_sample"] is not None and row["out_of_sample"] is not None for row in table)
    assert table[0]["params"] == summary["best_params"] == trials[0]["params"]
    objectives = [trial["objective"] for trial in trials if trial["eligible"]]
    assert objectives == sorted(objectives, reverse=True)
    listed = (await user_client.get(f"{API}/optimizations")).json()["items"]
    assert [item["id"] for item in listed] == [optimization_id] and "trials" not in listed[0]

    # Nothing was written back on its own; applying is the explicit step and creates a version.
    assert (await user_client.get(f"{API}/strategies/{strategy['id']}")).json()["version"] == 1
    applied = await user_client.post(f"{API}/optimizations/{optimization_id}/apply")
    assert applied.status_code == 201, applied.text
    best = summary["best_params"]
    saved = applied.json()
    assert saved["id"] == strategy["id"]
    assert {name: item["value"] for name, item in saved["spec"]["params"].items()} == best
    versions = (await user_client.get(f"{API}/strategies/{strategy['id']}/versions")).json()["items"]
    expected_version = 1 if best == {"fast": 5, "slow": 30} else 2
    assert saved["version"] == expected_version
    assert versions[0]["source"] == ("user" if expected_version == 1 else "optimizer")

    ranked = await user_client.post(f"{API}/optimizations/{optimization_id}/apply", json={"rank": 8})
    assert ranked.status_code == 201 and ranked.json()["version"] == expected_version + 1
    assert {n: i["value"] for n, i in ranked.json()["spec"]["params"].items()} == trials[8]["params"]
    explicit = await user_client.post(
        f"{API}/optimizations/{optimization_id}/apply", json={"params": {"fast": 3, "slow": 45}, "note": "by hand"}
    )
    assert explicit.status_code == 201, explicit.text
    fast = explicit.json()["spec"]["params"]["fast"]
    assert (fast["value"], fast["min"]) == (3, 3)
    newest = (await user_client.get(f"{API}/strategies/{strategy['id']}/versions")).json()["items"][0]
    assert (newest["source"], newest["note"]) == ("optimizer", "by hand")
    for body in ({"rank": 99}, {"params": {"unknown": 1}}, {"rank": 0, "params": {"fast": 5}}):
        refused = await user_client.post(f"{API}/optimizations/{optimization_id}/apply", json=body)
        assert refused.status_code == 422, refused.text

    assert (await user_client.delete(f"{API}/optimizations/{optimization_id}")).status_code == 204
    assert (await user_client.get(f"{API}/optimizations/{optimization_id}")).status_code == 404


async def test_optimization_of_an_unsaved_spec_and_refused_requests(user_client: ApiClient) -> None:
    config = {"backtest": BACKTEST_CONFIG, "min_trades": 0, "oos_fraction": 0, "max_trials": 4, "seed": 7}
    walk_forward = {**config, "walk_forward": {"train_bars": 120, "test_bars": 40}}
    refused = await user_client.post(f"{API}/optimizations", json={"spec": spec(), "config": walk_forward})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "walk_forward_unavailable"
    fixed = spec(params={}, indicators={"fast_ma": "sma(close, 5)", "slow_ma": "sma(close, 30)"})
    nothing = await user_client.post(f"{API}/optimizations", json={"spec": fixed, "config": config})
    assert nothing.status_code == 422 and nothing.json()["error"]["code"] == "invalid_optimization"

    created = await user_client.post(f"{API}/optimizations", json={"spec": spec(), "config": config})
    assert created.status_code == 202, created.text
    done = await wait_done(user_client, f"/optimizations/{created.json()['id']}")
    assert done["status"] == "done", done["error"]
    assert done["summary"]["method"] == "random" and len(done["trials"]) == 4
    assert done["summary"]["out_of_sample"] is None and done["strategy_id"] is None

    applied = await user_client.post(f"{API}/optimizations/{done['id']}/apply")
    assert applied.status_code == 201, applied.text
    strategy = applied.json()
    assert strategy["version"] == 1 and strategy["name"] == "Crossover"
    versions = (await user_client.get(f"{API}/strategies/{strategy['id']}/versions")).json()["items"]
    assert versions[0]["source"] == "optimizer"


@pytest.mark.parametrize(
    "rules",
    [
        {"slippage_bps": -500},  # every fill better than the market
        {"commission": {"kind": "percent", "rate": -1}},
        {"slippage_bps": "abc"},
        {"slippage_bps": "1e999999"},
        {"commission": {"kind": "weird", "rate": 1}},
        {"initial_margin": 0},
        {"no_such_setting": 1},
    ],
)
async def test_runs_check_their_account_settings_like_an_account(user_client: ApiClient, rules: dict[str, Any]):
    config = BACKTEST_CONFIG | {"settings": rules, "account_kind": "margin"}
    for path, body in (("backtests", config), ("optimizations", {"backtest": config})):
        response = await user_client.post(f"{API}/{path}", json={"spec": spec(), "config": body})
        assert response.status_code == 422, (path, response.text)
        assert response.json()["error"]["code"] == "invalid_settings"


async def test_a_run_on_a_text_that_is_no_symbol_is_refused(user_client: ApiClient):
    config = BACKTEST_CONFIG | {"symbols": ["not a symbol!"]}
    for path, body in (("backtests", config), ("optimizations", {"backtest": config})):
        response = await user_client.post(f"{API}/{path}", json={"spec": spec(), "config": body})
        assert response.status_code == 422, (path, response.text)


@pytest.mark.parametrize("path", ["backtests", "optimizations"])
async def test_lists_show_the_outcome_of_a_run_whose_job_ended_without_it(
    user_client: ApiClient, context: AppContext, path: str
):
    """The job runner can stop a handler before it has recorded how its run ended."""
    search = {"backtest": BACKTEST_CONFIG, "params": {"fast": {"min": 5, "max": 6, "step": 1}}}
    config = BACKTEST_CONFIG if path == "backtests" else search
    created = await user_client.post(f"{API}/{path}", json={"spec": spec(), "config": config})
    assert created.status_code in (201, 202), created.text
    await wait_done(user_client, f"/{path}/{created.json()['id']}")
    async with context.db.write_session() as session:
        await session.execute(update(Backtest if path == "backtests" else Optimization).values(status="running"))
        await session.execute(update(Job).values(status="failed", error="stopped"))
    (listed,) = (await user_client.get(f"{API}/{path}")).json()["items"]
    assert (listed["status"], listed["error"]) == ("failed", "stopped")
