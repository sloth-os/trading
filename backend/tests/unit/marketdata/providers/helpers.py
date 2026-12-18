"""Test doubles for the adapter tests: a scripted fetcher serving the fixtures under
``tests/fixtures/marketdata`` and a few instruments."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.marketdata.providers.base import PRIORITY_INTERACTIVE, UnavailableError
from app.marketdata.types import CALENDAR_24X7, InstrumentRef

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "marketdata"

#: 10:00 in New York on the day the fixtures were captured (regular session, after the captures).
NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)

AAPL = InstrumentRef(id=1, symbol="AAPL", name="Apple Inc.", exchange="NASDAQ", asset_class="equity")
MSFT = InstrumentRef(id=2, symbol="MSFT", asset_class="equity")
SPY = InstrumentRef(id=3, symbol="SPY", asset_class="etf")
IXIC = InstrumentRef(id=4, symbol="^IXIC", asset_class="index", tradable=False)
SPX = InstrumentRef(id=5, symbol="^SPX", asset_class="index", tradable=False)
BRK_B = InstrumentRef(id=6, symbol="BRK.B", asset_class="equity")
IBM = InstrumentRef(id=7, symbol="IBM", asset_class="equity")
KO = InstrumentRef(id=8, symbol="KO", asset_class="equity")
BTC = InstrumentRef(id=9, symbol="BTC-USD", asset_class="crypto", calendar=CALENDAR_24X7, timezone="UTC")
BTC_USDT = InstrumentRef(id=10, symbol="BTC-USDT", asset_class="crypto", calendar=CALENDAR_24X7)
SYNTHETIC = InstrumentRef(id=11, symbol="SYN-ALFA", asset_class="synthetic")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


def clock() -> datetime:
    return NOW


@dataclass
class Call:
    url: str
    group: str
    params: dict[str, str | int | float]
    headers: dict[str, str]
    priority: str


@dataclass
class FakeFetcher:
    """Serves scripted answers by URL fragment, first match wins; an answer may be a fixture file name,
    a parsed JSON value, an exception to raise or a list of those to hand out one per call."""

    routes: list[tuple[str, Any]] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)

    def on(self, fragment: str, answer: Any) -> FakeFetcher:
        self.routes.append((fragment, answer))
        return self

    def _answer(self, url: str) -> Any:
        for index, (fragment, answer) in enumerate(self.routes):
            if fragment not in url:
                continue
            if isinstance(answer, list) and answer and isinstance(answer[0], _Step):
                step = answer.pop(0)
                if not answer:
                    del self.routes[index]
                answer = step.value
            if isinstance(answer, BaseException):
                raise answer
            return answer
        raise UnavailableError(f"no scripted answer for {url}")

    def _record(
        self,
        url: str,
        group: str,
        params: Mapping[str, str | int | float] | None,
        headers: Mapping[str, str] | None,
        priority: str,
    ) -> None:
        self.calls.append(Call(url, group, dict(params or {}), dict(headers or {}), priority))

    async def get_text(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
        encoding: str | None = None,
    ) -> str:
        self._record(url, group, params, headers, priority)
        answer = self._answer(url)
        return fixture_text(answer) if _is_fixture(answer) else str(answer)

    async def get_json(
        self,
        url: str,
        *,
        group: str,
        params: Mapping[str, str | int | float] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        priority: str = PRIORITY_INTERACTIVE,
    ) -> Any:
        self._record(url, group, params, headers, priority)
        answer = self._answer(url)
        return fixture_json(answer) if _is_fixture(answer) else answer


@dataclass(frozen=True)
class _Step:
    value: Any


def sequence(*answers: Any) -> list[_Step]:
    """Answers for consecutive calls of one route."""
    return [_Step(answer) for answer in answers]


def _is_fixture(answer: Any) -> bool:
    return isinstance(answer, str) and answer.endswith((".json", ".csv")) and (FIXTURES / answer).is_file()


def envelope(data: Any, *, message: str | None = None) -> dict[str, Any]:
    """A successful Nasdaq response envelope around ``data``."""
    return {"data": data, "message": message, "status": {"rCode": 200, "bCodeMessage": None, "developerMessage": None}}
