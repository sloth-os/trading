"""Egress guard for user-supplied LLM base URLs (``docs/research/04-llm-api-compatibility.md`` §9.1).

Every request of the LLM layer goes through one guarded ``httpx2.AsyncClient``:

* ``https`` only; plain ``http`` only for operator-allowlisted ``host[:port]`` entries
  (``settings.llm_allowed_private_hosts``) or, for public hosts, when ``settings.llm_allow_insecure_http``
  is set; ports below 1024 other than the scheme's default need the allowlist as well;
* the host is resolved **once**; unless it is allowlisted, the request is refused when *any* resolved
  address is not public (loopback, private, link-local, carrier-grade NAT, multicast, unspecified,
  IPv4-mapped forms of those, NAT64, 6to4, Teredo);
* the validated address is the address that is dialled, so DNS rebinding has no window; TLS still
  verifies the certificate against the host name;
* no redirects, no ambient proxy or certificate configuration, no cookies, no unix sockets, no
  credentials in URLs;
* responses are requested uncompressed, compressed responses are rejected and the raw body is capped.

With an operator-configured outbound proxy the proxy resolves names itself, so connection pinning does
not apply: the guard then resolves and checks the destination before handing the request to the proxy
(the same address policy should be enforced in the proxy's own rules). Operator-allowlisted hosts are
private to this deployment and are always dialled directly.

Violations raise :class:`EgressBlocked`, an :class:`LLMError` of kind ``egress_blocked``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpcore2
import httpx2

from app.core.config import Settings
from app.llm.types import LLMError, LLMErrorKind

__all__ = [
    "MAX_RESPONSE_BYTES",
    "EgressBlocked",
    "EgressPolicy",
    "GuardedBackend",
    "GuardedTransport",
    "Resolver",
    "ResponseRejected",
    "ResponseTooLarge",
    "build_guarded_client",
    "is_public_address",
    "pinned_transport",
    "system_resolver",
    "trusted_ssl_context",
]

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_DEFAULT_PORTS = {"https": 443, "http": 80}
_FIRST_UNPRIVILEGED_PORT = 1024
_RESOLVE_TIMEOUT_SECONDS = 10.0
_LIMITS = httpx2.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=30.0)
_DEFAULT_TIMEOUT = httpx2.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)

#: Ranges ``ipaddress`` reports as global although they reach, or can map onto, internal address space.
_EXTRA_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "64:ff9b::/96",  # NAT64 well-known prefix
        "64:ff9b:1::/48",  # local-use NAT64
        "2002::/16",  # 6to4
        "2001::/32",  # Teredo
        "::/96",  # IPv4-compatible
        "::ffff:0:0:0/96",  # IPv4-translated
        "192.88.99.0/24",  # 6to4 relays
        "fec0::/10",  # site-local (deprecated)
        "5f00::/16",  # segment routing
        "168.63.129.16/32",  # host agent of a cloud platform, reachable from every guest
    )
)

#: ``(host, port) -> addresses``: one name resolution, every address as text.
Resolver = Callable[[str, int], Awaitable[Sequence[str]]]


class EgressBlocked(LLMError):
    """The destination is refused by the egress policy. Never retried."""

    def __init__(self, message: str) -> None:
        super().__init__(LLMErrorKind.EGRESS_BLOCKED, message)


class ResponseRejected(LLMError):
    """The upstream response violates the transport limits (encoding or size)."""

    def __init__(self, message: str) -> None:
        super().__init__(LLMErrorKind.PROTOCOL, message)


class ResponseTooLarge(ResponseRejected):
    """The raw response body exceeded the size cap."""


def is_public_address(address: str) -> bool:
    """True when ``address`` (an IP literal, optionally with a zone id) is a public unicast address."""
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    if not parsed.is_global or parsed.is_multicast:
        return False
    return not any(parsed in network for network in _EXTRA_BLOCKED_NETWORKS)


def _normalize_host(host: str) -> str:
    return host.strip().strip("[]").lower().rstrip(".")


def _parse_allow_entry(entry: str) -> tuple[str, int | None] | None:
    """``host``, ``host:port``, ``[v6]`` or ``[v6]:port`` -> ``(host, port or None)``; ``None`` if invalid."""
    text = entry.strip()
    if not text:
        return None
    port_text = ""
    if text.startswith("["):
        host, bracket, rest = text[1:].partition("]")
        if not bracket or (rest and not rest.startswith(":")):
            return None
        port_text = rest[1:]
    elif text.count(":") == 1:
        host, _, port_text = text.partition(":")
    else:
        host = text  # a bare name or a bare IPv6 literal
    host = _normalize_host(host)
    if not host:
        return None
    if not port_text:
        return host, None
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        return None
    return host, int(port_text)


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """Which destinations user-supplied base URLs may reach."""

    #: Operator-trusted destinations: ``(host, port)``, or ``(host, None)`` for every port of a host.
    #: They skip the address check and may use plain http.
    allowed_hosts: frozenset[tuple[str, int | None]] = frozenset()
    #: Plain http is accepted for public hosts as well (addresses are still checked).
    allow_insecure_http: bool = False
    max_response_bytes: int = MAX_RESPONSE_BYTES

    @classmethod
    def from_settings(cls, settings: Settings) -> EgressPolicy:
        allowed: set[tuple[str, int | None]] = set()
        for entry in settings.llm_allowed_private_hosts:
            parsed = _parse_allow_entry(entry)
            if parsed is None:
                log.warning("ignoring an invalid llm_allowed_private_hosts entry")
                continue
            allowed.add(parsed)
        return cls(allowed_hosts=frozenset(allowed), allow_insecure_http=settings.llm_allow_insecure_http)

    def is_allowlisted(self, host: str, port: int) -> bool:
        name = _normalize_host(host)
        return (name, port) in self.allowed_hosts or (name, None) in self.allowed_hosts

    def http_allowed(self, host: str, port: int) -> bool:
        """May this destination be reached over plain http? (Also the ``allow_http`` callback of
        :func:`app.llm.urls.normalize_base_url`.)"""
        return self.allow_insecure_http or self.is_allowlisted(host, port)

    def check_url(self, url: httpx2.URL) -> tuple[str, int]:
        """URL-level checks; returns the normalized ``(host, port)`` of the destination."""
        if url.scheme not in _DEFAULT_PORTS:
            raise EgressBlocked("Only https:// endpoints are allowed.")
        if url.userinfo:
            raise EgressBlocked("Endpoint URLs must not contain credentials.")
        host = _normalize_host(url.raw_host.decode("ascii", "replace"))
        if not host:
            raise EgressBlocked("The endpoint URL has no host name.")
        port = url.port or _DEFAULT_PORTS[url.scheme]
        if url.scheme == "http" and not self.http_allowed(host, port):
            raise EgressBlocked("Plain http is only allowed for endpoints the operator has allowlisted; use https://.")
        if (
            port < _FIRST_UNPRIVILEGED_PORT
            and port != _DEFAULT_PORTS[url.scheme]
            and not self.is_allowlisted(host, port)
        ):
            raise EgressBlocked(f"Port {port} is only allowed for endpoints the operator has allowlisted.")
        return host, port

    def check_addresses(self, host: str, port: int, addresses: Iterable[str]) -> None:
        """Refuse the destination when any resolved address is not public (unless allowlisted)."""
        if self.is_allowlisted(host, port):
            return
        if not all(is_public_address(address) for address in addresses):
            raise EgressBlocked(
                f"{host} is not a public address. Private, local and link-local destinations are only "
                "reachable when the operator has allowlisted them."
            )


async def system_resolver(host: str, port: int) -> list[str]:
    """Resolve ``host`` once with the operating system's resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _ResolutionFailed(Exception):
    pass


async def _resolve_checked(
    policy: EgressPolicy, resolver: Resolver, host: str, port: int, timeout: float | None
) -> list[str]:
    """The addresses of ``host`` after the policy check, in resolution order. An IP literal is its own
    address; names in other notations (``2130706433``, ``127.1``) go through the resolver like any name."""
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        pass
    else:
        policy.check_addresses(host, port, [host])
        return [host]
    try:
        async with asyncio.timeout(timeout if timeout is not None else _RESOLVE_TIMEOUT_SECONDS):
            addresses = list(dict.fromkeys(await resolver(host, port)))
    except (OSError, TimeoutError, UnicodeError) as exc:
        raise _ResolutionFailed(f"the name {host!r} could not be resolved") from exc
    if not addresses:
        raise _ResolutionFailed(f"the name {host!r} has no addresses")
    policy.check_addresses(host, port, addresses)
    return addresses


class GuardedBackend(httpcore2.AsyncNetworkBackend):
    """Network backend that resolves once, checks every address and dials the checked address."""

    def __init__(
        self,
        policy: EgressPolicy,
        resolver: Resolver = system_resolver,
        inner: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self._policy = policy
        self._resolver = resolver
        self._inner = inner if inner is not None else httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        try:
            addresses = await _resolve_checked(self._policy, self._resolver, host, port, timeout)
        except _ResolutionFailed as exc:
            raise httpcore2.ConnectError(str(exc)) from exc
        failure: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as exc:
                failure = exc
        if failure is None:  # unreachable: ``addresses`` is never empty
            raise httpcore2.ConnectError(f"no address of {host!r} could be dialled")
        raise failure

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore2.AsyncNetworkStream:
        raise EgressBlocked("Unix sockets are not allowed.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _CappedStream(httpx2.AsyncByteStream):
    """Aborts a response body after ``limit`` raw bytes."""

    def __init__(self, inner: httpx2.AsyncByteStream | httpx2.SyncByteStream, limit: int) -> None:
        self._inner = inner
        self._limit = limit
        self._seen = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if not isinstance(self._inner, httpx2.AsyncByteStream):
            raise ResponseRejected("The endpoint returned a response body that cannot be read asynchronously.")
        async for chunk in self._inner:
            self._seen += len(chunk)
            if self._seen > self._limit:
                raise ResponseTooLarge(f"The endpoint's response exceeded the limit of {self._limit} bytes.")
            yield chunk

    async def aclose(self) -> None:
        if isinstance(self._inner, httpx2.AsyncByteStream):
            await self._inner.aclose()


class GuardedTransport(httpx2.AsyncBaseTransport):
    """URL-level policy checks and response limits around another transport.

    With a ``resolver`` the destination is also resolved and checked here, before the request is handed
    to ``inner`` (proxy deployments and tests). Without one, ``inner`` must enforce the address policy at
    connect time (:func:`pinned_transport`).
    """

    def __init__(
        self, policy: EgressPolicy, inner: httpx2.AsyncBaseTransport, *, resolver: Resolver | None = None
    ) -> None:
        self._policy = policy
        self._inner = inner
        self._resolver = resolver

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        host, port = self._policy.check_url(request.url)
        if self._resolver is not None and not self._policy.is_allowlisted(host, port):
            try:
                await _resolve_checked(self._policy, self._resolver, host, port, None)
            except _ResolutionFailed as exc:
                raise httpx2.ConnectError(str(exc), request=request) from exc
        request.headers["Accept-Encoding"] = "identity"
        response = await self._inner.handle_async_request(request)
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity"):
            await response.aclose()
            raise ResponseRejected("The endpoint returned a compressed response although none was requested.")
        limit = self._policy.max_response_bytes
        if not _has_buffered_content(response):
            response.stream = _CappedStream(response.stream, limit)
        elif len(response.content) > limit:
            raise ResponseTooLarge(f"The endpoint's response exceeded the limit of {limit} bytes.")
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _has_buffered_content(response: httpx2.Response) -> bool:
    try:
        _ = response.content
    except httpx2.ResponseNotRead:
        return False
    return True


def trusted_ssl_context(ca_bundle: str = "") -> ssl.SSLContext:
    """A verifying TLS context that ignores ambient certificate configuration; ``ca_bundle`` adds
    operator-trusted authorities."""
    context = httpx2.create_ssl_context(verify=True, trust_env=False)
    if ca_bundle:
        context.load_verify_locations(cafile=ca_bundle)
    return context


def pinned_transport(
    policy: EgressPolicy, *, resolver: Resolver = system_resolver, ssl_context: ssl.SSLContext | None = None
) -> httpx2.AsyncHTTPTransport:
    """A direct transport whose connections are made through :class:`GuardedBackend`."""
    context = ssl_context if ssl_context is not None else trusted_ssl_context()
    transport = httpx2.AsyncHTTPTransport(verify=context, trust_env=False, limits=_LIMITS)
    # httpx2 offers no public way to choose the network backend of its transport: the connection pool is
    # replaced by an equivalent one with the guarded backend (pinned by a unit test).
    transport._pool = httpcore2.AsyncConnectionPool(
        ssl_context=context,
        max_connections=_LIMITS.max_connections,
        max_keepalive_connections=_LIMITS.max_keepalive_connections,
        keepalive_expiry=_LIMITS.keepalive_expiry,
        http1=True,
        http2=False,
        network_backend=GuardedBackend(policy, resolver),
    )
    return transport


class _ProxiedTransport(httpx2.AsyncBaseTransport):
    """Public destinations through the operator's proxy, allowlisted private ones directly: a proxy for the
    way out does not reach a model server on this machine or in its network."""

    def __init__(
        self, policy: EgressPolicy, *, proxied: httpx2.AsyncBaseTransport, direct: httpx2.AsyncBaseTransport
    ) -> None:
        self._policy = policy
        self._proxied = proxied
        self._direct = direct

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        host, port = self._policy.check_url(request.url)
        transport = self._direct if self._policy.is_allowlisted(host, port) else self._proxied
        return await transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._proxied.aclose()
        await self._direct.aclose()


def build_guarded_client(
    policy: EgressPolicy,
    *,
    resolver: Resolver | None = None,
    proxy: str = "",
    ca_bundle: str = "",
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """The HTTP client shared by every SDK client object of the process.

    * default: direct connections, pinned to the checked address;
    * ``proxy``: requests go through the proxy after the destination was resolved and checked here, except
      those to allowlisted hosts, which are dialled directly;
    * ``transport`` (tests): the given transport is wrapped; the destination is resolved and checked only
      when a ``resolver`` is given.
    """
    inner: httpx2.AsyncBaseTransport
    request_resolver: Resolver | None
    if transport is not None:
        inner, request_resolver = transport, resolver
    elif proxy:
        context = trusted_ssl_context(ca_bundle)
        inner = _ProxiedTransport(
            policy,
            proxied=httpx2.AsyncHTTPTransport(verify=context, trust_env=False, limits=_LIMITS, proxy=proxy),
            direct=pinned_transport(policy, resolver=resolver or system_resolver, ssl_context=context),
        )
        request_resolver = resolver or system_resolver
    else:
        inner = pinned_transport(
            policy, resolver=resolver or system_resolver, ssl_context=trusted_ssl_context(ca_bundle)
        )
        request_resolver = None
    return httpx2.AsyncClient(
        transport=GuardedTransport(policy, inner, resolver=request_resolver),
        follow_redirects=False,
        trust_env=False,
        timeout=_DEFAULT_TIMEOUT,
        # A jar that accepts nothing: one tenant's responses never add state to another's requests.
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    )
