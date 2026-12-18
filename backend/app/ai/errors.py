"""How failures of the model layer are presented to API callers."""

from __future__ import annotations

from app.core.errors import AppError, Conflict, RateLimited, UpstreamError, ValidationFailed
from app.llm.types import LLMError, LLMErrorKind

__all__ = ["llm_app_error"]


def llm_app_error(error: LLMError) -> AppError:
    """The API error for a model-layer failure.

    ``error.message`` is already redacted by the wire layer. Upstream failures answer 502
    ``llm_upstream_error`` with the failure class in ``details.kind`` so that clients can show a hint;
    the platform's own budget answers 429 and configuration problems 409.
    """
    details = {"kind": error.kind.value, "status": error.status}
    if error.kind is LLMErrorKind.CONFIG:
        return Conflict(error.message, code="llm_provider_misconfigured", details=details)
    if error.kind is LLMErrorKind.BUDGET:
        return RateLimited(error.message, code="llm_budget_exceeded", details=details)
    if error.kind is LLMErrorKind.CONTEXT_LENGTH:
        return ValidationFailed(error.message, code="llm_context_too_long", details=details)
    if error.kind in (LLMErrorKind.STRUCTURED_OUTPUT, LLMErrorKind.OUTPUT_TRUNCATED):
        return UpstreamError(
            "The model did not produce a usable answer. Try again, or use a more capable model.",
            code="llm_invalid_output",
            details=details,
        )
    return UpstreamError(f"The model endpoint failed: {error.message}", code="llm_upstream_error", details=details)
