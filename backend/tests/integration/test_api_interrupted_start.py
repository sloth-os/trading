"""A run is stored before its job is queued: a process that ends in between must not leave it waiting for ever."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.clock import utcnow
from app.core.config import Settings
from app.db.models import Instrument, Job, User
from app.db.models.ai import Analysis
from app.db.models.quant import Backtest, Optimization
from app.db.session import Database
from app.main import create_app
from tests.unit.sim.fakes import make_user


@pytest.mark.parametrize("queued", [False, True], ids=["before the job was queued", "before its number was noted"])
async def test_runs_of_an_interrupted_request_are_completed(db: Database, settings: Settings, queued: bool) -> None:
    user_id = await make_user(db, "alice")
    async with db.write_session() as session:
        (user := await session.get_one(User, user_id)).status = "disabled"  # so that no job begins
        instrument = Instrument(symbol="SYN-ALFA", name="Alfa", asset_class="synthetic", calendar="XNYS")
        session.add(instrument)
        await session.flush()
        rows: dict[str, Any] = {
            "backtest": Backtest(user_id=user.id, name="b", spec={}, config={}),
            "optimization": Optimization(user_id=user.id, name="o", spec={}, config={}),
            "analysis": Analysis(user_id=user.id, instrument_id=instrument.id, symbol="SYN-ALFA", as_of=utcnow()),
        }
        session.add_all(rows.values())
        await session.flush()
        jobs = {
            kind: Job(kind=kind, user_id=user.id, payload={}, ref_type=kind, ref_id=row.id)
            for kind, row in rows.items()
        }
        if queued:
            session.add_all(jobs.values())
            await session.flush()
        numbers = {kind: job.id for kind, job in jobs.items()}

    application = create_app(settings)
    async with application.router.lifespan_context(application), db.read_session() as session:
        for kind, row in rows.items():
            found = await session.get_one(type(row), row.id)
            assert found.job_id == numbers[kind]
            if not queued:
                assert found.status == "failed" and found.finished_at is not None and "restarted" in found.error
