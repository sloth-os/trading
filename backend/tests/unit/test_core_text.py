from __future__ import annotations

import pytest

from app.core.text import counted


@pytest.mark.parametrize(("number", "text"), [(0, "0 orders"), (1, "1 order"), (2, "2 orders"), (1200, "1,200 orders")])
def test_a_number_and_its_noun_agree(number: int, text: str) -> None:
    assert counted(number, "order") == text
