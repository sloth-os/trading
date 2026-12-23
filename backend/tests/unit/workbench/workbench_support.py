"""Helpers of the workbench unit tests: scripted bars and specs."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.db.models.quant import Deployment
from app.db.session import Database
from app.marketdata.types import BarData, date_to_epoch

TREND: dict[str, Any] = {
    "schema_version": 1,
    "name": "Trend",
    "universe": ["AAA"],
    "params": {
        "fast": {"value": 5, "type": "int", "min": 5, "max": 10, "step": 5},
        "slow": {"value": 20, "type": "int", "min": 20, "max": 30, "step": 10},
    },
    "indicators": {"fast_ma": "sma(close, fast)", "slow_ma": "sma(close, slow)"},
    "signals": {"long_entry": "fast_ma > slow_ma", "long_exit": "fast_ma < slow_ma"},
    "sizing": {"method": "percent_equity", "value": 0.5, "max_positions": 1},
    "risk": {"stop_loss_pct": 0.2},
}

ALWAYS_LONG: dict[str, Any] = {
    "schema_version": 1,
    "name": "Always long",
    "universe": ["AAA"],
    "signals": {"long_entry": "close > 0", "long_exit": "close < 0"},
    "sizing": {"method": "percent_equity", "value": 0.5, "max_positions": 1},
    "risk": {"stop_loss_pct": 0.5},
}


async def started_long_ago(db: Database, bot_id: int) -> None:
    """Lets a bot decide on the bars before the clock of the test, which it was only created at."""
    async with db.write_session() as session:
        bot = await session.get(Deployment, bot_id)
        assert bot is not None
        bot.active_since = datetime(2024, 1, 1, tzinfo=UTC)


def wave_bars(symbol: str, start: date, count: int, *, base: float = 100.0, period: float = 60.0) -> BarData:
    """Weekday bars following a slow sine wave around a rising line: several trend changes."""
    rows = []
    day = start
    index = 0
    while len(rows) < count:
        if day.weekday() < 5:
            close = base * (1 + 0.0004 * index) * (1 + 0.15 * math.sin(index / period * 2 * math.pi))
            rows.append((date_to_epoch(day), close * 0.998, close * 1.01, close * 0.99, close, 1_000_000.0))
            index += 1
        day += timedelta(days=1)
    return BarData.from_rows(symbol, rows, source="test")
