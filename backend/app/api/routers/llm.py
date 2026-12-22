"""LLM providers: the caller's own endpoints, the shared system endpoints (administrators), usage.

Every provider route is **session only**: an API token can never create, change, test or list provider
profiles, and no response contains a key. ``GET /llm/usage`` is also readable with a token.
"""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.ai.providers import ProbeOutcome, ProviderCreate, ProviderService, ProviderUpdate, presets
from app.ai.usage import MAX_REPORT_DAYS, UsageMeter
from app.api.deps import (
    AdminUser,
    ClientAddress,
    Context,
    CurrentUser,
    PageParams,
    Pagination,
    get_context,
    id_page,
    rate_limit_user,
    require_admin,
    require_scope,
)
from app.api.schemas.ai import (
    CapabilityProbeOut,
    ConnectionOut,
    ModelsOut,
    PresetOut,
    ProbeIn,
    ProviderIn,
    ProviderOut,
    ProviderPatch,
    QuotaOut,
    SharedUsageOut,
    SharedUsageRowOut,
    SharedUsageTotalsOut,
    SystemProviderIn,
    SystemProviderPatch,
    UsageBucketOut,
    UsageOut,
)
from app.api.state import AppContext
from app.core.errors import AppError, ServiceUnavailable
from app.db.models import User

__all__ = ["Meter", "Providers", "admin_router", "ai_service", "router"]

router = APIRouter(prefix="/llm", tags=["llm"])
admin_router = APIRouter(prefix="/admin/llm", tags=["admin"], dependencies=[Depends(require_admin)])

_USAGE_RANGES = {"1d": 1, "7d": 7, "30d": 30, "90d": 90}


def ai_service(name: str) -> Any:
    """A dependency that yields the AI service ``name`` (503 ``ai_unavailable`` when it is not running)."""

    def dependency(ctx: Annotated[AppContext, Depends(get_context)]) -> Any:
        service = ctx.services.get(name)
        if service is None:
            raise ServiceUnavailable("The AI features are not running.", code="ai_unavailable")
        return service

    return Depends(dependency)


Providers = Annotated[ProviderService, ai_service("llm_providers")]
Meter = Annotated[UsageMeter, ai_service("llm_meter")]


def _create(body: ProviderIn, *, shared: bool = False) -> ProviderCreate:
    return ProviderCreate(
        name=body.name,
        protocol=body.protocol,
        base_url=body.base_url,
        api_key=body.api_key.get_secret_value(),
        default_model=body.default_model,
        training_until=body.training_until,
        params=body.params,
        capabilities=body.capabilities,
        enabled=body.enabled,
        is_default=body.is_default,
        shared=shared,
    )


def _update(body: ProviderPatch, *, shared: bool | None = None) -> ProviderUpdate:
    return ProviderUpdate(
        name=body.name,
        base_url=body.base_url,
        api_key=None if body.api_key is None else body.api_key.get_secret_value(),
        default_model=body.default_model,
        training_until=body.training_until,
        params=body.params,
        capabilities=body.capabilities,
        enabled=body.enabled,
        is_default=body.is_default,
        shared=shared,
    )


def _connection(outcome: ProbeOutcome) -> ConnectionOut:
    return ConnectionOut(
        **outcome.report.to_dict(),
        base_url=outcome.base_url,
        request_url=outcome.request_url,
        models=outcome.models,
    )


# --- the caller's providers -------------------------------------------------------------------------


@router.get("/presets", response_model=list[PresetOut])
async def list_llm_presets(user: CurrentUser) -> list[PresetOut]:
    """Well-known endpoints to prefill the provider form with."""
    return [PresetOut.model_validate(item) for item in presets()]


@router.get("/providers", response_model=list[ProviderOut])
async def list_llm_providers(user: CurrentUser, providers: Providers) -> list[ProviderOut]:
    """The caller's providers, then the shared system providers (their connection details are withheld).
    Keys are never returned: see `has_key` and `api_key_hint`."""
    return [ProviderOut.model_validate(item) for item in await providers.list_for_user(user.id)]


@router.post(
    "/providers",
    response_model=ProviderOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_user("write"))],
)
async def create_llm_provider(
    body: ProviderIn, user: CurrentUser, providers: Providers, ctx: Context, address: ClientAddress
) -> ProviderOut:
    """Store a provider. The base URL is normalized and checked against the egress policy; the key is
    encrypted and bound to this provider and host. The caller's first provider becomes the default."""
    view = await providers.create(user.id, _create(body))
    await ctx.identity.audit("llm_provider.create", user.id, "llm_provider", str(view.id), ip=address)
    return ProviderOut.model_validate(view)


@router.post("/providers/probe", response_model=ConnectionOut, dependencies=[Depends(rate_limit_user("model"))])
async def probe_llm_provider(body: ProbeIn, user: CurrentUser, providers: Providers) -> ConnectionOut:
    """Test a protocol, base URL, key and model before saving them. Always answers 200 for a reachable
    question: `ok` tells whether the endpoint answered, `error_kind` and `hint` say what to fix
    (`egress_blocked` when the address is not allowed). Nothing is stored."""
    outcome = await providers.probe(
        user.id,
        protocol=body.protocol,
        base_url=body.base_url,
        api_key=body.api_key.get_secret_value(),
        model=body.model,
        owner_id=user.id,
        provider_id=body.provider_id,
        list_models=body.list_models,
    )
    return _connection(outcome)


@router.patch("/providers/{provider_id}", response_model=ProviderOut, dependencies=[Depends(rate_limit_user("write"))])
async def update_llm_provider(
    provider_id: int, body: ProviderPatch, user: CurrentUser, providers: Providers, ctx: Context, address: ClientAddress
) -> ProviderOut:
    """Change a provider. Pointing it at another host removes the stored key unless the request
    carries a new one."""
    view = await providers.update(user.id, provider_id, _update(body))
    await ctx.identity.audit("llm_provider.update", user.id, "llm_provider", str(provider_id), ip=address)
    return ProviderOut.model_validate(view)


@router.delete(
    "/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(rate_limit_user("write"))]
)
async def delete_llm_provider(
    provider_id: int, user: CurrentUser, providers: Providers, ctx: Context, address: ClientAddress
) -> Response:
    await providers.delete(user.id, provider_id)
    await ctx.identity.audit("llm_provider.delete", user.id, "llm_provider", str(provider_id), ip=address)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/providers/{provider_id}/test", response_model=ConnectionOut, dependencies=[Depends(rate_limit_user("model"))]
)
async def test_llm_provider(provider_id: int, user: CurrentUser, providers: Providers) -> ConnectionOut:
    """Send one small request through the stored provider and remember the outcome."""
    return _connection(await providers.test(user.id, user.id, provider_id))


@router.get(
    "/providers/{provider_id}/models", response_model=ModelsOut, dependencies=[Depends(rate_limit_user("model"))]
)
async def list_llm_provider_models(provider_id: int, user: CurrentUser, providers: Providers) -> ModelsOut:
    """Model ids the endpoint offers; empty when it cannot list them."""
    return ModelsOut(models=await providers.models(user.id, provider_id))


@router.post(
    "/providers/{provider_id}/capabilities",
    response_model=CapabilityProbeOut,
    dependencies=[Depends(rate_limit_user("model", cost=5.0))],
)
async def probe_llm_provider_capabilities(
    provider_id: int, user: CurrentUser, providers: Providers
) -> CapabilityProbeOut:
    """Probe what the endpoint supports (tools, structured output, usage reporting) with a handful of
    small requests and remember the result."""
    report = await providers.probe_capabilities(user.id, user.id, provider_id)
    document = report.to_dict()
    return CapabilityProbeOut(flags=document["flags"], probes=document["probes"], requests=document["requests"])


@router.get("/usage", response_model=UsageOut)
async def get_llm_usage(
    user: Annotated[User, require_scope("read")],
    meter: Meter,
    range_: Annotated[str, Query(alias="range", pattern="^(1d|7d|30d|90d)$")] = "30d",
) -> UsageOut:
    """The caller's token usage by day, feature and model, and today's allowance on shared providers."""
    report = await meter.report(user.id, days=_USAGE_RANGES[range_])
    return UsageOut(
        days=report.days,
        start=report.start,
        end=report.end,
        totals=report.totals(),
        buckets=[
            UsageBucketOut(**dataclasses.asdict(bucket), total_tokens=bucket.total_tokens) for bucket in report.buckets
        ],
        quota=QuotaOut(
            limit=report.quota.limit,
            used=report.quota.used,
            remaining=report.quota.remaining,
            resets_at=report.quota.resets_at,
        ),
    )


# --- system providers (administrators) ----------------------------------------------------------------


def _usage_position(page: PageParams) -> tuple[int, int] | None:
    match page.position:
        case None:
            return None
        case [int(tokens), int(user_id)] if 0 <= tokens < 2**63 and 0 <= user_id < 2**63:
            return tokens, user_id
        case _:
            raise AppError("The cursor is not valid.", code="invalid_cursor")


@admin_router.get("/usage", response_model=SharedUsageOut)
async def get_shared_llm_usage(
    meter: Meter,
    page: Pagination,
    days: Annotated[int, Query(ge=1, le=MAX_REPORT_DAYS, description="Calendar days (UTC), today included.")] = 30,
) -> SharedUsageOut:
    """Who used the shared system providers: requests and tokens per user, most tokens first, with today's use
    against the daily allowance. Users' own providers and the demo model are not part of any number, and connection
    tests by administrators are not metered."""
    report = await meter.shared_report(days=days, limit=page.limit, after=_usage_position(page))
    rows = id_page([SharedUsageRowOut.model_validate(row) for row in report.rows], report.next_position)
    return SharedUsageOut(
        items=rows.items,
        next_cursor=rows.next_cursor,
        days=report.days,
        start=report.start,
        end=report.end,
        resets_at=report.resets_at,
        users=report.users,
        totals=SharedUsageTotalsOut.model_validate(report.totals),
    )


@admin_router.get("/providers", response_model=list[ProviderOut])
async def list_system_llm_providers(providers: Providers) -> list[ProviderOut]:
    """Every system provider, including disabled ones and the demo provider."""
    return [ProviderOut.model_validate(item) for item in await providers.list_system()]


@admin_router.post("/providers", response_model=ProviderOut, status_code=status.HTTP_201_CREATED)
async def create_system_llm_provider(
    body: SystemProviderIn, admin: AdminUser, providers: Providers, ctx: Context, address: ClientAddress
) -> ProviderOut:
    """Add a system-wide provider. When `shared`, every user can use it within their daily allowance."""
    view = await providers.create(None, _create(body, shared=body.shared))
    await ctx.identity.audit("llm_provider.system_create", admin.id, "llm_provider", str(view.id), ip=address)
    return ProviderOut.model_validate(view)


@admin_router.patch("/providers/{provider_id}", response_model=ProviderOut)
async def update_system_llm_provider(
    provider_id: int,
    body: SystemProviderPatch,
    admin: AdminUser,
    providers: Providers,
    ctx: Context,
    address: ClientAddress,
) -> ProviderOut:
    view = await providers.update(None, provider_id, _update(body, shared=body.shared))
    await ctx.identity.audit("llm_provider.system_update", admin.id, "llm_provider", str(provider_id), ip=address)
    return ProviderOut.model_validate(view)


@admin_router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_system_llm_provider(
    provider_id: int, admin: AdminUser, providers: Providers, ctx: Context, address: ClientAddress
) -> Response:
    await providers.delete(None, provider_id)
    await ctx.identity.audit("llm_provider.system_delete", admin.id, "llm_provider", str(provider_id), ip=address)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@admin_router.post("/providers/{provider_id}/test", response_model=ConnectionOut)
async def test_system_llm_provider(provider_id: int, admin: AdminUser, providers: Providers) -> ConnectionOut:
    return _connection(await providers.test(admin.id, None, provider_id))
