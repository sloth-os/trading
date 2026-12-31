"""Texts for people."""

from __future__ import annotations

from datetime import date
from typing import Final

__all__ = ["counted", "day_text"]

_MONTHS: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def counted(number: int, noun: str) -> str:
    """``1 order``, ``2 orders``: for nouns that take an s."""
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def day_text(day: date) -> str:
    """``Jan 2, 2020``: a date within a sentence, written as the pages write it, whatever the locale of the server."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"
