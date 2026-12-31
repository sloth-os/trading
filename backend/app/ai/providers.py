"""LLM provider profiles: storage, key protection, resolution order and endpoint checks.

A provider row is ``protocol + base URL + encrypted key + default model``. Rows with ``user_id`` set
belong to one user; rows without belong to the installation (managed by administrators) and, when
``shared``, can be *used* but never *read* by every user. The built-in demo provider is a system row with
protocol ``demo``.

Keys are sealed with the application's :class:`~app.core.security.SecretBox` together with their binding
(owner, provider row, host and port). The binding is checked when a key is opened, so a ciphertext copied
to another row, or a row re-pointed at another host, yields nothing. Keys leave this module only inside an
:class:`~app.llm.types.EndpointConfig` handed to the wire layer for the duration of one call.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Final

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.errors import llm_app_error
from app.ai.training import parse_month
from app.ai.usage import UsageMeter, UsageRecord
from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.security import SecretBox, key_hint
from app.db.models import LLMProvider
from app.db.session import Database
from app.llm import capabilities as caps
from app.llm.conntest import ConnectionReport, ProbeReport, check_connection, hint_for, probe_capabilities
from app.llm.types import (
    PROTOCOL_ANTHROPIC,
    PROTOCOL_DEMO,
    PROTOCOL_OPENAI,
    EndpointConfig,
    LLMClient,
    LLMError,
    Usage,
)
from app.llm.urls import PRESETS, BaseUrlError, effective_request_url, host_port_of

__all__ = [
    "DEMO_PROVIDER_NAME",
    "MAX_PROVIDERS_PER_USER",
    "KeyBindingError",
    "PresetView",
    "ProbeOutcome",
    "ProviderCreate",
    "ProviderService",
    "ProviderUpdate",
    "ProviderView",
    "ResolvedProvider",
    "open_key",
    "presets",
    "seal_key",
]

log = logging.getLogger(__name__)

DEMO_PROVIDER_NAME: Final = "Demo model (not an LLM)"
DEMO_MODEL: Final = "demo"
MAX_PROVIDERS_PER_USER: Final = 20
MAX_MODELS_STORED: Final = 500
_USER_PROTOCOLS: Final = (PROTOCOL_OPENAI, PROTOCOL_ANTHROPIC)
_EFFORTS: Final = ("low", "medium", "high")
_BINDING_VERSION: Final = 1
_MAX_BASE_URL: Final = 500


# --------------------------------------------------------------------------------------------------
# Key sealing
# --------------------------------------------------------------------------------------------------


class KeyBindingError(ValueError):
    """A stored key cannot be used: wrong master key, damaged, or bound to another row or host."""


def _binding_host(base_url: str) -> str:
    host, port = host_port_of(base_url)
    return f"{host}:{port}"


def seal_key(box: SecretBox, api_key: str, *, user_id: int | None, provider_id: int, base_url: str) -> str:
    """Encrypt ``api_key`` together with its binding to owner, provider row and host."""
    payload = {
        "v": _BINDING_VERSION,
        "u": user_id or 0,
        "p": provider_id,
        "h": _binding_host(base_url),
        "k": api_key,
    }
    return box.encrypt(json.dumps(payload, separators=(",", ":")))


def open_key(box: SecretBox, ciphertext: str, *, user_id: int | None, provider_id: int, base_url: str) -> str:
    """Decrypt a sealed key and verify its binding. Raises :class:`KeyBindingError`; the message never
    contains key material."""
    try:
        payload = json.loads(box.decrypt(ciphertext))
    except ValueError as exc:
        raise KeyBindingError("the stored key cannot be decrypted") from exc
    if not isinstance(payload, dict) or payload.get("v") != _BINDING_VERSION:
        raise KeyBindingError("the stored key has an unknown format")
    expected = {"u": user_id or 0, "p": provider_id, "h": _binding_host(base_url)}
    if any(payload.get(name) != value for name, value in expected.items()):
        raise KeyBindingError("the stored key belongs to another provider or host")
    key = payload.get("k")
    if not isinstance(key, str):
        raise KeyBindingError("the stored key has an unknown format")
    return key


# --------------------------------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PresetView:
    id: str
    name: str
    protocol: str
    base_url: str
    #: The endpoint is a private address that only works when the operator allowlisted it.
    needs_allowlist: bool
    #: The URL contains a placeholder to replace.
    template: bool
    #: What a key of this vendor usually looks like (a hint for the form, never a real key).
    key_hint: str


_KEY_HINTS: Final[Mapping[str, str]] = {
    "openai": "sk-…",
    "anthropic": "sk-ant-…",
    "openrouter": "sk-or-…",
    "groq": "gsk_…",
    "xai": "xai-…",
    "ollama": "no key needed",
    "lmstudio": "no key needed",
}


def presets() -> list[PresetView]:
    """Well-known endpoints, one entry per protocol they speak."""
    out: list[PresetView] = []
    for preset in PRESETS:
        for protocol in _USER_PROTOCOLS:
            base_url = preset.base_url(protocol)
            if base_url:
                out.append(
                    PresetView(
                        id=preset.id,
                        name=preset.name,
                        protocol=protocol,
                        base_url=base_url,
                        needs_allowlist=preset.operator_allowlisted,
                        template=preset.template,
                        key_hint=_KEY_HINTS.get(preset.id, ""),
                    )
                )
    return out


@dataclass(frozen=True, slots=True)
class ProviderCreate:
    name: str
    protocol: str
    base_url: str = ""
    api_key: str = ""
    default_model: str = ""
    #: Month (``YYYY-MM``) up to which the default model was trained; empty when it is not known.
    training_until: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)
    #: User overrides of capability flags (``app.llm.capabilities``).
    capabilities: Mapping[str, Any] = field(default_factory=dict)
    enabled: bool = True
    is_default: bool = False
    #: System providers only: usable by every user.
    shared: bool = False

    def __repr__(self) -> str:
        return f"ProviderCreate(name={self.name!r}, protocol={self.protocol!r}, base_url={self.base_url!r})"


def _user_flags_only(kept: Mapping[str, Any]) -> dict[str, Any]:
    """The rest was found out about the models of another address."""
    return caps.with_user_flags(None, caps.unpack_layers(kept)["user"])


def _endpoint_key(row: LLMProvider, model: str) -> str:
    """Identifies who wrote a model turn, so that provider-native payloads go back only there: the row, the
    model and the address, because a row can be pointed at another host."""
    address = hashlib.sha256(f"{row.protocol} {row.base_url}".encode()).hexdigest()[:12]
    return f"p{row.id}:{model}@{address}"


@dataclass(frozen=True, slots=True)
class ProviderUpdate:
    """Changes to a provider; ``None`` leaves a field as it is. ``api_key=""`` removes the stored key and
    ``training_until=""`` the date, which another default model removes as well."""

    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    default_model: str | None = None
    training_until: str | None = None
    params: Mapping[str, Any] | None = None
    capabilities: Mapping[str, Any] | None = None
    enabled: bool | None = None
    is_default: bool | None = None
    shared: bool | None = None

    def __repr__(self) -> str:
        return f"ProviderUpdate(name={self.name!r}, base_url={self.base_url!r})"


@dataclass(frozen=True, slots=True)
class ProviderView:
    """A provider as API responses show it. There is no key in here, only ``has_key`` and a hint."""

    id: int
    name: str
    protocol: str
    base_url: str
    request_url: str
    default_model: str
    #: Month (``YYYY-MM``) up to which the default model was trained, as far as somebody entered it.
    training_until: str | None
    models: list[str]
    params: dict[str, Any]
    #: The user's capability overrides.
    capabilities: dict[str, Any]
    #: The flags in effect (presets, probed, learned and user layers merged).
    effective_capabilities: dict[str, Any]
    enabled: bool
    is_default: bool
    shared: bool
    #: Managed by the installation's administrators.
    system: bool
    demo: bool
    #: False for a system provider seen by an ordinary user: connection details are withheld.
    editable: bool
    has_key: bool
    api_key_hint: str
    last_test_at: datetime | None
    last_test_ok: bool | None
    last_error: str
    created_at: datetime | None
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class ResolvedProvider:
    """The endpoint a call will use. ``endpoint`` holds the decrypted key: keep it for one call only."""

    endpoint: EndpointConfig
    provider_id: int | None
    name: str
    protocol: str
    model: str
    #: A shared system provider: metered against the caller's daily allowance.
    metered: bool
    system: bool
    demo: bool
    #: Month up to which ``model`` was trained (entered for the default model of the provider only).
    training_until: str | None = None

    def describe(self) -> dict[str, Any]:
        """What a client may know about the endpoint that serves it."""
        return {"id": self.provider_id, "name": self.name, "protocol": self.protocol, "demo": self.demo}

    def require(self, expected_id: int | None) -> None:
        """409 ``provider_changed`` when the user was told that another provider answers (``None``: of none)."""
        if expected_id not in (None, self.provider_id):
            raise Conflict(
                f"By now {self.name} would answer, not the model provider named before. Nothing was sent.",
                code="provider_changed",
                details={"provider": self.describe()},
            )


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    """Result of a connection test, with the URL as it would be stored."""

    report: ConnectionReport
    base_url: str
    request_url: str
    models: list[str] = field(default_factory=list)


def _validation(field_name: str, message: str, code: str = "invalid_provider") -> ValidationFailed:
    return ValidationFailed(
        message, code=code, details={"fields": [{"field": field_name, "message": message, "type": "value_error"}]}
    )


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > 64:
        raise _validation("name", "The name must have 1 to 64 characters.")
    return cleaned


def _clean_model(model: str) -> str:
    cleaned = model.strip()
    if len(cleaned) > 128 or any(char.isspace() or ord(char) < 0x20 for char in cleaned):
        raise _validation("default_model", "The model id must be at most 128 characters without spaces.")
    return cleaned


def _clean_training_month(text: str, today: date) -> str | None:
    cleaned = text.strip()
    if not cleaned:
        return None
    month = parse_month(cleaned)
    if month is None or month > (today.year, today.month):
        raise _validation("training_until", "Enter a month as YYYY-MM that has begun, or leave the field empty.")
    return cleaned


def _clean_key(api_key: str) -> str:
    cleaned = api_key.strip()
    if len(cleaned) > 4096 or any(ord(char) < 0x20 or ord(char) == 0x7F for char in cleaned):
        raise _validation("api_key", "The API key contains characters that cannot be part of a key.")
    return cleaned


def _clean_params(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Per-provider request defaults: ``max_output_tokens``, ``effort``, ``temperature``, ``timeout_s``."""
    out: dict[str, Any] = {}
    for name, value in raw.items():
        if value is None:
            continue
        if name == "max_output_tokens":
            if isinstance(value, bool) or not isinstance(value, int) or not 16 <= value <= 200_000:
                raise _validation("params.max_output_tokens", "The output limit must be between 16 and 200000 tokens.")
        elif name == "effort":
            if value not in _EFFORTS:
                raise _validation("params.effort", "Effort must be low, medium or high.")
        elif name == "temperature":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 2:
                raise _validation("params.temperature", "Temperature must be between 0 and 2.")
            value = float(value)
        elif name == "timeout_s":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 5 <= value <= 900:
                raise _validation("params.timeout_s", "The timeout must be between 5 and 900 seconds.")
            value = float(value)
        else:
            raise _validation(f"params.{name}", f"Unknown provider parameter {name!r}.")
        out[name] = value
    return out


def _clean_user_flags(raw: Mapping[str, Any]) -> dict[str, Any]:
    try:
        packed: dict[str, Any] = caps.pack_layers(user=caps.validate_flags(raw)).get("user", {})
    except ValueError as exc:
        raise _validation("capabilities", str(exc)) from None
    return packed


# --------------------------------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------------------------------


class ProviderService:
    """Provider rows of users (``owner_id`` = the user) and of the installation (``owner_id=None``).

    ``factory`` returns the application's :class:`~app.llm.factory.LLMFactory` (or a stand-in with
    ``client_for`` and ``normalize_base_url``).
    """

    def __init__(
        self,
        db: Database,
        secret_box: SecretBox,
        factory: Callable[[], Any],
        settings_provider: Callable[[], Settings],
        meter: UsageMeter,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._db = db
        self._box = secret_box
        self._factory = factory
        self._settings = settings_provider
        self._meter = meter
        self._clock = clock

    # ------------------------------------------------------------------ views

    def _view(self, row: LLMProvider, *, redact: bool = False) -> ProviderView:
        demo = row.protocol == PROTOCOL_DEMO
        layers = caps.unpack_layers(row.capabilities)
        effective = caps.resolve_capabilities(
            row.protocol, row.base_url, row.default_model, caps.flags_for(row.capabilities, row.default_model)
        )
        return ProviderView(
            id=row.id,
            name=row.name,
            protocol=row.protocol,
            base_url="" if redact else row.base_url,
            request_url="" if redact else effective_request_url(row.protocol, row.base_url),
            default_model=row.default_model,
            training_until=row.training_until,
            models=[] if redact else [str(item) for item in row.models],
            params={} if redact else dict(row.params),
            capabilities={} if redact else caps.pack_layers(user=layers["user"]).get("user", {}),
            effective_capabilities={} if redact else effective.to_dict(),
            enabled=row.enabled,
            is_default=row.is_default,
            shared=row.shared,
            system=row.user_id is None,
            demo=demo,
            editable=not redact and not demo,
            has_key=bool(row.api_key_enc),
            api_key_hint="" if redact else row.api_key_hint,
            last_test_at=None if redact else row.last_test_at,
            last_test_ok=None if redact else row.last_test_ok,
            last_error="" if redact else row.last_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _owned(owner_id: int | None) -> Any:
        return LLMProvider.user_id.is_(None) if owner_id is None else LLMProvider.user_id == owner_id

    async def _load(self, session: AsyncSession, owner_id: int | None, provider_id: int) -> LLMProvider:
        row = await session.scalar(select(LLMProvider).where(LLMProvider.id == provider_id, self._owned(owner_id)))
        if row is None:
            raise NotFound("This provider does not exist.", code="provider_not_found")
        return row

    async def list_for_user(self, user_id: int) -> list[ProviderView]:
        """The user's own providers, then the shared system providers (connection details withheld)."""
        demo_on = self._settings().demo_llm_enabled
        async with self._db.read_session() as session:
            rows = (
                await session.scalars(
                    select(LLMProvider)
                    .where(
                        or_(
                            LLMProvider.user_id == user_id,
                            LLMProvider.user_id.is_(None)
                            & LLMProvider.shared.is_(True)
                            & LLMProvider.enabled.is_(True),
                        )
                    )
                    .order_by(LLMProvider.user_id.is_(None), LLMProvider.is_default.desc(), LLMProvider.id)
                )
            ).all()
        return [self._view(row, redact=row.user_id is None) for row in rows if row.protocol != PROTOCOL_DEMO or demo_on]

    async def list_system(self) -> list[ProviderView]:
        """Every system provider, for administrators."""
        async with self._db.read_session() as session:
            rows = (
                await session.scalars(select(LLMProvider).where(LLMProvider.user_id.is_(None)).order_by(LLMProvider.id))
            ).all()
        return [self._view(row) for row in rows]

    async def get(self, owner_id: int | None, provider_id: int) -> ProviderView:
        async with self._db.read_session() as session:
            return self._view(await self._load(session, owner_id, provider_id))

    # ------------------------------------------------------------------ writes

    def _normalize(self, protocol: str, base_url: str) -> str:
        try:
            normalized: str = self._factory().normalize_base_url(protocol, base_url)
            if len(normalized) > _MAX_BASE_URL:  # a host name in other letters is stored in its longer ASCII form
                raise BaseUrlError("too_long", "The base URL is too long.")
        except BaseUrlError as exc:
            raise ValidationFailed(
                exc.message,
                code="invalid_base_url",
                details={
                    "reason": exc.code,
                    "fields": [{"field": "base_url", "message": exc.message, "type": exc.code}],
                },
            ) from None
        return normalized

    @staticmethod
    def _set_default_model(row: LLMProvider, model: str) -> None:
        """The training date belongs to the model it was entered for."""
        cleaned = _clean_model(model)
        if cleaned != row.default_model:
            row.default_model, row.training_until = cleaned, None

    async def _check_name(self, session: AsyncSession, owner_id: int | None, name: str, *, except_id: int = 0) -> None:
        clash = await session.scalar(
            select(LLMProvider.id).where(
                self._owned(owner_id), func.lower(LLMProvider.name) == name.lower(), LLMProvider.id != except_id
            )
        )
        if clash is not None:
            raise Conflict(f"A provider named {name!r} already exists.", code="already_exists")

    async def _clear_default(self, session: AsyncSession, owner_id: int | None, *, except_id: int) -> None:
        await session.execute(
            update(LLMProvider)
            .where(self._owned(owner_id), LLMProvider.id != except_id, LLMProvider.is_default.is_(True))
            .values(is_default=False)
        )

    async def create(self, owner_id: int | None, data: ProviderCreate) -> ProviderView:
        """Store a new provider. A user's first provider becomes their default."""
        if data.protocol not in _USER_PROTOCOLS:
            raise _validation("protocol", "The protocol must be 'openai' or 'anthropic'.")
        name = _clean_name(data.name)
        base_url = self._normalize(data.protocol, data.base_url)
        api_key = _clean_key(data.api_key)
        model = _clean_model(data.default_model)
        training_until = _clean_training_month(data.training_until, self._clock().date())
        params = _clean_params(data.params)
        user_flags = _clean_user_flags(data.capabilities)
        if data.shared and owner_id is not None:
            raise _validation("shared", "Only system providers can be shared.")
        async with self._db.write_session() as session:
            count = int(
                await session.scalar(select(func.count()).select_from(LLMProvider).where(self._owned(owner_id))) or 0
            )
            if owner_id is not None and count >= MAX_PROVIDERS_PER_USER:
                raise Conflict(
                    f"At most {MAX_PROVIDERS_PER_USER} providers can be stored.", code="provider_limit_reached"
                )
            await self._check_name(session, owner_id, name)
            first = owner_id is not None and count == 0
            row = LLMProvider(
                user_id=owner_id,
                name=name,
                protocol=data.protocol,
                base_url=base_url,
                default_model=model,
                training_until=training_until,
                models=[],
                params=params,
                capabilities=caps.pack_layers(user=user_flags),
                enabled=data.enabled,
                is_default=data.is_default or first,
                shared=data.shared,
            )
            session.add(row)
            await session.flush()
            if api_key:
                row.api_key_enc = seal_key(self._box, api_key, user_id=owner_id, provider_id=row.id, base_url=base_url)
                row.api_key_hint = key_hint(api_key)
            if row.is_default:
                await self._clear_default(session, owner_id, except_id=row.id)
            await session.flush()
            return self._view(row)

    async def update(self, owner_id: int | None, provider_id: int, changes: ProviderUpdate) -> ProviderView:
        """Change a provider. Pointing it at another host removes the stored key unless the same
        request supplies a new one; learned and probed capability flags are forgotten with the address."""
        async with self._db.write_session() as session:
            row = await self._load(session, owner_id, provider_id)
            if row.protocol == PROTOCOL_DEMO:
                if changes.enabled is not None:
                    row.enabled = changes.enabled
                if any(
                    value is not None
                    for value in (
                        changes.name,
                        changes.base_url,
                        changes.api_key,
                        changes.default_model,
                        changes.training_until,
                        changes.params,
                    )
                ):
                    raise Conflict("The demo provider cannot be edited.", code="demo_provider")
                await session.flush()
                return self._view(row)
            if changes.name is not None:
                name = _clean_name(changes.name)
                await self._check_name(session, owner_id, name, except_id=row.id)
                row.name = name
            new_key = None if changes.api_key is None else _clean_key(changes.api_key)
            if changes.base_url is not None:
                base_url = self._normalize(row.protocol, changes.base_url)
                if base_url != row.base_url:
                    host_changed = host_port_of(base_url) != host_port_of(row.base_url)
                    old_key: str | None = None
                    if not host_changed and row.api_key_enc and new_key is None:
                        old_key = self._open(row)
                    row.base_url = base_url
                    row.capabilities = _user_flags_only(row.capabilities)
                    row.models = []
                    row.last_test_at, row.last_test_ok, row.last_error = None, None, ""
                    if host_changed:
                        row.api_key_enc, row.api_key_hint = "", ""
                    elif old_key is not None:
                        row.api_key_enc = seal_key(
                            self._box, old_key, user_id=owner_id, provider_id=row.id, base_url=base_url
                        )
            if new_key is not None:
                if new_key:
                    row.api_key_enc = seal_key(
                        self._box, new_key, user_id=owner_id, provider_id=row.id, base_url=row.base_url
                    )
                    row.api_key_hint = key_hint(new_key)
                else:
                    row.api_key_enc, row.api_key_hint = "", ""
            if changes.default_model is not None:
                self._set_default_model(row, changes.default_model)
            if changes.training_until is not None:
                row.training_until = _clean_training_month(changes.training_until, self._clock().date())
            if changes.params is not None:
                row.params = _clean_params(changes.params)
            if changes.capabilities is not None:
                row.capabilities = caps.with_user_flags(row.capabilities, _clean_user_flags(changes.capabilities))
            if changes.enabled is not None:
                row.enabled = changes.enabled
            if changes.shared is not None:
                if changes.shared and owner_id is not None:
                    raise _validation("shared", "Only system providers can be shared.")
                row.shared = changes.shared
            if changes.is_default is not None:
                row.is_default = changes.is_default
                if changes.is_default:
                    await self._clear_default(session, owner_id, except_id=row.id)
            row.updated_at = self._clock()
            await session.flush()
            return self._view(row)

    async def delete(self, owner_id: int | None, provider_id: int) -> None:
        async with self._db.write_session() as session:
            row = await self._load(session, owner_id, provider_id)
            if row.protocol == PROTOCOL_DEMO:
                raise Conflict("The demo provider cannot be deleted; disable it instead.", code="demo_provider")
            await session.delete(row)

    # ------------------------------------------------------------------ resolution

    def _open(self, row: LLMProvider) -> str:
        if not row.api_key_enc:
            return ""
        try:
            return open_key(self._box, row.api_key_enc, user_id=row.user_id, provider_id=row.id, base_url=row.base_url)
        except KeyBindingError as exc:
            log.warning("stored key of provider %s is unusable: %s", row.id, exc)
            raise Conflict(
                f"The stored API key of provider {row.name!r} cannot be used. Enter the key again.",
                code="llm_key_unusable",
                details={"provider_id": row.id},
            ) from None

    def _endpoint(self, row: LLMProvider, model: str | None = None) -> EndpointConfig:
        if row.protocol == PROTOCOL_DEMO:
            return EndpointConfig(
                protocol=PROTOCOL_DEMO,
                base_url="",
                api_key="",
                model=DEMO_MODEL,
                key=f"p{row.id}:{DEMO_MODEL}",
                name=row.name,
                params=dict(row.params),
            )
        chosen = _clean_model(model) if model else row.default_model
        if not chosen:
            raise Conflict(
                f"Provider {row.name!r} has no model. Choose a default model in Settings.",
                code="no_llm_model",
                details={"provider_id": row.id},
            )
        return EndpointConfig(
            protocol=row.protocol,
            base_url=row.base_url,
            api_key=self._open(row),
            model=chosen,
            key=_endpoint_key(row, chosen),
            name=row.name,
            capabilities=caps.flags_for(row.capabilities, chosen),
            params=dict(row.params),
        )

    def _resolved(self, row: LLMProvider, model: str | None) -> ResolvedProvider:
        endpoint = self._endpoint(row, model)
        demo = row.protocol == PROTOCOL_DEMO
        return ResolvedProvider(
            endpoint=endpoint,
            provider_id=row.id,
            name=row.name,
            protocol=row.protocol,
            model=endpoint.model,
            metered=row.user_id is None and not demo,
            system=row.user_id is None,
            demo=demo,
            training_until=self._training_until(row, endpoint.model),
        )

    @staticmethod
    def _training_until(row: LLMProvider, model: str) -> str | None:
        return row.training_until if not model or model == row.default_model else None

    async def training_of(self, user_id: int, provider_id: int | None, model: str = "") -> tuple[str | None, bool]:
        """The month up to which the model of a selection was trained, and whether it is the demo model (which
        was not). ``(None, False)`` when no model is configured."""
        row, chosen = await self._select(user_id, provider_id)
        if row is None:
            return None, False
        return self._training_until(row, model if chosen else ""), row.protocol == PROTOCOL_DEMO

    async def resolve(
        self, user_id: int, provider_id: int | None = None, *, model: str | None = None, strict: bool = False
    ) -> ResolvedProvider:
        """The endpoint for a call of ``user_id``.

        Order: the requested provider when the user owns it or it is a shared system provider; the
        user's default provider; the default (or first) shared system provider; the demo provider when
        enabled; otherwise 409 ``no_llm_provider``. Only providers that are switched on count, and an own
        provider that is not marked as the default is used only on request: what a user writes goes to no
        endpoint the interface did not name. The web client applies the same order
        (``frontend/src/features/providers/answering.ts``), and both are tested with the same table of cases.

        With ``strict`` an unusable ``provider_id`` answers 404 instead of falling through (for ids that
        come straight from a request). ``model`` overrides the provider's default model only for the
        requested provider.
        """
        row, chosen = await self._select(user_id, provider_id)
        if strict and provider_id is not None and not chosen:
            raise NotFound("This provider does not exist or is disabled.", code="provider_not_found")
        if row is None:
            raise Conflict(
                "No model answers by default. Add a provider in Settings → Model providers, or make one of yours "
                "the default.",
                code="no_llm_provider",
            )
        return self._resolved(row, model if chosen else None)

    async def _select(self, user_id: int, provider_id: int | None) -> tuple[LLMProvider | None, bool]:
        """The row :meth:`resolve` uses, and whether it is the requested one."""
        demo_on = self._settings().demo_llm_enabled
        usable = LLMProvider.enabled.is_(True)
        system_shared = LLMProvider.user_id.is_(None) & LLMProvider.shared.is_(True)
        async with self._db.read_session() as session:
            if provider_id is not None:
                row = await session.scalar(
                    select(LLMProvider).where(
                        LLMProvider.id == provider_id, usable, or_(LLMProvider.user_id == user_id, system_shared)
                    )
                )
                if row is not None and (row.protocol != PROTOCOL_DEMO or demo_on):
                    return row, True
            row = await session.scalar(
                select(LLMProvider)
                .where(LLMProvider.user_id == user_id, usable, LLMProvider.is_default.is_(True))
                .order_by(LLMProvider.id)
                .limit(1)
            )
            if row is None:
                row = await session.scalar(
                    select(LLMProvider)
                    .where(system_shared, usable, LLMProvider.protocol != PROTOCOL_DEMO)
                    .order_by(LLMProvider.is_default.desc(), LLMProvider.id)
                    .limit(1)
                )
            if row is None and demo_on:
                row = await session.scalar(
                    select(LLMProvider)
                    .where(LLMProvider.user_id.is_(None), usable, LLMProvider.protocol == PROTOCOL_DEMO)
                    .order_by(LLMProvider.id)
                    .limit(1)
                )
        return row, False

    async def record_learned(self, provider: ResolvedProvider, learned: Mapping[str, Any]) -> None:
        """Persist the capability flags that a client learned from the errors of one model (no-op when nothing is
        new, or the provider has another address by now)."""
        if provider.provider_id is None or not learned:
            return
        async with self._db.write_session() as session:
            row = await session.get(LLMProvider, provider.provider_id)
            if row is None or row.base_url != provider.endpoint.base_url:
                return
            merged = caps.remember(row.capabilities, provider.model, learned=learned)
            if merged != row.capabilities:
                row.capabilities = merged

    # ------------------------------------------------------------------ bootstrap

    async def bootstrap(self) -> None:
        """Create or refresh the demo provider and the optional system provider from the settings."""
        settings = self._settings()
        async with self._db.write_session() as session:
            demo = await session.scalar(
                select(LLMProvider).where(LLMProvider.user_id.is_(None), LLMProvider.protocol == PROTOCOL_DEMO)
            )
            if demo is None and settings.demo_llm_enabled:
                session.add(
                    LLMProvider(
                        user_id=None,
                        name=DEMO_PROVIDER_NAME,
                        protocol=PROTOCOL_DEMO,
                        default_model=DEMO_MODEL,
                        models=[DEMO_MODEL],
                        shared=True,
                        enabled=True,
                    )
                )
            if not settings.system_llm_protocol or not settings.system_llm_base_url.strip():
                return
            name = _clean_name(settings.system_llm_name)
            base_url = self._normalize(settings.system_llm_protocol, settings.system_llm_base_url)
            secret = settings.system_llm_api_key
            api_key = _clean_key(secret.get_secret_value()) if secret is not None else ""
            row = await session.scalar(
                select(LLMProvider).where(LLMProvider.user_id.is_(None), LLMProvider.name == name)
            )
            if row is None:
                has_default = await session.scalar(
                    select(LLMProvider.id).where(
                        LLMProvider.user_id.is_(None),
                        LLMProvider.is_default.is_(True),
                        LLMProvider.protocol != PROTOCOL_DEMO,
                    )
                )
                row = LLMProvider(
                    user_id=None,
                    name=name,
                    protocol=settings.system_llm_protocol,
                    base_url=base_url,
                    shared=True,
                    enabled=True,
                    is_default=has_default is None,
                )
                session.add(row)
                await session.flush()
            elif row.protocol != settings.system_llm_protocol or row.base_url != base_url:
                row.protocol = settings.system_llm_protocol
                row.base_url = base_url
                row.capabilities = _user_flags_only(row.capabilities)
                row.models = []
            self._set_default_model(row, settings.system_llm_model)
            if api_key:
                row.api_key_enc = seal_key(self._box, api_key, user_id=None, provider_id=row.id, base_url=base_url)
                row.api_key_hint = key_hint(api_key)
            else:
                row.api_key_enc, row.api_key_hint = "", ""

    # ------------------------------------------------------------------ endpoint checks

    def _client(self, endpoint: EndpointConfig) -> LLMClient:
        client: LLMClient = self._factory().client_for(endpoint)
        return client

    async def _record_test(
        self,
        actor_id: int,
        endpoint: EndpointConfig,
        provider_id: int | None,
        usage: Usage,
        *,
        duration_ms: int = 0,
        error_kind: str | None = None,
    ) -> None:
        await self._meter.record(
            [
                UsageRecord(
                    user_id=actor_id,
                    feature="test",
                    protocol=endpoint.protocol,
                    model=endpoint.model,
                    provider_id=provider_id,
                    usage=usage,
                    duration_ms=duration_ms,
                    status="error" if error_kind else "ok",
                    error_code=error_kind or "",
                )
            ]
        )

    async def _record_report(
        self, actor_id: int, endpoint: EndpointConfig, provider_id: int | None, report: ConnectionReport
    ) -> None:
        await self._record_test(
            actor_id,
            endpoint,
            provider_id,
            report.usage,
            duration_ms=report.latency_ms,
            error_kind=None if report.ok else (report.error_kind or "error"),
        )

    async def test(self, actor_id: int, owner_id: int | None, provider_id: int) -> ProbeOutcome:
        """Send one small request through the stored provider and remember the outcome.

        ``actor_id`` is the user who asked (for metering); ``owner_id`` selects whose row it is.
        """
        async with self._db.read_session() as session:
            row = await self._load(session, owner_id, provider_id)
        endpoint = self._endpoint(row)
        factory = self._factory()
        async with self._meter.slot(actor_id):
            report = await check_connection(self._client(endpoint), alternative=factory.client_for)
        async with self._db.write_session() as session:
            stored = await session.get(LLMProvider, provider_id)
            if stored is not None:
                stored.last_test_at = self._clock()
                stored.last_test_ok = report.ok
                stored.last_error = "" if report.ok else report.message
                if report.learned and stored.base_url == endpoint.base_url:
                    stored.capabilities = caps.remember(stored.capabilities, endpoint.model, learned=report.learned)
        await self._record_report(actor_id, endpoint, provider_id, report)
        return ProbeOutcome(
            report=report, base_url=row.base_url, request_url=effective_request_url(row.protocol, row.base_url)
        )

    async def probe(
        self,
        actor_id: int,
        *,
        protocol: str,
        base_url: str,
        api_key: str = "",
        model: str = "",
        owner_id: int | None = None,
        provider_id: int | None = None,
        list_models: bool = False,
    ) -> ProbeOutcome:
        """Test an endpoint before it is saved. Nothing is stored.

        With ``provider_id`` and an empty ``api_key`` the stored key of that provider is used, but only
        when the URL still points at the host the key is bound to. Without a ``model`` the endpoint's
        model list is fetched instead of sending a completion request.
        """
        if protocol not in _USER_PROTOCOLS:
            raise _validation("protocol", "The protocol must be 'openai' or 'anthropic'.")
        normalized = self._normalize(protocol, base_url)
        key = _clean_key(api_key)
        if not key and provider_id is not None:
            async with self._db.read_session() as session:
                row = await self._load(session, owner_id, provider_id)
            if row.protocol == protocol and host_port_of(row.base_url) == host_port_of(normalized):
                key = self._open(row)
        chosen = _clean_model(model)
        endpoint = EndpointConfig(protocol=protocol, base_url=normalized, api_key=key, model=chosen, name="probe")
        request_url = effective_request_url(protocol, normalized)
        client = self._client(endpoint)
        models: list[str] = []
        async with self._meter.slot(actor_id):
            if list_models or not chosen:
                try:
                    models = (await client.list_models())[:MAX_MODELS_STORED]
                except LLMError as error:
                    if not chosen:
                        failed = ConnectionReport(
                            ok=False,
                            latency_ms=0,
                            error_kind=error.kind.value,
                            status=error.status,
                            message=error.message,
                            hint=hint_for(error.kind),
                        )
                        return ProbeOutcome(report=failed, base_url=normalized, request_url=request_url)
            if not chosen:
                note = "The endpoint answered. Choose a model to complete the test." if models else ""
                listed = ConnectionReport(
                    ok=bool(models),
                    latency_ms=0,
                    note=note,
                    error_kind=None if models else "not_found",
                    message="" if models else "The endpoint does not list its models. Enter a model id and test again.",
                )
                return ProbeOutcome(report=listed, base_url=normalized, request_url=request_url, models=models)
            report = await check_connection(client, alternative=self._factory().client_for)
        await self._record_report(actor_id, endpoint, None, report)
        return ProbeOutcome(report=report, base_url=normalized, request_url=request_url, models=models)

    async def models(self, owner_id: int | None, provider_id: int) -> list[str]:
        """Model ids the endpoint offers (remembered on the row); ``[]`` when it cannot list them."""
        async with self._db.read_session() as session:
            row = await self._load(session, owner_id, provider_id)
        if row.protocol == PROTOCOL_DEMO:
            return [DEMO_MODEL]
        endpoint = EndpointConfig(
            protocol=row.protocol,
            base_url=row.base_url,
            api_key=self._open(row),
            model=row.default_model,
            key=f"p{row.id}:{row.default_model}",
            name=row.name,
            capabilities=caps.flags_for(row.capabilities, row.default_model),
            params=dict(row.params),
        )
        try:
            found = await self._client(endpoint).list_models()
        except LLMError as error:
            raise llm_app_error(error) from None
        listed = sorted(dict.fromkeys(str(item) for item in found))[:MAX_MODELS_STORED]
        async with self._db.write_session() as session:
            stored = await session.get(LLMProvider, provider_id)
            if stored is not None and listed:
                stored.models = list(listed)
        return listed

    async def probe_capabilities(self, actor_id: int, owner_id: int | None, provider_id: int) -> ProbeReport:
        """Run the capability probe (a handful of small requests) with the provider's own model and keep its flags
        for that model."""
        async with self._db.read_session() as session:
            row = await self._load(session, owner_id, provider_id)
        endpoint = self._endpoint(row)
        factory = self._factory()
        async with self._meter.slot(actor_id):
            report = await probe_capabilities(self._client(endpoint), client_for=factory.client_for)
        if row.protocol != PROTOCOL_DEMO:
            async with self._db.write_session() as session:
                stored = await session.get(LLMProvider, provider_id)
                if stored is not None and stored.base_url == endpoint.base_url:
                    stored.capabilities = caps.remember(stored.capabilities, endpoint.model, probed=report.flags)
        await self._record_test(actor_id, endpoint, provider_id, report.usage)
        return report
