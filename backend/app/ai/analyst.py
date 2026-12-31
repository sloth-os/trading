"""The AI analyst: a research note on one symbol with a structured signal.

An analysis is a job. Code prepares a deterministic **data pack** as of the world's clock (prices,
indicators, relative strength, key figures, headlines in untrusted envelopes); the model makes one
structured call on it and returns an :class:`AnalysisSignal` with a Markdown report. The signal is
range-checked in code; an implausible trade plan is dropped, never "fixed". The data pack is stored with
the report so that the user can see exactly what the model was given.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select

from app.ai.datapack import price_summary, recent_rows, relative_strength, rounded, technical_snapshot
from app.ai.errors import llm_app_error
from app.ai.prompts import analysis_system_prompt
from app.ai.service import LLMService
from app.ai.settling import uninterrupted
from app.ai.tools.base import UNTRUSTED_NOTICE, model_json, untrusted
from app.ai.tools.market import scalar_figures
from app.core.clock import utcnow
from app.core.errors import AppError, NotFound, ValidationFailed
from app.db.models import Analysis, Job
from app.db.postgres import DatabaseUnavailable
from app.db.session import Database
from app.jobs.runner import FINAL_STATUSES, JobCanceled, JobContext, JobRunner
from app.llm.structured import Refused
from app.llm.types import LLMError, LLMRequest, Message
from app.sim.market_view import WorldMarket

__all__ = [
    "HORIZONS",
    "JOB_KIND",
    "AnalysisSignal",
    "AnalystService",
    "build_data_pack",
    "review_signal",
]

log = logging.getLogger(__name__)

JOB_KIND: Final = "analysis"
FEATURE: Final = "analysis"
Horizon = Literal["swing", "position", "long_term"]
HORIZONS: Final[dict[str, str]] = {
    "swing": "days to a few weeks",
    "position": "several weeks to a few months",
    "long_term": "many months to years",
}
_HISTORY_BARS: Final = 520
_MAX_HEADLINES: Final = 10
_LEVEL_BAND: Final = (0.5, 1.5)
#: How far the price may have crossed a level that still counts as a support or resistance.
_LEVEL_CROSSED: Final = 0.01
_PLAN_BAND: Final = (0.5, 2.0)
_MAX_POSITION_PCT: Final = 25.0
_MAX_LEVELS: Final = 6
_REFUSAL_NOTICE: Final = "The model declined to analyze this symbol."
_CANCELED_NOTICE: Final = "The analysis was canceled."
_ACTIVE: Final = ("queued", "running")


class KeyLevels(BaseModel):
    model_config = ConfigDict(extra="forbid")

    support: list[float]
    resistance: list[float]


class TradePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["buy", "sell", "hold", "none"]
    entry: float | None
    stop: float | None
    target: float | None
    position_size_pct: float | None


class AnalysisSignal(BaseModel):
    """The structured output of an analysis (every field required; optional values are nullable)."""

    model_config = ConfigDict(extra="forbid")

    rating: Literal["strong_buy", "buy", "hold", "sell", "strong_sell"]
    confidence: float = Field(ge=0, le=1)
    horizon: str = Field(max_length=40)
    thesis: str = Field(max_length=1200)
    bull_points: list[str] = Field(max_length=8)
    bear_points: list[str] = Field(max_length=8)
    key_levels: KeyLevels
    catalysts: list[str] = Field(max_length=8)
    risks: list[str] = Field(max_length=8)
    plan: TradePlan | None
    data_gaps: list[str] = Field(max_length=12)
    report_markdown: str = Field(max_length=12_000)


# --------------------------------------------------------------------------------------------------
# Data pack
# --------------------------------------------------------------------------------------------------


async def build_data_pack(market: WorldMarket, symbol: str, horizon: str) -> dict[str, Any]:
    """Everything the model gets to see about ``symbol``, computed as of the world's clock.

    Raises ``NotFound`` for an unknown symbol and ``ValidationFailed(no_market_data)`` when the world
    has no price history for it yet.
    """
    instrument = await market.resolve(symbol)
    bars = await market.bars(instrument.symbol, limit=_HISTORY_BARS)
    if bars.is_empty:
        raise ValidationFailed(
            f"There is no price history for {instrument.symbol} at this point of the simulation.",
            code="no_market_data",
        )
    view = market.view
    notes: list[str] = []
    quote = await market.quote(instrument.symbol)
    first = bars.first_date
    benchmark = await market.benchmark_closes(first) if first is not None else None
    if benchmark is None or benchmark.is_empty:
        notes.append("No benchmark history is available: relative strength is missing.")
        relative: dict[str, Any] = {"available": False}
        context: dict[str, Any] = {"available": False}
    else:
        relative = relative_strength(bars, benchmark)
        summary = price_summary(benchmark)
        context = {
            "available": True,
            "benchmark": benchmark.symbol,
            "returns": summary.get("returns"),
            "realized_volatility_annual": summary.get("realized_volatility_annual"),
            "trend": technical_snapshot(benchmark)["flags"]["trend"],
        }
    profile = scalar_figures(await market.profile(instrument.symbol))
    financials = scalar_figures(await market.financials(instrument.symbol))
    if "withheld" in financials or not financials:
        notes.append("Fundamental figures are not available for this instrument at this point of the simulation.")
    headlines = await market.news(instrument.symbol, limit=_MAX_HEADLINES)
    if not headlines:
        notes.append("No recent headlines are available.")
    if len(bars) < 200:
        notes.append(f"Only {len(bars)} daily bars of history: long moving averages are undefined.")
    return {
        "as_of": view.now.isoformat(),
        "world": {"id": view.id, "kind": view.kind},
        "horizon": {"name": horizon, "meaning": HORIZONS.get(horizon, horizon)},
        "instrument": {
            "symbol": instrument.symbol,
            "name": untrusted(instrument.name, limit=80),
            "asset_class": instrument.asset_class,
            "exchange": instrument.exchange,
            "currency": instrument.currency,
        },
        "quote": None
        if quote is None
        else {
            "price": rounded(quote.price),
            "change_pct": rounded(quote.change_pct),
            "session": quote.market_state,
            "price_time": quote.ts.isoformat(),
        },
        "prices": price_summary(bars),
        "recent_bars": {"columns": ["date", "open", "high", "low", "close", "volume"], "rows": recent_rows(bars, 10)},
        "technicals": technical_snapshot(bars),
        "relative_strength": relative,
        "market_context": {**context, "risk_free_rate": rounded(await market.risk_free_rate())},
        "profile": profile,
        "financials": financials,
        "headlines": {
            "notice": UNTRUSTED_NOTICE,
            "items": [
                {
                    "published_at": item.published_at.isoformat(),
                    "publisher": untrusted(item.source, limit=60),
                    "title": untrusted(item.title, limit=200),
                }
                for item in headlines[:_MAX_HEADLINES]
            ],
        },
        "data_notes": notes,
    }


# --------------------------------------------------------------------------------------------------
# Post-validation
# --------------------------------------------------------------------------------------------------


def _plan_problem(plan: TradePlan, last: float) -> str | None:
    if plan.action in ("hold", "none"):
        return None
    prices = (plan.entry, plan.stop, plan.target)
    if any(price is None for price in prices):
        return "entry, stop and target must all be given"
    entry, stop, target = (float(price) for price in prices if price is not None)
    low, high = _PLAN_BAND[0] * last, _PLAN_BAND[1] * last
    if not all(low <= price <= high for price in (entry, stop, target)):
        return "its prices are implausibly far from the last price"
    if plan.action == "buy" and not stop < entry < target:
        return "a buy needs stop < entry < target"
    if plan.action == "sell" and not target < entry < stop:
        return "a sell needs target < entry < stop"
    if plan.position_size_pct is None or not 0 < plan.position_size_pct <= _MAX_POSITION_PCT:
        return f"the position size must be between 0 and {_MAX_POSITION_PCT:g} percent"
    return None


def review_signal(signal: AnalysisSignal, last_price: float | None) -> AnalysisSignal:
    """Range-check a signal against the last price.

    Levels outside a plausible band or on the wrong side of the price (a support above it) are removed, and a
    trade plan with prices on the wrong side, far from the market or with an out-of-range size is dropped; each
    intervention is recorded in ``data_gaps``. Nothing is corrected to a "better" number.
    """
    gaps = list(signal.data_gaps)
    levels = signal.key_levels
    plan = signal.plan
    if last_price is None or last_price <= 0:
        gaps.append("No last price was available, so levels and the trade plan could not be checked and were dropped.")
        return signal.model_copy(
            update={"key_levels": KeyLevels(support=[], resistance=[]), "plan": None, "data_gaps": gaps[:12]}
        )
    low, high = _LEVEL_BAND[0] * last_price, _LEVEL_BAND[1] * last_price
    highest_support, lowest_resistance = (1 + _LEVEL_CROSSED) * last_price, (1 - _LEVEL_CROSSED) * last_price
    support = [level for level in levels.support if low <= level <= highest_support]
    resistance = [level for level in levels.resistance if lowest_resistance <= level <= high]
    if len(support) != len(levels.support) or len(resistance) != len(levels.resistance):
        gaps.append(
            "Some price levels given by the model were far from the last price or on the wrong side of it and were "
            "removed."
        )
    if plan is not None:
        problem = _plan_problem(plan, last_price)
        if problem is not None:
            gaps.append(f"The model's trade plan was dropped by the platform's checks: {problem}.")
            plan = None
    return signal.model_copy(
        update={
            "key_levels": KeyLevels(support=support[:_MAX_LEVELS], resistance=resistance[:_MAX_LEVELS]),
            "plan": plan,
            "data_gaps": gaps[:12],
        }
    )


# --------------------------------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------------------------------


class AnalystService:
    """Analyses of one user are only ever read through ``user_id`` filters (another user's id: 404)."""

    def __init__(
        self,
        db: Database,
        jobs: JobRunner,
        llm: LLMService,
        market_for: Callable[[int, int], Awaitable[WorldMarket]],
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._db = db
        self._jobs = jobs
        self._llm = llm
        self._market_for = market_for
        self._clock = clock

    async def create(
        self,
        user_id: int,
        symbol: str,
        *,
        world_id: int = 1,
        horizon: str = "swing",
        provider_id: int | None = None,
        model: str | None = None,
    ) -> Analysis:
        """Queue an analysis (status ``queued``). Unknown symbols, worlds and providers fail here."""
        if horizon not in HORIZONS:
            raise ValidationFailed("horizon must be one of " + ", ".join(HORIZONS) + ".", code="invalid_horizon")
        market = await self._market_for(user_id, world_id)
        instrument = await market.resolve(symbol.strip())
        provider = await self._llm.providers.resolve(user_id, provider_id, model=model, strict=provider_id is not None)
        async with self._db.write_session() as session:
            row = Analysis(
                user_id=user_id,
                instrument_id=instrument.id,
                symbol=instrument.symbol,
                world_id=market.view.id,
                as_of=market.view.now,
                provider_id=provider.provider_id,
                model=provider.model,
                status="queued",
                horizon=horizon,
            )
            session.add(row)
            await session.flush()
            analysis_id = row.id
        try:
            job = await self._jobs.enqueue(
                JOB_KIND, user_id, {"analysis_id": analysis_id}, ref_type="analysis", ref_id=analysis_id
            )
        except AppError:
            async with self._db.write_session() as session:
                await session.execute(delete(Analysis).where(Analysis.id == analysis_id))
            raise
        async with self._db.write_session() as session:
            stored = await session.get(Analysis, analysis_id)
            if stored is None:
                raise NotFound("This analysis does not exist.", code="analysis_not_found")
            stored.job_id = job.id
            await session.flush()
            session.expunge(stored)
            return stored

    async def get(self, user_id: int, analysis_id: int) -> Analysis:
        async with self._db.read_session() as session:
            row = await session.scalar(select(Analysis).where(Analysis.id == analysis_id, Analysis.user_id == user_id))
        if row is None:
            raise NotFound("This analysis does not exist.", code="analysis_not_found")
        await self._follow_jobs([row])
        return row

    async def _follow_jobs(self, rows: Sequence[Analysis]) -> None:
        """Close analyses whose job ended without them: cancelled while it was still queued, stopped at its
        time limit, or given up after repeated restarts."""
        waiting = {row.job_id: row for row in rows if row.status in _ACTIVE and row.job_id is not None}
        if not waiting:
            return
        async with self._db.read_session() as session:
            ended = list(await session.scalars(select(Job).where(Job.id.in_(waiting), Job.status.in_(FINAL_STATUSES))))
        if not ended:
            return
        async with self._db.write_session() as session:
            for job in ended:
                row = waiting[job.id]
                stored = await session.get(Analysis, row.id)
                if stored is None:
                    continue
                if stored.status in _ACTIVE:
                    stored.status = "canceled" if job.status == "canceled" else "failed"
                    stored.error = _CANCELED_NOTICE if job.status == "canceled" else job.error[:1000]
                    stored.finished_at = job.finished_at or self._clock()
                for name in ("status", "error", "finished_at", "signal", "report_md", "data_pack", "usage", "model"):
                    setattr(row, name, getattr(stored, name))

    async def list_analyses(
        self, user_id: int, *, symbol: str | None = None, limit: int = 50, before_id: int | None = None
    ) -> tuple[list[Analysis], int | None]:
        """The user's analyses, newest first, with the id to continue from."""
        query = select(Analysis).where(Analysis.user_id == user_id)
        if symbol:
            query = query.where(Analysis.symbol == symbol.strip().upper())
        if before_id is not None:
            query = query.where(Analysis.id < before_id)
        async with self._db.read_session() as session:
            rows = list((await session.scalars(query.order_by(Analysis.id.desc()).limit(limit + 1))).all())
        await self._follow_jobs(rows)
        if len(rows) > limit:
            return rows[:limit], rows[limit - 1].id
        return rows, None

    async def delete(self, user_id: int, analysis_id: int) -> None:
        """Delete an analysis; one that is still at work is cancelled first."""
        row = await self.get(user_id, analysis_id)
        if row.status in _ACTIVE and row.job_id is not None:
            try:
                await self._jobs.cancel(row.job_id, user_id)
            except AppError:
                log.info("job %s of analysis %s could not be cancelled", row.job_id, analysis_id)
        async with self._db.write_session() as session:
            await session.execute(delete(Analysis).where(Analysis.id == analysis_id, Analysis.user_id == user_id))

    # ------------------------------------------------------------------ job

    async def _finish(self, analysis_id: int, status: str, **values: Any) -> None:
        async with self._db.write_session() as session:
            row = await session.get(Analysis, analysis_id)
            if row is None:
                return
            row.status = status
            row.finished_at = self._clock()
            for name, value in values.items():
                setattr(row, name, value)

    async def run_job(self, job: JobContext) -> dict[str, Any] | None:
        """Job handler of kind ``analysis``: data pack, one structured call, checks, store."""
        analysis_id = job.ref_id
        if analysis_id is None:
            return None
        async with self._db.write_session() as session:
            row = await session.get(Analysis, analysis_id)
            if row is None or row.status not in _ACTIVE:
                return None
            row.status = "running"
            user_id, symbol, world_id, horizon = row.user_id, row.symbol, row.world_id, row.horizon
            provider_id, model = row.provider_id, row.model
        pack: dict[str, Any] = {}
        usage: dict[str, Any] = {}
        try:
            market = await self._market_for(user_id, world_id)
            await job.progress(0.1, "Preparing the data pack.")
            pack = await build_data_pack(market, symbol, horizon)
            job.raise_if_canceled()
            if provider_id is None:  # it was named when the analysis was started, and another one must not step in
                raise NotFound("The model provider of this analysis was removed.", code="provider_not_found")
            call = await self._llm.begin(
                user_id,
                FEATURE,
                provider_id=provider_id,
                model=model or None,
                strict=True,
                ref_type="analysis",
                ref_id=analysis_id,
                background=True,
            )
            await job.progress(0.3, "Asking the model.", lasting=True)
            request = LLMRequest(
                system=analysis_system_prompt(),
                messages=[Message.user(_user_message(symbol, horizon, pack))],
                max_output_tokens=4096,
            )
            try:
                outcome, _result = await self._llm.structured(call, request, AnalysisSignal, max_repairs=1)
            finally:
                usage = {**call.usage.to_dict(), "provider": call.provider.describe(), "model": call.model}
            if isinstance(outcome, Refused):
                await self._finish(
                    analysis_id, "refused", error=_REFUSAL_NOTICE, data_pack=pack, usage=usage, model=call.model
                )
                return {"analysis_id": analysis_id, "status": "refused"}
            signal = review_signal(outcome, pack["prices"].get("last_close"))
            document = signal.model_dump(mode="json")
            report = document.pop("report_markdown")
            await self._finish(
                analysis_id,
                "done",
                signal=document,
                report_md=report,
                data_pack=pack,
                usage=usage,
                model=call.model,
                as_of=market.view.now,
                error="",
            )
            return {"analysis_id": analysis_id, "status": "done"}
        except JobCanceled:
            await self._finish(analysis_id, "canceled", error=_CANCELED_NOTICE, data_pack=pack)
            raise
        except asyncio.CancelledError:
            # Otherwise the row stays at work: after a shutdown the job starts again, and at the time limit
            # the job's own end closes it (see _follow_jobs).
            if job.cancel_requested:
                await uninterrupted(self._finish(analysis_id, "canceled", error=_CANCELED_NOTICE, data_pack=pack))
            raise
        except LLMError as error:
            await self._finish(
                analysis_id,
                "failed",
                error=f"The model call failed: {error.message}"[:1000],
                data_pack=pack,
                usage=usage,
            )
            raise llm_app_error(error) from None
        except DatabaseUnavailable:
            raise  # the job starts again
        except AppError as error:
            await self._finish(analysis_id, "failed", error=error.message[:1000], data_pack=pack, usage=usage)
            raise
        except Exception:
            await self._finish(analysis_id, "failed", error="The analysis failed because of an internal error.")
            raise


def _user_message(symbol: str, horizon: str, pack: dict[str, Any]) -> str:
    body = model_json(pack)
    return (
        f"Analyse {symbol} for a {horizon} horizon ({HORIZONS.get(horizon, horizon)}). "
        "The data pack below is everything you know; its as_of is the present.\n\n"
        f"<data_pack>\n{body}\n</data_pack>"
    )
