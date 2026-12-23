"""The error envelope.

Every error leaves the API as ``{"error": {"code", "message", "details"?}}``. Codes are stable; messages
are for people. Unexpected exceptions are rendered by the request middleware (see
:mod:`app.api.middleware`) with the same envelope and never expose internals.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from app.api.refusals import RefusalLog
from app.api.schemas.common import ErrorEnvelope
from app.core.errors import AppError
from app.db.postgres import DatabaseUnavailable

__all__ = ["ERROR_RESPONSES", "error_response", "install_error_handlers"]

log = logging.getLogger(__name__)

_STATUS_CODES: Final[dict[int, tuple[str, str]]] = {
    400: ("bad_request", "The request is malformed."),
    401: ("not_authenticated", "Authentication is required."),
    403: ("forbidden", "You are not allowed to do that."),
    404: ("not_found", "Not found."),
    405: ("method_not_allowed", "This method is not allowed here."),
    406: ("not_acceptable", "The requested representation is not available."),
    408: ("request_timeout", "The request took too long."),
    413: ("payload_too_large", "The request body is too large."),
    415: ("unsupported_media_type", "This content type is not supported."),
    422: ("validation_failed", "The request is not valid."),
    429: ("rate_limited", "Too many requests, slow down."),
    500: ("internal_error", "Something went wrong on the server."),
    503: ("service_unavailable", "The service is temporarily unavailable."),
}

#: OpenAPI declaration of the error envelope, attached to every API route.
ERROR_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    "4XX": {"model": ErrorEnvelope, "description": "The request was rejected; see `error.code`."},
    "5XX": {"model": ErrorEnvelope, "description": "The server or an upstream service failed."},
}


def error_response(
    status_code: int,
    code: str | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build an envelope response. ``code`` and ``message`` default to the standard ones of the status."""
    default_code, default_message = _STATUS_CODES.get(status_code, (f"http_{status_code}", "The request failed."))
    body: dict[str, Any] = {"code": code or default_code, "message": message or default_message}
    if details:
        body["details"] = details
    return JSONResponse({"error": body}, status_code=status_code, headers=headers)


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    refusals: RefusalLog = request.app.state.refusals
    refusals.note(request, exc.status_code, exc.code)
    return JSONResponse(exc.to_dict(), status_code=exc.status_code, headers=exc.headers or None)


async def _handle_database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    log.warning("%s %s: %s", request.method, request.url.path, exc)
    return error_response(
        503,
        "database_unavailable",
        "The database is not reachable at the moment. Try again shortly, and look first whether your last change was "
        "carried out.",
        headers={"Retry-After": "5"},
    )


async def _handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    fields = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg", "invalid value")).removeprefix("Value error, ")
        # The rejected input is deliberately not echoed: it may be a password or a key.
        fields.append({"field": location, "message": message, "type": str(error.get("type", "value_error"))})
    return error_response(422, details={"fields": fields})


async def _handle_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    headers = dict(exc.headers) if exc.headers else None
    # Starlette's own details ("Not Found", "Method Not Allowed") add nothing to the standard message.
    return error_response(exc.status_code, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    app.state.refusals = RefusalLog()
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(DatabaseUnavailable, _handle_database_unavailable)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
