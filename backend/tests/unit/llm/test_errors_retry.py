"""Error classification, redaction and the retry policy."""

from __future__ import annotations

import random
import ssl
import time
from typing import Any

import httpx2
import pytest

from app.llm.errors import (
    ProviderError,
    Redactor,
    error_from_body,
    error_from_status,
    extract_error_fields,
    has_error_body,
    map_exception,
    offending_param,
    protocol_error,
)
from app.llm.guard import EgressBlocked
from app.llm.retry import BACKGROUND, INTERACTIVE, RetryPolicy, parse_retry_after
from app.llm.types import LLMError, LLMErrorKind

KEY = "sk-live-9f8e7d6c5b4a39281706"
REDACTOR = Redactor(KEY)


@pytest.mark.parametrize(
    ("status", "body", "kind", "retryable"),
    [
        (401, {"error": {"message": "Incorrect API key provided", "code": "invalid_api_key"}}, "auth", False),
        (403, {"error": {"message": "Country not supported"}}, "auth", False),
        (403, {"error": {"message": "Insufficient balance", "code": "insufficient_balance"}}, "quota", False),
        (402, "Payment Required", "quota", False),
        (404, {"error": {"message": "The model `nope` does not exist", "code": "model_not_found"}}, "not_found", False),
        (404, {"error": {"message": "API key not valid. Please pass a valid API key."}}, "auth", False),
        (
            400,
            {"error": {"message": "Invalid value for 'temperature'", "param": "temperature"}},
            "invalid_request",
            False,
        ),
        (400, {"error": {"message": "This model's maximum context length is 8192 tokens"}}, "context_length", False),
        (400, {"error": {"code": "context_length_exceeded", "message": "too big"}}, "context_length", False),
        (413, {"error": {"type": "request_too_large", "message": "Request too large"}}, "context_length", False),
        (
            422,
            {"detail": [{"loc": ["body", "stream_options"], "msg": "extra fields not permitted"}]},
            "invalid_request",
            False,
        ),
        (429, {"error": {"message": "Rate limit reached", "type": "rate_limit_error"}}, "rate_limit", True),
        (429, {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}}, "quota", False),
        (500, "<html><body>Internal Server Error</body></html>", "server", True),
        (503, {"message": "Service unavailable"}, "overloaded", True),
        (529, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, "overloaded", True),
        (307, "", "config", False),
    ],
)
def test_status_and_body_classification(status: int, body: Any, kind: str, retryable: bool) -> None:
    error = error_from_status(status, body, {}, redactor=REDACTOR, host="llm.example.test")
    assert error.kind is LLMErrorKind(kind)
    assert error.retryable is retryable
    assert error.status == status


def test_error_fields_are_read_from_every_known_body_shape() -> None:
    assert extract_error_fields({"error": {"message": "m", "code": 7, "type": "t", "param": "p"}}).code == "7"
    assert extract_error_fields({"error": "plain string"}).message == "plain string"
    assert extract_error_fields({"message": "top level", "code": "c"}).message == "top level"
    assert extract_error_fields({"detail": "FastAPI style"}).message == "FastAPI style"
    listed = extract_error_fields({"detail": [{"loc": ["body", "stream_options"], "msg": "extra fields"}]})
    assert listed.message == "body.stream_options: extra fields" and listed.param == "stream_options"
    assert extract_error_fields([{"error": {"message": "first of a list"}}]).message == "first of a list"
    assert extract_error_fields("not json at all").message == "not json at all"
    assert extract_error_fields(None, "raw fallback").message == "raw fallback"
    assert has_error_body({"error": {"message": "x"}}) and has_error_body({"type": "error"})
    assert not has_error_body({"choices": []}) and not has_error_body({"error": None}) and not has_error_body("x")


def test_errors_without_a_status_are_classified_by_code_type_and_wording() -> None:
    def kind(body: Any, **options: Any) -> LLMErrorKind:
        return error_from_body(body, redactor=REDACTOR, **options).kind

    assert kind({"error": {"message": "bad key", "code": 401}}) is LLMErrorKind.AUTH
    assert kind({"error": {"message": "Rate limit exceeded", "code": 429}}) is LLMErrorKind.RATE_LIMIT
    assert kind({"type": "error", "error": {"type": "overloaded_error", "message": "x"}}) is LLMErrorKind.OVERLOADED
    assert kind({"error": {"message": "Your credit balance is too low"}}) is LLMErrorKind.QUOTA
    assert kind({"error": {"message": "prompt is too long: 250000 tokens"}}) is LLMErrorKind.CONTEXT_LENGTH
    assert kind({"error": {"message": "mystery"}}) is LLMErrorKind.PROTOCOL
    in_stream = error_from_body({"error": {"message": "mystery"}}, redactor=REDACTOR, in_stream=True)
    assert in_stream.kind is LLMErrorKind.SERVER and in_stream.retryable


def test_headers_request_id_retry_after_and_should_retry() -> None:
    headers = {"retry-after": "7", "request-id": "req_123", "x-should-retry": "false"}
    error = error_from_status(429, {"error": {"message": "slow down"}}, headers, redactor=REDACTOR)
    assert error.retry_after == 7.0 and error.request_id == "req_123"
    assert error.retryable is False  # the server said not to
    assert parse_retry_after({"Retry-After": "7"}) == 7.0
    assert parse_retry_after({"retry-after-ms": "1500", "retry-after": "9"}) == 1.5
    assert parse_retry_after({"retry-after": "Wed, 21 Oct 2015 07:28:10 GMT"}, now=lambda: 1445412480.0) == 10.0
    assert parse_retry_after({}) is None and parse_retry_after({"retry-after": "soon"}) is None
    assert parse_retry_after({"retry-after": "nan"}) is None and parse_retry_after({"retry-after": "-3"}) == 0.0


def test_redaction_of_the_exact_key_key_like_text_and_control_characters() -> None:
    body = {
        "error": {
            "message": f"Incorrect API key provided: {KEY}. Also seen: Bearer abcdefghijklmnop123456 and "
            "sk-proj-AAAABBBBCCCCDDDDEEEEFFFF\x1b[31m\nnext line",
            "code": KEY,
        }
    }
    error = error_from_status(401, body, {}, redactor=REDACTOR, host="llm.example.test")
    for text in (error.message, error.provider_message, error.provider_code or "", str(error), repr(error.to_dict())):
        assert KEY not in text and "abcdefghijklmnop123456" not in text and "AAAABBBBCCCCDDDDEEEEFFFF" not in text
        assert "\x1b" not in text and "\n" not in text
    assert "llm.example.test" in error.message and "Provider message:" in error.message

    assert Redactor("abc")("abc is too short to be treated as a secret") == "abc is too short to be treated as a secret"
    long_text = Redactor().clean("x" * 1000)
    assert len(long_text) == 300 and long_text.endswith("…")
    jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkw.SflKxwRJSMeKKF2QT4fwpMeJf36"
    assert jwt not in Redactor()(f"token {jwt} rejected")


def test_a_key_at_the_cut_of_a_long_message_is_masked_as_a_whole() -> None:
    """Truncation comes after redaction: otherwise the first half of a key would survive it."""
    key = "0123456789abcdefghijklmnopqrstuvwxyz"
    for start in range(255, 300):
        page = "x" * start + " " + key + " is not a valid key"
        for body in (page, f"<html><body>{page}</body></html>"):
            error = error_from_status(500, body, {"x-request-id": f"req-{key}"}, redactor=Redactor(key))
            shown = str(error.to_dict()) + error.provider_message
            assert key[:8] not in shown, (start, body[:10])


@pytest.mark.parametrize(
    "body", [">" + "<" * 2_000_000, "<script" * 400_000 + ">", {"error": {"message": "max " * 1_000_000}}]
)
def test_a_hostile_error_body_does_not_occupy_the_event_loop(body: Any) -> None:
    started = time.perf_counter()
    error_from_status(500, body, {}, redactor=REDACTOR)
    assert time.perf_counter() - started < 1.0


def test_offending_parameter_detection() -> None:
    sent = {
        "response_format",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "stream_options",
        "max_completion_tokens",
        "max_tokens",
        "temperature",
    }
    unsupported = "Unsupported parameter: 'max_completion_tokens' is not supported with this model."
    assert offending_param(400, unsupported, sent, "max_completion_tokens") == "max_completion_tokens"
    assert offending_param(400, unsupported, sent) == "max_completion_tokens"  # not mistaken for max_tokens
    assert offending_param(400, "Unrecognized request argument supplied: parallel_tool_calls", sent) == (
        "parallel_tool_calls"
    )
    assert offending_param(422, "body.stream_options: extra fields not permitted", sent) == "stream_options"
    assert offending_param(400, "not supported", sent, "response_format.json_schema") == "response_format"
    assert offending_param(400, "messages: prompt is too long", sent) is None
    assert offending_param(401, "temperature is wrong", sent) is None  # never on authentication errors
    assert offending_param(500, "temperature is wrong", sent) is None
    assert offending_param(400, "thinking.type.disabled is not supported", {"temperature"}) is None  # was not sent
    assert offending_param(None, "temperature is wrong", sent) is None


def test_sdk_and_transport_exceptions_map_to_kinds() -> None:
    request = httpx2.Request("POST", "https://llm.example.test/v1/chat/completions")

    def mapped(exc: BaseException) -> LLMError:
        return map_exception(exc, redactor=REDACTOR, host="llm.example.test")

    assert mapped(httpx2.ReadTimeout("slow", request=request)).kind is LLMErrorKind.TIMEOUT
    refused = mapped(httpx2.ConnectError("All connection attempts failed", request=request))
    assert refused.kind is LLMErrorKind.CONNECTION and refused.retryable and "llm.example.test" in refused.message
    cut = mapped(httpx2.RemoteProtocolError("peer closed connection", request=request))
    assert cut.kind is LLMErrorKind.PROTOCOL and cut.retryable

    certificate = httpx2.ConnectError("TLS failed", request=request)
    certificate.__cause__ = ssl.SSLCertVerificationError("certificate verify failed")
    assert mapped(certificate).kind is LLMErrorKind.CONNECTION and not mapped(certificate).retryable

    try:
        import json

        json.loads("{broken")
    except ValueError as exc:
        assert mapped(exc).kind is LLMErrorKind.PROTOCOL

    wrapped = RuntimeError("wrapper")
    wrapped.__cause__ = EgressBlocked("not allowed")
    assert mapped(wrapped).kind is LLMErrorKind.EGRESS_BLOCKED and not mapped(wrapped).retryable
    unknown = mapped(KeyError("surprise"))
    assert unknown.kind is LLMErrorKind.PROTOCOL and not unknown.retryable


def _error(kind: str, **fields: Any) -> ProviderError:
    return ProviderError(kind, "x", retryable=fields.pop("retryable", True), **fields)


def test_retry_policy_decisions() -> None:
    rng = random.Random(7).random
    policy = INTERACTIVE
    assert policy.max_attempts == 3 and BACKGROUND.max_attempts == 5

    delays = [policy.backoff(index, rng=rng) for index in range(6)]
    for index, delay in enumerate(delays):
        ceiling = min(8.0, 0.5 * 2**index)
        assert delay is not None and ceiling / 2 <= delay <= ceiling

    transient = _error("overloaded")
    assert policy.next_delay(transient, attempt=1, emitted=False, rng=rng) is not None
    assert policy.next_delay(transient, attempt=2, emitted=False, rng=rng) is not None
    assert policy.next_delay(transient, attempt=3, emitted=False, rng=rng) is None  # attempts exhausted
    assert policy.next_delay(transient, attempt=1, emitted=True, rng=rng) is None  # output was forwarded
    assert policy.next_delay(transient, attempt=1, emitted=False, remaining=0.01, rng=rng) is None  # deadline
    assert policy.next_delay(_error("auth", retryable=False), attempt=1, emitted=False, rng=rng) is None
    assert policy.next_delay(_error("rate_limit", retryable=False), attempt=1, emitted=False, rng=rng) is None
    blocked = EgressBlocked("no")
    assert policy.next_delay(blocked, attempt=1, emitted=False, rng=rng) is None

    honoured = policy.next_delay(_error("rate_limit", retry_after=5.0), attempt=1, emitted=False, rng=rng)
    assert honoured is not None and 5.0 <= honoured <= 5.25
    assert policy.next_delay(_error("rate_limit", retry_after=3600.0), attempt=1, emitted=False, rng=rng) is None

    malformed = protocol_error("empty body")
    assert policy.next_delay(malformed, attempt=1, emitted=False, rng=rng) == 0.0
    assert policy.next_delay(malformed, attempt=2, emitted=False, protocol_retries_used=1, rng=rng) is None
    assert RetryPolicy(max_attempts=1).next_delay(transient, attempt=1, emitted=False, rng=rng) is None
