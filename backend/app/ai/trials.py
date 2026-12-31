"""Agent trials: the same agent several times over the same market, to see how far the results lie apart.

A trial is a job of the queue. Each repetition gets a hidden replay world (:mod:`app.sim.hidden`) with an account
and a copy of the agent as it was when the trial was started, and runs through the replay clock and the agent
service like any other agent in a replay world. When it is over, its curve, orders, run summaries and figures are
stored and the world is deleted. A repetition that was interrupted leaves nothing but its tokens and starts again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.agents import MAX_CONSECUTIVE_FAILURES, MAX_UNIVERSE, AgentConfig, AgentService
from app.ai.providers import ResolvedProvider
from app.ai.schedules import AUTOMATION_KIND
from app.ai.service import LLMService
from app.ai.settling import uninterrupted
from app.ai.training import TrainingMark, training_mark
from app.ai.trial_figures import (
    RepetitionFigures,
    Spread,
    add_usage,
    median_curve,
    spread,
    total_tokens,
    wins,
)
from app.ai.trial_market import Alternative, MarketWindow, RunBacktest, alternatives
from app.ai.usage import QuotaStatus
from app.core.clock import day_start, ensure_utc, iso_z, utcnow
from app.core.config import Settings
from app.core.errors import AppError, Conflict, NotFound, RateLimited, ValidationFailed
from app.core.money import to_text
from app.core.text import day_text
from app.db.models import Agent, AgentRun, AgentTrial, AgentTrialRepetition, LLMProvider, User
from app.db.models.sim import Account, CashTransaction, World
from app.db.models.sim import Order as OrderRow
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.runner import JobCanceled, JobContext, JobRunner
from app.marketdata.api import MarketData, TradingCalendar
from app.marketdata.mode import GENERATED, MIXED, MODE_SYNTHETIC, REAL, kind_of_mode
from app.marketdata.private import EARLIEST_SECRET_SESSION, new_market_seed
from app.marketdata.providers.common import SETTLED_AFTER
from app.marketdata.symbols import is_synthetic_symbol
from app.marketdata.types import CALENDAR_24X7, CALENDAR_XNYS
from app.quant import SpecError, StrategyRunner
from app.sim.accounts import checked_cash, open_books, validate_settings
from app.sim.habits import load_executions, trading_costs
from app.sim.hidden import HiddenPlace, inside
from app.sim.mapping import account_settings
from app.sim.service import Simulator
from app.sim.worlds import EARLIEST_START, build_view
from app.workbench.common import ACTIVE_RUN_STATUSES, check_spec_in_thread, find_jobs, reconcile_with_job, spec_error
from app.workbench.strategies import StrategyService

__all__ = [
    "CONCURRENT_TRIALS",
    "JOB_KIND",
    "JOB_TIMEOUT_SECONDS",
    "MAX_DECIDE_EVERY",
    "MAX_REPETITIONS",
    "MIN_REPETITIONS",
    "MIN_SESSIONS",
    "RepetitionDetail",
    "TokenEstimate",
    "TrialPlan",
    "TrialRequest",
    "TrialService",
    "TrialView",
]

log = logging.getLogger(__name__)

JOB_KIND: Final = "agent_trial"
#: Backstop. The number of runs and the time budget of each bound a trial long before.
JOB_TIMEOUT_SECONDS: Final = 72 * 3600.0
MIN_REPETITIONS: Final = 2
MAX_REPETITIONS: Final = 10
MIN_SESSIONS: Final = 2
MAX_DECIDE_EVERY: Final = 60
#: Trials that work at the same time on the whole server.
CONCURRENT_TRIALS: Final = 4
#: Finished runs an average number of tokens is taken from, newest first.
_MEASURED_RUNS: Final = 50
_MAX_EXECUTIONS: Final = 100_000
_PROGRESS_WRITE_SECONDS: Final = 0.5
_CHECK_HISTORY: Final = timedelta(days=14)
_FAILED: Final = ("failed", "refused")
_PRICES: Final = {REAL: "real prices", GENERATED: "generated prices", MIXED: "a mix of real and generated prices"}

TokenBasis = Literal["measured", "budget"]


class TrialStopped(AppError):
    """The trial ends here and keeps its finished repetitions; the message says why."""

    code = "trial_stopped"


@dataclass(frozen=True, slots=True)
class TrialRequest:
    """What a user asks for. The market is history between two dates, or a generated one with ``sessions``."""

    market: str = "history"
    start: date | None = None
    end: date | None = None
    sessions: int | None = None
    decide_every: int = 1
    repetitions: int = 5
    #: ``None``: the starting cash of the agent's account.
    starting_cash: Decimal | None = None
    #: What the agent trades on a generated market; ``None``: the generated symbols it is configured with.
    symbols: Sequence[str] | None = None
    strategy_id: int | None = None
    strategy_version: int | None = None
    #: Take market, days, rhythm and cash from this trial, so that the two can be laid over each other.
    same_market_as: int | None = None
    #: The provider the plan named: the trial starts with no other.
    expected_provider_id: int | None = None


@dataclass(frozen=True, slots=True)
class TokenEstimate:
    #: Tokens of one run and of all runs.
    per_run: int
    total: int
    #: ``measured``: the average of this agent's finished runs with the same model. ``budget``: the most a run may
    #: use, because there is no such run.
    basis: TokenBasis
    measured_runs: int


@dataclass(frozen=True, slots=True)
class TrialPlan:
    """What a trial would be, before it is started. Nothing of it is stored."""

    window: MarketWindow
    first_session: date
    sessions: int
    decide_every: int
    repetitions: int
    decisions: int
    runs: int
    tokens: TokenEstimate
    #: Today's allowance when the model is shared; ``None`` for a provider of one's own.
    allowance: QuotaStatus | None
    training: TrainingMark
    provider: dict[str, Any]
    model: str
    symbols: tuple[str, ...]
    starting_cash: Decimal
    #: The agent proposes its trades normally; in a trial it places them itself.
    trades_directly: bool


@dataclass(frozen=True, slots=True)
class _Prepared:
    agent: Agent
    provider: ResolvedProvider
    config: AgentConfig
    calendar: TradingCalendar
    window: MarketWindow
    #: Kind of the prices on this market: that of the server, or generated ones.
    price_kind: str
    sessions: int
    decide_every: int
    starting_cash: Decimal
    account_kind: str
    account_settings: dict[str, Any]
    strategy: dict[str, Any] | None

    @property
    def decisions(self) -> int:
        return -(-self.sessions // self.decide_every)


@dataclass(frozen=True, slots=True)
class RepetitionDetail:
    number: int
    figures: RepetitionFigures
    curve: list[float]
    usage: dict[str, Any]
    note: str
    started_at: datetime
    finished_at: datetime
    orders: list[dict[str, Any]]
    runs: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class TrialView:
    """A trial with what its finished repetitions say together."""

    row: AgentTrial
    window: MarketWindow
    #: The starting day and every session: the days of the curves.
    days: list[date]
    training: TrainingMark
    demo: bool
    repetitions: list[RepetitionDetail]
    spreads: dict[str, Spread]
    median_curve: list[float] | None
    #: By the key of an alternative: in how many repetitions the agent's return was higher.
    better: dict[str, int]
    usage: dict[str, Any]

    @property
    def failed_runs(self) -> int:
        """Runs of the finished repetitions in which the agent could decide nothing."""
        return sum(run["status"] in _FAILED for item in self.repetitions for run in item.runs)


@dataclass(frozen=True, slots=True)
class _Record:
    """A finished repetition, ready to be stored."""

    number: int
    started_at: datetime
    figures: RepetitionFigures
    curve: list[float]
    orders: list[dict[str, Any]]
    runs: list[dict[str, Any]]
    note: str


def _invalid(field: str, message: str, code: str = "invalid_trial") -> ValidationFailed:
    return ValidationFailed(
        message, code=code, details={"fields": [{"field": field, "message": message, "type": "value_error"}]}
    )


def _endpoint_mark(provider: ResolvedProvider) -> str:
    """Identifies the address, the model and the request settings that serve a trial."""
    params = json.dumps(provider.endpoint.params, sort_keys=True, default=str)
    return hashlib.sha256(f"{provider.endpoint.key} {params}".encode()).hexdigest()


def _comparison_key(prepared: _Prepared) -> str:
    window = prepared.window
    parts = [
        "history" if window.seed is None else window.seed,
        window.calendar,
        window.start.isoformat(),
        window.end.isoformat(),
        str(prepared.decide_every),
        to_text(prepared.starting_cash),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _window_of(row: AgentTrial) -> MarketWindow:
    return MarketWindow(
        calendar=row.calendar,
        start=ensure_utc(row.start_ts).date(),
        end=ensure_utc(row.end_ts).date(),
        seed=row.market_seed,
    )


class TrialService:
    def __init__(
        self,
        db: Database,
        jobs: JobRunner,
        sim: Simulator,
        agents: AgentService,
        llm: LLMService,
        market_data: MarketData,
        strategies: StrategyService,
        settings_provider: Callable[[], Settings],
        run_backtest: RunBacktest,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._db = db
        self._jobs = jobs
        self._sim = sim
        self._agents = agents
        self._llm = llm
        self._market_data = market_data
        self._strategies = strategies
        self._settings = settings_provider
        self._run_backtest = run_backtest
        self._clock = clock

    # ------------------------------------------------------------------ planning

    async def plan(self, user_id: int, agent_id: int, request: TrialRequest) -> TrialPlan:
        """What the trial would take. Checks everything :meth:`create` checks, and stores nothing."""
        prepared = await self._prepare(user_id, agent_id, request)
        provider = prepared.provider
        runs = prepared.decisions * request.repetitions
        return TrialPlan(
            window=prepared.window,
            first_session=prepared.calendar.next_session(prepared.window.start),
            sessions=prepared.sessions,
            decide_every=prepared.decide_every,
            repetitions=request.repetitions,
            decisions=prepared.decisions,
            runs=runs,
            tokens=await self._estimate(prepared, runs),
            allowance=await self._llm.meter.quota(user_id) if provider.metered else None,
            training=self._mark(
                prepared.window, provider.training_until, demo=provider.demo, price_kind=prepared.price_kind
            ),
            provider=provider.describe(),
            model=provider.model,
            symbols=prepared.config.universe.symbols,
            starting_cash=prepared.starting_cash,
            trades_directly=self._agents.config_of(prepared.agent).autonomy != "execute",
        )

    def _mark(self, window: MarketWindow, until: str | None, *, demo: bool, price_kind: str | None) -> TrainingMark:
        """``price_kind`` is ``None`` for a trial that did not record it: then the present one is taken."""
        calendar = self._market_data.calendar(window.calendar)
        generated = price_kind == GENERATED or (price_kind is None and self._market_data.mode == MODE_SYNTHETIC)
        return training_mark(
            calendar.next_session(window.start), window.end, until=until, generated=generated, demo=demo
        )

    async def _estimate(self, prepared: _Prepared, runs: int) -> TokenEstimate:
        async with self._db.read_session() as session:
            usages = await session.scalars(
                select(AgentRun.usage)
                .where(AgentRun.agent_id == prepared.agent.id, AgentRun.status == "done")
                .order_by(AgentRun.id.desc())
                .limit(_MEASURED_RUNS)
            )
            tokens = [
                total_tokens(usage)
                for usage in usages
                if usage.get("requested_model", usage.get("model")) == prepared.provider.model
                and (usage.get("provider") or {}).get("id") == prepared.provider.provider_id
            ]
        if tokens:
            per_run = round(sum(tokens) / len(tokens))
            return TokenEstimate(per_run, round(sum(tokens) * runs / len(tokens)), "measured", len(tokens))
        budget = prepared.config.budgets.max_tokens_per_run
        return TokenEstimate(budget, budget * runs, "budget", 0)

    async def _prepare(self, user_id: int, agent_id: int, request: TrialRequest) -> _Prepared:
        agent = await self._agents.get(user_id, agent_id)
        settings = self._settings()
        if not MIN_REPETITIONS <= request.repetitions <= MAX_REPETITIONS:
            raise _invalid("repetitions", f"Choose {MIN_REPETITIONS} to {MAX_REPETITIONS} repetitions.")
        price_kind = kind_of_mode(await self._market_data.ready())
        model_trial: AgentTrial | None = None
        if request.same_market_as is not None:
            model_trial = await self._get(user_id, request.same_market_as)
            request = replace(
                request,
                market=model_trial.market,
                decide_every=model_trial.decide_every,
                starting_cash=model_trial.starting_cash,
            )
            if model_trial.market == "history" and model_trial.price_kind != price_kind:
                before = _PRICES.get(model_trial.price_kind or "", "prices of a kind that was not recorded")
                raise _invalid(
                    "same_market_as_id",
                    f"Trial {model_trial.id} ran at {before}, and the server has {_PRICES[price_kind]} now: the two "
                    "could not be compared.",
                )
        if request.market not in ("history", "generated"):
            raise _invalid("market", "The market must be 'history' or 'generated'.")
        if not 1 <= request.decide_every <= MAX_DECIDE_EVERY:
            raise _invalid("decide_every", f"The agent decides every 1 to {MAX_DECIDE_EVERY} sessions.")

        config = await self._trial_config(user_id, agent, request, model_trial)
        if model_trial is not None:
            window = _window_of(model_trial)
            calendar = self._market_data.calendar(window.calendar)
        else:
            name = await self._calendar_name(config.universe.symbols)
            calendar = self._market_data.calendar(name)
            window = self._window(request, name, calendar)
        sessions = len(window.days(calendar)) - 1
        limit = settings.max_agent_trial_sessions
        if not MIN_SESSIONS <= sessions <= limit:
            raise _invalid(
                "sessions", f"A trial covers {MIN_SESSIONS} to {limit} sessions; this one has {max(0, sessions)}."
            )
        decisions = -(-sessions // request.decide_every)
        runs = decisions * request.repetitions
        if runs > settings.max_agent_trial_runs:
            raise _invalid(
                "repetitions",
                f"This trial takes {runs} runs of the agent and at most {settings.max_agent_trial_runs} are allowed. "
                "Choose fewer sessions, fewer repetitions or more sessions between two decisions.",
                "too_many_runs",
            )
        if window.seed is None:
            await self._check_history(config.universe.symbols, window)

        async with self._db.read_session() as session:
            account = await session.get(Account, agent.account_id)
        if account is None:
            raise NotFound("Account not found.", code="account_not_found")
        rules = account_settings(account.settings).to_dict()
        return _Prepared(
            agent=agent,
            # Whoever would answer a run of the agent now; the trial then stays with that one.
            provider=await self._llm.providers.resolve(user_id, agent.provider_id, model=agent.model or None),
            config=config,
            calendar=calendar,
            window=window,
            price_kind=price_kind if window.seed is None else GENERATED,
            sessions=sessions,
            decide_every=request.decide_every,
            starting_cash=checked_cash(
                account.starting_cash if request.starting_cash is None else request.starting_cash,
                settings.default_starting_cash,
            ),
            account_kind=account.kind,
            account_settings=validate_settings(rules, kind=account.kind, limits=settings).to_dict(),
            strategy=await self._strategy(user_id, request, config.universe.symbols),
        )

    async def _trial_config(
        self, user_id: int, agent: Agent, request: TrialRequest, model_trial: AgentTrial | None
    ) -> AgentConfig:
        """The agent's configuration as a trial uses it: it trades by itself, in the rhythm of the trial."""
        config = self._agents.config_of(agent)
        universe = config.universe
        if request.market == "generated":
            wanted = [symbol.strip().upper() for symbol in request.symbols or () if symbol.strip()]
            if not wanted:
                wanted = [symbol for symbol in universe.symbols if is_synthetic_symbol(symbol)]
            if not wanted and model_trial is not None:
                wanted = list(AgentConfig.model_validate(model_trial.config).universe.symbols)
            known = await self._market_data.resolve_many(wanted) if wanted else {}
            strange = [name for name in wanted if name not in known or not is_synthetic_symbol(known[name].symbol)]
            if strange:
                raise _invalid(
                    "symbols", "Only generated symbols (SYN-...) exist in this market, not " + ", ".join(strange) + "."
                )
            if not wanted and universe.mode == "list":
                raise _invalid("symbols", "Choose the generated symbols (SYN-...) the agent trades in this market.")
            if len(wanted) > MAX_UNIVERSE:
                raise _invalid("symbols", f"An agent watches at most {MAX_UNIVERSE} symbols.")
            universe = universe.model_copy(update={"symbols": tuple(dict.fromkeys(wanted))})
        elif request.symbols:
            raise _invalid("symbols", "In history the agent trades the symbols it is configured with.")
        elif universe.symbols:
            known = await self._market_data.resolve_many(universe.symbols)
            unknown = [symbol for symbol in universe.symbols if symbol not in known]
            if unknown:
                raise _invalid("symbols", "There is no data for " + ", ".join(unknown) + ".", "unknown_symbol")
        schedule = config.schedule.model_copy(update={"every_bars": request.decide_every})
        return config.model_copy(update={"universe": universe, "schedule": schedule, "autonomy": "execute"})

    async def _calendar_name(self, symbols: Sequence[str]) -> str:
        """Round the clock when everything the agent trades is, otherwise the exchange's sessions."""
        known = await self._market_data.resolve_many(symbols) if symbols else {}
        calendars = {instrument.calendar for instrument in known.values()}
        return CALENDAR_24X7 if calendars == {CALENDAR_24X7} else CALENDAR_XNYS

    def _window(self, request: TrialRequest, name: str, calendar: TradingCalendar) -> MarketWindow:
        """The sessions a request means."""
        # A replay plays a session once its closing prices are known: real ones some time after the bell.
        at_once = request.market == "generated" or self._market_data.mode == MODE_SYNTHETIC or name == CALENDAR_24X7
        last = calendar.last_completed_session(self._clock() - (timedelta(0) if at_once else SETTLED_AFTER))
        if last is None:
            raise _invalid("end", "There is no completed session yet.")
        if (request.end is None) == (request.sessions is None):
            raise _invalid("sessions", "Give either the last day or the number of sessions.")
        limit = self._settings().max_agent_trial_sessions
        if request.sessions is not None and not MIN_SESSIONS <= request.sessions <= limit:
            raise _invalid("sessions", f"A trial covers {MIN_SESSIONS} to {limit} sessions.")
        generated = request.market == "generated"
        if request.start is not None:
            wanted = request.start
        elif generated and request.sessions is not None:
            wanted = calendar.add_sessions(last, 1 - request.sessions)
        else:
            raise _invalid("start", "A first day is required.")
        # Every generated market closes at the same price on one published date, see EARLIEST_SECRET_SESSION.
        earliest = EARLIEST_SECRET_SESSION + timedelta(days=1) if generated else EARLIEST_START
        if not earliest <= wanted <= last:
            raise _invalid("start", f"The first day must lie between {day_text(earliest)} and {day_text(last)}.")
        first = calendar.session_on_or_after(wanted)
        if first > last:
            raise _invalid("start", f"The first day must not be after {day_text(last)}, the last completed session.")
        if request.sessions is not None:
            # Counted before looking it up: the calendar ends in a few years.
            if len(calendar.sessions_between(first, last)) < request.sessions:
                raise _invalid(
                    "sessions",
                    f"There are fewer than {request.sessions} sessions from {day_text(first)} to {day_text(last)}.",
                )
            end = calendar.add_sessions(first, request.sessions - 1)
        else:
            assert request.end is not None
            if request.end > last:
                raise _invalid("end", f"The last day must not be after {day_text(last)}, the last completed session.")
            if request.end < first:
                raise _invalid("end", "The last day must follow the first one.")
            end = calendar.session_on_or_before(request.end)
        return MarketWindow(
            calendar=name,
            start=calendar.previous_session(first),
            end=end,
            seed=new_market_seed() if generated else None,
        )

    async def _check_history(self, symbols: Sequence[str], window: MarketWindow) -> None:
        """An agent whose symbols had no prices yet would spend tokens on nothing."""
        if not symbols:
            return
        bars = await self._market_data.bars_many(list(symbols), start=window.start - _CHECK_HISTORY, end=window.start)
        missing = [symbol for symbol in symbols if symbol not in bars or bars[symbol].is_empty]
        if missing:
            raise _invalid(
                "start",
                f"{', '.join(missing)}: no prices are known on {day_text(window.start)}. Choose a later first day.",
                "no_price_history",
            )

    async def _strategy(
        self, user_id: int, request: TrialRequest, agent_symbols: Sequence[str]
    ) -> dict[str, Any] | None:
        """The comparison strategy as the backtest engine will run it."""
        if request.strategy_id is None:
            return None
        version = await self._strategies.version(user_id, request.strategy_id, request.strategy_version)
        parsed, _warnings = await check_spec_in_thread(version.spec)
        symbols: list[str] | None = None
        try:
            if request.market == "generated" and not all(map(is_synthetic_symbol, parsed.universe)):
                symbols = list(agent_symbols) or None
            runner = StrategyRunner(parsed, {}, symbols=symbols)
        except SpecError as exc:
            raise spec_error(exc) from None
        foreign = [symbol for symbol in runner.data_symbols if not is_synthetic_symbol(symbol)]
        if request.market == "generated" and foreign:
            raise _invalid(
                "strategy_id",
                "This strategy needs " + ", ".join(foreign) + ", which does not exist in a generated market.",
                "synthetic_symbols_only",
            )
        return {
            "id": request.strategy_id,
            "version": version.version,
            "name": parsed.name,
            "spec": parsed.model_dump(mode="json", exclude_none=True),
            "symbols": symbols,
        }

    # ------------------------------------------------------------------ create, cancel, delete

    async def create(self, user_id: int, agent_id: int, request: TrialRequest) -> TrialView:
        """Freeze the agent, store the trial and enqueue its job (409 ``trial_active`` while another one of the
        user's is not finished, 409 ``provider_changed``, 429 ``llm_quota_exceeded`` when a shared model's allowance
        is used up)."""
        await self._check_free(user_id)
        prepared = await self._prepare(user_id, agent_id, request)
        agent, provider, window = prepared.agent, prepared.provider, prepared.window
        provider.require(request.expected_provider_id)
        if provider.metered:
            await self._llm.meter.check_quota(user_id)
        async with self._db.write_session() as session:
            # The row of the user serializes two requests that arrive at the same time.
            await session.scalar(select(User.id).where(User.id == user_id).with_for_update())
            self._refuse_second(await self._active_count(session, user_id))
            row = AgentTrial(
                user_id=user_id,
                agent_id=agent.id,
                status="queued",
                agent_name=agent.name,
                instructions=agent.instructions,
                provider_id=provider.provider_id,
                provider_name=provider.name,
                protocol=provider.protocol,
                model=provider.model,
                training_until=provider.training_until,
                config=prepared.config.model_dump(mode="json"),
                account_kind=prepared.account_kind,
                account_settings=prepared.account_settings,
                starting_cash=prepared.starting_cash,
                market="history" if window.seed is None else "generated",
                calendar=window.calendar,
                start_ts=day_start(window.start),
                end_ts=day_start(window.end),
                sessions=prepared.sessions,
                decide_every=prepared.decide_every,
                market_seed=window.seed,
                price_kind=prepared.price_kind,
                comparison_key=_comparison_key(prepared),
                repetitions=request.repetitions,
                strategy=prepared.strategy,
                usage={},
            )
            session.add(row)
            await session.flush()
            trial_id = row.id
        try:
            job = await self._jobs.enqueue(
                JOB_KIND, user_id, {"endpoint": _endpoint_mark(provider)}, ref_type="agent_trial", ref_id=trial_id
            )
        except BaseException:
            async with self._db.write_session() as session:
                await session.execute(delete(AgentTrial).where(AgentTrial.id == trial_id))
            raise
        async with self._db.write_session() as session:
            await session.execute(update(AgentTrial).where(AgentTrial.id == trial_id).values(job_id=job.id))
        return await self.get(user_id, trial_id)

    @staticmethod
    async def _active_count(session: AsyncSession, user_id: int) -> int:
        count = select(func.count()).select_from(AgentTrial)
        return (
            await session.scalar(count.where(AgentTrial.user_id == user_id, AgentTrial.status.in_(ACTIVE_RUN_STATUSES)))
            or 0
        )

    def _refuse_second(self, active: int) -> None:
        limit = self._settings().max_agent_trials_per_user
        if active >= limit:
            raise Conflict(
                "Another trial of yours is not finished yet. Wait for it or cancel it."
                if limit == 1
                else f"You have {limit} unfinished trials. Wait for one or cancel it.",
                code="trial_active",
                details={"limit": limit},
            )

    async def _check_free(self, user_id: int) -> None:
        async with self._db.write_session() as session:
            rows = await session.scalars(
                select(AgentTrial).where(AgentTrial.user_id == user_id, AgentTrial.status.in_(ACTIVE_RUN_STATUSES))
            )
            for row in list(rows):
                await reconcile_with_job(session, row)
            await session.flush()
            self._refuse_second(await self._active_count(session, user_id))

    async def cancel(self, user_id: int, trial_id: int) -> TrialView:
        """Stop a trial within seconds, also during a model request. Finished repetitions stay; a trial that has
        ended is returned unchanged."""
        row = await self._get(user_id, trial_id)
        if row.status in ACTIVE_RUN_STATUSES and row.job_id is not None:
            await self._jobs.cancel(row.job_id, user_id)
        return await self.get(user_id, trial_id)

    async def delete(self, user_id: int, trial_id: int) -> None:
        """Delete a trial with its repetitions, stopping its job first."""
        row = await self._get(user_id, trial_id)
        if row.status in ACTIVE_RUN_STATUSES and row.job_id is not None:
            await self._jobs.cancel(row.job_id, user_id)
        async with self._db.write_session() as session:
            await session.delete(await self._owned(session, user_id, trial_id))

    # ------------------------------------------------------------------ reading

    @staticmethod
    async def _owned(session: AsyncSession, user_id: int, trial_id: int) -> AgentTrial:
        row = await session.get(AgentTrial, trial_id)
        if row is None or row.user_id != user_id:
            raise NotFound("Trial not found.", code="agent_trial_not_found")
        return row

    async def _get(self, user_id: int, trial_id: int) -> AgentTrial:
        async with self._db.read_session() as session:
            row = await self._owned(session, user_id, trial_id)
        if row.status not in ACTIVE_RUN_STATUSES:
            return row
        async with self._db.write_session() as session:
            row = await self._owned(session, user_id, trial_id)
            await reconcile_with_job(session, row)
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        return row

    async def get(self, user_id: int, trial_id: int) -> TrialView:
        row = await self._get(user_id, trial_id)
        return (await self._views([row]))[0]

    async def list_trials(
        self,
        user_id: int,
        *,
        agent_id: int | None = None,
        comparable_to: int | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[list[TrialView], int | None]:
        """The user's trials, newest first. ``comparable_to``: the other trials over the market, the days, the
        rhythm and the cash of this one."""
        statement = select(AgentTrial).where(AgentTrial.user_id == user_id)
        if agent_id is not None:
            statement = statement.where(AgentTrial.agent_id == agent_id)
        if comparable_to is not None:
            reference = await self._get(user_id, comparable_to)
            statement = statement.where(
                AgentTrial.comparison_key == reference.comparison_key,
                AgentTrial.price_kind.is_not_distinct_from(reference.price_kind),
                AgentTrial.id != reference.id,
            )
        if before_id is not None:
            statement = statement.where(AgentTrial.id < before_id)
        async with self._db.read_session() as session:
            rows = list(await session.scalars(statement.order_by(AgentTrial.id.desc()).limit(limit + 1)))
        page: list[AgentTrial] = []
        for row in rows[:limit]:
            with contextlib.suppress(NotFound):  # deleted in the meantime
                page.append(await self._get(user_id, row.id) if row.status in ACTIVE_RUN_STATUSES else row)
        return await self._views(page), rows[limit - 1].id if len(rows) > limit else None

    async def _views(self, rows: Sequence[AgentTrial]) -> list[TrialView]:
        ids = [row.id for row in rows]
        async with self._db.read_session() as session:
            stored = list(
                await session.scalars(
                    select(AgentTrialRepetition)
                    .where(AgentTrialRepetition.trial_id.in_(ids))
                    .order_by(AgentTrialRepetition.trial_id, AgentTrialRepetition.number)
                )
            )
            active = [row.id for row in rows if row.status in ACTIVE_RUN_STATUSES]
            working: dict[int, list[dict[str, Any]]] = {}
            if active:
                found = await session.execute(
                    select(World.trial_id, AgentRun.usage)
                    .join(Account, Account.world_id == World.id)
                    .join(AgentRun, AgentRun.account_id == Account.id)
                    .where(World.trial_id.in_(active), AgentRun.status != "running")
                )
                for trial_id, usage in found:
                    if trial_id is not None:
                        working.setdefault(trial_id, []).append(usage)
            # A date that was entered after the start counts as well, for the model it was entered for.
            providers = {row.provider_id for row in rows if row.provider_id is not None}
            entered = {
                (item.id, item.default_model): item.training_until
                for item in await session.execute(
                    select(LLMProvider.id, LLMProvider.default_model, LLMProvider.training_until).where(
                        LLMProvider.id.in_(providers)
                    )
                )
            }
        by_trial: dict[int, list[AgentTrialRepetition]] = {}
        for item in stored:
            by_trial.setdefault(item.trial_id, []).append(item)
        return [
            self._view(
                row,
                by_trial.get(row.id, []),
                working.get(row.id, []),
                row.training_until or (entered.get((row.provider_id, row.model)) if row.provider_id else None),
            )
            for row in rows
        ]

    def _view(
        self,
        row: AgentTrial,
        stored: Sequence[AgentTrialRepetition],
        working: Sequence[Mapping[str, Any]],
        training_until: str | None,
    ) -> TrialView:
        window = _window_of(row)
        repetitions = [
            RepetitionDetail(
                number=item.number,
                figures=RepetitionFigures(**item.figures),
                curve=item.curve,
                usage=item.usage,
                note=item.note,
                started_at=item.started_at,
                finished_at=item.finished_at,
                orders=item.orders,
                runs=item.runs,
            )
            for item in stored
        ]
        figures = [item.figures for item in repetitions]
        returns = [item.total_return for item in figures]
        columns = {
            "total_return": returns,
            "max_drawdown": [item.max_drawdown for item in figures],
            "trades": [float(item.trades) for item in figures],
            "costs": [item.costs for item in figures],
        }
        spreads = {name: found for name, values in columns.items() if (found := spread(values)) is not None}
        demo = row.protocol == "demo"
        return TrialView(
            row=row,
            window=window,
            days=window.days(self._market_data.calendar(window.calendar)),
            training=self._mark(window, training_until, demo=demo, price_kind=row.price_kind),
            demo=demo,
            repetitions=repetitions,
            spreads=spreads,
            median_curve=median_curve([item.curve for item in repetitions]),
            better={
                item["key"]: wins(returns, item["total_return"])
                for item in row.alternatives or ()
                if item["total_return"] is not None
            },
            usage=add_usage(row.usage, working),
        )

    async def repetition(self, user_id: int, trial_id: int, number: int) -> RepetitionDetail:
        """One finished repetition with its orders and the reports of its runs."""
        view = await self.get(user_id, trial_id)
        for item in view.repetitions:
            if item.number == number:
                return item
        raise NotFound("This repetition is not finished or does not exist.", code="agent_trial_repetition_not_found")

    # ------------------------------------------------------------------ the job

    async def recover(self) -> int:
        """After a restart, before the jobs begin: remove the hidden worlds a previous process left behind. Their
        repetitions start again. Returns how many there were."""
        await find_jobs(self._db, AgentTrial, JOB_KIND)
        return await self._clear()

    async def _clear(self, trial_id: int | None = None) -> int:
        async with self._db.read_session() as session:
            found = (
                await session.execute(
                    select(World.id, World.trial_id).where(
                        World.trial_id.is_not(None) if trial_id is None else World.trial_id == trial_id
                    )
                )
            ).all()
        for world_id, owner in found:
            await self._dispose(owner, world_id, None)
        return len(found)

    async def run_job(self, job: JobContext) -> dict[str, Any] | None:
        """Job handler of kind ``agent_trial``."""
        trial_id = job.ref_id
        if trial_id is None:
            return None
        async with self._db.write_session() as session:
            row = await session.get(AgentTrial, trial_id)
            if row is None or row.status not in ACTIVE_RUN_STATUSES:
                return None
            row.status, row.error = "running", ""
            row.started_at = row.started_at or self._clock()
            await session.flush()
            await session.refresh(row)
            session.expunge(row)
        await self._clear(trial_id)
        try:
            await self._until_canceled(job, row)
        except JobCanceled:
            await self._close(trial_id, "canceled")
            raise
        except TrialStopped as exc:
            await self._close(trial_id, "stopped", exc.message)
            return {"trial_id": trial_id}
        except asyncio.CancelledError:
            if job.cancel_requested:
                await uninterrupted(self._close(trial_id, "canceled"))
            raise
        except DatabaseUnavailable:
            raise  # the job starts again with the first repetition that is not finished
        except AppError as exc:
            await self._close(trial_id, "failed", exc.message)
            raise
        except Exception:
            await self._close(trial_id, "failed", "The trial failed because of an internal error.")
            raise
        await self._close(trial_id, "done")
        return {"trial_id": trial_id}

    async def _close(self, trial_id: int, status: str, error: str = "") -> None:
        async with self._db.write_session() as session:
            await session.execute(
                update(AgentTrial)
                .where(AgentTrial.id == trial_id, AgentTrial.status.in_(ACTIVE_RUN_STATUSES))
                .values(status=status, error=error[:2000], finished_at=self._clock())
            )

    async def _until_canceled(self, job: JobContext, trial: AgentTrial) -> None:
        """Work on the trial. A cancellation interrupts it wherever it is, a request to a model included."""
        work = asyncio.ensure_future(self._work(job, trial))
        stop = asyncio.ensure_future(job.cancel_event.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                raise JobCanceled()
            await work
        finally:
            stop.cancel()
            if not work.done():
                work.cancel()
                await uninterrupted(asyncio.wait({work}))

    async def _work(self, job: JobContext, trial: AgentTrial) -> None:
        await self._check_prices(trial)
        if trial.alternatives is None:
            await job.progress(0.0, "Computing the alternatives")
            await self._store_alternatives(job, trial)
        async with self._db.read_session() as session:
            finished = set(
                await session.scalars(
                    select(AgentTrialRepetition.number).where(AgentTrialRepetition.trial_id == trial.id)
                )
            )
        for number in range(1, trial.repetitions + 1):
            if number not in finished:
                await self._repeat(job, trial, number)
                await job.checkpoint()

    async def _store_alternatives(self, job: JobContext, trial: AgentTrial) -> None:
        found: list[Alternative] = await alternatives(
            self._market_data,
            _window_of(trial),
            symbols=AgentConfig.model_validate(trial.config).universe.symbols,
            strategy=trial.strategy,
            cash=trial.starting_cash,
            account_kind=trial.account_kind,
            account_settings=trial.account_settings,
            benchmark_symbol=self._settings().benchmark_symbol,
            run=self._run_backtest,
        )
        async with self._db.write_session() as session:
            await session.execute(
                update(AgentTrial)
                .where(AgentTrial.id == trial.id)
                .values(alternatives=[item.to_dict() for item in found])
            )

    # ------------------------------------------------------------------ one repetition

    async def _repeat(self, job: JobContext, trial: AgentTrial, number: int) -> None:
        await self._check_possible(job, trial)
        try:
            place = await self._set_up(trial, number)
        except BaseException:  # interrupted, perhaps after its world was stored
            await uninterrupted(self._clear(trial.id))
            raise
        record: _Record | None = None
        try:
            with inside(place):
                record = await self._play(job, trial, number, place)
        finally:
            await uninterrupted(self._dispose(trial.id, place.world_id, record))

    async def _set_up(self, trial: AgentTrial, number: int) -> HiddenPlace:
        """A world, an account and a copy of the agent for one repetition. Nobody is told."""
        window = _window_of(trial)
        async with self._db.write_session() as session:
            if await session.get(AgentTrial, trial.id) is None:
                raise JobCanceled()  # deleted, perhaps with its owner
            world = window.world(cursor=window.start, name="Trial")
            world.trial_id, world.created_at = trial.id, self._clock()
            session.add(world)
            await session.flush()
            account = Account(
                user_id=trial.user_id,
                name=f"Repetition {number}",
                kind=trial.account_kind,
                starting_cash=trial.starting_cash,
                settings=dict(trial.account_settings),
                is_public=False,
            )
            await open_books(session, account, build_view(world, self._market_data, self._clock()))
            agent = Agent(
                user_id=trial.user_id,
                account_id=account.id,
                name=trial.agent_name,
                instructions=trial.instructions,
                provider_id=trial.provider_id,
                model=trial.model,
                config=trial.config,
                status="active",
                consecutive_failures=await _failures_before(session, trial.id, number),
            )
            session.add(agent)
            await session.flush()
            place = HiddenPlace(world_id=world.id, account_id=account.id, agent_id=agent.id)
        with inside(place):
            await self._sim.automation.claim(place.account_id, AUTOMATION_KIND, place.agent_id, user_id=trial.user_id)
        return place

    async def _play(self, job: JobContext, trial: AgentTrial, number: int, place: HiddenPlace) -> _Record:
        """Let the agent decide at the close of the starting day and then take the world through every session."""
        started = self._clock()
        progress = _Progress(self._db, job, trial, number)
        await progress(0)
        await self._agents.run_to_completion(place.agent_id, "replay")
        seen = await self._check_runs(job, trial, place, 0)
        for session_number in range(1, trial.sessions + 1):
            if session_number % trial.decide_every == 0 and session_number < trial.sessions:
                await self._check_possible(job, trial)
            else:
                await self._check_prices(trial)
            result = await self._sim.replay.step(None, place.world_id)
            if result.at_present:
                raise TrialStopped(
                    "The closing prices of a day of this trial are not known yet, or their sources do not answer. Try"
                    " again later, or choose an earlier last day."
                )
            if result.steps != 1:
                raise RuntimeError(f"the world of trial {trial.id} did not move on")
            seen = await self._check_runs(job, trial, place, seen)
            await progress(session_number)
        await self._check_prices(trial)
        return await self._record(trial, number, place, started)

    async def _check_possible(self, job: JobContext, trial: AgentTrial) -> None:
        """Stop the trial when no further run can succeed or would be comparable with the earlier ones."""
        await self._check_prices(trial)
        async with self._db.read_session() as session:
            provider_id = await session.scalar(select(AgentTrial.provider_id).where(AgentTrial.id == trial.id))
        try:
            await self._llm.meter.check_active(trial.user_id)
            if provider_id is None:
                raise TrialStopped("The provider of this trial was removed.")
            provider = await self._llm.providers.resolve(
                trial.user_id, provider_id, model=trial.model or None, strict=True
            )
            if provider.metered:
                await self._llm.meter.check_quota(trial.user_id)
        except RateLimited:
            raise TrialStopped("Today's token allowance on the shared model is used up.") from None
        except NotFound:
            raise TrialStopped("The provider of this trial was removed or disabled.") from None
        except AppError as exc:
            raise TrialStopped(exc.message) from None
        if _endpoint_mark(provider) != job.payload.get("endpoint"):
            raise TrialStopped(
                "The address or the settings of the provider were changed: further repetitions could not be compared "
                "with the earlier ones."
            )

    async def _check_prices(self, trial: AgentTrial) -> None:
        """Stop the trial when the server has another kind of prices than at its start."""
        if trial.market_seed is not None:
            return
        current = kind_of_mode(await self._market_data.ready())
        if trial.price_kind not in (None, current):
            raise TrialStopped(
                f"The trial was started at {_PRICES[trial.price_kind]}, and the server has {_PRICES[current]} now: "
                "further repetitions could not be compared with the earlier ones."
            )

    async def _check_runs(self, job: JobContext, trial: AgentTrial, place: HiddenPlace, seen: int) -> int:
        """Look at the runs after ``seen`` and stop the trial when going on makes no sense."""
        async with self._db.read_session() as session:
            agent = await session.get(Agent, place.agent_id)
            runs = list(
                await session.scalars(
                    select(AgentRun)
                    .where(AgentRun.agent_id == place.agent_id, AgentRun.id > seen)
                    .order_by(AgentRun.id)
                )
            )
        if agent is None:
            raise JobCanceled()  # deleted together with its owner
        if not runs:
            return seen
        last = runs[-1]
        if last.status != "done":
            await self._check_possible(job, trial)
        if agent.status == "error":
            what = "was refused by the model" if last.status == "refused" else "failed"
            problem = last.error or last.summary or "unknown"
            raise TrialStopped(
                f"{MAX_CONSECUTIVE_FAILURES} runs in a row did not succeed; the last one {what}: {problem}"
            )
        return last.id

    async def _record(self, trial: AgentTrial, number: int, place: HiddenPlace, started: datetime) -> _Record:
        """What is kept of a repetition: read from its books by the simulator's own functions."""
        report = await self._sim.accounts.performance(trial.user_id, place.account_id)
        if len(report.curve) != trial.sessions + 1:
            raise RuntimeError(f"trial {trial.id}: {len(report.curve)} values for {trial.sessions} sessions")
        async with self._db.read_session() as session:
            executions = await load_executions(session, place.account_id, _MAX_EXECUTIONS)
            orders = list(
                await session.scalars(
                    select(OrderRow).where(OrderRow.account_id == place.account_id).order_by(OrderRow.id)
                )
            )
            runs = list(
                await session.scalars(select(AgentRun).where(AgentRun.agent_id == place.agent_id).order_by(AgentRun.id))
            )
            agent = await session.get(Agent, place.agent_id)
            ledger = (
                await session.execute(
                    select(CashTransaction.kind, CashTransaction.amount).where(
                        CashTransaction.account_id == place.account_id,
                        CashTransaction.kind.in_(("dividend", "interest", "borrow_fee")),
                    )
                )
            ).all()
        money: dict[str, Decimal] = {}
        for kind, amount in ledger:
            money[kind] = money.get(kind, Decimal(0)) + amount
        costs = trading_costs(executions.fills, account_settings(trial.account_settings))
        placed = [order for order in orders if order.source == "agent"]
        figures = RepetitionFigures(
            total_return=report.metrics.total_return,
            max_drawdown=report.metrics.max_drawdown,
            trades=sum(1 for order in orders if order.filled_qty > 0),
            orders=len(placed),
            closed_trades=report.trades.closed,
            costs=round(float(costs), 2),
            financing=round(-float(money.get("interest", Decimal(0)) + money.get("borrow_fee", Decimal(0))), 2),
            dividends=round(float(money.get("dividend", Decimal(0))), 2),
            end_equity=round(float(report.end_equity or 0.0), 2),
        )
        return _Record(
            number=number,
            started_at=started,
            figures=figures,
            curve=[round(value, 6) for value in report.curve],
            orders=[_order(order) for order in orders],
            runs=[_run(index, run) for index, run in enumerate(runs, start=1)],
            note=_note(agent, runs),
        )

    async def _dispose(self, trial_id: int | None, world_id: int, record: _Record | None) -> None:
        """Delete a hidden world. Its tokens go to the trial, and with ``record`` the repetition is finished; all
        of it in one transaction, so that a crash leaves either the world or its result."""
        guard = self._sim.guard
        async with guard.step(world_id), guard.clock(world_id), self._db.write_session() as session:
            usages = list(
                await session.scalars(
                    select(AgentRun.usage)
                    .join(Account, Account.id == AgentRun.account_id)
                    .where(Account.world_id == world_id)
                    .order_by(AgentRun.id)
                )
            )
            trial = None if trial_id is None else await session.get(AgentTrial, trial_id, with_for_update=True)
            if trial is not None:
                trial.usage = add_usage(trial.usage, usages)
                if record is not None:
                    session.add(
                        AgentTrialRepetition(
                            trial_id=trial.id,
                            number=record.number,
                            figures=record.figures.to_dict(),
                            curve=record.curve,
                            orders=record.orders,
                            runs=record.runs,
                            usage=add_usage({}, usages),
                            note=record.note,
                            started_at=record.started_at,
                            finished_at=self._clock(),
                        )
                    )
            world = await session.get(World, world_id)
            if world is not None:
                await session.delete(world)


async def _failures_before(session: AsyncSession, trial_id: int, number: int) -> int:
    """How many runs in a row had not succeeded when repetition ``number`` begins. Its copy of the agent goes on
    counting there, so that a model that never answers ends the trial also when a repetition has only one or two runs."""
    earlier = await session.scalars(
        select(AgentTrialRepetition.runs)
        .where(AgentTrialRepetition.trial_id == trial_id, AgentTrialRepetition.number < number)
        .order_by(AgentTrialRepetition.number.desc())
        .limit(MAX_CONSECUTIVE_FAILURES)
    )
    count = 0
    for run in (run for runs in earlier for run in reversed(runs)):
        if run["status"] == "done":
            break
        count += run["status"] in _FAILED
    return count


class _Progress:
    """Tells the job and the trial's row how far a repetition is."""

    def __init__(self, db: Database, job: JobContext, trial: AgentTrial, number: int) -> None:
        self._db = db
        self._job = job
        self._trial = trial
        self._number = number
        self._last = 0.0

    async def __call__(self, session_number: int) -> None:
        trial, number = self._trial, self._number
        done = ((number - 1) * trial.sessions + session_number) / (trial.repetitions * trial.sessions)
        await self._job.progress(
            done, f"Repetition {number} of {trial.repetitions}, session {session_number} of {trial.sessions}"
        )
        now = asyncio.get_running_loop().time()
        if 0 < session_number < trial.sessions and now - self._last < _PROGRESS_WRITE_SECONDS:
            return
        self._last = now
        async with self._db.write_session() as session:
            await session.execute(
                update(AgentTrial)
                .where(AgentTrial.id == trial.id)
                .values(current_repetition=number, current_session=session_number)
            )


def _text(value: Decimal | None) -> str | None:
    return None if value is None else to_text(value)


def _order(order: OrderRow) -> dict[str, Any]:
    return {
        "submitted_ts": iso_z(order.submitted_ts),
        "symbol": order.symbol,
        "side": order.side,
        "type": order.type,
        "qty": _text(order.qty),
        "notional": _text(order.notional),
        "limit_price": _text(order.limit_price),
        "stop_price": _text(order.stop_price),
        "status": order.status,
        "filled_qty": to_text(order.filled_qty),
        "avg_fill_price": _text(order.avg_fill_price),
        "reject_reason": order.reject_reason,
        #: ``agent``, or ``system`` for one the platform placed, such as the liquidation of a margin call.
        "source": order.source,
        "note": order.note,
    }


def _run(number: int, run: AgentRun) -> dict[str, Any]:
    decision = run.decision or {}
    return {
        "number": number,
        "world_ts": iso_z(run.world_ts),
        "status": run.status,
        "summary": run.summary,
        "market_view": str(decision.get("market_view") or ""),
        "actions": [str(action) for action in decision.get("actions") or ()],
        "confidence": decision.get("confidence"),
        "orders": len(run.order_ids),
        "error": run.error,
        "model": str(run.usage.get("model") or ""),
        "tokens": total_tokens(run.usage),
    }


def _note(agent: Agent | None, runs: Sequence[AgentRun]) -> str:
    """What a reader has to know about a repetition besides its figures."""
    notes: list[str] = []
    if agent is not None and agent.status == "paused" and agent.error:
        notes.append(f"{agent.error} It made no further decisions in this repetition.")
    failed = sum(1 for run in runs if run.status in _FAILED)
    if failed:
        notes.append(f"{failed} of {len(runs)} runs did not succeed and changed nothing further.")
    substitutes = sorted({str(run.usage.get("model")) for run in runs if run.usage.get("substituted")})
    if substitutes:
        notes.append("The provider answered some requests with another model: " + ", ".join(substitutes) + ".")
    return " ".join(notes)
