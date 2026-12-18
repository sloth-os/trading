"""The LLM client factory: one guarded HTTP client for the process, one cheap client per call.

``LLMFactory`` is created at application start-up (:func:`register`) and stored on the application
context as ``ctx.llm_factory``. It owns the shared :class:`httpx2.AsyncClient` behind the egress guard;
SDK client objects are built per call with that call's key and base URL and are never closed (closing
one would close the shared HTTP client).
"""

from __future__ import annotations

import importlib
import logging
import os
from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Any

import httpx2

from app.core.config import Settings
from app.llm.anthropic_messages import AnthropicMessagesClient
from app.llm.guard import EgressPolicy, Resolver, build_guarded_client
from app.llm.openai_chat import OpenAIChatClient
from app.llm.retry import INTERACTIVE, RetryPolicy
from app.llm.types import (
    PROTOCOL_ANTHROPIC,
    PROTOCOL_DEMO,
    PROTOCOL_OPENAI,
    EndpointConfig,
    LLMClient,
    LLMError,
    LLMErrorKind,
)
from app.llm.urls import normalize_base_url

if TYPE_CHECKING:
    from app.api.registry import Registry
    from app.api.state import AppContext

__all__ = ["SDK_ENVIRONMENT_PREFIXES", "LLMFactory", "register", "scrub_sdk_environment"]

log = logging.getLogger(__name__)

#: Both SDKs read configuration from variables with these prefixes (custom headers, organization and
#: project ids, base URLs, keys, profiles) even when key and base URL are passed explicitly.
SDK_ENVIRONMENT_PREFIXES = ("OPENAI_", "ANTHROPIC_")

_DEMO_MODULE = "app.llm.demo"
_SERVICE_NAME = "llm"


def scrub_sdk_environment(environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Remove every ``OPENAI_*`` / ``ANTHROPIC_*`` variable from the process environment.

    Operator-side SDK settings must never travel to hosts that users choose. Returns the removed
    names (never their values).
    """
    target = os.environ if environ is None else environ
    removed = sorted(name for name in target if name.upper().startswith(SDK_ENVIRONMENT_PREFIXES))
    for name in removed:
        del target[name]
    if removed:
        log.info("removed %d SDK configuration variable(s) from the process environment", len(removed))
    return removed


class LLMFactory:
    """Builds :class:`~app.llm.types.LLMClient` objects for endpoint configurations.

    Constructing the factory scrubs the SDK environment variables of the process, so no SDK client can
    ever be built with ambient configuration.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        """``transport`` and ``resolver`` are test seams: a mock transport behind the guard and an
        injected name resolver."""
        scrub_sdk_environment()
        self._settings = settings
        self.policy = EgressPolicy.from_settings(settings)
        self._http = build_guarded_client(
            self.policy,
            resolver=resolver,
            proxy=settings.outbound_proxy.strip(),
            ca_bundle=settings.ca_bundle,
            transport=transport,
        )

    @property
    def http_client(self) -> httpx2.AsyncClient:
        """The shared guarded client; the only HTTP client the LLM layer may use."""
        return self._http

    def normalize_base_url(self, protocol: str, url: str) -> str:
        """:func:`app.llm.urls.normalize_base_url` under this deployment's egress policy."""
        return normalize_base_url(protocol, url, allow_http=self.policy.http_allowed)

    def client_for(
        self,
        endpoint: EndpointConfig,
        *,
        retry_policy: RetryPolicy = INTERACTIVE,
        deadline_seconds: float | None = None,
    ) -> LLMClient:
        """A client bound to ``endpoint``. Cheap: build one per call and drop it afterwards.

        ``retry_policy``: :data:`app.llm.retry.INTERACTIVE` (default) or :data:`app.llm.retry.BACKGROUND`.
        ``deadline_seconds`` defaults to ``settings.llm_request_timeout_seconds``; the endpoint's own
        ``params["timeout_s"]`` can only shorten it.
        """
        deadline = deadline_seconds if deadline_seconds is not None else self._settings.llm_request_timeout_seconds
        if endpoint.protocol == PROTOCOL_OPENAI:
            return OpenAIChatClient(endpoint, self._http, deadline_seconds=deadline, retry_policy=retry_policy)
        if endpoint.protocol == PROTOCOL_ANTHROPIC:
            return AnthropicMessagesClient(endpoint, self._http, deadline_seconds=deadline, retry_policy=retry_policy)
        if endpoint.protocol == PROTOCOL_DEMO:
            return self._demo_client(endpoint)
        raise LLMError(LLMErrorKind.CONFIG, f"Unknown provider protocol {endpoint.protocol!r}.")

    def _demo_client(self, endpoint: EndpointConfig) -> LLMClient:
        """The built-in demo provider (``app.llm.demo``: ``create_client(endpoint)`` or ``DemoClient``)."""
        if not self._settings.demo_llm_enabled:
            raise LLMError(LLMErrorKind.CONFIG, "The demo provider is disabled on this server.")
        try:
            module = importlib.import_module(_DEMO_MODULE)
        except ModuleNotFoundError as exc:
            if exc.name != _DEMO_MODULE:
                raise
            raise LLMError(LLMErrorKind.CONFIG, "The demo provider is not available on this server.") from exc
        build: Any = getattr(module, "create_client", None) or getattr(module, "DemoClient", None)
        if build is None:
            raise LLMError(LLMErrorKind.CONFIG, "The demo provider is not available on this server.")
        client: LLMClient = build(endpoint)
        return client

    async def aclose(self) -> None:
        """Close the shared HTTP client (application shutdown)."""
        await self._http.aclose()


def register(registry: Registry) -> None:
    """Create the factory at start-up, expose it as ``ctx.llm_factory`` and close it at shutdown."""

    async def start(ctx: AppContext) -> None:
        factory = LLMFactory(ctx.settings)
        ctx.services[_SERVICE_NAME] = factory
        ctx.llm_factory = factory

    async def stop(ctx: AppContext) -> None:
        factory = ctx.services.pop(_SERVICE_NAME, None)
        if isinstance(factory, LLMFactory):
            await factory.aclose()

    registry.add_service(_SERVICE_NAME, start, stop)
