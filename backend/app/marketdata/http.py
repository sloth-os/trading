"""The only network path of the market data layer: a paced, classified HTTP GET.

:class:`HttpFetcher` implements the :class:`~app.marketdata.providers.base.Fetcher` protocol on one
shared ``httpx2.AsyncClient``. For every request it

1. asks the :class:`~app.marketdata.pacing.Pacer` for a slot of the host group (which refuses at once
   while the group's circuit is open),
2. sends the request through the configured proxy with the configured trust store, follows at most two
   redirects that stay on the same host and reads at most ``max_bytes`` of the decoded body,
3. classifies the outcome into :class:`RateLimitedError`, :class:`BlockedError`,
   :class:`UnavailableError`, :class:`NoDataError` (the resource does not exist) or
   :class:`SchemaChangedError` (``get_json`` on a body that is not JSON) and reports it to the pacer.

The client is stateless on purpose: no cookies are kept, the User-Agent is the operator's generic
setting unless an adapter passes its own headers, and nothing is done to get around a block. Error
messages name the host and path only, never the query string (it may carry an operator's API key).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import ssl
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Final

import httpx2

from app.core.clock import ensure_utc, utcnow
from app.core.config import Settings
from app.marketdata.pacing import CircuitOpenError, Pacer
from app.marketdata.providers.base import (
    PRIORITY_INTERACTIVE,
    BlockedError,
    NoDataError,
    RateLimitedError,
    SchemaChangedError,
    UnavailableError,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_BYTES: Final = 16 * 1024 * 1024
MAX_REDIRECTS: Final = 2

_REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})
_BLOCK_STATUSES: Final = frozenset({403, 451})
#: The request was understood and the resource does not exist: no penalty for the host.
_MISSING_STATUSES: Final = frozenset({400, 404, 410, 422})
_ERROR_BODY_BYTES: Final = 8192
_SNIFF_CHARS: Final = 4096
#: Fragments of bot-challenge and access-denied interstitials, matched against lower-cased HTML.
_CHALLENGE_MARKERS: Final = (
    "cf-browser-verification",
    "cf-challenge",
    "challenge-platform",
    "/cdn-cgi/challenge",
    "just a moment...",
    "attention required! | cloudflare",
    "px-captcha",
    "captcha-delivery.com",
    "incapsula incident id",
    "errors.edgesuite.net",
)
_WRITE_TIMEOUT: Final = 10.0
_POOL_TIMEOUT: Final = 10.0


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait according to a ``Retry-After`` header (delta seconds or an HTTP date)."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        seconds = (ensure_utc(when) - ensure_utc(now)).total_seconds()
    if seconds != seconds or seconds < 0:  # NaN or in the past
        return 0.0
    return seconds


def looks_like_challenge(headers: Mapping[str, str], text: str) -> bool:
    """True for a bot-challenge or access-denied interstitial served instead of the content."""
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    head = text[:_SNIFF_CHARS].lstrip("\ufeff \t\r\n").lower()
    if not head.startswith("<"):
        return False
    return any(marker in head for marker in _CHALLENGE_MARKERS)


def _describe(url: httpx2.URL) -> str:
    return f"{url.host}{url.path}"


def _decode(body: bytes, encoding: str | None) -> str:
    try:
        return body.decode(encoding or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SchemaChangedError("the response is not JSON") from exc


@dataclass(frozen=True, slots=True)
class _Request:
    url: str
    group: str
    params: Mapping[str, str | int | float] | None
    headers: Mapping[str, str] | None
    read_timeout: float | None
    priority: str
    encoding: str | None


class HttpFetcher:
    """Paced HTTP GET with failure classification (the :class:`Fetcher` of every source adapter)."""

    def __init__(
        self,
        settings: Settings,
        pacer: Pacer | None = None,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        retry_delay: tuple[float, float] = (2.0, 5.0),
    ) -> None:
        self._settings = settings
        self._pacer = pacer or Pacer(clock=clock)
        self._transport = transport
        self._max_bytes = max_bytes
        self._clock = clock
        self._sleep = sleep
        self._retry_delay = retry_delay
        self._client: httpx2.AsyncClient | None = None

    @property
    def pacer(self) -> Pacer:
        return self._pacer

    # ------------------------------------------------------------------ client

    def _ssl_context(self) -> ssl.SSLContext:
        context = httpx2.create_ssl_context(verify=True, trust_env=True)
        if self._settings.ca_bundle:
            context.load_verify_locations(cafile=self._settings.ca_bundle)
        return context

    def _get_client(self) -> httpx2.AsyncClient:
        if self._client is None:
            headers = {"Accept": "*/*"}
            if self._settings.http_user_agent:
                headers["User-Agent"] = self._settings.http_user_agent
            self._client = httpx2.AsyncClient(
                headers=headers,
                # A jar that accepts nothing: requests never carry state from earlier responses.
                cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
                verify=self._ssl_context() if self._transport is None else True,
                # An explicit proxy replaces the standard proxy environment variables, which apply
                # otherwise (trust_env). An injected transport is used as it is.
                proxy=(self._settings.outbound_proxy.strip() or None) if self._transport is None else None,
                trust_env=True,
                transport=self._transport,
                follow_redirects=False,
                limits=httpx2.Limits(max_connections=16, max_keepalive_connections=8),
            )
        return self._client

    async def aclose(self) -> None:
        """Closes the connection pool. The fetcher stays usable: the next request opens a new one."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    # ------------------------------------------------------------------ Fetcher protocol

    async def get_text(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - the name is fixed by the Fetcher protocol
        priority: str = PRIORITY_INTERACTIVE,
        encoding: str | None = None,
    ) -> str:
        request = _Request(url, group, params, headers, timeout, priority, encoding)
        text: str = await self._get(request, None)
        return text

    async def get_json(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - the name is fixed by the Fetcher protocol
        priority: str = PRIORITY_INTERACTIVE,
    ) -> Any:
        return await self._get(_Request(url, group, params, headers, timeout, priority, None), _parse_json)

    # ------------------------------------------------------------------ request cycle

    async def _get(self, request: _Request, parse: Callable[[str], Any] | None) -> Any:
        try:
            return await self._attempt(request, parse)
        except CircuitOpenError:
            raise
        except UnavailableError:
            # Interactive callers fail over to the next source at once; background work tries once more.
            if request.priority == PRIORITY_INTERACTIVE:
                raise
        low, high = self._retry_delay
        await self._sleep(random.uniform(low, high))  # noqa: S311 - jitter, not a secret
        return await self._attempt(request, parse)

    async def _attempt(self, request: _Request, parse: Callable[[str], Any] | None) -> Any:
        pacer = self._pacer
        group = request.group
        async with pacer.slot(group, request.priority):
            try:
                text = await self._send(request)
                value = text if parse is None else parse(text)
            except RateLimitedError as exc:
                pacer.record_rate_limited(group, exc.retry_after, str(exc))
                raise
            except BlockedError as exc:
                pacer.record_blocked(group, str(exc))
                logger.warning("market data host group %s is blocking requests: %s", group, exc)
                raise
            except (UnavailableError, SchemaChangedError) as exc:
                pacer.record_failure(group, str(exc))
                raise
            except NoDataError:
                pacer.record_success(group)
                raise
            pacer.record_success(group)
            return value

    async def _send(self, request: _Request) -> str:
        url, params, headers, encoding = request.url, request.params, request.headers, request.encoding
        limits = self._pacer.limits_for(request.group)
        read_timeout = request.read_timeout if request.read_timeout is not None else limits.read_timeout
        timeouts = httpx2.Timeout(
            connect=limits.connect_timeout, read=read_timeout, write=_WRITE_TIMEOUT, pool=_POOL_TIMEOUT
        )
        # The read timeout restarts with every chunk; this bounds the whole exchange.
        deadline = limits.connect_timeout + 3 * read_timeout
        try:
            target = httpx2.URL(url, params=dict(params)) if params else httpx2.URL(url)
        except (httpx2.InvalidURL, TypeError, ValueError) as exc:
            raise UnavailableError("invalid request URL") from exc
        where = _describe(target)
        try:
            async with asyncio.timeout(deadline):
                status, response_headers, body, charset = await self._exchange(target, headers, timeouts)
        except TimeoutError as exc:
            raise UnavailableError(f"{where}: timed out") from exc
        except httpx2.TimeoutException as exc:
            raise UnavailableError(f"{where}: timed out ({type(exc).__name__})") from exc
        except (httpx2.HTTPError, httpx2.InvalidURL, httpx2.StreamError, OSError) as exc:
            raise UnavailableError(f"{where}: {type(exc).__name__}") from exc

        text = _decode(body, encoding or charset)
        if status == 429:
            retry_after = parse_retry_after(response_headers.get("retry-after"), self._clock())
            raise RateLimitedError(f"{where}: HTTP 429", retry_after=retry_after)
        if status in _BLOCK_STATUSES:
            raise BlockedError(f"{where}: HTTP {status}")
        if looks_like_challenge(response_headers, text):
            raise BlockedError(f"{where}: challenge page (HTTP {status})")
        if 200 <= status < 300:
            return text
        if status in _MISSING_STATUSES:
            raise NoDataError(f"{where}: HTTP {status}")
        raise UnavailableError(f"{where}: HTTP {status}")

    async def _exchange(
        self, target: httpx2.URL, headers: Mapping[str, str] | None, timeouts: httpx2.Timeout
    ) -> tuple[int, Mapping[str, str], bytes, str | None]:
        """Sends the request, following same-host redirects, and reads the (capped) body."""
        client = self._get_client()
        url = target
        for _hop in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", url, headers=dict(headers or {}), timeout=timeouts) as response:
                status = response.status_code
                location = response.headers.get("location")
                if status in _REDIRECT_STATUSES and location:
                    try:
                        nxt = response.url.join(location)
                    except (httpx2.InvalidURL, ValueError) as exc:
                        raise UnavailableError(f"{_describe(url)}: invalid redirect") from exc
                    same_host = (nxt.host or "").lower() == (url.host or "").lower()
                    downgrade = url.scheme == "https" and nxt.scheme != "https"
                    if not same_host or downgrade or nxt.scheme not in ("http", "https"):
                        raise UnavailableError(f"{_describe(url)}: redirect to another host refused")
                    url = nxt
                    continue
                cap = self._max_bytes if 200 <= status < 300 else _ERROR_BODY_BYTES
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > cap:
                        if 200 <= status < 300:
                            raise UnavailableError(f"{_describe(url)}: response larger than {cap} bytes")
                        chunks.append(chunk[: max(0, cap - (size - len(chunk)))])
                        break
                    chunks.append(chunk)
                lowered = {key.lower(): value for key, value in response.headers.items()}
                return status, lowered, b"".join(chunks), response.charset_encoding
        raise UnavailableError(f"{_describe(target)}: too many redirects")
