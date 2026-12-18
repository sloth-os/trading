"""Token buckets, priorities, concurrency limits and circuit breakers on virtual time."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from app.marketdata.pacing import (
    REASON_BLOCKED,
    REASON_FAILURES,
    REASON_RATE_LIMITED,
    STATE_CLOSED,
    STATE_HALF_OPEN,
    STATE_OPEN,
    CircuitOpenError,
    CircuitPolicy,
    GroupLimits,
    Pacer,
)
from app.marketdata.providers.base import (
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    UnavailableError,
)
from tests.unit.marketdata.fakes import VirtualTime, settle

GROUP = "data.example.test"


def make_pacer(vt: VirtualTime, limits: GroupLimits, **kwargs: object) -> Pacer:
    return Pacer(
        {GROUP: limits},
        monotonic=vt.monotonic,
        sleep=vt.sleep,
        clock=lambda: datetime(2026, 12, 18, 15, 0, tzinfo=UTC),
        **kwargs,  # type: ignore[arg-type]
    )


async def call(pacer: Pacer, priority: str = PRIORITY_INTERACTIVE, *, ok: bool = True) -> None:
    async with pacer.slot(GROUP, priority):
        if ok:
            pacer.record_success(GROUP)
        else:
            pacer.record_failure(GROUP, "boom")


async def test_burst_goes_out_at_once_then_the_rate_applies() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=0.5, burst=2))
    await call(pacer)
    await call(pacer)
    assert vt.now == 0.0
    await call(pacer)
    assert vt.now == pytest.approx(2.0)
    await call(pacer)
    assert vt.now == pytest.approx(4.0)


async def test_bucket_refills_only_up_to_the_burst() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=3))
    for _ in range(3):
        await call(pacer)
    vt.advance(60.0)
    for _ in range(3):
        await call(pacer)
    assert vt.now == pytest.approx(60.0)
    await call(pacer)
    assert vt.now == pytest.approx(61.0)


async def test_waiting_requests_are_served_by_priority() -> None:
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=1))
    await call(pacer)  # empties the bucket
    order: list[str] = []

    async def tagged(priority: str) -> None:
        async with pacer.slot(GROUP, priority):
            order.append(priority)
            pacer.record_success(GROUP)

    tasks = []
    for priority in (PRIORITY_BACKFILL, PRIORITY_POLLING, PRIORITY_INTERACTIVE):
        tasks.append(asyncio.create_task(tagged(priority)))
        await settle()
    assert pacer.snapshot()[0].waiting == 3
    for served in range(1, 4):
        vt.advance(1.0)
        await settle()
        assert len(order) == served
    await asyncio.gather(*tasks)
    assert order == [PRIORITY_INTERACTIVE, PRIORITY_POLLING, PRIORITY_BACKFILL]


async def test_backfill_needs_a_half_full_bucket() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=6))
    for _ in range(4):
        await call(pacer)  # 2 of 6 tokens left
    assert vt.now == 0.0
    await call(pacer, PRIORITY_POLLING)  # ordinary work still takes a token at once
    assert vt.now == 0.0
    await call(pacer, PRIORITY_BACKFILL)  # waits until 3 tokens are there again
    assert vt.now == pytest.approx(2.0)
    snapshot = pacer.snapshot()[0]
    assert snapshot.tokens == pytest.approx(2.0)


async def test_group_concurrency_limit() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=100.0, burst=10, concurrency=2))
    running = 0
    peak = 0
    release = asyncio.Event()

    async def hold() -> None:
        nonlocal running, peak
        async with pacer.slot(GROUP):
            running += 1
            peak = max(peak, running)
            await release.wait()
            running -= 1
            pacer.record_success(GROUP)

    tasks = [asyncio.create_task(hold()) for _ in range(5)]
    await settle()
    assert running == 2
    assert pacer.snapshot()[0].in_flight == 2
    release.set()
    await asyncio.gather(*tasks)
    assert peak == 2


async def test_rate_limit_opens_the_circuit_and_a_probe_closes_it() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=10.0, burst=5))
    async with pacer.slot(GROUP):
        pacer.record_rate_limited(GROUP, None, "HTTP 429")
    snapshot = pacer.snapshot()[0]
    assert (snapshot.state, snapshot.reason) == (STATE_OPEN, REASON_RATE_LIMITED)
    assert snapshot.cooldown_until == datetime(2026, 12, 18, 15, 1, tzinfo=UTC)
    with pytest.raises(CircuitOpenError) as refused:
        await call(pacer)
    assert refused.value.retry_after == pytest.approx(60.0)
    assert isinstance(refused.value, UnavailableError)
    assert pacer.is_open(GROUP)

    vt.advance(61.0)
    assert not pacer.is_open(GROUP)
    assert pacer.snapshot()[0].state == STATE_HALF_OPEN
    await call(pacer)
    snapshot = pacer.snapshot()[0]
    assert (snapshot.state, snapshot.reason, snapshot.cooldown_until) == (STATE_CLOSED, "", None)


async def test_consecutive_rate_limits_double_the_cooldown_and_retry_after_wins() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=10.0, burst=5), policy=CircuitPolicy(rate_limit_cooldown_max=200.0))
    expected = [60.0, 120.0, 200.0]
    for cooldown in expected:
        async with pacer.slot(GROUP):
            pacer.record_rate_limited(GROUP)
        with pytest.raises(CircuitOpenError) as refused:
            pacer.check(GROUP)
        assert refused.value.retry_after == pytest.approx(cooldown)
        vt.advance(cooldown + 1)

    async with pacer.slot(GROUP):
        pacer.record_rate_limited(GROUP, 7.0)
    with pytest.raises(CircuitOpenError) as refused:
        pacer.check(GROUP)
    assert refused.value.retry_after == pytest.approx(7.0)


async def test_block_opens_the_circuit_for_hours() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=10.0, burst=5))
    async with pacer.slot(GROUP):
        pacer.record_blocked(GROUP, "HTTP 403")
    vt.advance(5 * 3600.0)
    with pytest.raises(CircuitOpenError) as refused:
        await call(pacer)
    assert refused.value.reason == REASON_BLOCKED
    vt.advance(3600.0 + 1)
    await call(pacer)
    assert pacer.snapshot()[0].state == STATE_CLOSED


async def test_repeated_failures_open_the_circuit_and_a_failed_probe_backs_off() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=100.0, burst=50))
    for _ in range(4):
        await call(pacer, ok=False)
    assert pacer.snapshot()[0].state == STATE_CLOSED
    await call(pacer, ok=False)
    snapshot = pacer.snapshot()[0]
    assert (snapshot.state, snapshot.reason, snapshot.consecutive_failures) == (STATE_OPEN, REASON_FAILURES, 5)
    assert snapshot.last_error == "boom"

    vt.advance(61.0)
    await call(pacer, ok=False)  # the half-open probe fails
    with pytest.raises(CircuitOpenError) as refused:
        pacer.check(GROUP)
    assert refused.value.retry_after == pytest.approx(120.0)

    vt.advance(121.0)
    await call(pacer)
    await call(pacer, ok=False)  # one failure after recovery does not reopen it
    assert pacer.snapshot()[0].state == STATE_CLOSED


async def test_only_one_probe_while_half_open() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=100.0, burst=50, concurrency=4))
    async with pacer.slot(GROUP):
        pacer.record_rate_limited(GROUP)
    vt.advance(61.0)
    release = asyncio.Event()

    async def probe() -> None:
        async with pacer.slot(GROUP):
            await release.wait()
            pacer.record_success(GROUP)

    task = asyncio.create_task(probe())
    await settle()
    with pytest.raises(CircuitOpenError):
        await call(pacer)
    release.set()
    await task
    await call(pacer)


async def test_cancelled_probe_lets_the_next_request_probe() -> None:
    vt = VirtualTime()
    pacer = make_pacer(vt, GroupLimits(rate=100.0, burst=50))
    async with pacer.slot(GROUP):
        pacer.record_rate_limited(GROUP)
    vt.advance(61.0)

    async def hang() -> None:
        async with pacer.slot(GROUP):
            await asyncio.Event().wait()

    task = asyncio.create_task(hang())
    await settle()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await call(pacer)
    assert pacer.snapshot()[0].state == STATE_CLOSED


async def test_unknown_groups_get_the_default_budget_and_reset_closes_circuits() -> None:
    vt = VirtualTime()
    pacer = Pacer(monotonic=vt.monotonic, sleep=vt.sleep)
    assert pacer.limits_for("api.nasdaq.com").rate == pytest.approx(0.5)
    assert pacer.limits_for("unknown.example.test").burst == 1
    pacer.record_blocked("unknown.example.test")
    assert pacer.is_open("unknown.example.test")
    pacer.reset()
    assert not pacer.is_open("unknown.example.test")
    with pytest.raises(ValueError):
        async with pacer.slot("unknown.example.test", "urgent"):
            pass
