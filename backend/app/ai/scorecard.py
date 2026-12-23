"""How the analyst's ratings turned out, counted over the measurements of :mod:`app.ai.outcomes`.

A rating is right when the total return of the symbol has its sign: above zero after "buy" and "strong buy", below
zero after "sell" and "strong sell". "Hold" names no direction. The yardstick is what somebody would have reached
who always named the direction that turned out to be the more frequent one among the same analyses.

Figures that rest on fewer than :data:`MIN_OBSERVATIONS` measurements are left out; counts are always given.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import fmean, median
from typing import Final, Literal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.outcomes import FOLLOWED_SESSIONS, known_at, span_after
from app.core.clock import ensure_utc
from app.core.errors import ValidationFailed
from app.db.models import LIVE_WORLD_ID, Analysis, AnalysisOutcome, Instrument, World
from app.db.session import Database
from app.db.types import code_point_order
from app.marketdata.calendar import get_calendar
from app.sim.worlds import WorldService

__all__ = ["MIN_OBSERVATIONS", "Observation", "Scorecard", "ScorecardService", "direction_of", "is_right", "summarize"]

#: A median or a share of fewer measurements is not shown.
MIN_OBSERVATIONS: Final = 20
RATINGS: Final = ("strong_buy", "buy", "hold", "sell", "strong_sell")
#: Borders of the bands of confidence; the last band includes 1.
_BANDS: Final = ((0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.0))
_UP: Final = frozenset({"strong_buy", "buy"})
_DOWN: Final = frozenset({"strong_sell", "sell"})

Direction = Literal["up", "down"]
#: ``live``, all replays together, or everything.
WorldFilter = Literal["all", "live", "replay"]


@dataclass(frozen=True, slots=True)
class Observation:
    symbol: str
    rating: str
    confidence: float
    symbol_return: float
    benchmark_return: float | None


@dataclass(frozen=True, slots=True)
class RatingRow:
    rating: str
    count: int
    median_return: float | None
    #: Measurements with a benchmark to compare with, and those among them that did better than it.
    compared: int
    beat: int
    beat_share: float | None


@dataclass(frozen=True, slots=True)
class DirectionScore:
    """How often the named direction was right, and the yardstick."""

    #: Measurements of ratings that name a direction.
    count: int
    right: int
    right_share: float | None
    rises: int
    falls: int
    frequent: Direction | None
    frequent_share: float | None


@dataclass(frozen=True, slots=True)
class ConfidenceBand:
    low: float
    high: float
    count: int
    right: int
    #: Mean confidence the model stated, and the share that was right.
    stated: float | None
    actual: float | None


@dataclass(frozen=True, slots=True)
class Summary:
    measured: int
    symbols: int
    ratings: tuple[RatingRow, ...]
    direction: DirectionScore
    confidence: tuple[ConfidenceBand, ...]


@dataclass(frozen=True, slots=True)
class ModelChoice:
    model: str
    analyses: int


@dataclass(frozen=True, slots=True)
class WorldChoice:
    id: int
    #: Empty when the world was deleted.
    name: str
    kind: Literal["live", "replay"]
    analyses: int


@dataclass(frozen=True, slots=True)
class Scorecard:
    sessions: int
    #: Finished analyses the filters let through.
    analyses: int
    no_price: int
    other_prices: int
    #: Not due, or still waiting for a late price.
    open: int
    #: Their replay world was deleted, or it ended, before the day came.
    world_gone: int
    summary: Summary
    minimum: int
    models: tuple[ModelChoice, ...]
    worlds: tuple[WorldChoice, ...]


def direction_of(rating: str) -> Direction | None:
    return "up" if rating in _UP else "down" if rating in _DOWN else None


def is_right(rating: str, symbol_return: float) -> bool | None:
    """Whether the price went the way of the rating; ``None`` for "hold"."""
    direction = direction_of(rating)
    return None if direction is None else symbol_return > 0 if direction == "up" else symbol_return < 0


def _figure[T](values: Sequence[T], figure: Callable[[Sequence[T]], float]) -> float | None:
    return round(figure(values), 6) if len(values) >= MIN_OBSERVATIONS else None


def _rating_row(rating: str, observations: Sequence[Observation]) -> RatingRow:
    returns = [item.symbol_return for item in observations if item.rating == rating]
    better = [
        item.symbol_return > item.benchmark_return
        for item in observations
        if item.rating == rating and item.benchmark_return is not None
    ]
    return RatingRow(rating, len(returns), _figure(returns, median), len(better), sum(better), _figure(better, fmean))


def summarize(observations: Sequence[Observation]) -> Summary:
    directed = [(item, is_right(item.rating, item.symbol_return)) for item in observations]
    named = [(item, right) for item, right in directed if right is not None]
    rises = sum(1 for item, _ in named if item.symbol_return > 0)
    falls = sum(1 for item, _ in named if item.symbol_return < 0)
    frequent: Direction | None = None if len(named) < MIN_OBSERVATIONS else "up" if rises >= falls else "down"
    bands = []
    for low, high in _BANDS:
        inside = [
            (item, right) for item, right in named if low <= item.confidence and (item.confidence < high or high == 1.0)
        ]
        bands.append(
            ConfidenceBand(
                low,
                high,
                len(inside),
                sum(right for _, right in inside),
                _figure([item.confidence for item, _ in inside], fmean),
                _figure([right for _, right in inside], fmean),
            )
        )
    hits = [right for _, right in named]
    return Summary(
        measured=len(observations),
        symbols=len({item.symbol for item in observations}),
        ratings=tuple(_rating_row(rating, observations) for rating in RATINGS),
        direction=DirectionScore(
            count=len(named),
            right=sum(hits),
            right_share=_figure(hits, fmean),
            rises=rises,
            falls=falls,
            frequent=frequent,
            frequent_share=None if frequent is None else round(max(rises, falls) / len(named), 6),
        ),
        confidence=tuple(bands),
    )


class ScorecardService:
    """The scorecard of one user: only the analyses of ``user_id`` are ever read."""

    def __init__(self, db: Database, worlds: WorldService) -> None:
        self._db = db
        self._worlds = worlds

    async def scorecard(
        self,
        user_id: int,
        *,
        sessions: int = 21,
        model: str | None = None,
        world: WorldFilter = "all",
        world_id: int | None = None,
    ) -> Scorecard:
        """The measurements after ``sessions`` sessions. ``world_id`` narrows ``world`` down to one world."""
        if sessions not in FOLLOWED_SESSIONS:
            raise ValidationFailed(
                "sessions must be one of " + ", ".join(map(str, FOLLOWED_SESSIONS)) + ".", code="invalid_sessions"
            )
        mine: list[ColumnElement[bool]] = [Analysis.user_id == user_id, Analysis.status == "done"]
        wanted = list(mine)
        if model is not None:
            wanted.append(Analysis.model == model)
        if world != "all":
            wanted.append(Analysis.world_id == LIVE_WORLD_ID if world == "live" else Analysis.world_id != LIVE_WORLD_ID)
        if world_id is not None:
            wanted.append(Analysis.world_id == world_id)
        measurements = (
            select(
                Analysis.symbol,
                Analysis.world_id,
                AnalysisOutcome.status,
                AnalysisOutcome.rating,
                AnalysisOutcome.confidence,
                AnalysisOutcome.symbol_return,
                AnalysisOutcome.benchmark_return,
            )
            .join(Analysis, Analysis.id == AnalysisOutcome.analysis_id)
            .where(*wanted, AnalysisOutcome.sessions == sessions)
        )
        async with self._db.read_session() as session:
            rows = (await session.execute(measurements)).all()
            per_world = select(Analysis.world_id, func.count()).where(*wanted).group_by(Analysis.world_id)
            unmeasured = Counter({ident: count for ident, count in (await session.execute(per_world)).all()})
            total = unmeasured.total()
            unmeasured.subtract(row.world_id for row in rows)
            existing = set(await session.scalars(select(World.id).where(World.id.in_(unmeasured))))
            too_late = await self._after_the_end(session, wanted, sessions)
            models = (
                await session.execute(
                    select(Analysis.model, func.count())
                    .where(*mine)
                    .group_by(Analysis.model)
                    .order_by(code_point_order(Analysis.model))
                )
            ).all()
            used = (
                await session.execute(
                    select(Analysis.world_id, func.count())
                    .where(*mine)
                    .group_by(Analysis.world_id)
                    .order_by(Analysis.world_id)
                )
            ).all()
        names = {view.id: view.name for view in await self._worlds.list(user_id)}
        statuses = Counter(row.status for row in rows)
        observations = [
            Observation(row.symbol, row.rating, row.confidence, row.symbol_return, row.benchmark_return)
            for row in rows
            if row.status == "done"
        ]
        return Scorecard(
            sessions=sessions,
            analyses=total,
            no_price=statuses["no_price"],
            other_prices=statuses["other_prices"],
            open=sum(count for ident, count in unmeasured.items() if ident in existing) - too_late,
            world_gone=sum(count for ident, count in unmeasured.items() if ident not in existing) + too_late,
            summary=summarize(observations),
            minimum=MIN_OBSERVATIONS,
            models=tuple(ModelChoice(name, count) for name, count in models),
            worlds=tuple(
                WorldChoice(ident, names.get(ident, ""), "live" if ident == LIVE_WORLD_ID else "replay", count)
                for ident, count in used
            ),
        )

    @staticmethod
    async def _after_the_end(session: AsyncSession, wanted: Sequence[ColumnElement[bool]], sessions: int) -> int:
        """Analyses whose day lies after the last one of a replay world that has ended."""
        measured = select(AnalysisOutcome.analysis_id).where(AnalysisOutcome.sessions == sessions)
        rows = await session.execute(
            select(Analysis.as_of, Instrument.calendar, World.cursor_ts)
            .join(World, World.id == Analysis.world_id)
            .join(Instrument, Instrument.id == Analysis.instrument_id)
            .where(*wanted, World.status == "finished", Analysis.id.not_in(measured))
        )
        return sum(
            span_after(get_calendar(calendar), known_at(as_of, None, live=False), sessions).exit
            > ensure_utc(cursor).date()
            for as_of, calendar, cursor in rows
            if cursor is not None
        )
