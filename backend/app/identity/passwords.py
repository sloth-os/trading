"""Which new passwords are refused because they are easy to guess.

The length is not decided here (``SQ_PASSWORD_MIN_LENGTH``). There are no rules about kinds of characters: they make
passwords harder to remember, not harder to guess. Everything is compared in lower case.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Final

__all__ = ["common_passwords", "weakness"]

PRODUCT_NAME: Final = "SlothQuant"
_LIST_FILE: Final = Path(__file__).with_name("common_passwords.txt")
#: "Little added": a known word and fewer further characters than this is as easy to guess as the word.
_LITTLE: Final = 6
#: Shorter names are part of too many good passwords.
_SHORTEST_NAME: Final = 3
_SHORTEST_RUN: Final = 3
_SEPARATORS: Final = str.maketrans("", "", " -_./")
#: Digits, the alphabet, and the rows and columns of common keyboards.
_ROWS: Final = (
    "01234567890123456789",
    "abcdefghijklmnopqrstuvwxyz",
    *("qwertyuiop", "asdfghjkl", "zxcvbnm"),
    *("qwertzuiop", "yxcvbnm"),
    *("azertyuiop", "qsdfghjklm", "wxcvbn"),
    *("1qaz", "2wsx", "3edc", "4rfv", "5tgb", "6yhn", "7ujm"),
    *("1qay", "6zhn", "1aqw", "2zsx"),
)
_SEQUENCES: Final = _ROWS + tuple(row[::-1] for row in _ROWS)


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    """The list of common passwords (8 or more characters, lower case). Its first lines name source and licence."""
    lines = _LIST_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(line for line in lines if line and not line.startswith("# "))


def weakness(password: str, *, username: str = "", email: str | None = None, product: str = PRODUCT_NAME) -> str | None:
    """Why ``password`` is refused, as the end of a sentence that begins with "The password", or ``None``."""
    text = password.strip().lower()
    if len(set(text)) <= 1:
        return "must not be one repeated character"
    if text in common_passwords():
        return "must not be one of the most common passwords, which are tried first"
    if _is_plain_run(text.translate(_SEPARATORS)):
        return "must not be a plain sequence of digits, letters or neighbouring keys"
    if _is_repeated_piece(text.translate(_SEPARATORS)):
        return "must not be the same few characters again and again"
    if _core(text) in common_passwords() and len(text) - len(_core(text)) < _LITTLE:
        return "must not be one of the most common passwords with little added"
    for names, message in (
        ((product, PRODUCT_NAME), "must not be the name of this platform with little added"),
        ((username,), "must not be your user name with little added"),
        (((email or "").partition("@")[0],), "must not be the name in your e-mail address with little added"),
    ):
        if any(_is_little_more_than(text, name) for name in names):
            return message
    return None


def _core(text: str) -> str:
    """``text`` without the digits and signs in front of and behind it."""
    letters = [index for index, char in enumerate(text) if char.isalpha()]
    return text[letters[0] : letters[-1] + 1] if letters else ""


def _is_little_more_than(text: str, name: str) -> bool:
    name = name.strip().lower().translate(_SEPARATORS)
    text = text.translate(_SEPARATORS)
    if len(name) < _SHORTEST_NAME or name not in text:
        return False
    rest = text.replace(name, "")
    return len(rest) < _LITTLE or _is_plain_run(rest)


def _is_repeated_piece(text: str) -> bool:
    """Whether ``text`` is one short or common piece, repeated: ``blahblahblah``, ``1313131313``, ``sunshinesunshine``."""
    length = (text + text).find(text, 1) if text else 0
    return 0 < length < len(text) and (length < _LITTLE or text[:length] in common_passwords())


def _is_plain_run(text: str) -> bool:
    """Whether ``text`` consists of nothing but pieces like ``1234``, ``fedc``, ``qwert`` or ``aaaa``."""
    return bool(text) and all(length >= _SHORTEST_RUN for length in _runs(text))


def _runs(text: str) -> Iterator[int]:
    """Lengths of the longest sequences ``text`` can be cut into from left to right."""
    start = 0
    while start < len(text):
        length = max(_repeated(text, start), *(_shared(text, start, row) for row in _SEQUENCES))
        yield length
        start += length


def _repeated(text: str, start: int) -> int:
    length = 1
    while start + length < len(text) and text[start + length] == text[start]:
        length += 1
    return length


def _shared(text: str, start: int, row: str) -> int:
    """How many characters from ``start`` on stand in ``row`` in the same order."""
    at = row.find(text[start])
    if at < 0:
        return 0
    length = 1
    while start + length < len(text) and at + length < len(row) and text[start + length] == row[at + length]:
        length += 1
    return length
