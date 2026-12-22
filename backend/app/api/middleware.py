"""ASGI middleware: request ids, security headers, the last-resort error envelope, the body size limit.

Pure ASGI (no ``BaseHTTPMiddleware``), so streaming responses and client disconnects behave normally.
"""

from __future__ import annotations

import logging
import re
import secrets
from contextvars import ContextVar
from typing import Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response

__all__ = [
    "API_PREFIX",
    "DEFAULT_MAX_BODY_BYTES",
    "BodySizeLimitMiddleware",
    "RequestContextMiddleware",
    "request_id_var",
]

log = logging.getLogger("app.api.request")

API_PREFIX: Final = "/api/"
DEFAULT_MAX_BODY_BYTES: Final = 1_048_576

#: The id of the request being handled (empty outside a request); usable from any log call.
request_id_var: ContextVar[str] = ContextVar("request_id", default="")

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

#: The bundled single-page app only loads its own scripts, styles, fonts and images and only talks to
#: its own origin. Inline scripts are forbidden; inline style attributes are needed by chart libraries.
CONTENT_SECURITY_POLICY: Final = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)
#: The interactive API documentation loads its viewer from a CDN and boots it with an inline script.
_DOCS_CONTENT_SECURITY_POLICY: Final = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly",
        "font-src 'self' data: https://fonts.gstatic.com",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)


def cookie_names(headers: Headers) -> set[str]:
    return {pair.partition("=")[0].strip() for line in headers.getlist("cookie") for pair in line.split(";")}


class RequestContextMiddleware:
    """Outermost middleware.

    * assigns a request id (a well-formed inbound ``X-Request-ID`` is kept) and returns it as a header;
    * adds the security headers and ``Cache-Control: no-store`` on API responses;
    * clears cookies under names that are not used any more;
    * turns an unexpected exception into the 500 envelope, logging it with the request id.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        docs_paths: tuple[str, ...] = (),
        hsts: bool = False,
        outdated_cookies: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self._outdated_cookies = outdated_cookies
        self._docs_paths = docs_paths
        self._hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_headers = Headers(scope=scope)
        inbound = request_headers.get("x-request-id", "")
        request_id = inbound if _SAFE_REQUEST_ID.fullmatch(inbound) else secrets.token_hex(8)
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)
        path: str = scope.get("path", "")
        is_api = path.startswith(API_PREFIX)
        csp = _DOCS_CONTENT_SECURITY_POLICY if path in self._docs_paths else CONTENT_SECURITY_POLICY
        outdated = [name for name in self._outdated_cookies if name in cookie_names(request_headers)]
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Content-Security-Policy"] = csp
                headers["Cross-Origin-Opener-Policy"] = "same-origin"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
                headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(), payment=()"
                if self._hsts:
                    headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                if is_api:
                    headers["Cache-Control"] = "no-store"
                    for name in outdated:
                        headers.append("Set-Cookie", f"{name}=; Path=/; Max-Age=0; HttpOnly; SameSite=lax; Secure")
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            log.exception("unhandled error [request %s] %s %s", request_id, scope.get("method", ""), path)
            if started:
                raise  # the response is already on the wire; let the server close the connection
            response = error_response(500, details={"request_id": request_id})
            await response(scope, receive, send_with_headers)
        finally:
            request_id_var.reset(token)


class BodySizeLimitMiddleware:
    """Rejects request bodies larger than ``max_bytes`` with 413, declared or streamed."""

    def __init__(self, app: ASGIApp, *, max_bytes: int = DEFAULT_MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            try:
                too_large = int(declared) > self.max_bytes
            except ValueError:
                response = error_response(400, message="The Content-Length header is not a number.")
                await response(scope, receive, send)
                return
            if too_large:
                await error_response(413)(scope, receive, send)
                return
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise HTTPException(status_code=413)
            return message

        await self.app(scope, limited_receive, send)
