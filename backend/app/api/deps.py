"""Dependencies shared by all routers.

Authentication
    A request is authenticated by the session cookie (:func:`session_cookie`) or by ``Authorization: Bearer sqt_...``.

    * ``CurrentUser`` / ``current_user`` / ``current_principal`` declared **without a scope** accept cookie
      sessions only. This is the safe default: credential, session, token, LLM-key and admin routes use
      it and are therefore unreachable with an API token.
    * ``require_scope("trade")`` (or ``principal_with_scope``) additionally admits API tokens that carry
      the scope; with several scopes the token needs all of them. Every token carries ``read``.
    * Whatever makes the platform place orders needs ``trade``, also where the route belongs to another scope.
      A route that places orders only for some resources calls ``ensure_scope(principal, "trade")`` itself.

    Cookie-authenticated requests with an unsafe method must present the session's ``X-CSRF-Token`` and
    pass the Origin check. Bearer requests are exempt (browsers never attach them on their own).

    After a password reset the user has to choose a new password first: until then every dependency above
    answers ``403 password_change_required``. ``signed_in_principal`` (``signed_in_with_scope``) is the same
    without this rule, for the two routes that lead out of the state: ``GET /auth/me`` and
    ``POST /auth/password``.

Usage::

    @router.get("/orders")
    async def list_orders(user: Annotated[User, require_scope("read")], ctx: Context, page: Pagination): ...

    @router.post("/orders", dependencies=[Depends(rate_limit_user("write"))])
    async def place_order(user: Annotated[User, require_scope("trade")], ...): ...

    @router.post("/llm/providers")          # session only: API tokens are refused
    async def add_provider(user: CurrentUser, ...): ...
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Final
from urllib.parse import urlsplit

from fastapi import Depends, Query, Request, Security
from fastapi.security import SecurityScopes
from starlette.requests import HTTPConnection

from app.api.cookies import session_cookie
from app.api.schemas.common import Page
from app.api.state import AppContext
from app.core.addresses import client_network, parse_ip
from app.core.caller import caller_id_var
from app.core.config import Settings
from app.core.errors import AppError, Forbidden, NotAuthenticated
from app.db.models import User
from app.identity.service import Principal, csrf_matches, password_change_required

__all__ = [
    "CSRF_HEADER",
    "AdminUser",
    "ClientAddress",
    "Context",
    "CurrentPrincipal",
    "CurrentUser",
    "OptionalUser",
    "PageParams",
    "Pagination",
    "SignedInPrincipal",
    "authenticate_request",
    "check_origin",
    "client_address",
    "current_principal",
    "current_user",
    "decode_cursor",
    "encode_cursor",
    "enforce_csrf",
    "enforce_origin",
    "ensure_scope",
    "get_context",
    "id_page",
    "limit_failures_by_address",
    "limit_registrations_by_address",
    "optional_user",
    "page_params",
    "principal_with_scope",
    "rate_limit_ip",
    "rate_limit_user",
    "require_admin",
    "require_scope",
    "signed_in_principal",
    "signed_in_with_scope",
]

CSRF_HEADER: Final = "X-CSRF-Token"
_SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS: Final = {"http": 80, "https": 443}


# --- context ----------------------------------------------------------------------------------------


def get_context(request: HTTPConnection) -> AppContext:
    """The application context created in the lifespan."""
    context: AppContext | None = getattr(request.app.state, "context", None)
    if context is None:
        raise RuntimeError("the application has not been started (lifespan did not run)")
    return context


Context = Annotated[AppContext, Depends(get_context)]


# --- client address ---------------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _trusted_networks(entries: tuple[str, ...]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        mapped = network.network_address.ipv4_mapped if isinstance(network, ipaddress.IPv6Network) else None
        if mapped is not None and network.prefixlen >= 96:  # like parse_ip: ::ffff:10.0.0.1 is 10.0.0.1
            network = ipaddress.ip_network((mapped, network.prefixlen - 96))
        networks.append(network)
    return tuple(networks)


def client_address(request: HTTPConnection, settings: Settings) -> str:
    """The client's IP address.

    ``X-Forwarded-For`` is honoured only when the direct peer is one of ``settings.trusted_proxies``
    (addresses or networks). The header is read from the right: the first address that is not a trusted
    proxy is the client, so a client cannot spoof its address by sending the header itself. A proxy may add
    its hop as a further header line; all lines together are the list.
    """
    peer = request.client.host if request.client else ""
    networks = _trusted_networks(tuple(settings.trusted_proxies))
    peer_ip = parse_ip(peer)
    if not networks or peer_ip is None or not any(peer_ip in network for network in networks):
        return peer
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
    for hop in reversed([part for part in forwarded.split(",") if part.strip()]):
        hop_ip = parse_ip(hop)
        if hop_ip is None:
            break
        if not any(hop_ip in network for network in networks):
            return str(hop_ip)
    return peer


def _client_address(request: Request, ctx: Context) -> str:
    return client_address(request, ctx.settings)


ClientAddress = Annotated[str, Depends(_client_address)]


# --- CSRF and Origin --------------------------------------------------------------------------------


def _origin_key(url: str) -> tuple[str, str, int] | None:
    parts = urlsplit(url)
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    try:
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
    except ValueError:
        return None
    return parts.scheme, parts.hostname.lower(), port


def check_origin(request: Request, settings: Settings) -> None:
    """Reject unsafe requests that a browser sent from another site.

    With ``settings.public_url`` the ``Origin`` (or, without it, the ``Referer``) must be exactly that
    origin. Without it, the header's host must equal the request's ``Host``. Requests that carry
    neither header do not come from a browser page and pass.
    """
    if request.method in _SAFE_METHODS:
        return
    source = request.headers.get("origin") or request.headers.get("referer")
    if source is None:
        return
    failure = Forbidden("This request did not come from the application.", code="csrf_failed")
    presented = _origin_key(source)
    if presented is None:
        raise failure
    if settings.public_url:
        if presented != _origin_key(settings.public_url):
            raise failure
        return
    host = request.headers.get("host", "").lower()
    scheme, hostname, port = presented
    hostname = f"[{hostname}]" if ":" in hostname else hostname
    candidates = {f"{hostname}:{port}"}
    if port == _DEFAULT_PORTS[scheme]:
        candidates.add(hostname)
    if host not in candidates:
        raise failure


def enforce_origin(request: Request, ctx: Context) -> None:
    """Dependency form of :func:`check_origin`, for unsafe routes that need no authentication (sign-in)."""
    check_origin(request, ctx.settings)


# --- authentication ---------------------------------------------------------------------------------


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise NotAuthenticated("Unsupported Authorization header.", code="invalid_token")
    return value.strip()


async def authenticate_request(request: Request, ctx: AppContext) -> Principal | None:
    """Resolve the caller once per request. Returns ``None`` when no credentials were sent."""
    cached: Principal | None = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    principal: Principal | None = None
    bearer = _bearer_token(request)
    if bearer is not None:
        principal = await ctx.identity.authenticate_token(bearer)
    else:
        cookie = request.cookies.get(session_cookie(ctx.settings))
        if cookie:
            principal = await ctx.identity.authenticate_session(cookie)
    if principal is not None:
        request.state.principal = principal
        caller_id_var.set(principal.user.id)
    return principal


def enforce_csrf(request: Request, ctx: AppContext, principal: Principal) -> None:
    """For cookie sessions on unsafe methods: Origin check plus the per-session ``X-CSRF-Token``."""
    if principal.method != "session" or request.method in _SAFE_METHODS:
        return
    check_origin(request, ctx.settings)
    if not csrf_matches(principal, request.headers.get(CSRF_HEADER)):
        raise Forbidden("The CSRF token is missing or not valid.", code="csrf_failed")


def ensure_scope(principal: Principal, *scopes: str) -> None:
    """403 ``insufficient_scope`` when an API token lacks one of ``scopes``. Cookie sessions carry them all."""
    if principal.method != "token":
        return
    missing = sorted(set(scopes) - principal.scopes)
    if missing:
        raise Forbidden(
            f"The API token lacks the scope: {', '.join(missing)}.",
            code="insufficient_scope",
            details={"required": missing},
        )


async def signed_in_principal(request: Request, security_scopes: SecurityScopes, ctx: Context) -> Principal:
    """The authenticated caller, with scope and CSRF enforcement, even while they have to change their password.

    Only for the routes a user needs in that state; everything else uses :func:`current_principal`.
    """
    principal = await authenticate_request(request, ctx)
    if principal is None:
        raise NotAuthenticated("Sign in to continue.", headers={"WWW-Authenticate": "Bearer"})
    if principal.method == "token":
        if not security_scopes.scopes:
            raise Forbidden("This operation is not available to API tokens.", code="token_not_allowed")
        ensure_scope(principal, *security_scopes.scopes)
    else:
        enforce_csrf(request, ctx, principal)
    return principal


async def current_principal(principal: Annotated[Principal, Depends(signed_in_principal)]) -> Principal:
    """The authenticated caller, with scope and CSRF enforcement (see the module documentation)."""
    if principal.user.must_change_password:
        raise password_change_required()
    return principal


async def current_user(principal: Annotated[Principal, Depends(current_principal)]) -> User:
    """The authenticated user (cookie session; API tokens only where a scope is declared)."""
    return principal.user


async def optional_user(request: Request, ctx: Context) -> User | None:
    """The caller if they are signed in, otherwise ``None``. For public routes that personalize.

    Invalid or expired credentials and a password that has to be changed first count as "not signed in".
    Only use it on safe (GET) routes.
    """
    try:
        principal = await authenticate_request(request, ctx)
    except AppError:
        return None
    return None if principal is None or principal.user.must_change_password else principal.user


async def require_admin(principal: Annotated[Principal, Depends(current_principal)]) -> User:
    """An administrator signed in with a cookie session."""
    if principal.user.role != "admin":
        raise Forbidden("Administrator rights are required.")
    return principal.user


def require_scope(*scopes: str) -> Any:
    """``Annotated[User, require_scope("trade")]``: cookie sessions, or API tokens carrying all ``scopes``."""
    return Security(current_user, scopes=list(scopes))


def principal_with_scope(*scopes: str) -> Any:
    """Like :func:`require_scope` but yields the :class:`Principal` (auth method, session id, scopes)."""
    return Security(current_principal, scopes=list(scopes))


def signed_in_with_scope(scope: str) -> Any:
    """:func:`signed_in_principal`, also for API tokens carrying ``scope``."""
    return Security(signed_in_principal, scopes=[scope])


SignedInPrincipal = Annotated[Principal, Depends(signed_in_principal)]
CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
CurrentUser = Annotated[User, Depends(current_user)]
OptionalUser = Annotated[User | None, Depends(optional_user)]
AdminUser = Annotated[User, Depends(require_admin)]


# --- rate limits ------------------------------------------------------------------------------------


def _address_key(request: Request, ctx: AppContext) -> str:
    return f"ip:{client_network(client_address(request, ctx.settings))}"


def rate_limit_ip(name: str = "auth", *, cost: float = 1.0) -> Callable[..., Awaitable[None]]:
    """Dependency: take ``cost`` tokens from the bucket ``name``, keyed by client address."""

    async def dependency(request: Request, ctx: Context) -> None:
        ctx.limits.get(name).check(_address_key(request, ctx), cost)

    return dependency


async def limit_failures_by_address(request: Request, ctx: Context) -> AsyncIterator[None]:
    """Dependency: a request that fails uses up what is left for guessing from this address, one that succeeds does
    not. The token is taken first, so that many guesses at the same time count as well."""
    limiter, key = ctx.limits.get("auth_failures"), _address_key(request, ctx)
    limiter.check(key)
    yield  # raises here when the request failed
    limiter.give_back(key)


async def limit_registrations_by_address(request: Request, ctx: Context) -> AsyncIterator[None]:
    """Dependency: attempts to create an account. One that was created with an invitation does not count: an
    administrator has decided about it."""
    limiter, key = ctx.limits.get("register"), _address_key(request, ctx)
    limiter.check(key)
    yield
    if ctx.effective_settings.registration_mode == "invite":
        limiter.give_back(key)


def rate_limit_user(name: str = "write", *, cost: float = 1.0) -> Callable[..., Awaitable[None]]:
    """Dependency: take ``cost`` tokens from the bucket ``name``, keyed by the authenticated user
    (by client address for anonymous callers). It does not authorize anything by itself."""

    async def dependency(request: Request, ctx: Context) -> None:
        try:
            principal = await authenticate_request(request, ctx)
        except AppError:
            principal = None
        if principal is not None:
            key = f"user:{principal.user.id}"
        else:
            key = _address_key(request, ctx)
        ctx.limits.get(name).check(key, cost)

    return dependency


# --- pagination -------------------------------------------------------------------------------------


def encode_cursor(position: Any) -> str:
    """Pack a JSON-serializable position (usually the last id of the page) into an opaque cursor."""
    raw = json.dumps(position, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str) -> Any:
    """Inverse of :func:`encode_cursor`. A cursor that was not issued by the API answers 400."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii") + b"=" * (-len(cursor) % 4))
        return json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise AppError("The cursor is not valid.", code="invalid_cursor") from exc


@dataclass(frozen=True, slots=True)
class PageParams:
    limit: int
    cursor: str | None

    @property
    def position(self) -> Any:
        """The decoded cursor, or ``None`` on the first page."""
        return None if self.cursor is None else decode_cursor(self.cursor)

    @property
    def before_id(self) -> int | None:
        """For id-ordered lists (newest first): return only rows with a smaller id."""
        position = self.position
        if position is None:
            return None
        if isinstance(position, bool) or not isinstance(position, int):
            raise AppError("The cursor is not valid.", code="invalid_cursor")
        return position


def page_params(
    limit: Annotated[int, Query(ge=1, le=200, description="Page size.")] = 50,
    cursor: Annotated[str | None, Query(max_length=512, description="`next_cursor` of the previous page.")] = None,
) -> PageParams:
    return PageParams(limit=limit, cursor=cursor)


Pagination = Annotated[PageParams, Depends(page_params)]


def id_page[T](items: Sequence[T], next_position: Any | None) -> Page[T]:
    """The page envelope for ``items``; ``next_position`` (if any) becomes the opaque ``next_cursor``."""
    return Page[T](items=list(items), next_cursor=None if next_position is None else encode_cursor(next_position))
