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

from sqlalchemy import func, select

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AccountDisabled, RateLimited
from app.db.models import LLMUsage, User
from app.db.session import Database
from app.llm.types import Usage

__all__ = [
    "FEATURES",
    "QuotaStatus",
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
    """The caller's daily allowance on shared system providers (``limit`` 0 = unlimited)."""

    limit: int
    used: int
    resets_at: datetime

    @property
    def remaining(self) -> int | None:
        return None if self.limit <= 0 else max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.limit > 0 and self.used >= self.limit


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


def _day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


_TOKENS = LLMUsage.input_tokens + LLMUsage.output_tokens + LLMUsage.cache_read_tokens + LLMUsage.cache_write_tokens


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

    async def quota(self, user_id: int) -> QuotaStatus:
        """Tokens used today (UTC) on shared system providers against the user's allowance."""
        now = self._clock()
        start = _day_start(now)
        async with self._db.read_session() as session:
            personal = await session.scalar(select(User.llm_daily_token_limit).where(User.id == user_id))
            used = await session.scalar(
                select(func.coalesce(func.sum(_TOKENS), 0)).where(
                    LLMUsage.user_id == user_id, LLMUsage.shared.is_(True), LLMUsage.ts >= start
                )
            )
        limit = personal if personal is not None else self._settings().llm_default_daily_token_limit
        return QuotaStatus(limit=max(0, int(limit)), used=int(used or 0), resets_at=start + timedelta(days=1))

    async def check_quota(self, user_id: int) -> QuotaStatus:
        """Raise 429 ``llm_quota_exceeded`` when today's allowance on shared providers is used up."""
        status = await self.quota(user_id)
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
        """Write ledger rows (one short transaction; call it after the model answered, never during). The rows of
        a user who was deleted meanwhile are dropped, like the user's earlier ones."""
        if not records:
            return
        now = self._clock()
        async with self._db.write_session() as session:
            users = set(await session.scalars(select(User.id).where(User.id.in_({item.user_id for item in records}))))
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
                        input_tokens=item.usage.input_tokens,
                        output_tokens=item.usage.output_tokens,
                        cache_read_tokens=item.usage.cache_read_tokens,
                        cache_write_tokens=item.usage.cache_write_tokens,
                        duration_ms=item.duration_ms,
                        status=item.status,
                        error_code=item.error_code[:64],
                    )
                )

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
