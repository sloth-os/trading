"""Building blocks shared by every router's schemas.

* :class:`RequestModel` rejects unknown fields (the API answers 422 for them).
* :class:`ApiModel` is the base of response models and reads ORM rows directly.
* :data:`DecimalStr` serializes exact numbers as strings (``"1250.00"``), :data:`UtcDateTime` serializes
  timestamps as ISO 8601 UTC with a ``Z`` suffix.
* :class:`Page` is the list envelope, :class:`ErrorEnvelope` the error envelope.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer, WithJsonSchema

from app.core.clock import ensure_utc, iso_z
from app.core.money import to_text

__all__ = [
    "ApiModel",
    "DecimalStr",
    "ErrorBody",
    "ErrorEnvelope",
    "FieldError",
    "Message",
    "Page",
    "RequestModel",
    "UtcDateTime",
]


def _finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("must be a finite number")
    return value


#: An exact decimal. Accepts a string or number on input, always serialized as a plain decimal string.
DecimalStr = Annotated[
    Decimal,
    AfterValidator(_finite),
    PlainSerializer(to_text, return_type=str),
    WithJsonSchema({"type": "string", "pattern": r"^-?\d+(\.\d+)?$", "examples": ["1250.00"]}),
]

#: A timestamp. Naive input is taken to be UTC; output is ISO 8601 with ``Z``.
UtcDateTime = Annotated[
    datetime,
    AfterValidator(ensure_utc),
    PlainSerializer(iso_z, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]


class RequestModel(BaseModel):
    """Base of request bodies: unknown fields are an error, strings are not coerced from numbers."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class ApiModel(BaseModel):
    """Base of response models; can be built from ORM rows with ``model_validate(row)``."""

    model_config = ConfigDict(from_attributes=True)


class Page[T](ApiModel):
    """One page of a list, newest first. ``next_cursor`` is ``null`` on the last page."""

    items: list[T]
    next_cursor: str | None = None


class Message(ApiModel):
    """A bare acknowledgement."""

    ok: bool = True


class FieldError(ApiModel):
    #: Dotted location, for example ``body.password`` or ``query.limit``.
    field: str
    message: str
    type: str


class ErrorBody(ApiModel):
    #: Stable machine-readable code.
    code: str
    #: Text for people; may change between versions.
    message: str
    details: dict[str, Any] | None = None


class ErrorEnvelope(ApiModel):
    error: ErrorBody
