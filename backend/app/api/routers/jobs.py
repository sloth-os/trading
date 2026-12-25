"""The caller's background jobs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import Context, Pagination, id_page, principal_with_scope, require_scope
from app.api.schemas.common import Page
from app.api.schemas.jobs import JobOut, JobStatus
from app.core.errors import Forbidden
from app.db.models import User
from app.identity.service import Principal

router = APIRouter(prefix="/jobs", tags=["jobs"])

_JOB_WRITE_SCOPES = frozenset({"quant", "ai"})


@router.get("", response_model=Page[JobOut])
async def list_jobs(
    user: Annotated[User, require_scope("read")],
    ctx: Context,
    page: Pagination,
    status: Annotated[JobStatus | None, Query()] = None,
    kind: Annotated[str | None, Query(max_length=32, description="A part of the kind.")] = None,
) -> Page[JobOut]:
    """The caller's jobs, newest first."""
    rows, next_id = await ctx.jobs.list_jobs(
        limit=page.limit, before_id=page.before_id, user_id=user.id, status=status, kind=kind
    )
    return id_page([JobOut.model_validate(row) for row in rows], next_id)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: int, user: Annotated[User, require_scope("read")], ctx: Context) -> JobOut:
    return JobOut.model_validate(await ctx.jobs.get(job_id, user.id))


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: int, principal: Annotated[Principal, principal_with_scope("read")], ctx: Context
) -> JobOut:
    """Ask a queued or running job to stop. Finished jobs are returned unchanged.

    An API token needs one of the scopes that can start jobs (`quant` or `ai`).
    """
    if principal.method == "token" and not principal.scopes & _JOB_WRITE_SCOPES:
        raise Forbidden(
            "The API token lacks a scope that may cancel jobs (quant or ai).",
            code="insufficient_scope",
            details={"required": sorted(_JOB_WRITE_SCOPES)},
        )
    return JobOut.model_validate(await ctx.jobs.cancel(job_id, principal.user.id))
