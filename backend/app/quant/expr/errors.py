"""The errors of the expression language."""

from __future__ import annotations


class ExprError(ValueError):
    """An expression is malformed, ill-typed or cannot be evaluated.

    ``message`` is written for the author of the expression (a person or a language model) and names the
    offending construct. ``position`` is the zero-based character offset in the expression text the message
    refers to, or ``None`` when no single place is responsible.
    """

    def __init__(self, message: str, position: int | None = None) -> None:
        super().__init__(message if position is None else f"{message} (at position {position})")
        self.message = message
        self.position = position


class EvaluationStopped(Exception):
    """The caller asked to stop an evaluation (cancelled, or out of time)."""
