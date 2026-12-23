"""The last bars of a generated market are kept, and are always those of the date that was asked for."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from app.marketdata import private, synthetic
from app.marketdata.private import PrivateMarket
from app.marketdata.symbols import normalize_symbol


class Names:
    async def resolve(self, symbol: str) -> Any:
        return type("Ref", (), {"symbol": normalize_symbol(symbol)})()


def market(seed: str) -> PrivateMarket:
    return PrivateMarket(Names(), seed)  # type: ignore[arg-type]


async def test_the_kept_bars_are_the_end_of_the_history_of_that_market_and_date() -> None:
    first = date(2024, 2, 26)
    for _ in range(2):
        for seed in ("one", "two"):
            for symbol in ("SYN-ALFA", "syn-bank"):
                for day in (first + timedelta(days=offset) for offset in range(9)):
                    whole = synthetic.daily_bars(seed, symbol, date(2023, 6, 1), day)
                    for limit in (1, 2):
                        tail = await market(seed).bars(symbol, end=day, limit=limit)
                        assert tail.ts.tolist() == whole.ts[-limit:].tolist()
                        assert tail.close.tolist() == whole.close[-limit:].tolist()


async def test_they_are_generated_once_and_not_without_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    private._tails.clear()
    monkeypatch.setattr(private, "_MAX_TAILS", 5)
    generated: list[date] = []
    generate = PrivateMarket._generate

    def noted(self: PrivateMarket, symbol: str, start: date | None, end: date, *rest: Any) -> Any:
        generated.append(end)
        return generate(self, symbol, start, end, *rest)

    monkeypatch.setattr(PrivateMarket, "_generate", noted)
    days = [date(2024, 3, day) for day in range(4, 9)]
    for day in (*days, *days):
        await market("three").bars("SYN-ALFA", end=day, limit=2)
    assert generated == days
    await market("three").bars("SYN-ALFA", end=date(2024, 3, 11), limit=2)
    assert len(private._tails) == 1
    # Longer series are not kept.
    await market("three").bars("SYN-ALFA", end=days[0], limit=3)
    assert len(private._tails) == 1
