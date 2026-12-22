"""What the training of a model has to do with a market period, and the month the owner of a provider enters."""

from __future__ import annotations

from datetime import date

import pytest

from app.ai.providers import ProviderUpdate
from app.ai.training import parse_month, training_mark
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.db.session import Database
from tests.unit.ai.ai_support import make_stack
from tests.unit.sim.fakes import make_user


@pytest.mark.parametrize(
    ("first", "last", "until", "state"),
    [
        (date(2024, 7, 1), date(2024, 7, 31), "2024-06", "after"),
        (date(2024, 6, 30), date(2024, 7, 31), "2024-06", "partly"),
        (date(2024, 6, 1), date(2024, 6, 30), "2024-06", "known"),
        (date(2024, 6, 1), date(2024, 7, 1), "2024-06", "partly"),
        (date(2024, 2, 29), date(2024, 2, 29), "2024-02", "known"),
        (date(2024, 3, 1), date(2024, 3, 1), "2024-02", "after"),
        (date(2023, 12, 31), date(2024, 1, 1), "2023-12", "partly"),
        (date(2024, 1, 1), date(2024, 1, 1), "2023-12", "after"),
        (date(2024, 6, 1), date(2024, 6, 30), None, "unknown"),
        (date(2024, 6, 1), date(2024, 6, 30), "", "unknown"),
        (date(2024, 6, 1), date(2024, 6, 30), "2024-13", "unknown"),
    ],
)
def test_the_mark_at_the_borders(first: date, last: date, until: str | None, state: str) -> None:
    mark = training_mark(first, last, until=until)
    assert mark.state == state
    assert mark.until == (until if state in ("after", "known", "partly") else None)


def test_generated_prices_are_unknown_to_every_model_and_the_demo_model_was_not_trained() -> None:
    days = (date(2020, 1, 2), date(2020, 2, 3))
    assert training_mark(*days, until="2024-06", generated=True).state == "generated"
    assert training_mark(*days, until=None, generated=True, demo=True).state == "untrained"


@pytest.mark.parametrize("text", ["2024-6", "2024-00", "24-06", "2024-06-01", "1999-12", " 2024-06", "2024-06\n"])
def test_only_a_month_is_a_month(text: str) -> None:
    assert parse_month(text) is None


async def test_the_month_belongs_to_the_default_model(db: Database, settings: Settings) -> None:
    alice = await make_user(db, "alice")
    stack = make_stack(db, settings)
    provider = await stack.add_provider(alice, default_model="model-x", training_until=" 2024-06 ")
    assert (await stack.providers.get(alice, provider)).training_until == "2024-06"
    assert (await stack.providers.resolve(alice, provider)).training_until == "2024-06"
    assert (await stack.providers.resolve(alice, provider, model="model-y")).training_until is None
    assert await stack.providers.training_of(alice, provider, "") == ("2024-06", False)
    assert await stack.providers.training_of(alice, provider, "model-y") == (None, False)
    assert await stack.providers.training_of(alice, None, "model-y") == ("2024-06", False)

    async def change(**fields: str) -> str | None:
        return (await stack.providers.update(alice, provider, ProviderUpdate(**fields))).training_until  # type: ignore[arg-type]

    assert await change(name="Renamed", default_model="model-x") == "2024-06"
    assert await change(default_model="model-z") is None
    assert await change(default_model="model-a", training_until="2023-01") == "2023-01"
    assert await change(training_until="") is None
    for wrong in ("June 2024", "2024-6", "2999-01"):
        with pytest.raises(ValidationFailed):
            await change(training_until=wrong)
