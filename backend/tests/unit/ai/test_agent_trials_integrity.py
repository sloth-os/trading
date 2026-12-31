"""Agent trials: what must hold for repetitions to be comparable, and what must not be left behind."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from app.ai.trials import TrialRequest
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.db.models import AgentTrial, Job
from app.db.models.sim import Account
from app.db.session import Database
from app.llm.demo import ScriptStep
from app.llm.types import ToolResultPart
from app.marketdata.calendar import get_calendar
from tests.unit.ai.trials_support import FIRST, START, TrialEnv, buy, finish, make_trials

SESSIONS = 6


@pytest.fixture
async def t(db: Database, settings: Settings) -> AsyncIterator[TrialEnv]:
    env = await make_trials(db, settings)
    yield env
    for runner in env.runners:
        await runner.stop()


def request(**fields: Any) -> TrialRequest:
    return TrialRequest(**{"start": FIRST, "sessions": SESSIONS, "decide_every": 2, "repetitions": 2, **fields})


def days() -> list[date]:
    calendar = get_calendar("XNYS")
    return calendar.sessions_between(START, calendar.add_sessions(FIRST, SESSIONS - 1))


# --------------------------------------------------------------------------------------------------
# Real and generated prices
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("trades", [True, False])
async def test_a_trial_stops_when_the_server_changes_its_kind_of_prices(t: TrialEnv, trades: bool) -> None:
    def script(run: int) -> list[Any]:
        if run == 4:
            t.env.h.market.mode = "synthetic"  # in the middle of the second repetition
        return [buy(5), finish()] if trades else [finish()]

    t.brain(script)
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request(repetitions=3)))
    assert trial.row.status == "stopped" and "generated prices" in trial.row.error
    assert [item.number for item in trial.repetitions] == [1]
    assert await t.hidden_worlds() == []


async def test_a_trial_that_waited_does_not_begin_at_other_prices(t: TrialEnv) -> None:
    await t.jobs.stop()
    trial = await t.trials.create(t.alice, (await t.agent()).id, request())
    t.env.h.market.mode = "synthetic"
    await t.restart()
    view = await t.finished(trial)
    assert view.row.status == "stopped" and view.repetitions == [] and t.factory.runs == 0


async def test_a_trial_keeps_its_kind_of_prices(t: TrialEnv) -> None:
    """History at real prices is neither compared with history at generated ones nor called generated later."""
    agent = await t.agent()
    real = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    assert real.training.state == "unknown"
    t.env.h.market.mode = "synthetic"
    generated = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    assert generated.row.status == "done" and generated.training.state == "generated"
    assert (await t.trials.get(t.alice, real.row.id)).training.state == "unknown"
    for trial in (real, generated):
        assert (await t.trials.list_trials(t.alice, comparable_to=trial.row.id))[0] == []
    with pytest.raises(ValidationFailed, match="real prices"):
        await t.trials.plan(t.alice, agent.id, TrialRequest(same_market_as=real.row.id))
    same = await t.trials.create(t.alice, agent.id, TrialRequest(same_market_as=generated.row.id, repetitions=2))
    assert (await t.finished(same)).row.status == "done"


# --------------------------------------------------------------------------------------------------
# Alternatives
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("minutes", [5, 19, 25], ids=lambda minutes: f"{minutes} minutes after the bell")
async def test_a_trial_up_to_the_last_session(t: TrialEnv, minutes: int) -> None:
    """No model is asked about a day that cannot be played yet."""
    today = date(2024, 6, 11)
    t.env.h.clock.set(datetime(2024, 6, 11, 20, 0, tzinfo=UTC) + timedelta(minutes=minutes))
    agent = await t.agent()
    wanted = TrialRequest(start=FIRST, end=today, decide_every=2, repetitions=2)
    if minutes < 20:
        with pytest.raises(ValidationFailed) as refused:
            await t.trials.create(t.alice, agent.id, wanted)
        assert "Jun 10, 2024, the last completed session" in str(refused.value) and t.factory.runs == 0
    else:
        trial = await t.finished(await t.trials.create(t.alice, agent.id, wanted))
        assert (trial.row.status, trial.row.end_ts.date()) == ("done", today)


async def test_a_trial_whose_last_day_has_no_prices_yet_ends_with_a_reason(
    t: TrialEnv, caplog: pytest.LogCaptureFixture
) -> None:
    """The next morning. The bar of the share that the agent holds comes later than all others."""
    t.brain(lambda _run: [buy(5), finish()])
    t.env.h.clock.set(datetime(2024, 6, 12, 11, 0, tzinfo=UTC))
    t.env.h.market.late_bars = {"AAA"}
    del t.env.h.market._bars["AAA"][date(2024, 6, 11)]
    wanted = TrialRequest(start=FIRST, end=date(2024, 6, 11), decide_every=2, repetitions=2)
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, wanted))
    assert trial.row.status == "stopped" and "not known yet" in trial.row.error
    assert [record for record in caplog.records if record.levelname == "ERROR"] == []


async def test_the_benchmark_is_bought_at_the_first_open_like_everything_else(t: TrialEnv) -> None:
    """Prices fall by almost a tenth before the first open. Nobody who decides at the start can lose that."""
    for offset, day in enumerate(days()[1:]):
        level = 115.0 + offset
        t.env.h.market.set_bar("SPY", day, (level, level + 1, level - 1, level + 0.5, 1e6))
    t.brain(lambda run: [buy(60, "SPY"), finish()] if run % 3 == 0 else [finish()])
    agent = await t.agent(universe={"symbols": ["SPY"]})
    view = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    benchmark, parts = view.row.alternatives or []
    assert benchmark["curve"] == parts["curve"] and benchmark["label"] == "SPY"
    # All but the reserve, bought at the open of 115 with slippage and commission.
    shares = 9950 / (115 * 1.001)
    assert benchmark["total_return"] == pytest.approx((shares * (120.5 - 115 * 1.001) - 1) / 10_000, abs=1e-4)
    (one, two) = view.repetitions
    assert one.figures.total_return == two.figures.total_return
    assert one.figures.total_return == pytest.approx((60 * (120.5 - 115 * 1.001) - 1) / 10_000, abs=1e-5)
    assert view.better["benchmark"] == 0


# --------------------------------------------------------------------------------------------------
# The inside of a hidden world
# --------------------------------------------------------------------------------------------------


async def test_the_agent_finds_its_own_account_in_the_list_of_accounts(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(tool_calls=[("list_accounts", {})]), finish()])
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request()))
    assert trial.row.status == "done"
    for client in t.factory.clients:
        (answer,) = [
            part
            for message in client.requests[1].messages
            for part in message.parts
            if isinstance(part, ToolResultPart)
        ]
        (account,) = json.loads(answer.content)["accounts"]
        assert account["name"].startswith("Repetition ") and account["cash"] == "10000.00"


async def test_no_other_model_answers_when_the_provider_is_removed_before_a_run(t: TrialEnv) -> None:
    other = await t.env.stack.add_provider(t.alice, name="Other")
    agent = await t.agent()
    step, taken = t.env.h.sim.replay.step, 0

    async def remove_and_step(*args: Any) -> Any:
        nonlocal taken
        taken += 1
        if taken == 4:  # on the way to the last decision of the first repetition
            await t.env.stack.providers.delete(t.alice, t.provider_id)
        return await step(*args)

    t.env.h.sim.replay.step = remove_and_step  # type: ignore[method-assign]
    trial = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    assert not [endpoint for endpoint in t.factory.endpoints if endpoint.key.startswith(f"p{other}:")]
    assert trial.row.status == "stopped" and "removed" in trial.row.error and trial.repetitions == []


# --------------------------------------------------------------------------------------------------
# What is left behind
# --------------------------------------------------------------------------------------------------


async def test_a_cancellation_while_a_repetition_is_set_up_leaves_no_world(t: TrialEnv) -> None:
    waiting = asyncio.Event()

    async def claim(*_args: Any, **_fields: Any) -> None:
        waiting.set()
        await asyncio.sleep(60)

    t.env.h.sim.automation.claim = claim  # type: ignore[assignment, method-assign]
    trial = await t.trials.create(t.alice, (await t.agent()).id, request())
    await asyncio.wait_for(waiting.wait(), 20)
    assert len(await t.hidden_worlds()) == 1
    await t.trials.cancel(t.alice, trial.row.id)
    assert (await t.finished(trial, seconds=5)).row.status == "canceled"
    assert await t.hidden_worlds() == [] and await t.count(Account) == 1


async def test_a_trial_whose_job_was_never_queued_does_not_block_the_next_one(t: TrialEnv) -> None:
    """The process ended between storing the trial and queueing its job."""
    agent = await t.agent()
    lost = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    async with t.db.write_session() as session:
        await session.execute(update(AgentTrial).values(status="queued", job_id=None, finished_at=None))
        await session.execute(update(Job).values(ref_id=None))
    await t.restart()
    view = await t.trials.get(t.alice, lost.row.id)
    assert view.row.status == "failed" and view.row.finished_at is not None
    assert (await t.finished(await t.trials.create(t.alice, agent.id, request()))).row.status == "done"


async def test_a_trial_finds_its_job_again_after_a_crash(t: TrialEnv) -> None:
    """The process ended between queueing the job and noting its number in the trial: it can still be cancelled."""
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)])
    trial = await t.trials.create(t.alice, (await t.agent()).id, request())
    await t.begun(1)
    async with t.db.write_session() as session:
        await session.execute(update(AgentTrial).values(job_id=None))
    await t.restart()
    await t.begun(2)
    await t.trials.cancel(t.alice, trial.row.id)
    assert (await t.finished(trial, seconds=5)).row.status == "canceled"
