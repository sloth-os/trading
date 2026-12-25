"""Liveness and product metadata (no authentication)."""

from __future__ import annotations

from importlib import metadata

from fastapi import APIRouter

from app.api.deps import Context
from app.api.schemas.system import HealthOut, MetaOut
from app.core.clock import utcnow
from app.core.errors import ServiceUnavailable
from app.identity.schemas import TOKEN_SCOPES

router = APIRouter(tags=["meta"])

#: The health check of the container waits for four seconds.
_HEALTH_SECONDS = 3.0

DISCLAIMERS: tuple[str, ...] = (
    "All trading on this platform uses simulated money. No real orders are sent to any market.",
    "Nothing shown here is investment advice. Simulated and historical results do not predict future returns.",
    "AI-generated analysis can be wrong, incomplete or out of date. Verify it before relying on it.",
    "Market data may be delayed, incomplete or synthetic, and is provided without warranty.",
)


def product_version() -> str:
    try:
        return metadata.version("slothquant")
    except metadata.PackageNotFoundError:
        return "0.0.0"


@router.get("/health", response_model=HealthOut)
async def get_health(ctx: Context) -> HealthOut:
    """Liveness plus a database round trip. The data sources are named, but do not decide."""
    if not await ctx.db.answers(_HEALTH_SECONDS):
        raise ServiceUnavailable("The database is not reachable.", code="database_unavailable")
    return HealthOut(
        status="ok", database="ok", market_data=ctx.data_mode, sources_answering=ctx.sources_answering, time=utcnow()
    )


@router.get("/meta", response_model=MetaOut)
async def get_meta(ctx: Context) -> MetaOut:
    """What the client needs before sign-in: product, registration mode, feature flags, disclaimers."""
    settings = ctx.effective_settings
    features = {
        "demo_llm": settings.demo_llm_enabled,
        "api_docs": settings.docs_served,
        **ctx.features,
    }
    return MetaOut(
        name=settings.app_name,
        version=product_version(),
        registration_mode=settings.registration_mode,
        data_mode=ctx.data_mode,
        sources_answering=ctx.sources_answering,
        features=features,
        token_scopes=list(TOKEN_SCOPES),
        password_min_length=settings.password_min_length,
        default_starting_cash=settings.default_starting_cash,
        disclaimers=list(DISCLAIMERS),
    )
