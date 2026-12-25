"""Response models of the job routes."""

from __future__ import annotations

from typing import Any, Literal

from app.api.schemas.common import ApiModel, UtcDateTime

JobStatus = Literal["queued", "running", "done", "failed", "canceled"]


class JobOut(ApiModel):
    id: int
    kind: str
    status: JobStatus
    #: Completed fraction in ``[0, 1]``.
    progress: float
    message: str
    #: The resource the job works for, for example ``backtest`` / 17.
    ref_type: str
    ref_id: int | None
    result: dict[str, Any]
    error: str
    cancel_requested: bool
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None


class AdminJobOut(JobOut):
    user_id: int | None
    username: str | None
    attempts: int
