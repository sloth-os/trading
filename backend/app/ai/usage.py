"""Usage metering for model calls: the ledger, the per-user concurrency cap and the daily allowance.

One :class:`UsageMeter` exists per application. Every model request passes through it (see
:class:`app.ai.service.LLMService`): a slot is taken for the duration of the call, the daily token
allowance is checked for shared system providers, and one ledger row is written per upstream request.
The ledger never holds prompt or completion text: only counts, durations and a status.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import and_, case, func, or_, select

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AccountDisabled, Forbidden, RateLimited
from app.db.models import LLMUsage, User
from app.db.session import Database
from app.llm.accumulators import MAX_TOKEN_COUNT
from app.llm.types import Usage

__all__ = [
    "FEATURES",
    "MAX_REPORT_DAYS",
    "QuotaStatus",
    "SharedUsageReport",
    "SharedUsageRow",
    "SharedUsageTotals",
    "UsageBucket",
    "UsageMeter",
    "UsageRecord",
    "UsageReport",
]

#: Values of ``llm_usage.feature``.
FEATURES: Final = ("chat", "analysis", "strategy", "agent", "explain", "test")
UsageStatus = Literal["ok", "error", "refusal", "canceled"]

#: How long a call waits for a free slot before it is refused.
DEFAULT_SLOT_WAIT_SECONDS: Final = 30.0
MAX_REPORT_DAYS: Final = 90


@dataclass(frozen=True, slots=True)
class UsageRecord:
    """One model request as it is written to the ledger."""

    user_id: int
    feature: str
    protocol: str
    model: str
    provider_id: int | None = None
    #: True when the request ran on a shared system provider (counts against the daily allowance).
    shared: bool = False
    usage: Usage = field(default_factory=Usage)
    duration_ms: int = 0
    status: UsageStatus = "ok"
    error_code: str = ""
    ref_type: str = ""
    ref_id: str = ""


@dataclass(frozen=True, slots=True)
class QuotaStatus:
    """The caller's daily allowance on shared system providers (``limit`` 0 = unlimited, unless ``blocked``)."""

    limit: int
    used: int
    resets_at: datetime
    #: An administrator gave the user an allowance of 0: no use of shared providers at all.
    blocked: bool = False

    @property
    def remaining(self) -> int | None:
        return None if self.limit <= 0 and not self.blocked else max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.remaining == 0


@dataclass(frozen=True, slots=True)
class UsageBucket:
    """Aggregated usage of one (day, feature, model) group."""

    day: str
    feature: str
    model: str
    requests: int
    errors: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    shared_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass(frozen=True, slots=True)
class UsageReport:
    days: int
    start: datetime
    end: datetime
    buckets: list[UsageBucket]
    quota: QuotaStatus

    def totals(self) -> dict[str, int]:
        keys = ("requests", "errors", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        out = {key: sum(getattr(bucket, key) for bucket in self.buckets) for key in keys}
        out["total_tokens"] = sum(bucket.total_tokens for bucket in self.buckets)
        return out


@dataclass(frozen=True, slots=True)
class SharedUsageTotals:
    """Requests and tokens on the shared system providers."""

    requests: int
    failed_requests: int
    #: Everything sent, whether the provider read it from its cache or not.
    input_tokens: int
    output_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class SharedUsageRow(SharedUsageTotals):
    """What one user used of the shared system providers."""

    user_id: int
    username: str
    display_name: str
    status: str
    #: Tokens used today (UTC) and the daily allowance they count against (0 = unlimited, unless ``blocked``).
    tokens_today: int
    daily_limit: int
    #: The user's own allowance is 0: no use of the shared models at all.
    blocked: bool


@dataclass(frozen=True, slots=True)
class SharedUsageReport:
    days: int
    start: datetime
    end: datetime
    resets_at: datetime
    #: Of all users, whatever part of the rows this page holds.
    users: int
    totals: SharedUsageTotals
    rows: list[SharedUsageRow]
    #: ``(total tokens, user id)`` of the last row when more follow.
    next_position: tuple[int, int] | None


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


_INPUT = LLMUsage.input_tokens + LLMUsage.cache_read_tokens + LLMUsage.cache_write_tokens
_TOKENS = _INPUT + LLMUsage.output_tokens


def _allowance(personal: int | None, default: int) -> int:
    """The daily allowance of a user: their own (0 = no use at all), else the server's (0 = unlimited)."""
    return max(0, int(personal if personal is not None else default))


def _sum(expression: Any) -> Any:
    return func.coalesce(func.sum(expression), 0)


class UsageMeter:
    """Concurrency slots, the daily allowance and the usage ledger."""

    def __init__(
        self,
        db: Database,
        settings_provider: Callable[[], Settings],
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._db = db
        self._settings = settings_provider
        self._clock = clock
        self._active: dict[int, int] = {}
        #: Tokens of answers from shared providers since the start, by user, and those of them that have ledger rows.
        self._received: dict[int, int] = {}
        self._recorded: dict[int, int] = {}
        self._changed = asyncio.Condition()

    # ------------------------------------------------------------------ concurrency

    def active(self, user_id: int) -> int:
        """Model calls of ``user_id`` in flight right now."""
        return self._active.get(user_id, 0)

    @contextlib.asynccontextmanager
    async def slot(self, user_id: int, *, wait_seconds: float = DEFAULT_SLOT_WAIT_SECONDS) -> AsyncIterator[None]:
        """Hold one of the user's concurrent model-call slots.

        Waits up to ``wait_seconds`` for a free slot, then answers 429 ``llm_busy``. The limit is read
        from the effective settings on every attempt, so an administrator's change applies at once.
        """

        def free() -> bool:
            return self._active.get(user_id, 0) < max(1, self._settings().llm_max_concurrency_per_user)

        async with self._changed:
            if not free():
                try:
                    await asyncio.wait_for(self._changed.wait_for(free), timeout=max(0.0, wait_seconds))
                except TimeoutError:
                    limit = max(1, self._settings().llm_max_concurrency_per_user)
                    raise RateLimited(
                        f"At most {limit} model requests may run at the same time. Try again when one has finished.",
                        code="llm_busy",
                        retry_after=5,
                        details={"limit": limit},
                    ) from None
            self._active[user_id] = self._active.get(user_id, 0) + 1
        try:
            yield
        finally:
            # Shielded bookkeeping: a cancelled call must still give its slot back.
            await asyncio.shield(self._release(user_id))

    async def _release(self, user_id: int) -> None:
        async with self._changed:
            remaining = self._active.get(user_id, 0) - 1
            if remaining > 0:
                self._active[user_id] = remaining
            else:
                self._active.pop(user_id, None)
            self._changed.notify_all()

    # ------------------------------------------------------------------ allowance

    async def check_active(self, user_id: int) -> None:
        """Raise 403 ``account_disabled`` when the user was disabled or deleted."""
        async with self._db.read_session() as session:
            if await session.scalar(select(User.status).where(User.id == user_id)) != "active":
                raise AccountDisabled()

    def received(self, user_id: int) -> int:
        """Tokens of the answers the user got from shared providers since the start of the process."""
        return self._received.get(user_id, 0)

    def note_received(self, user_id: int, tokens: int) -> None:
        """Count the tokens of an answer at once: its ledger row follows when the whole call has ended."""
        self._received[user_id] = self._received.get(user_id, 0) + tokens

    def note_recorded(self, user_id: int, tokens: int) -> None:
        """Tokens given to :meth:`note_received` are in the ledger now."""
        self._recorded[user_id] = self._recorded.get(user_id, 0) + tokens

    async def quota(self, user_id: int) -> QuotaStatus:
        """Tokens used today (UTC) on shared system providers against the user's allowance, with those of calls
        that are still running."""
        now = self._clock()
        start = _day_start(now)
        # Read before the ledger: a call that is recorded meanwhile is then counted twice rather than not at all.
        recorded = self._recorded.get(user_id, 0)
        async with self._db.read_session() as session:
            personal = await session.scalar(select(User.llm_daily_token_limit).where(User.id == user_id))
            used = await session.scalar(
                select(func.coalesce(func.sum(_TOKENS), 0)).where(
                    LLMUsage.user_id == user_id, LLMUsage.shared.is_(True), LLMUsage.ts >= start
                )
            )
        limit = _allowance(personal, self._settings().llm_default_daily_token_limit)
        running = self.received(user_id) - recorded
        return QuotaStatus(
            limit=limit, used=int(used or 0) + running, resets_at=start + timedelta(days=1), blocked=personal == 0
        )

    async def check_quota(self, user_id: int) -> QuotaStatus:
        """Raise 429 ``llm_quota_exceeded`` when today's allowance on shared providers is used up, and 403
        ``shared_models_blocked`` for a user who may not use them at all."""
        status = await self.quota(user_id)
        if status.blocked:
            raise Forbidden(
                "The shared models are switched off for your account. Add your own provider in Settings, or ask the "
                "administrator of this server.",
                code="shared_models_blocked",
            )
        if status.exhausted:
            wait = (status.resets_at - self._clock()).total_seconds()
            raise RateLimited(
                "Today's token allowance on the shared model is used up. It resets at midnight UTC; "
                "add your own provider in Settings to continue now.",
                code="llm_quota_exceeded",
                retry_after=max(1.0, wait),
                details={"limit": status.limit, "used": status.used, "resets_at": status.resets_at.isoformat()},
            )
        return status

    # ------------------------------------------------------------------ ledger

    async def record(self, records: Sequence[UsageRecord]) -> None:
        """Write ledger rows (one short transaction; call it after the model answered, never during), however long the
        database is away: the tokens are spent, and without this the answer would be lost as well. The rows of a user
        who was deleted meanwhile are dropped, like the user's earlier ones."""
        if not records:
            return
        now, first, repeated = self._clock(), records[0], False

        async def store() -> None:
            nonlocal repeated
            async with self._db.write_session() as session:
                if repeated and await session.scalar(
                    select(LLMUsage.id)
                    .where(LLMUsage.ts == now, LLMUsage.user_id == first.user_id, LLMUsage.ref_id == first.ref_id[:64])
                    .limit(1)
                ):
                    return  # stored already, only the answer of the database was lost
                repeated = True
                users = set(
                    await session.scalars(select(User.id).where(User.id.in_({item.user_id for item in records})))
                )
                for item in records:
                    if item.user_id not in users:
                        continue
                    session.add(
                        LLMUsage(
                            ts=now,
                            user_id=item.user_id,
                            provider_id=item.provider_id,
                            shared=item.shared,
                            protocol=item.protocol[:16],
                            model=item.model[:128],
                            feature=item.feature[:16],
                            ref_type=item.ref_type[:32],
                            ref_id=item.ref_id[:64],
                            input_tokens=min(item.usage.input_tokens, MAX_TOKEN_COUNT),
                            output_tokens=min(item.usage.output_tokens, MAX_TOKEN_COUNT),
                            cache_read_tokens=min(item.usage.cache_read_tokens, MAX_TOKEN_COUNT),
                            cache_write_tokens=min(item.usage.cache_write_tokens, MAX_TOKEN_COUNT),
                            duration_ms=item.duration_ms,
                            status=item.status,
                            error_code=item.error_code[:64],
                        )
                    )

        await self._db.persistently(store)

    async def report(self, user_id: int, *, days: int = 30) -> UsageReport:
        """The user's usage of the last ``days`` days (UTC), grouped by day (newest first), feature and model."""
        days = max(1, min(days, MAX_REPORT_DAYS))
        now = self._clock()
        start = _day_start(now) - timedelta(days=days - 1)
        async with self._db.read_session() as session:
            rows = (
                await session.execute(
                    select(
                        LLMUsage.ts,
                        LLMUsage.feature,
                        LLMUsage.model,
                        LLMUsage.status,
                        LLMUsage.shared,
                        LLMUsage.input_tokens,
                        LLMUsage.output_tokens,
                        LLMUsage.cache_read_tokens,
                        LLMUsage.cache_write_tokens,
                    ).where(LLMUsage.user_id == user_id, LLMUsage.ts >= start)
                )
            ).all()
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for ts, feature, model, status, shared, tokens_in, tokens_out, cache_read, cache_write in rows:
            key = (ts.date().isoformat(), feature, model)
            group = groups.setdefault(
                key,
                {
                    "requests": 0,
                    "errors": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "shared_tokens": 0,
                },
            )
            group["requests"] += 1
            group["errors"] += 1 if status == "error" else 0
            group["input_tokens"] += tokens_in
            group["output_tokens"] += tokens_out
            group["cache_read_tokens"] += cache_read
            group["cache_write_tokens"] += cache_write
            if shared:
                group["shared_tokens"] += tokens_in + tokens_out + cache_read + cache_write
        ordered = sorted(sorted(groups.items()), key=lambda item: item[0][0], reverse=True)
        buckets = [
            UsageBucket(day=day, feature=feature, model=model, **values) for (day, feature, model), values in ordered
        ]
        return UsageReport(days=days, start=start, end=now, buckets=buckets, quota=await self.quota(user_id))

    async def shared_report(
        self, *, days: int = 30, limit: int = 50, after: tuple[int, int] | None = None
    ) -> SharedUsageReport:
        """Who used the shared system providers in the last ``days`` days (UTC): one row per user with at least
        one request, most tokens first. Requests on users' own providers are not part of any number."""
        days = max(1, min(days, MAX_REPORT_DAYS))
        now = self._clock()
        today = _day_start(now)
        start = today - timedelta(days=days - 1)
        sums = (
            func.count().label("requests"),
            _sum(case((LLMUsage.status == "error", 1), else_=0)).label("failed"),
            _sum(_INPUT).label("input"),
            _sum(LLMUsage.output_tokens).label("output"),
        )
        shared = and_(LLMUsage.shared.is_(True), LLMUsage.ts >= start)
        used = (
            select(LLMUsage.user_id, *sums, _sum(_TOKENS).label("total"))
            .where(shared)
            .group_by(LLMUsage.user_id)
            .subquery()
        )
        page = select(User, used).join(used, used.c.user_id == User.id)
        if after is not None:
            tokens, user_id = after
            page = page.where(or_(used.c.total < tokens, and_(used.c.total == tokens, User.id < user_id)))
        async with self._db.read_session() as session:
            everyone = (
                await session.execute(select(func.count(LLMUsage.user_id.distinct()), *sums).where(shared))
            ).one()
            found = (await session.execute(page.order_by(used.c.total.desc(), User.id.desc()).limit(limit + 1))).all()
            by_user = await session.execute(
                select(LLMUsage.user_id, _sum(_TOKENS))
                .where(
                    LLMUsage.shared.is_(True),
                    LLMUsage.ts >= today,
                    LLMUsage.user_id.in_([row.User.id for row in found]),
                )
                .group_by(LLMUsage.user_id)
            )
            tokens_today = {user_id: int(tokens) for user_id, tokens in by_user}
        default_limit = self._settings().llm_default_daily_token_limit
        rows = [
            SharedUsageRow(
                requests=int(row.requests),
                failed_requests=int(row.failed),
                input_tokens=int(row.input),
                output_tokens=int(row.output),
                user_id=row.User.id,
                username=row.User.username,
                display_name=row.User.display_name,
                status=row.User.status,
                tokens_today=tokens_today.get(row.User.id, 0),
                daily_limit=_allowance(row.User.llm_daily_token_limit, default_limit),
                blocked=row.User.llm_daily_token_limit == 0,
            )
            for row in found[:limit]
        ]
        return SharedUsageReport(
            days=days,
            start=start,
            end=now,
            resets_at=today + timedelta(days=1),
            users=int(everyone[0]),
            totals=SharedUsageTotals(
                requests=int(everyone.requests),
                failed_requests=int(everyone.failed),
                input_tokens=int(everyone.input),
                output_tokens=int(everyone.output),
            ),
            rows=rows,
            next_position=(rows[-1].total_tokens, rows[-1].user_id) if len(found) > limit else None,
        )
