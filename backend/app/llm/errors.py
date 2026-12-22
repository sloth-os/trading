"""Mapping of SDK exceptions, HTTP statuses and provider error bodies to :class:`LLMError`.

Provider-originated text is untrusted: before it becomes part of an error message it is stripped of
control characters, truncated and redacted (the exact key in use plus anything that looks like a key).
Classification is primarily by HTTP status; the body refines it (quota versus rate limit, context
length, authentication failures disguised as 400 / 404).
"""

from __future__ import annotations

import json
import logging
import re
import ssl
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx2
import openai
import pydantic

from app.core.logging import redact as redact_key_patterns
from app.llm.retry import RETRYABLE_KINDS, parse_retry_after
from app.llm.types import LLMError, LLMErrorKind

__all__ = [
    "ErrorFields",
    "ProviderError",
    "Redactor",
    "classify_status",
    "error_from_body",
    "error_from_status",
    "extract_error_fields",
    "has_error_body",
    "map_exception",
    "offending_param",
    "protocol_error",
]

log = logging.getLogger(__name__)

_MAX_PROVIDER_MESSAGE = 300
#: Only the start of an error text is examined: a hostile body may be megabytes of input that is slow to
#: match. Far more than is shown, so that redaction sees whole keys before the final cut.
_MAX_EXAMINED = 8000
_MAX_DETAILS = 20
_MIN_SECRET_LENGTH = 6
_MASK = "***"

_EXTRA_KEY_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"\b((?:sk|pk|rk|gsk|xai|pplx|hf|fw|csk|nvapi|or)[-_][A-Za-z0-9]{2})[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\b(AIza[A-Za-z0-9_\-]{2})[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(eyJ[A-Za-z0-9_\-]{4})[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

_AUTH_WORDING = re.compile(
    r"(?i)api[\s_-]?key|x-api-key|authori[sz]ation|authenticat|unauthori[sz]ed|credential"
    r"|invalid (?:access )?token|token (?:is )?(?:expired|invalid|incorrect)"
)
_CONTEXT_WORDING = re.compile(
    r"(?i)context[ _]length|context window|maximum context|max(?:imum)? (?:input|prompt) (?:length|tokens)"
    r"|too many (?:input )?tokens|prompt is too long|input is too long|reduce the length"
    r"|exceeds? the (?:model'?s? )?(?:maximum|max) (?:context|input|token)"
)
_QUOTA_WORDING = re.compile(
    r"(?i)credit balance|insufficient (?:balance|credits?|quota|funds)|exceeded your current quota"
    r"|billing|payment required|spend limit|out of credits?"
)
_QUOTA_CODES = re.compile(
    r"(?i)insufficient_quota|credit_balance|billing|payment_required|spend_limit|usage_limit|insufficient_balance"
)

_CODE_KINDS: dict[str, LLMErrorKind] = {
    "overloaded_error": LLMErrorKind.OVERLOADED,
    "overloaded": LLMErrorKind.OVERLOADED,
    "unavailable_error": LLMErrorKind.OVERLOADED,
    "service_unavailable": LLMErrorKind.OVERLOADED,
    "engine_overloaded": LLMErrorKind.OVERLOADED,
    "rate_limit_error": LLMErrorKind.RATE_LIMIT,
    "rate_limit_exceeded": LLMErrorKind.RATE_LIMIT,
    "rate_limited": LLMErrorKind.RATE_LIMIT,
    "too_many_requests": LLMErrorKind.RATE_LIMIT,
    "authentication_error": LLMErrorKind.AUTH,
    "invalid_api_key": LLMErrorKind.AUTH,
    "incorrect_api_key_error": LLMErrorKind.AUTH,
    "permission_error": LLMErrorKind.AUTH,
    "permission_denied": LLMErrorKind.AUTH,
    "unauthorized": LLMErrorKind.AUTH,
    "not_found_error": LLMErrorKind.NOT_FOUND,
    "model_not_found": LLMErrorKind.NOT_FOUND,
    "invalid_request_error": LLMErrorKind.INVALID_REQUEST,
    "bad_request": LLMErrorKind.INVALID_REQUEST,
    "context_length_exceeded": LLMErrorKind.CONTEXT_LENGTH,
    "request_too_large": LLMErrorKind.CONTEXT_LENGTH,
    "api_error": LLMErrorKind.SERVER,
    "server_error": LLMErrorKind.SERVER,
    "internal_error": LLMErrorKind.SERVER,
    "internal_server_error": LLMErrorKind.SERVER,
    "timeout_error": LLMErrorKind.TIMEOUT,
    "timeout": LLMErrorKind.TIMEOUT,
    "billing_error": LLMErrorKind.QUOTA,
    "insufficient_quota": LLMErrorKind.QUOTA,
}

#: Request parameters whose rejection can be answered by sending the request again without them.
_DEGRADABLE_PARAMS = frozenset(
    {
        "response_format",
        "json_schema",
        "parallel_tool_calls",
        "disable_parallel_tool_use",
        "stream_options",
        "tool_choice",
        "max_completion_tokens",
        "max_tokens",
        "reasoning_effort",
        "reasoning_content",
        "temperature",
        "top_p",
        "stop",
        "stop_sequences",
        "strict",
        "thinking",
        "signature",
        "redacted_thinking",
        "output_config",
        "developer",
        "fallbacks",
        "anthropic-version",
        "anthropic-beta",
        "tools",
    }
)


class Redactor:
    """Removes secrets from text: the exact values given, then anything shaped like an API key."""

    def __init__(self, *secrets: str) -> None:
        unique = {secret for secret in secrets if secret and len(secret) >= _MIN_SECRET_LENGTH}
        self._secrets = sorted(unique, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, _MASK)
        text = redact_key_patterns(text)
        for pattern in _EXTRA_KEY_PATTERNS:
            text = pattern.sub(lambda match: match.group(1) + _MASK, text)
        return text

    def clean(self, text: str, *, limit: int = _MAX_PROVIDER_MESSAGE) -> str:
        """Provider text made safe to show: control characters removed, redacted, truncated."""
        flattened = _CONTROL_CHARACTERS.sub(" ", text).strip()
        redacted = self(flattened)
        return redacted if len(redacted) <= limit else redacted[: limit - 1].rstrip() + "…"


class ProviderError(LLMError):
    """An :class:`LLMError` that originated from a provider response.

    ``param`` is the request parameter the provider's structured error names (if any) and
    ``provider_message`` the redacted provider text; both drive parameter degradation.
    """

    def __init__(
        self,
        kind: LLMErrorKind | str,
        message: str,
        *,
        status: int | None = None,
        provider_code: str | None = None,
        request_id: str | None = None,
        retry_after: float | None = None,
        retryable: bool = False,
        param: str | None = None,
        provider_message: str = "",
    ) -> None:
        super().__init__(
            kind,
            message,
            status=status,
            provider_code=provider_code,
            request_id=request_id,
            retry_after=retry_after,
            retryable=retryable,
        )
        self.param = param
        self.provider_message = provider_message


@dataclass(frozen=True, slots=True)
class ErrorFields:
    """What could be read from a provider error body."""

    message: str = ""
    code: str = ""
    type: str = ""
    param: str = ""


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value[:_MAX_EXAMINED]
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _detail_text(detail: Any) -> str:
    if isinstance(detail, str):
        return _text(detail)
    if isinstance(detail, list):
        parts: list[str] = []
        for item in detail[:_MAX_DETAILS]:
            if isinstance(item, dict):
                location = item.get("loc")
                where = ".".join(str(piece) for piece in location) if isinstance(location, list) else ""
                text = _text(item.get("msg")) or _text(item.get("message"))
                parts.append(f"{where}: {text}" if where and text else text or where)
            elif isinstance(item, str):
                parts.append(_text(item))
        return "; ".join(part for part in parts if part)
    return ""


def extract_error_fields(body: Any, raw_text: str = "") -> ErrorFields:
    """Read message, code, type and parameter from the error shapes seen in the wild.

    Message order: ``error.message``; ``error`` as a string; ``message``; ``detail`` (string or list);
    otherwise the start of the raw text. A list-valued body is represented by its first element.
    """
    if isinstance(body, list):
        body = body[0] if body else None
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode("utf-8", "replace")
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except (ValueError, RecursionError):  # not JSON, or nested beyond the interpreter's limit
            return ErrorFields(message=raw_text or _strip_markup(body))
        if not isinstance(parsed, (dict, list)):
            return ErrorFields(message=_text(body))
        return extract_error_fields(parsed, raw_text)
    if not isinstance(body, dict):
        return ErrorFields(message=raw_text)
    error = body.get("error")
    inner: dict[str, Any] = error if isinstance(error, dict) else {}
    message = (
        _text(inner.get("message"))
        or (_text(error) if isinstance(error, str) else "")
        or _text(body.get("message"))
        or _detail_text(body.get("detail"))
        or _text(body.get("msg"))
        or raw_text
    )
    code = _text(inner.get("code")) or _text(body.get("code"))
    kind = _text(inner.get("type")) or (_text(body.get("type")) if body.get("type") != "error" else "")
    param = _text(inner.get("param")) or _text(body.get("param"))
    if not param and isinstance(body.get("detail"), list):
        first = body["detail"][0] if body["detail"] else None
        location = first.get("loc") if isinstance(first, dict) else None
        if isinstance(location, list):
            param = next((str(piece) for piece in location if piece not in ("body", "query", "header")), "")
    return ErrorFields(message=message, code=code, type=kind, param=param)


def has_error_body(body: Any) -> bool:
    """True when a parsed HTTP 200 body is an error object rather than a completion."""
    if not isinstance(body, dict):
        return False
    if body.get("type") == "error":
        return True
    error = body.get("error")
    return bool(error) and isinstance(error, (dict, str))


def _is_quota(fields: ErrorFields) -> bool:
    return bool(_QUOTA_CODES.search(f"{fields.code} {fields.type}") or _QUOTA_WORDING.search(fields.message))


def classify_status(status: int, fields: ErrorFields = ErrorFields()) -> LLMErrorKind:
    """The error kind for an HTTP status, refined by the provider's code, type and wording."""
    text = fields.message
    labels = f"{fields.code} {fields.type}".lower()
    if status == 401:
        return LLMErrorKind.AUTH
    if status == 402:
        return LLMErrorKind.QUOTA
    if status == 403:
        return LLMErrorKind.QUOTA if _is_quota(fields) else LLMErrorKind.AUTH
    if status == 413:
        return LLMErrorKind.CONTEXT_LENGTH
    if status == 429:
        return LLMErrorKind.QUOTA if _is_quota(fields) else LLMErrorKind.RATE_LIMIT
    if status in (400, 404, 405, 422):
        if "context_length" in labels or _CONTEXT_WORDING.search(text):
            return LLMErrorKind.CONTEXT_LENGTH
        if _is_quota(fields):
            return LLMErrorKind.QUOTA
        if _AUTH_WORDING.search(text) or _CODE_KINDS.get(fields.code.lower()) is LLMErrorKind.AUTH:
            return LLMErrorKind.AUTH
        return LLMErrorKind.NOT_FOUND if status in (404, 405) else LLMErrorKind.INVALID_REQUEST
    if status in (503, 529):
        return LLMErrorKind.OVERLOADED
    if 300 <= status < 400:
        return LLMErrorKind.CONFIG
    if status >= 500 or status in (408, 409, 425):
        return LLMErrorKind.SERVER
    return LLMErrorKind.INVALID_REQUEST


def _classify_body(fields: ErrorFields) -> LLMErrorKind | None:
    for label in (fields.code, fields.type):
        lowered = label.lower()
        if lowered.isdigit() and 300 <= int(lowered) <= 599:
            return classify_status(int(lowered), fields)
        if lowered in _CODE_KINDS:
            return _CODE_KINDS[lowered]
    if _is_quota(fields):
        return LLMErrorKind.QUOTA
    if _CONTEXT_WORDING.search(fields.message):
        return LLMErrorKind.CONTEXT_LENGTH
    if _AUTH_WORDING.search(fields.message):
        return LLMErrorKind.AUTH
    return None


def _summary(kind: LLMErrorKind, host: str, status: int | None) -> str:
    where = host or "the endpoint"
    if kind is LLMErrorKind.AUTH:
        return f"The API key was rejected by {where}."
    if kind is LLMErrorKind.NOT_FOUND:
        return f"Model or URL not found on {where}: check the base URL and the model id."
    if kind is LLMErrorKind.CONTEXT_LENGTH:
        return "The conversation is too long for this model."
    if kind is LLMErrorKind.RATE_LIMIT:
        return f"Rate limited by {where}."
    if kind is LLMErrorKind.QUOTA:
        return "The provider account is out of credit or over its spend limit."
    if kind is LLMErrorKind.OVERLOADED:
        return f"{where} is overloaded."
    if kind is LLMErrorKind.SERVER:
        return f"{where} had an internal error" + (f" (HTTP {status})." if status else ".")
    if kind is LLMErrorKind.TIMEOUT:
        return f"{where} did not answer in time."
    if kind is LLMErrorKind.CONNECTION:
        return f"Could not reach {where}."
    if kind is LLMErrorKind.CONFIG:
        return f"{where} answered with a redirect (HTTP {status}); enter the final URL as the base URL."
    if kind is LLMErrorKind.PROTOCOL:
        return "The endpoint returned a response this app cannot read."
    return f"{where} rejected the request" + (f" (HTTP {status})." if status else ".")


def _compose(kind: LLMErrorKind, host: str, status: int | None, provider_message: str) -> str:
    summary = _summary(kind, host, status)
    return f"{summary} Provider message: {provider_message}" if provider_message else summary


def _header(headers: Mapping[str, str] | None, *names: str) -> str:
    if headers is None:
        return ""
    for name in names:
        value = headers.get(name)
        if value:
            return str(value)
    return ""


def _request_id(redactor: Redactor, value: str | None) -> str | None:
    return redactor.clean(value, limit=80) or None if value else None


def error_from_status(
    status: int,
    body: Any,
    headers: Mapping[str, str] | None = None,
    *,
    redactor: Redactor,
    host: str = "",
    raw_text: str = "",
    request_id: str | None = None,
) -> ProviderError:
    """The error for an HTTP error response."""
    fields = extract_error_fields(body, raw_text)
    kind = classify_status(status, fields)
    retryable = kind in RETRYABLE_KINDS and kind is not LLMErrorKind.PROTOCOL
    if _header(headers, "x-should-retry").strip().lower() == "false":
        retryable = False
    provider_message = redactor.clean(fields.message)
    return ProviderError(
        kind,
        _compose(kind, host, status, provider_message),
        status=status,
        provider_code=redactor.clean(fields.code or fields.type, limit=80) or None,
        request_id=_request_id(redactor, request_id or _header(headers, "request-id", "x-request-id")),
        retry_after=parse_retry_after(headers) if headers is not None else None,
        retryable=retryable,
        param=fields.param or None,
        provider_message=provider_message,
    )


def error_from_body(
    body: Any, *, redactor: Redactor, host: str = "", in_stream: bool = False, request_id: str | None = None
) -> ProviderError:
    """The error for an error object without a meaningful HTTP status: an HTTP 200 error body or a
    mid-stream error event. Unclassifiable bodies are ``protocol`` errors, unclassifiable stream errors
    ``server`` errors (both retried only while nothing was forwarded)."""
    fields = extract_error_fields(body)
    kind = _classify_body(fields) or (LLMErrorKind.SERVER if in_stream else LLMErrorKind.PROTOCOL)
    provider_message = redactor.clean(fields.message)
    return ProviderError(
        kind,
        _compose(kind, host, None, provider_message),
        provider_code=redactor.clean(fields.code or fields.type, limit=80) or None,
        request_id=_request_id(redactor, request_id),
        retryable=kind in RETRYABLE_KINDS,
        param=fields.param or None,
        provider_message=provider_message,
    )


def protocol_error(detail: str, *, retryable: bool = True) -> ProviderError:
    """A malformed, empty or truncated response."""
    return ProviderError(
        LLMErrorKind.PROTOCOL,
        f"The endpoint returned a response this app cannot read: {detail}. Is it really compatible with the "
        "selected protocol?",
        retryable=retryable,
    )


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _root_detail(exc: BaseException, redactor: Redactor) -> str:
    """A short, redacted description of the innermost cause (for connection failures)."""
    innermost = list(_chain(exc))[-1]
    text = str(innermost).strip()
    label = type(innermost).__name__
    return redactor.clean(f"{label}: {text}" if text else label, limit=160)


_STATUS_ERRORS = (openai.APIStatusError, anthropic.APIStatusError)
_TIMEOUT_ERRORS = (openai.APITimeoutError, anthropic.APITimeoutError, httpx2.TimeoutException, TimeoutError)
_CONNECTION_ERRORS = (openai.APIConnectionError, anthropic.APIConnectionError, httpx2.TransportError, OSError)
_MALFORMED_ERRORS = (
    openai.APIResponseValidationError,
    anthropic.APIResponseValidationError,
    json.JSONDecodeError,
    pydantic.ValidationError,
    httpx2.DecodingError,
    httpx2.StreamError,
    UnicodeDecodeError,
)
_API_ERRORS = (openai.APIError, anthropic.APIError)
_SDK_ERRORS = (openai.OpenAIError, anthropic.AnthropicError)


def map_exception(exc: BaseException, *, redactor: Redactor, host: str = "") -> LLMError:
    """Translate anything raised while talking to an endpoint into an :class:`LLMError`.

    An :class:`LLMError` anywhere in the cause chain wins (the egress guard raises inside the HTTP
    client and the ``anthropic`` SDK wraps it in a connection error).
    """
    for link in _chain(exc):
        if isinstance(link, LLMError):
            return link
    if isinstance(exc, _STATUS_ERRORS):
        status = exc.status_code
        headers = exc.response.headers
        request_id = getattr(exc, "request_id", None)
        if status < 300:  # an ``event: error`` inside a 200 stream
            return error_from_body(exc.body, redactor=redactor, host=host, in_stream=True, request_id=request_id)
        raw_text = ""
        if exc.body is None or isinstance(exc.body, str):
            raw_text = _plain_text(exc.response)
        return error_from_status(
            status, exc.body, headers, redactor=redactor, host=host, raw_text=raw_text, request_id=request_id
        )
    if isinstance(exc, _MALFORMED_ERRORS):
        return protocol_error(f"malformed data ({type(exc).__name__})")
    if isinstance(exc, _TIMEOUT_ERRORS):
        return ProviderError(LLMErrorKind.TIMEOUT, _summary(LLMErrorKind.TIMEOUT, host, None), retryable=True)
    if isinstance(exc, _CONNECTION_ERRORS):
        certificate = any(isinstance(link, ssl.SSLCertVerificationError) for link in _chain(exc))
        detail = _root_detail(exc, redactor)
        if any(isinstance(link, httpx2.RemoteProtocolError) for link in _chain(exc)):
            return protocol_error(f"the connection was closed early ({detail})")
        return ProviderError(
            LLMErrorKind.CONNECTION,
            f"{_summary(LLMErrorKind.CONNECTION, host, None)} ({detail})",
            retryable=not certificate,
        )
    if isinstance(exc, _API_ERRORS):  # an error object inside the stream
        return error_from_body(exc.body, redactor=redactor, host=host, in_stream=True)
    if isinstance(exc, _SDK_ERRORS):
        return ProviderError(LLMErrorKind.CONFIG, f"The endpoint configuration is unusable: {redactor.clean(str(exc))}")
    log.warning("unexpected %s while calling an LLM endpoint", type(exc).__name__)
    return protocol_error(f"unexpected {type(exc).__name__}", retryable=False)


def _strip_markup(text: str) -> str:
    """The start of a non-JSON body as one line of text, without HTML markup."""
    text = text[:_MAX_EXAMINED]
    if "<" in text and ">" in text:
        text = re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _plain_text(response: httpx2.Response) -> str:
    """Start of a non-JSON error body with markup removed; empty when the body was not read."""
    try:
        return _strip_markup(response.text)
    except (httpx2.ResponseNotRead, httpx2.StreamError, UnicodeDecodeError):
        return ""


def offending_param(status: int | None, message: str, sent: Iterable[str], body_param: str | None = None) -> str | None:
    """Which optional parameter of the request does a 400 / 404 / 422 complain about?

    Only names that were actually sent are candidates. The structured ``param`` field wins; otherwise the
    name must appear as a whole word in the message (longest name first, so ``max_completion_tokens`` is
    not mistaken for ``max_tokens``).
    """
    if status not in (400, 404, 422):
        return None
    candidates = {name for name in sent if name in _DEGRADABLE_PARAMS}
    if body_param:
        root = re.split(r"[.\[]", body_param, maxsplit=1)[0]
        if root in candidates:
            return root
    lowered = (message or "").lower()
    for name in sorted(candidates, key=lambda item: (-len(item), item)):
        if re.search(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", lowered):
            return name
    return None
