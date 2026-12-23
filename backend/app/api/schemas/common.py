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

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, WithJsonSchema, model_validator

from app.core.clock import ensure_utc, iso_z
from app.core.money import to_text
from app.quant.metrics import MIN_RATIO_RETURNS

__all__ = [
    "ApiModel",
    "DailyRatio",
    "DecimalStr",
    "ErrorBody",
    "ErrorEnvelope",
    "FieldError",
    "Message",
    "Page",
    "RequestModel",
    "UtcDateTime",
]


#: Levels of objects and lists in a request. Pydantic sends no answer with more than about 250.
MAX_NESTING = 100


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

#: A figure computed from the distribution of daily returns.
DailyRatio = Annotated[
    float | None,
    Field(description=f"Null when it is undefined and for a history of fewer than {MIN_RATIO_RETURNS} daily returns."),
]


class RequestModel(BaseModel):
    """Base of request bodies: unknown fields are an error, strings are not coerced from numbers, and all
    text is valid Unicode."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    @model_validator(mode="before")
    @classmethod
    def _valid_unicode(cls, data: Any) -> Any:
        """JSON can spell half of a surrogate pair (``"\\ud800"``). Pydantic accepts it in plain strings and
        free-form objects; once stored, no answer that contains it could be sent any more, and neither one that is
        nested too deeply. The null character cannot be stored in every database."""
        pending: list[tuple[Any, int]] = [(data, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > MAX_NESTING:
                raise ValueError(f"the document is nested more than {MAX_NESTING} levels deep")
            if isinstance(value, str):
                if not value.isascii() and any("\ud800" <= char <= "\udfff" for char in value):
                    raise ValueError("the text is not valid Unicode")
                if "\0" in value:
                    raise ValueError("the text contains a null character")
            elif isinstance(value, dict):
                pending.extend((key, depth) for key in value)
                pending.extend((item, depth + 1) for item in value.values())
            elif isinstance(value, list):
                pending.extend((item, depth + 1) for item in value)
        return data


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
