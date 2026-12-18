"""Fixtures of the simulator's integration tests: a simulator on scripted market data."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.core.config import Settings
from app.db.session import Database
from tests.integration.sim.support import WALL_NOW
from tests.unit.sim.fakes import Harness, make_harness


@pytest.fixture
async def h(db: Database, settings: Settings) -> AsyncIterator[Harness]:
    harness = await make_harness(db, settings, WALL_NOW)
    yield harness
    await harness.sim.stop()
