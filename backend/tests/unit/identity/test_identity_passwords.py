"""Which new passwords count as easy to guess."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.identity.passwords import common_passwords, weakness

ROOT = Path(__file__).resolve().parents[4]


def test_the_list_is_large_lower_case_and_starts_at_eight_characters() -> None:
    entries = common_passwords()
    assert len(entries) > 40_000
    assert sum(len(entry) >= 10 for entry in entries) >= 3_000  # ASVS 6.2.4: 3000 that are long enough to be chosen
    assert all(len(entry) >= 8 and entry == entry.lower() for entry in entries)
    assert {"password123", "1234567890"} <= entries
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "common_passwords.txt" in notices and "Permission is hereby granted, free of charge" in notices
    assert "Django Software Foundation" in notices


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("Password123", "most common passwords"),
        ("1234567890", "most common passwords"),
        ("  PassWord1234 ", "most common passwords"),
        ("Football2026!", "common passwords with little added"),
        ("!!sunshine99", "common passwords with little added"),
        ("aaaaaaaaaaaa", "one repeated character"),
        ("..............", "one repeated character"),
        ("9876543210987", "plain sequence"),
        ("abcdefghijklm", "plain sequence"),
        ("asdfghjklqwerty", "plain sequence"),
        ("123-456-789-012", "plain sequence"),
        ("abcd1234efgh", "plain sequence"),
        ("wsxedcrfvtgb", "plain sequence"),
        ("1qaz-2wsx-3edc", "plain sequence"),
        ("vfrcdexswzaq", "plain sequence"),
        ("BlubBlubBlub", "again and again"),
        ("13-13-13-13-13", "again and again"),
        ("sunshine sunshine", "again and again"),
        ("slothquant", "name of this platform"),
        ("SlothQuant2026", "name of this platform"),
        ("Sloth-Quant!!!!!!!!", "name of this platform"),
        ("maria.lopez", "user name"),
        ("MariaLopez#1", "user name"),
        ("maria.lopezmaria.lopez", "user name"),
        ("mlo-privat-77", "e-mail address"),
        ("private-desk", "name of this platform"),
    ],
)
def test_easy_passwords_are_refused_with_the_reason(password: str, reason: str) -> None:
    found = weakness(password, username="maria.lopez", email="mlo.privat@example.org", product="Private Desk")
    assert found is not None and reason in found


@pytest.mark.parametrize(
    "password",
    [
        "correct-horse-battery",
        "admin-horse-battery",
        "maria likes long walks",
        "slothquant is not my password",
        "x7ben9Qk2m",
        "Übergrößenträger",
        "7f3k-2mqp-9xtr",
        "7f3k2m-7f3k2m",
        "bananabread and tea",
        "k3y$",
    ],
)
def test_other_passwords_are_accepted(password: str) -> None:
    assert weakness(password, username="admin", email="maria@example.org") is None


def test_short_names_do_not_spoil_good_passwords() -> None:
    assert weakness("q8abzz1!kw", username="a.b", email="ab@example.org") is None


def test_the_passwords_in_guides_journeys_and_examples_are_accepted() -> None:
    sources = [
        *(ROOT / "e2e").glob("*.mjs"),
        *(ROOT / "e2e" / "journeys").glob("*.mjs"),
        *(ROOT / "docs" / "guide").glob("*.md"),
        ROOT / "docker-compose.yml",
    ]
    found = {
        password
        for source in sources
        for password in re.findall(
            r"""PASSWORD(?:_\w+)?\s*[=:]\s*["']?([^\s"'$<>{}]{10,})""", source.read_text(encoding="utf-8")
        )
    }
    assert "correct-horse-battery" in found
    assert {password: weakness(password) for password in found if weakness(password)} == {}
