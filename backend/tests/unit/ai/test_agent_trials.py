"""Agent trials: repetitions, what they say together, and everything that can end one early."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import date
from decimal import Decimal
from statistics import median

import pytest
from sqlalchemy import select, update

from app.ai.providers import ProviderUpdate
from app.ai.trials import TrialRequest, TrialView
from app.core.config import Settings
from app.core.errors import Conflict, NotFound, RateLimited, ValidationFailed
from app.db.models import Agent, AgentMemory, AgentRun, AgentTrialRepetition, User
from app.db.models.sim import Account, Order, World
from app.db.session import Database
from app.llm.demo import ScriptStep
from app.llm.types import LLMError, LLMErrorKind
from app.marketdata import synthetic
from app.marketdata.calendar import get_calendar
from tests.unit.ai.agents_support import HISTORY_START
from tests.unit.ai.trials_support import FIRST, START, TrialEnv, buy, finish, make_trials, steep, wavy
from tests.unit.sim.fakes import received

SESSIONS = 6


@pytest.fixture
async def t(db: Database, settings: Settings) -> AsyncIterator[TrialEnv]:
    env = await make_trials(db, settings)
    yield env
    for runner in env.runners:
        await runner.stop()


def request(**fields: object) -> TrialRequest:
    values: dict[str, object] = {"start": FIRST, "sessions": SESSIONS, "decide_every": 2, "repetitions": 3}
    return TrialRequest(**{**values, **fields})  # type: ignore[arg-type]


def index_of(day: date) -> int:
    return len(get_calendar("XNYS").sessions_between(HISTORY_START, day)) - 1


def days() -> list[date]:
    calendar = get_calendar("XNYS")
    return calendar.sessions_between(START, calendar.add_sessions(FIRST, SESSIONS - 1))


def decline(curve: list[float]) -> float:
    peak, worst = curve[0], 0.0
    for value in curve:
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return worst


def differing(run: int) -> list[object]:
    """Three runs per repetition; repetition ``n`` buys ``10 * n`` shares in its first one."""
    repetition, step = divmod(run, 3)
    return [buy(10 * (repetition + 1)), finish(f"Bought in {repetition + 1}.")] if step == 0 else [finish()]


# --------------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------------


async def test_repetitions_differ_and_their_figures_can_be_recomputed(t: TrialEnv) -> None:
    t.brain(differing)
    agent = await t.agent()
    events = t.env.h.subscribe(t.alice)
    view = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    assert (view.row.status, view.row.error) == ("done", "")
    assert t.factory.runs == 9 and [item.number for item in view.repetitions] == [1, 2, 3]

    # Bought at the open after the starting day for 0.1 % more, one dollar of commission, then held.
    prices = [wavy(index_of(day)) for day in days()]
    returns = []
    for number, item in enumerate(view.repetitions, start=1):
        shares = 10 * number
        paid = round(prices[1] * 1.001, 4)
        equity = [10_000.0] + [10_000 - 1 - shares * paid + shares * price for price in prices[1:]]
        assert item.curve == pytest.approx([value / 10_000 for value in equity], abs=2e-6)
        returns.append(equity[-1] / 10_000 - 1)
        assert item.figures.total_return == pytest.approx(returns[-1], abs=2e-6)
        assert item.figures.max_drawdown == pytest.approx(decline(equity), abs=2e-6)
        assert (item.figures.trades, item.figures.orders, item.figures.closed_trades) == (1, 1, 0)
        assert item.figures.costs == pytest.approx(1 + shares * paid * 0.001, abs=0.011)
        assert [order["symbol"] for order in item.orders] == ["AAA"]
        assert [run["summary"] for run in item.runs] == [f"Bought in {number}.", "Done.", "Done."]
        assert [run["world_ts"][:10] for run in item.runs] == [days()[i].isoformat() for i in (0, 2, 4)]
    assert len({round(value, 6) for value in returns}) == 3

    found = view.spreads["total_return"]
    assert (found.median, found.low, found.high) == pytest.approx(
        (median(returns), min(returns), max(returns)), abs=2e-6
    )
    assert view.spreads["trades"].median == 1
    assert view.median_curve == view.repetitions[1].curve
    # Two turns in the runs that trade, one in the others, 150 tokens each.
    assert view.usage["runs"] == 9 and view.usage["input_tokens"] == 100 * 12

    # Nobody was told about anything that happened in there, and nothing of it is left.
    assert {event.kind for event in received(events)} == {"job"}
    assert t.env.notices == [] and t.env.h.notices == []
    assert await t.hidden_worlds() == [] and await t.count(Account) == 1 and await t.count(Agent) == 1
    assert await t.count(AgentRun) == await t.count(Order) == 0


async def test_the_alternatives_can_be_recomputed(t: TrialEnv) -> None:
    first, second = index_of(START), index_of(FIRST)
    # No gap on the first day, so that what is sized with the last close can be paid at the open.
    prices = {
        "AAA": lambda i: wavy(first if i == second else i),
        "BBB": lambda i: steep(first if i == second else i),
    }
    for symbol, price in prices.items():
        t.env.h.market.set_bar(symbol, FIRST, price(second))
    t.brain(differing)
    saved = await t.strategies.create(
        t.alice,
        name="All in B",
        spec={
            "name": "All in B",
            "mode": "rebalance",
            "universe": ["BBB"],
            "rebalance": {"schedule": "every_n_bars", "every_n_bars": 500, "cash_buffer": 0.5},
        },
    )
    agent = await t.agent()
    view = await t.finished(await t.trials.create(t.alice, agent.id, request(strategy_id=saved.strategy.id)))
    benchmark, parts, compared = view.row.alternatives or []
    assert benchmark["label"] == "SPY"

    def held(shares: dict[str, float], cash: float) -> list[float]:
        return [1.0] + [
            (cash + sum(count * prices[name](index_of(day)) for name, count in shares.items())) / 10_000
            for day in days()[1:]
        ]

    # Sized with the close of the starting day, filled at the next open with slippage and commission.
    shares = {"AAA": 4975 / wavy(first), "BBB": 4975 / steep(first)}
    cash = 10_000 - 2 - 2 * 4975 * 1.001
    assert parts["curve"] == pytest.approx(held(shares, cash), abs=2e-4)
    spy = [100.0 + 0.25 * index_of(day) for day in days()]
    bought = 9950 / (spy[1] * 1.001)
    assert benchmark["curve"] == pytest.approx(
        [1.0] + [(9_999 + bought * (level - spy[1] * 1.001)) / 10_000 for level in spy[1:]], abs=1e-5
    )
    half = {"BBB": 5000 / steep(first)}
    assert compared["label"] == "All in B"
    assert compared["curve"] == pytest.approx(held(half, 9_999 - 5000 * 1.001), abs=2e-4)

    returns = [item.figures.total_return for item in view.repetitions]
    for item in (benchmark, parts, compared):
        assert item["total_return"] == pytest.approx(item["curve"][-1] - 1, abs=1e-6)
        assert item["max_drawdown"] == pytest.approx(decline(item["curve"]), abs=1e-6)
        assert view.better[item["key"]] == sum(value > item["total_return"] for value in returns)


async def test_every_repetition_begins_without_the_others_and_sees_only_the_past(t: TrialEnv) -> None:
    def script(run: int) -> list[object]:
        note = ("write_journal", {"note": f"note of run {run}"})
        return [ScriptStep(tool_calls=[note]), finish(f"summary {run}")]

    t.brain(script)
    agent = await t.agent()
    await t.finished(await t.trials.create(t.alice, agent.id, request(repetitions=2)))
    closes = {day: wavy(index_of(day)) for day in days()}
    for number, client in enumerate(t.factory.clients):
        text = client.requests[0].messages[0].text
        snapshot = json.loads(text.split("<snapshot>\n")[1].split("\n</snapshot>")[0])
        step = number % 3
        present = days()[2 * step]
        assert snapshot["as_of"][:10] == present.isoformat() == snapshot["world"]["last_session"]
        price = next(row for row in snapshot["universe"] if row["symbol"] == "AAA")["price"]
        assert price == pytest.approx(closes[present])
        own = range(number - step, number)
        assert [note["note"] for note in snapshot["journal"]] == [f"note of run {run}" for run in own]
        assert (snapshot["last_run"] is None) == (step == 0)
        assert snapshot["trade_mode"] == "execute"
    assert await t.count(AgentMemory) == 0


async def test_an_agent_that_stands_still_has_a_spread_of_zero(t: TrialEnv) -> None:
    view = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request(repetitions=2)))
    found = view.spreads["total_return"]
    assert (found.low, found.median, found.high) == (0.0, 0.0, 0.0)
    assert all(item.curve == [1.0] * (SESSIONS + 1) for item in view.repetitions)
    assert view.better["benchmark"] == 0


async def test_a_drawdown_stop_ends_the_decisions_of_one_repetition(t: TrialEnv) -> None:
    calendar = get_calendar("XNYS")
    for offset in range(1, SESSIONS):
        t.env.h.market.set_bar("AAA", calendar.add_sessions(FIRST, offset), 40.0)
    t.brain(lambda run: [buy(60), finish()] if run == 0 else [finish()])
    view = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request(repetitions=2)))
    first, second = view.repetitions
    assert view.row.status == "done" and second.note == ""
    assert first.note.startswith("Drawdown stop") and "no further decisions" in first.note
    assert [run["status"] for run in first.runs] == ["done", "skipped"]
    assert len(first.curve) == SESSIONS + 1


# --------------------------------------------------------------------------------------------------
# Generated markets and trials that can be compared
# --------------------------------------------------------------------------------------------------


async def test_a_generated_market_is_the_same_for_all_repetitions_and_new_for_every_trial(
    t: TrialEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeds = iter(["0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"])
    monkeypatch.setattr("app.ai.trials.new_market_seed", lambda: next(seeds))
    t.brain(lambda run: [buy(5, "SYN-TREND"), finish()] if run % 3 == 0 else [finish()])
    agent = await t.agent()
    asked = request(market="generated", repetitions=2, symbols=["SYN-TREND"])
    first = await t.finished(await t.trials.create(t.alice, agent.id, asked))
    assert first.row.status == "done" and first.training.state == "generated"
    one, two = first.repetitions
    assert one.curve == two.curve and one.figures.trades == 1
    seed = first.row.market_seed
    assert seed is not None and seed not in repr(first)
    bars = synthetic.daily_bars(seed, "SYN-TREND", START, days()[-1])
    paid = round(float(bars.open[1]) * 1.001, 4)
    paid_out = sum(5 * item.value for item in synthetic.dividends(seed, "SYN-TREND", FIRST, days()[-1]))
    assert one.figures.dividends == pytest.approx(paid_out) and paid_out > 0
    expected = 9_999 + 5 * (float(bars.close[-1]) - paid) + paid_out
    assert one.curve[-1] == pytest.approx(expected / 10_000, abs=2e-6)

    other = await t.finished(await t.trials.create(t.alice, agent.id, asked))
    assert other.row.market_seed != seed and other.row.comparison_key != first.row.comparison_key
    same = await t.finished(
        await t.trials.create(t.alice, agent.id, TrialRequest(repetitions=2, same_market_as=first.row.id))
    )
    assert same.row.market_seed == seed and same.repetitions[0].curve == one.curve
    found, _next = await t.trials.list_trials(t.alice, comparable_to=first.row.id)
    assert [item.row.id for item in found] == [same.row.id]


async def test_trials_over_the_same_history_can_be_compared(t: TrialEnv) -> None:
    agent = await t.agent()
    first = await t.finished(await t.trials.create(t.alice, agent.id, request(repetitions=2)))
    second = await t.finished(
        await t.trials.create(t.alice, agent.id, request(sessions=None, end=days()[-1], repetitions=4))
    )
    third = await t.finished(await t.trials.create(t.alice, agent.id, request(decide_every=3)))
    assert first.row.comparison_key == second.row.comparison_key != third.row.comparison_key
    found, _next = await t.trials.list_trials(t.alice, agent_id=agent.id)
    assert [item.row.id for item in found] == [third.row.id, second.row.id, first.row.id]


# --------------------------------------------------------------------------------------------------
# The plan
# --------------------------------------------------------------------------------------------------


async def test_the_plan_counts_runs_and_estimates_tokens(t: TrialEnv) -> None:
    agent = await t.agent(budgets={"max_tokens_per_run": 5000})
    plan = await t.trials.plan(t.alice, agent.id, request(sessions=7))
    assert (plan.sessions, plan.decisions, plan.runs) == (7, 4, 12)
    assert (plan.tokens.basis, plan.tokens.per_run, plan.tokens.total) == ("budget", 5000, 60_000)
    assert plan.trades_directly and plan.allowance is None and plan.window.start == START
    assert plan.first_session == FIRST

    async with t.db.write_session() as session:
        for status, model, tokens in (
            ("done", "model-x", 100),
            ("done", "model-x", 201),
            ("done", "other", 9000),
            ("failed", "model-x", 9000),
        ):
            session.add(
                AgentRun(
                    agent_id=agent.id,
                    user_id=t.alice,
                    account_id=t.account_id,
                    trigger="manual",
                    world_ts=t.env.h.clock(),
                    status=status,
                    usage={"input_tokens": tokens, "output_tokens": 50, "model": model, "provider": {"id": 1}},
                    started_at=t.env.h.clock(),
                )
            )
        await session.flush()
        await session.execute(update(AgentRun).values(agent_id=agent.id))
    assert t.provider_id == 1
    plan = await t.trials.plan(t.alice, agent.id, request(sessions=7))
    assert (plan.tokens.basis, plan.tokens.measured_runs) == ("measured", 2)
    assert plan.tokens.total == round((150 + 251) / 2 * 12)
    assert await t.count(World) == 1 and (await t.trials.list_trials(t.alice))[0] == []


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"repetitions": 1}, "invalid_trial"),
        ({"repetitions": 11}, "invalid_trial"),
        ({"sessions": 1}, "invalid_trial"),
        ({"sessions": 13}, "invalid_trial"),
        ({"sessions": 12, "decide_every": 1, "repetitions": 4}, "too_many_runs"),
        ({"sessions": None}, "invalid_trial"),
        ({"end": date(2024, 7, 1)}, "invalid_trial"),
        ({"sessions": None, "end": date(2024, 5, 1)}, "invalid_trial"),
        ({"start": date(2024, 11, 29)}, "invalid_trial"),
        ({"start": date(2024, 1, 2)}, "no_price_history"),
        ({"symbols": ["SYN-TREND"]}, "invalid_trial"),
        ({"market": "generated"}, "invalid_trial"),
        ({"market": "generated", "symbols": ["AAA"]}, "invalid_trial"),
        ({"market": "generated", "symbols": ["SYN-TREND"], "start": date(2020, 1, 2)}, "invalid_trial"),
        ({"market": "live"}, "invalid_trial"),
    ],
)
async def test_a_plan_that_cannot_be_carried_out_is_refused(t: TrialEnv, fields: dict[str, object], code: str) -> None:
    limits = t.settings.model_copy(update={"max_agent_trial_sessions": 12, "max_agent_trial_runs": 40})
    t.trials._settings = lambda: limits  # type: ignore[attr-defined]
    agent = await t.agent()
    with pytest.raises(ValidationFailed) as refused:
        await t.trials.plan(t.alice, agent.id, request(**fields))
    assert refused.value.code == code


async def test_a_strategy_that_needs_real_symbols_cannot_run_on_a_generated_market(t: TrialEnv) -> None:
    spec = {
        "name": "Follow SPY",
        "mode": "rebalance",
        "universe": ["AAA"],
        "rebalance": {"schedule": "daily", "filter": "close > 1", "fallback_symbol": "SPY"},
    }
    saved = await t.strategies.create(t.alice, name="Follow SPY", spec=spec)
    agent = await t.agent()
    with pytest.raises(ValidationFailed, match="SPY, which does not exist"):
        await t.trials.plan(
            t.alice, agent.id, request(market="generated", symbols=["SYN-TREND"], strategy_id=saved.strategy.id)
        )


# --------------------------------------------------------------------------------------------------
# Early ends
# --------------------------------------------------------------------------------------------------


async def test_a_trial_can_be_canceled_during_a_model_request(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)] if run == 4 else [buy(5), finish()])
    agent = await t.agent()
    trial = await t.trials.create(t.alice, agent.id, request())
    await t.begun(5)
    with pytest.raises(Conflict) as second:
        await t.trials.create(t.alice, agent.id, request())
    assert second.value.code == "trial_active"
    running = await t.trials.get(t.alice, trial.row.id)
    assert running.row.current_repetition == 2 and running.usage["runs"] == 4
    (world,) = await t.hidden_worlds()
    assert world.created_at == t.env.h.clock(), "its prices are per share of that moment"
    await t.trials.cancel(t.alice, trial.row.id)
    view = await t.finished(trial, seconds=5)
    assert view.row.status == "canceled" and view.row.finished_at is not None
    assert [item.number for item in view.repetitions] == [1]
    assert view.spreads == {} and view.median_curve is None and view.better["benchmark"] in (0, 1)
    assert view.usage["runs"] == 5  # the tokens of the interrupted repetition count
    assert await t.hidden_worlds() == [] and await t.count(Account) == 1
    await t.trials.create(t.alice, agent.id, request())  # and the next one may begin


async def test_finished_repetitions_survive_a_restart_and_the_interrupted_one_starts_again(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)] if run in (4, 9) else [buy(5), finish()])
    agent = await t.agent()
    trial = await t.trials.create(t.alice, agent.id, request())
    for hanging in (5, 10):  # one restart per repetition: the attempts are counted anew for each
        await t.begun(hanging)
        before = await t.trials.get(t.alice, trial.row.id)
        await t.restart()
        if hanging == 5:
            kept = before.repetitions[0]
    view = await t.finished(trial)
    assert view.row.status == "done" and [item.number for item in view.repetitions] == [1, 2, 3]
    assert view.repetitions[0].finished_at == kept.finished_at
    assert await t.hidden_worlds() == []


async def test_a_world_left_by_a_crash_is_removed_and_its_tokens_are_counted(t: TrialEnv) -> None:
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request(repetitions=2)))
    row = await t.row(trial.row.id)
    assert row is not None
    place = await t.trials._set_up(row, 1)  # type: ignore[attr-defined]
    async with t.db.write_session() as session:
        session.add(
            AgentRun(
                agent_id=place.agent_id,
                user_id=t.alice,
                account_id=place.account_id,
                trigger="replay",
                world_ts=t.env.h.clock(),
                status="running",
                usage={"input_tokens": 7},
                started_at=t.env.h.clock(),
            )
        )
    assert await t.trials.recover() == 1
    after = await t.trials.get(t.alice, trial.row.id)
    assert after.usage["input_tokens"] == trial.usage["input_tokens"] + 7
    assert await t.hidden_worlds() == [] and await t.count(Account) == 1


async def test_a_trial_stops_when_the_allowance_is_used_up(t: TrialEnv) -> None:
    shared = await t.env.stack.add_provider(None, name="House", shared=True)
    t.provider_id = shared
    agent = await t.agent()
    async with t.db.write_session() as session:
        await session.execute(update(User).values(llm_daily_token_limit=150 * 4))
    plan = await t.trials.plan(t.alice, agent.id, request())
    assert plan.allowance is not None and plan.allowance.remaining == 600
    trial = await t.finished(await t.trials.create(t.alice, agent.id, request()))
    assert trial.row.status == "stopped" and "allowance" in trial.row.error
    assert [item.number for item in trial.repetitions] == [1] and trial.usage["runs"] == 4
    assert await t.hidden_worlds() == []
    with pytest.raises(RateLimited):
        await t.trials.create(t.alice, agent.id, request())


async def test_a_trial_is_answered_like_its_agent_and_by_no_other_provider_than_the_one_named(t: TrialEnv) -> None:
    default = t.provider_id
    t.provider_id = chosen = await t.env.stack.add_provider(t.alice, name="Chosen")
    t.brain(lambda run: [finish()])
    agent = await t.agent()
    assert (await t.trials.plan(t.alice, agent.id, request())).provider["id"] == chosen
    await t.env.stack.providers.update(t.alice, chosen, ProviderUpdate(enabled=False))
    # A provider that is switched off counts as not chosen, and the plan names the one that answers instead.
    assert (await t.trials.plan(t.alice, agent.id, request())).provider["id"] == default
    with pytest.raises(Conflict) as changed:
        await t.trials.create(t.alice, agent.id, request(expected_provider_id=chosen))
    assert changed.value.code == "provider_changed" and t.factory.runs == 0
    trial = await t.finished(await t.trials.create(t.alice, agent.id, request(expected_provider_id=default)))
    assert (trial.row.status, trial.row.provider_id) == ("done", default)


async def test_a_trial_stops_when_its_provider_is_removed_or_changed(t: TrialEnv) -> None:
    trials = []
    for change in ("delete", "params"):
        t.provider_id = await t.env.stack.add_provider(t.alice, name=change)
        agent = await t.agent()
        base = t.factory.runs
        t.brain(lambda run, at=base + 4: [ScriptStep(text="slow", delay_s=0.4)] if run == at else [finish()])
        trial = await t.trials.create(t.alice, agent.id, request())
        await t.begun(base + 5)
        if change == "delete":
            await t.env.stack.providers.delete(t.alice, t.provider_id)
        else:
            await t.env.stack.providers.update(t.alice, t.provider_id, ProviderUpdate(params={"temperature": 0.1}))
        trials.append(await t.finished(trial))
    removed, changed = trials
    assert removed.row.status == changed.row.status == "stopped"
    assert "removed" in removed.row.error and "were changed" in changed.row.error
    assert len(removed.repetitions) == len(changed.repetitions) == 1
    assert t.factory.endpoints[-1].key.startswith(f"p{t.provider_id}:")


async def test_a_trial_stops_after_three_failed_runs_in_a_row(t: TrialEnv) -> None:
    error = LLMError(LLMErrorKind.SERVER, "The model is broken.")
    t.brain(lambda run: [ScriptStep(error=error)] if run in (1, 3, 4, 5) else [finish()])
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request()))
    assert trial.row.status == "stopped" and trial.row.error.startswith("3 runs in a row did not succeed")
    (kept,) = trial.repetitions
    assert [run["status"] for run in kept.runs] == ["done", "failed", "done"]
    assert kept.note.startswith("1 of 3 runs did not succeed") and trial.failed_runs == 1
    assert t.env.notices == []


@pytest.mark.parametrize(
    ("bad", "fields", "runs"),
    [
        # Two decisions in each repetition, and one: no repetition has three runs by itself.
        (lambda _run: True, {"decide_every": 3, "repetitions": 4}, 3),
        (lambda _run: True, {"decide_every": 6, "repetitions": 5}, 3),
        # The last run of the first repetition and the first two of the second.
        (lambda run: run in (2, 3, 4), {"decide_every": 2, "repetitions": 3}, 5),
    ],
    ids=["two runs", "one run", "across the border"],
)
async def test_failed_runs_are_counted_across_the_repetitions(
    t: TrialEnv, bad: Callable[[int], bool], fields: dict[str, int], runs: int
) -> None:
    error = LLMError(LLMErrorKind.SERVER, "The model is broken.")
    t.brain(lambda run: [ScriptStep(error=error)] if bad(run) else [finish()])
    trial = await t.finished(await t.trials.create(t.alice, (await t.agent()).id, request(**fields)))
    assert trial.row.status == "stopped" and trial.row.error.startswith("3 runs in a row did not succeed")
    assert t.factory.runs == runs


async def test_a_run_that_succeeds_begins_the_count_of_failed_runs_again(t: TrialEnv) -> None:
    error = LLMError(LLMErrorKind.SERVER, "The model is broken.")
    t.brain(lambda run: [finish()] if run % 3 == 2 else [ScriptStep(error=error)])
    trial = await t.finished(
        await t.trials.create(t.alice, (await t.agent()).id, request(decide_every=3, repetitions=4))
    )
    assert (trial.row.status, trial.failed_runs, t.factory.runs) == ("done", 6, 8)


async def test_disabling_or_deleting_the_user_ends_the_trial(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)] if run in (4, 9) else [finish()])
    agent = await t.agent()
    trial = await t.trials.create(t.alice, agent.id, request())
    await t.begun(5)
    async with t.db.write_session() as session:
        await session.execute(update(User).where(User.id == t.alice).values(status="disabled"))
    await t.jobs.cancel_user_jobs(t.alice)
    ended = await t.finished(trial, seconds=5)
    assert ended.row.status == "canceled" and await t.hidden_worlds() == []

    async with t.db.write_session() as session:
        await session.execute(update(User).where(User.id == t.alice).values(status="active"))
    trial = await t.trials.create(t.alice, agent.id, request())
    await t.begun(10)
    async with t.db.write_session() as session:
        await session.delete(await session.get(User, t.alice))
    t.jobs.interrupt_user_jobs(t.alice)

    async def idle() -> bool:
        return t.jobs.running_count() == 0

    await t.until(idle, 5)
    assert await t.row(trial.row.id) is None
    assert await t.hidden_worlds() == [] and await t.count(AgentTrialRepetition) == await t.count(AgentRun) == 0


async def test_deleting_a_running_trial_stops_it(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)] if run == 4 else [finish()])
    trial = await t.trials.create(t.alice, (await t.agent()).id, request())
    await t.begun(5)
    with pytest.raises(NotFound):
        await t.trials.delete(t.env.h.bob, trial.row.id)
    await t.trials.delete(t.alice, trial.row.id)
    assert trial.row.job_id is not None
    await t.jobs.wait(trial.row.job_id, 5)
    assert await t.row(trial.row.id) is None and await t.hidden_worlds() == []
    assert await t.count(AgentTrialRepetition) == 0


# --------------------------------------------------------------------------------------------------
# Hidden
# --------------------------------------------------------------------------------------------------


async def test_nothing_of_a_running_repetition_can_be_reached_or_is_counted(t: TrialEnv) -> None:
    t.brain(lambda run: [ScriptStep(text="late", delay_s=60)] if run == 1 else [buy(5), finish()])
    limits = t.settings.model_copy(update={"max_agents_per_user": 2, "max_accounts_per_user": 2})
    agent = await t.agent()
    trial = await t.trials.create(t.alice, agent.id, request(decide_every=1))
    await t.begun(2)
    (world,) = await t.hidden_worlds()
    async with t.db.read_session() as session:
        account = await session.scalar(select(Account).where(Account.world_id == world.id))
        run = await session.scalar(select(AgentRun).where(AgentRun.status == "done"))
        order = await session.scalar(select(Order))
    assert account is not None and run is not None and order is not None
    sim, agents = t.env.h.sim, t.env.agents
    for user in (t.alice, t.env.h.bob, None):
        with pytest.raises(NotFound):
            await sim.worlds.view(user, world.id)
        with pytest.raises(NotFound):
            await sim.replay.step(user, world.id)
    for call in (
        sim.accounts.detail(t.alice, account.id),
        sim.accounts.performance(t.alice, account.id),
        sim.accounts.deposit(t.alice, account.id, Decimal("5")),
        sim.accounts.close(t.alice, account.id),
        sim.orders.list(t.alice, account.id),
        sim.orders.detail(t.alice, account.id, order.id),
        sim.orders.cancel(t.alice, account.id, order.id),
        sim.worlds.delete(t.alice, world.id),
        agents.get(t.alice, run.agent_id),
        agents.runs(t.alice, run.agent_id),
        agents.run(t.alice, run.agent_id, run.id),
        agents.memories(t.alice, run.agent_id),
        agents.stop(t.alice, run.agent_id),
        agents.delete(t.alice, run.agent_id),
        agents.run_now(t.alice, run.agent_id),
    ):
        with pytest.raises(NotFound):
            await call
    assert [item.id for item in (await agents.list_agents(t.alice))[0]] == [agent.id]
    assert [item.account.id for item in await sim.accounts.list(t.alice)] == [t.account_id]
    assert [item.id for item in await sim.worlds.list(t.alice)] == [1]

    # Limits of two: the hidden agent and the hidden account do not use the second place.
    agents._settings = lambda: limits  # type: ignore[attr-defined]
    sim._deps.settings = lambda: limits  # type: ignore[attr-defined]
    await t.agent()
    await t.env.account(t.alice)
    await t.trials.cancel(t.alice, trial.row.id)
    assert (await t.finished(trial)).row.status == "canceled"


async def test_other_users_do_not_see_a_trial(t: TrialEnv) -> None:
    agent = await t.agent()
    trial: TrialView = await t.finished(await t.trials.create(t.alice, agent.id, request(repetitions=2)))
    bob = t.env.h.bob
    for call in (
        t.trials.get(bob, trial.row.id),
        t.trials.repetition(bob, trial.row.id, 1),
        t.trials.cancel(bob, trial.row.id),
        t.trials.plan(bob, agent.id, request()),
        t.trials.create(bob, agent.id, request()),
        t.trials.list_trials(bob, comparable_to=trial.row.id),
    ):
        with pytest.raises(NotFound):
            await call
    assert (await t.trials.list_trials(bob))[0] == (await t.trials.list_trials(bob, agent_id=agent.id))[0] == []
    assert (await t.trials.repetition(t.alice, trial.row.id, 2)).number == 2
    with pytest.raises(NotFound):
        await t.trials.repetition(t.alice, trial.row.id, 3)
    await t.trials.delete(t.alice, trial.row.id)
    assert (await t.trials.list_trials(t.alice))[0] == []


async def test_a_trial_outlives_its_agent(t: TrialEnv) -> None:
    agent = await t.agent()
    trial = await t.finished(await t.trials.create(t.alice, agent.id, request(repetitions=2)))
    await t.env.agents.delete(t.alice, agent.id)
    view = await t.trials.get(t.alice, trial.row.id)
    assert view.row.agent_id is None and view.row.agent_name == "Momentum" and len(view.repetitions) == 2
