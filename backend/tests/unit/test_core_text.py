from __future__ import annotations

from datetime import date

import pytest

from app.core.text import counted, day_text


@pytest.mark.parametrize(("number", "text"), [(0, "0 orders"), (1, "1 order"), (2, "2 orders"), (1200, "1,200 orders")])
def test_a_number_and_its_noun_agree(number: int, text: str) -> None:
    assert counted(number, "order") == text


def test_a_date_in_a_sentence_is_written_as_on_the_pages() -> None:
    assert day_text(date(2020, 1, 2)) == "Jan 2, 2020"
    assert day_text(date(2026, 12, 31)) == "Dec 31, 2026"
