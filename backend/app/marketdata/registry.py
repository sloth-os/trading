"""Builds the provider list and the market data service for the application.

Source adapters live in ``app.marketdata.providers.<name>`` and expose
``create(settings, fetcher) -> MarketDataProvider | None`` (``None`` = not configured, for example a
keyed vendor without a key). They are imported lazily, so a deployment without one of them still
starts: the adapter is reported as unavailable on the status page instead.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Final, cast

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.events import EventBus
from app.db.session import Database
from app.marketdata.http import HttpFetcher
from app.marketdata.pacing import Pacer
from app.marketdata.providers.base import Fetcher, MarketDataProvider
from app.marketdata.service import MarketDataService
from app.marketdata.synthetic import SyntheticProvider

logger = logging.getLogger(__name__)

#: Real sources in chain order; the synthetic generator always comes last.
DEFAULT_PROVIDER_ORDER: Final = ("nasdaq", "tencent", "coinbase", "treasury")
SYNTHETIC_PROVIDER: Final = "synthetic"


def _load(name: str, settings: Settings, fetcher: Fetcher) -> tuple[MarketDataProvider | None, str]:
    """The adapter ``name`` or the reason it is unavailable."""
    module_name = f"app.marketdata.providers.{name}"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        logger.warning("market data adapter %s is not available (missing module %s)", name, exc.name)
        return None, "adapter not installed"
    except Exception:
        logger.exception("market data adapter %s could not be imported", name)
        return None, "adapter failed to load"
    create = getattr(module, "create", None)
    if not callable(create):
        logger.warning("market data adapter %s has no create() function", name)
        return None, "adapter has no create() function"
    try:
        provider = create(settings, fetcher)
    except Exception:
        logger.exception("market data adapter %s could not be created", name)
        return None, "adapter failed to initialize"
    if provider is None:
        return None, "not configured"
    return provider, ""


def build_providers_with_report(
    settings: Settings, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow
) -> tuple[list[MarketDataProvider], dict[str, str]]:
    """The enabled providers in chain order and, for every provider that was left out, the reason."""
    disabled = {name.strip().lower() for name in settings.market_providers_disabled}
    providers: list[MarketDataProvider] = []
    unavailable: dict[str, str] = {}
    for name in DEFAULT_PROVIDER_ORDER:
        if name in disabled:
            unavailable[name] = "disabled by configuration"
            continue
        provider, reason = _load(name, settings, fetcher)
        if provider is None:
            unavailable[name] = reason
        else:
            providers.append(provider)
    if SYNTHETIC_PROVIDER in disabled:
        unavailable[SYNTHETIC_PROVIDER] = "disabled by configuration"
    else:
        # BaseProvider declares its attributes as class variables, the protocol as instance variables;
        # the type checker does not accept one for the other although the adapter satisfies the protocol.
        providers.append(cast(MarketDataProvider, SyntheticProvider(settings.synthetic_seed, clock)))
    return providers, unavailable


def build_providers(
    settings: Settings, fetcher: Fetcher, *, clock: Callable[[], datetime] = utcnow
) -> list[MarketDataProvider]:
    """Providers in the default order (:data:`DEFAULT_PROVIDER_ORDER`, then synthetic), without those
    switched off by ``SQ_MARKET_PROVIDERS_DISABLED``, missing or not configured."""
    return build_providers_with_report(settings, fetcher, clock=clock)[0]


def build_market_data(settings: Settings, db: Database, event_bus: EventBus | None = None) -> MarketDataService:
    """The service for the application lifespan: call ``await service.start()`` on start-up and
    ``await service.stop()`` on shutdown (which also closes the HTTP connection pool)."""
    pacer = Pacer()
    fetcher = HttpFetcher(settings, pacer)
    providers, unavailable = build_providers_with_report(settings, fetcher)
    return MarketDataService(
        settings, db, providers, event_bus=event_bus, pacer=pacer, fetcher=fetcher, unavailable=unavailable
    )
