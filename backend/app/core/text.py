"""Texts for people."""

from __future__ import annotations

__all__ = ["counted"]


def counted(number: int, noun: str) -> str:
    """``1 order``, ``2 orders``: for nouns that take an s."""
    return f"{number:,} {noun}{'' if number == 1 else 's'}"
