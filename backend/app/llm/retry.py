"""The single retry policy of the LLM layer.

Both SDKs run with ``max_retries=0``; the adapters ask :class:`RetryPolicy` whether and when to try again.
The rules (``docs/design/05-llm-gateway.md`` §5):

* only transient failures are retried (:attr:`LLMError.retryable`), with exponential back-off and jitter;
* a server-provided ``Retry-After`` is honoured up to :attr:`RetryPolicy.max_retry_after`; a longer wait is
  surfaced instead of holding the request;
* a malformed response (``protocol``) is retried once;
* nothing is retried after output of the call was forwarded, or when the wait would pass the deadline.
"""

from __future__ import annotations

import email.utils
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.llm.types import LLMError, LLMErrorKind

__all__ = [
    "BACKGROUND",
    "INTERACTIVE",
    "NEVER_RETRY_STATUS",
    "RETRYABLE_KINDS",
    "RETRYABLE_STATUS",
    "RetryPolicy",
    "parse_retry_after",
]

RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})
NEVER_RETRY_STATUS = frozenset({400, 401, 402, 403, 404, 405, 413, 422})
RETRYABLE_KINDS = frozenset(
    {
        LLMErrorKind.RATE_LIMIT,
        LLMErrorKind.OVERLOADED,
        LLMErrorKind.SERVER,
        LLMErrorKind.CONNECTION,
        LLMErrorKind.TIMEOUT,
        LLMErrorKind.PROTOCOL,
    }
)

_RETRY_AFTER_JITTER_SECONDS = 0.25


def parse_retry_after(headers: Mapping[str, str], *, now: Callable[[], float] = time.time) -> float | None:
    """Seconds the server asked to wait: ``retry-after-ms``, or ``retry-after`` as seconds or HTTP date."""
    lowered = {str(name).lower(): str(value) for name, value in headers.items()}
    try:
        if "retry-after-ms" in lowered:
            seconds = float(lowered["retry-after-ms"]) / 1000.0
        else:
            raw = lowered.get("retry-after")
            if raw is None:
                return None
            try:
                seconds = float(raw)
            except ValueError:
                seconds = email.utils.parsedate_to_datetime(raw).timestamp() - now()
    except (ValueError, TypeError, OverflowError):
        return None
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return None
    return max(0.0, seconds)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """When to repeat an upstream request. ``max_attempts`` counts the first try."""

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    #: A longer server-requested wait is not honoured: the error is surfaced with ``retry_after`` set.
    max_retry_after: float = 30.0
    #: How often a malformed or truncated response is retried.
    protocol_retries: int = 1

    def backoff(
        self, retry_index: int, *, retry_after: float | None = None, rng: Callable[[], float]
    ) -> float | None:
        """Seconds to wait before retry number ``retry_index`` (0-based); ``None`` = do not retry."""
        if retry_after is not None:
            if retry_after > self.max_retry_after:
                return None
            return max(0.0, retry_after) + _RETRY_AFTER_JITTER_SECONDS * rng()
        return min(self.max_delay, self.base_delay * (2.0**retry_index)) * (0.5 + 0.5 * rng())

    def next_delay(
        self,
        error: LLMError,
        *,
        attempt: int,
        emitted: bool,
        protocol_retries_used: int = 0,
        remaining: float | None = None,
        rng: Callable[[], float],
    ) -> float | None:
        """Seconds to wait before another attempt after ``error``, or ``None`` to give up.

        ``attempt`` is the number of attempts made so far (1 after the first failure), ``emitted`` says
        whether output of this call was already forwarded, ``remaining`` is the time left until the
        call's deadline.
        """
        if emitted or not error.retryable or error.kind not in RETRYABLE_KINDS:
            return None
        if attempt >= self.max_attempts:
            return None
        if error.kind is LLMErrorKind.PROTOCOL:
            if protocol_retries_used >= self.protocol_retries:
                return None
            delay: float | None = 0.0
        else:
            delay = self.backoff(attempt - 1, retry_after=error.retry_after, rng=rng)
        if delay is None:
            return None
        if remaining is not None and delay >= remaining:
            return None
        return delay


INTERACTIVE = RetryPolicy(max_attempts=3)
BACKGROUND = RetryPolicy(max_attempts=5)
