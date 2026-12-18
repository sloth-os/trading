"""Helpers of the quant API tests: specs on generated instruments and polling for finished runs."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from tests.conftest import API, ApiClient

SYMBOL = "SYN-ALFA"
BENCHMARK = "SYN-MKTX"

#: A moving-average crossover with two optimizable parameters, on generated instruments.
CROSSOVER: dict[str, Any] = {
    "schema_version": 1,
    "name": "Crossover",
    "mode": "signals",
    "universe": [SYMBOL, "SYN-BYTE"],
    "params": {
        "fast": {"value": 5, "type": "int", "min": 5, "max": 15, "step": 5},
        "slow": {"value": 30, "type": "int", "min": 20, "max": 40, "step": 10},
    },
    "indicators": {"fast_ma": "sma(close, fast)", "slow_ma": "sma(close, slow)"},
    "signals": {"long_entry": "fast_ma > slow_ma", "long_exit": "fast_ma < slow_ma"},
    "sizing": {"method": "percent_equity", "value": 0.4, "max_positions": 2},
    "risk": {"stop_loss_pct": 0.15},
    "plots": ["fast_ma"],
}

#: Always invested: buys on the first bar it sees, so a bot trades at once.
ALWAYS_LONG: dict[str, Any] = {
    "schema_version": 1,
    "name": "Always long",
    "mode": "signals",
    "universe": [SYMBOL],
    "signals": {"long_entry": "close > 0", "long_exit": "close < 0"},
    "sizing": {"method": "percent_equity", "value": 0.5, "max_positions": 1},
    "risk": {"stop_loss_pct": 0.5},
}

BACKTEST_CONFIG: dict[str, Any] = {
    "start": "2021-01-04",
    "end": "2022-12-30",
    "benchmark": BENCHMARK,
    "data_mode": "synthetic",
    "settings": {"slippage_bps": "0"},
}


def spec(base: dict[str, Any] = CROSSOVER, **changes: Any) -> dict[str, Any]:
    document = copy.deepcopy(base)
    document.update(changes)
    return document


async def create_strategy(client: ApiClient, document: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    response = await client.post(f"{API}/strategies", json={"spec": document or spec(), **fields})
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def wait_done(client: ApiClient, path: str, *, timeout: float = 90.0) -> dict[str, Any]:
    """Poll a backtest or optimization until it left the queue and stopped running."""
    seen: list[float] = []
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await client.get(f"{API}{path}")
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        seen.append(body["progress"])
        if body["status"] not in ("queued", "running"):
            assert seen == sorted(seen), f"progress went backwards: {seen}"
            return body
        assert asyncio.get_running_loop().time() < deadline, f"{path} did not finish: {body}"
        await asyncio.sleep(0.1)
