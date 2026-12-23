"""Every report says how often the strategy had been tried, also after reports were deleted."""

from __future__ import annotations

import multiprocessing
from typing import Any

import pytest
from sqlalchemy import update

from app.api.state import AppContext
from app.db.models.quant import Optimization
from app.quant.metrics import expected_max_sharpe
from tests.conftest import API, ApiClient
from tests.integration.api_quant.quant_support import BACKTEST_CONFIG, create_strategy, spec, wait_done
from tests.unit.marketdata.fakes import wait_until

SEARCH = {"backtest": BACKTEST_CONFIG, "min_trades": 0, "oos_fraction": 0.3}
WALK_FORWARD = {
    "backtest": BACKTEST_CONFIG,
    "min_trades": 0,
    "walk_forward": {"train_bars": 200, "test_bars": 200},
}


async def report(client: ApiClient, kind: str, **body: Any) -> dict[str, Any]:
    created = await client.post(f"{API}/{kind}", json=body)
    assert created.status_code == 202, created.text
    done = await wait_done(client, f"/{kind}/{created.json()['id']}")
    assert done["status"] == "done", done["error"]
    return done


async def test_tries_are_counted_over_all_reports_and_survive_them(user_client: ApiClient) -> None:
    strategy = await create_strategy(user_client)
    mine = {"strategy_id": strategy["id"]}
    first = await report(user_client, "backtests", **mine, config=BACKTEST_CONFIG)
    tries = first["tries"]
    assert (tries["own"], tries["earlier"], tries["total"], tries["origin"]) == (1, 0, 1, "")
    assert tries["luck"]["lucky_sharpe"] == 0 and tries["luck"]["spread"] == "sampling"
    assert tries["luck"]["sharpe"] == first["metrics"]["sharpe"]
    assert tries["luck"]["days"] == first["metrics"]["bars"] - 1

    search = await report(user_client, "optimizations", **mine, config=SEARCH)
    assert (search["tries"]["own"], search["tries"]["earlier"], search["tries"]["total"]) == (9, 1, 10)
    luck = search["tries"]["luck"]
    assert luck["spread"] == "search" and luck["sharpe"] == pytest.approx(search["trials"][0]["in_sample"]["sharpe"])
    assert (await user_client.get(f"{API}/strategies/{strategy['id']}")).json()["tries"] == 10

    # Deleted reports still happened, and a new version is the same strategy.
    assert (await user_client.delete(f"{API}/backtests/{first['id']}")).status_code == 204
    assert (await user_client.delete(f"{API}/optimizations/{search['id']}")).status_code == 204
    changed = await user_client.patch(f"{API}/strategies/{strategy['id']}", json={"spec": spec(plots=[])})
    assert (changed.json()["version"], changed.json()["tries"]) == (2, 10)
    second = await report(user_client, "backtests", **mine, config=BACKTEST_CONFIG)
    assert (second["tries"]["earlier"], second["tries"]["total"]) == (10, 11)
    days = second["tries"]["luck"]["days"]
    assert second["tries"]["luck"]["lucky_sharpe"] == pytest.approx(
        expected_max_sharpe(11, 1 / (days - 1)) * second["metrics"]["periods_per_year"] ** 0.5
    )

    # The same search again meets a higher hurdle than before.
    again = await report(user_client, "optimizations", **mine, config=SEARCH)
    assert (again["tries"]["earlier"], again["tries"]["total"]) == (11, 20)
    assert again["trials"] == search["trials"]
    assert again["tries"]["luck"]["lucky_sharpe"] > luck["lucky_sharpe"]
    assert again["summary"]["deflated_sharpe"] < search["summary"]["deflated_sharpe"]
    warning = next(text for text in again["summary"]["warnings"] if "Deflated Sharpe Ratio" in text)
    assert "correcting for 20 tries, 11 of them before this search" in warning
    assert any("generated" in text for text in again["summary"]["warnings"])

    windows = await report(user_client, "optimizations", **mine, config=WALK_FORWARD)
    figures = windows["summary"]["walk_forward"]
    assert windows["tries"]["own"] == figures["windows"] * 9 and windows["tries"]["earlier"] == 20
    assert windows["tries"]["luck"]["sharpe"] == figures["sharpe"]
    assert windows["tries"]["luck"]["spread"] == "sampling"

    # A fork is a strategy of its own; it says where it comes from.
    fork = (await user_client.post(f"{API}/strategies/{strategy['id']}/fork", json={})).json()
    assert fork["tries"] == 0
    copied = await report(user_client, "backtests", strategy_id=fork["id"], config=BACKTEST_CONFIG)
    assert (copied["tries"]["earlier"], copied["tries"]["total"]) == (0, 1)
    assert copied["tries"]["origin"] == f"Forked from “Crossover” (strategy {strategy['id']}, version 2)."


async def test_parallel_searches_count_every_try_once_and_a_killed_worker_none(user_client: ApiClient) -> None:
    strategy = await create_strategy(user_client)
    request = {"strategy_id": strategy["id"], "config": SEARCH}
    queued = [(await user_client.post(f"{API}/optimizations", json=request)).json()["id"] for _ in range(2)]
    both = [(await wait_done(user_client, f"/optimizations/{number}"))["tries"] for number in queued]
    assert sorted((tries["own"], tries["earlier"], tries["total"]) for tries in both) == [(9, 0, 9), (9, 9, 18)]

    long = {**SEARCH, "backtest": {**BACKTEST_CONFIG, "start": "2005-01-03"}}
    lost = await user_client.post(f"{API}/optimizations", json={**request, "config": long})
    await wait_until(lambda: bool(multiprocessing.active_children()), 30)
    multiprocessing.active_children()[0].kill()
    failed = await wait_done(user_client, f"/optimizations/{lost.json()['id']}")
    assert (failed["status"], failed["tries"]) == ("failed", None)
    assert failed["error"] == "A worker process ended unexpectedly (possibly out of memory)."
    assert (await user_client.get(f"{API}/strategies/{strategy['id']}")).json()["tries"] == 18


async def test_only_backtests_that_ran_are_tries(user_client: ApiClient) -> None:
    # A window of zero bars is an invalid parameter set and never runs.
    ranges = {"fast": {"min": 0, "max": 10, "step": 5}, "slow": {"min": 20, "max": 40, "step": 10}}
    strategy = await create_strategy(user_client)
    too_short = {**SEARCH, "backtest": {**BACKTEST_CONFIG, "end": "2021-01-20"}}
    queued = await user_client.post(f"{API}/optimizations", json={"strategy_id": strategy["id"], "config": too_short})
    failed = await wait_done(user_client, f"/optimizations/{queued.json()['id']}")
    assert (failed["status"], failed["tries"]) == ("failed", None)
    assert (await user_client.get(f"{API}/strategies/{strategy['id']}")).json()["tries"] == 0
    search = await report(user_client, "optimizations", strategy_id=strategy["id"], config={**SEARCH, "params": ranges})
    assert len(search["trials"]) == 9
    assert search["tries"]["own"] == sum(1 for trial in search["trials"] if not trial["error"]) == 6


async def test_an_unsaved_strategy_has_no_past_until_a_search_is_applied(user_client: ApiClient) -> None:
    done = await report(user_client, "backtests", spec=spec(), config=BACKTEST_CONFIG)
    assert (done["tries"]["own"], done["tries"]["earlier"], done["tries"]["total"]) == (1, None, 1)
    search = await report(user_client, "optimizations", spec=spec(), config=SEARCH)
    assert (search["tries"]["own"], search["tries"]["earlier"]) == (9, None)
    applied = (await user_client.post(f"{API}/optimizations/{search['id']}/apply")).json()
    assert applied["tries"] == 9


async def test_a_search_from_before_the_count_still_gets_its_yardstick(
    user_client: ApiClient, context: AppContext
) -> None:
    strategy = await create_strategy(user_client)
    search = await report(user_client, "optimizations", strategy_id=strategy["id"], config=SEARCH)
    old = {key: value for key, value in search["summary"].items() if key != "luck"}
    async with context.db.write_session() as session:
        await session.execute(update(Optimization).where(Optimization.id == search["id"]).values(summary=old))
    tries = (await user_client.get(f"{API}/optimizations/{search['id']}")).json()["tries"]
    assert tries["luck"]["days"] is None
    for name in ("sharpe", "lucky_sharpe"):
        assert tries["luck"][name] == pytest.approx(search["tries"]["luck"][name], abs=1e-3)
