"""Administration: users, invitations, run-time settings, statistics, jobs, the audit trail.

Every route requires an administrator signed in with a cookie session (never an API token).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select

from app.api.deps import (
    AdminUser,
    ClientAddress,
    Context,
    CurrentPrincipal,
    Pagination,
    id_page,
    rate_limit_user,
    require_admin,
)
from app.api.schemas.common import Page
from app.api.schemas.jobs import AdminJobOut, JobStatus
from app.api.schemas.market import MarketSourceOut
from app.api.schemas.system import MarketPricesOut, ModelUsageStats, StatsOut, UserStats
from app.api.state import AppContext
from app.core.clock import utcnow
from app.core.errors import NotFound, ServiceUnavailable
from app.db.models import Account, Invite, Job, LLMUsage, Order, User
from app.identity.runtime_settings import EDITABLE_SETTINGS
from app.identity.schemas import (
    AdminUserOut,
    AdminUserUpdate,
    AuditEntryOut,
    InviteCreate,
    InviteCreated,
    InviteOut,
    InviteUseOut,
    PasswordConfirmation,
    PasswordResetOut,
    RevokedSessions,
    RuntimeSettingsOut,
    RuntimeSettingsUpdate,
    RuntimeSettingsValues,
    invite_state,
)
from app.marketdata.api import MarketData
from app.sim.hidden import hidden_accounts
from app.sim.price_kind import PriceKinds, PriceStatus
from app.sim.service import Simulator

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


# --- statistics -------------------------------------------------------------------------------------


@router.get("/stats", response_model=StatsOut)
async def get_stats(ctx: Context) -> StatsOut:
    """Totals for the administration overview."""
    since = utcnow() - timedelta(hours=24)
    async with ctx.db.read_session() as session:
        user_rows = (
            await session.execute(select(User.status, User.role, func.count()).group_by(User.status, User.role))
        ).all()
        accounts = await session.scalar(
            select(func.count()).select_from(Account).where(Account.id.not_in(hidden_accounts()))
        )
        orders = await session.scalar(
            select(func.count()).select_from(Order).where(Order.account_id.not_in(hidden_accounts()))
        )
        job_rows = (
            await session.execute(select(Job.status, func.count()).group_by(Job.status).order_by(Job.status))
        ).all()
        usage_total = await session.scalar(select(func.count()).select_from(LLMUsage))
        usage_day = (
            await session.execute(
                select(
                    func.count(),
                    func.coalesce(func.sum(LLMUsage.input_tokens), 0),
                    func.coalesce(func.sum(LLMUsage.output_tokens), 0),
                ).where(LLMUsage.ts >= since)
            )
        ).one()
    users = UserStats(
        total=sum(count for _status, _role, count in user_rows),
        active=sum(count for user_status, _role, count in user_rows if user_status == "active"),
        disabled=sum(count for user_status, _role, count in user_rows if user_status == "disabled"),
        admins=sum(count for _status, role, count in user_rows if role == "admin"),
    )
    return StatsOut(
        users=users,
        accounts=int(accounts or 0),
        orders=int(orders or 0),
        jobs={job_status: count for job_status, count in job_rows},
        jobs_running_now=ctx.jobs.running_count(),
        model_usage=ModelUsageStats(
            requests_24h=int(usage_day[0]),
            input_tokens_24h=int(usage_day[1]),
            output_tokens_24h=int(usage_day[2]),
            requests_total=int(usage_total or 0),
        ),
        open_streams=ctx.bus.subscriber_count(),
    )


# --- users ------------------------------------------------------------------------------------------


@router.get("/users", response_model=Page[AdminUserOut])
async def list_users(
    ctx: Context,
    page: Pagination,
    q: Annotated[str, Query(max_length=64, description="Filter by user name or display name.")] = "",
) -> Page[AdminUserOut]:
    rows, next_id = await ctx.identity.list_users(limit=page.limit, before_id=page.before_id, query=q.strip())
    return id_page([AdminUserOut.model_validate(row) for row in rows], next_id)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def update_user(
    user_id: int, body: AdminUserUpdate, principal: CurrentPrincipal, ctx: Context, ip: ClientAddress
) -> AdminUserOut:
    """Change a user's role, status or daily model quota. Giving the administrator role needs `current_password` of
    the acting administrator. Disabling a user ends their sessions and event streams and cancels their jobs, agent
    runs and model requests in progress."""
    admin, proof = principal.user, None
    if body.current_password is not None and body.role == "admin":
        proof = await ctx.identity.confirm_password(
            admin.id, body.current_password, session_id=principal.session_id, ip=ip
        )
    user = await ctx.identity.admin_update_user(admin.id, user_id, body, proof, ip=ip)
    if user.status == "disabled":
        await ctx.end_user_work(user_id)
    return AdminUserOut.model_validate(user)


@router.post("/users/{user_id}/revoke-sessions", response_model=RevokedSessions)
async def revoke_user_sessions(user_id: int, principal: CurrentPrincipal, ctx: Context) -> RevokedSessions:
    """Sign a user out everywhere (the administrator's own current session is kept)."""
    keep = principal.session_id if user_id == principal.user.id else None
    revoked = await ctx.identity.admin_revoke_sessions(principal.user.id, user_id, except_session_id=keep)
    return RevokedSessions(revoked=revoked)


@router.post(
    "/users/{user_id}/reset-password",
    response_model=PasswordResetOut,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def reset_user_password(
    user_id: int, body: PasswordConfirmation, principal: CurrentPrincipal, ctx: Context, ip: ClientAddress
) -> PasswordResetOut:
    """Give a user who forgot the password a temporary one, valid for 72 hours. It is part of this response only
    and has to be changed after signing in. Ends the user's lock, sessions, event streams and API tokens and forgets
    their browsers. `current_password` is the administrator's own."""
    proof = await ctx.identity.confirm_password(
        principal.user.id, body.current_password, session_id=principal.session_id, ip=ip
    )
    return PasswordResetOut.model_validate(await ctx.identity.reset_password(user_id, by=proof, ip=ip))


# --- invitations ------------------------------------------------------------------------------------


def _invite_out(invite: Invite) -> InviteOut:
    return InviteOut(
        id=invite.id,
        note=invite.note,
        max_uses=invite.max_uses,
        uses=invite.uses,
        created_at=invite.created_at,
        expires_at=invite.expires_at,
        revoked_at=invite.revoked_at,
        state=invite_state(
            uses=invite.uses, max_uses=invite.max_uses, expires_at=invite.expires_at, revoked_at=invite.revoked_at
        ),
    )


@router.get("/invites", response_model=Page[InviteOut])
async def list_invites(ctx: Context, page: Pagination) -> Page[InviteOut]:
    rows, next_id = await ctx.identity.list_invites(limit=page.limit, before_id=page.before_id)
    return id_page([_invite_out(row) for row in rows], next_id)


@router.post("/invites", response_model=InviteCreated, status_code=status.HTTP_201_CREATED)
async def create_invite(body: InviteCreate, admin: AdminUser, ctx: Context) -> InviteCreated:
    """Create an invitation code for one or more accounts. The code is part of this response only."""
    invite, code = await ctx.identity.create_invite(admin.id, body.note, body.expires_in_hours, body.max_uses)
    return InviteCreated(**_invite_out(invite).model_dump(), code=code)


@router.get("/invites/{invite_id}/uses", response_model=Page[InviteUseOut])
async def list_invite_uses(invite_id: int, ctx: Context, page: Pagination) -> Page[InviteUseOut]:
    """The accounts made with an invitation, newest first. Accounts deleted since are missing, as are those made
    before the server kept this list; `uses` of the invitation counts them all."""
    rows, next_id = await ctx.identity.list_invite_uses(invite_id, limit=page.limit, before_id=page.before_id)
    items = [
        InviteUseOut(user_id=user.id, username=user.username, display_name=user.display_name, created_at=use.created_at)
        for use, user in rows
    ]
    return id_page(items, next_id)


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(invite_id: int, admin: AdminUser, ctx: Context) -> None:
    await ctx.identity.revoke_invite(admin.id, invite_id)


# --- run-time settings ------------------------------------------------------------------------------


def _settings_out(ctx: AppContext) -> RuntimeSettingsOut:
    effective = ctx.effective_settings
    values = {name: getattr(effective, name) for name in EDITABLE_SETTINGS}
    configured = RuntimeSettingsValues.model_validate(ctx.runtime.base)
    return RuntimeSettingsOut(**values, overridden=ctx.runtime.overridden, configured=configured)


@router.get("/settings", response_model=RuntimeSettingsOut)
async def get_settings(ctx: Context) -> RuntimeSettingsOut:
    return _settings_out(ctx)


@router.patch("/settings", response_model=RuntimeSettingsOut)
async def update_settings(body: RuntimeSettingsUpdate, admin: AdminUser, ctx: Context) -> RuntimeSettingsOut:
    """Override settings at run time, also for later starts. `null`, or the value of the server configuration, ends
    the override."""
    changes = body.model_dump(include=body.model_fields_set)
    if changes:
        await ctx.runtime.update(changes, updated_by=admin.id)
        await ctx.identity.audit("admin.settings_update", admin.id, meta={"changed": sorted(changes)})
    return _settings_out(ctx)


# --- operations -------------------------------------------------------------------------------------


@router.get("/jobs", response_model=Page[AdminJobOut])
async def list_all_jobs(
    ctx: Context,
    page: Pagination,
    status: Annotated[JobStatus | None, Query()] = None,
    kind: Annotated[str | None, Query(max_length=32, description="A part of the kind.")] = None,
    user_id: Annotated[int | None, Query()] = None,
) -> Page[AdminJobOut]:
    """Jobs of all users, newest first."""
    rows, next_id = await ctx.jobs.list_jobs(
        limit=page.limit, before_id=page.before_id, user_id=user_id, status=status, kind=kind
    )
    names = await ctx.identity.usernames(row.user_id for row in rows)
    jobs = [AdminJobOut.model_validate({**row.as_dict(), "username": names.get(row.user_id)}) for row in rows]
    return id_page(jobs, next_id)


@router.get("/audit", response_model=Page[AuditEntryOut])
async def list_audit(
    ctx: Context,
    page: Pagination,
    user_id: Annotated[int | None, Query()] = None,
    action: Annotated[str, Query(max_length=64, description="A part of the action's name.")] = "",
) -> Page[AuditEntryOut]:
    """The audit trail, newest first."""
    rows, next_id = await ctx.identity.list_audit(
        limit=page.limit, before_id=page.before_id, user_id=user_id, action=action
    )
    targets = {row.id: int(row.target_id) for row in rows if row.target_type == "user"}
    names = await ctx.identity.usernames([*(row.user_id for row in rows), *targets.values()])
    entries = []
    for row in rows:
        people = {"username": names.get(row.user_id), "target_name": names.get(targets.get(row.id))}
        entries.append(AuditEntryOut.model_validate({**row.as_dict(), **people}))
    return id_page(entries, next_id)


# --- market data sources ----------------------------------------------------------------------------


def _market_data(ctx: AppContext) -> MarketData:
    market_data = ctx.market_data
    if market_data is None:
        raise ServiceUnavailable("Market data is not available.", code="market_data_unavailable")
    facade: MarketData = market_data
    return facade


@router.get("/market/providers", response_model=list[MarketSourceOut])
async def list_market_sources(ctx: Context) -> list[MarketSourceOut]:
    """Health of every market data source, in the order they are asked; disabled ones last."""
    return [MarketSourceOut.model_validate(row) for row in await _market_data(ctx).status()]


@router.post("/market/providers/{name}/reset", response_model=MarketSourceOut)
async def reset_market_source(name: str, admin: AdminUser, ctx: Context, ip: ClientAddress) -> MarketSourceOut:
    """End a source's cool-down: its circuit breakers are closed and it is asked again at once."""
    market_data = _market_data(ctx)
    market_data.reset_provider(name)
    await ctx.identity.audit("admin.market_provider_reset", admin.id, "market_provider", name, ip=ip)
    for row in await market_data.status():
        if row.name == name:
            return MarketSourceOut.model_validate(row)
    raise NotFound("There is no market data source with this name.", code="unknown_provider")


def _price_kinds(ctx: AppContext) -> PriceKinds:
    simulator = ctx.simulator
    if not isinstance(simulator, Simulator) or simulator.price_kinds is None:
        raise ServiceUnavailable("Market data is not available.", code="market_data_unavailable")
    return simulator.price_kinds


def _prices_out(status: PriceStatus) -> MarketPricesOut:
    return MarketPricesOut(
        data_mode=status.mode,
        configured_mode=status.configured,
        reason=status.reason,
        sources_answering=status.answering,
        real_prices_available=status.real_prices_available,
        accounts_real=status.in_use.real,
        accounts_generated=status.in_use.generated,
        accounts_standing_still=status.standing_still,
    )


@router.get("/market/prices", response_model=MarketPricesOut)
async def get_market_prices(ctx: Context) -> MarketPricesOut:
    """Whether the installation runs on real or generated prices, and what a change would mean."""
    return _prices_out(await _price_kinds(ctx).status())


@router.post("/market/real-prices", response_model=MarketPricesOut)
async def use_real_prices(admin: AdminUser, ctx: Context, ip: ClientAddress) -> MarketPricesOut:
    """Change from generated to real prices without a restart, for good. Accounts that trade at generated prices of
    real symbols stand still from then on. Mode `auto` only (409 `market_mode_configured`), and only while the
    sources answer (409 `real_prices_unavailable`)."""
    status = await _price_kinds(ctx).use_real_prices()
    await ctx.identity.audit("admin.real_prices_chosen", admin.id, "market", "prices", ip=ip)
    return _prices_out(status)
