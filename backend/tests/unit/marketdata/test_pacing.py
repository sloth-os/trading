"""Token buckets, priorities, concurrency limits and circuit breakers on virtual time."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable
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
    FairQueue,
    GroupLimits,
    IdleWork,
    Pacer,
    QueueFullError,
    idle_work_var,
    urgency_var,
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


async def test_idle_work_lets_everybody_pass_until_somebody_wants_it() -> None:
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=1))
    await call(pacer)  # empties the bucket
    order: list[str] = []
    work = IdleWork()

    async def tagged(name: str, priority: str, idle: IdleWork | None = None) -> None:
        idle_work_var.set(idle)
        async with pacer.slot(GROUP, priority):
            order.append(name)
            pacer.record_success(GROUP)

    async def serve(count: int) -> None:
        for _ in range(count):
            vt.advance(1.0)
            await settle()

    tasks = [asyncio.create_task(tagged("ahead", PRIORITY_INTERACTIVE, work))]
    await settle()
    for number in range(8):
        tasks.append(asyncio.create_task(tagged(f"user {number}", PRIORITY_BACKFILL)))
    await settle()
    await serve(5)  # more than any other request would let pass
    assert order == [f"user {number}" for number in range(5)]
    work.wanted = True  # it was there before the others
    await serve(4)
    assert order[5:] == ["ahead", "user 5", "user 6", "user 7"]
    await asyncio.gather(*tasks)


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


async def test_a_slow_answer_does_not_save_up_a_burst() -> None:
    """Requests that queue behind a slow one leave at the configured rate, not back to back."""
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=0.5, burst=2))
    slow = asyncio.Event()
    sent: list[float] = []

    async def request(gate: asyncio.Event | None = None) -> None:
        async with pacer.slot(GROUP):
            sent.append(vt.now)
            if gate is not None:
                await gate.wait()
            pacer.record_success(GROUP)

    first = asyncio.create_task(request(slow))
    await settle()
    others = [asyncio.create_task(request()) for _ in range(8)]
    for _ in range(20):
        vt.advance(1.0)
        await settle()
    assert len(sent) == 1  # one connection at a time
    slow.set()
    for _ in range(40):
        await settle()
        vt.advance(0.5)
    await asyncio.gather(first, *others)
    waited = sent[1:]
    # A full bucket allows two requests at once, then one every two seconds.
    assert waited[0] == waited[1] == 20.0
    assert all(later - earlier >= 2.0 - 1e-6 for earlier, later in itertools.pairwise(waited[1:]))


async def test_a_waiting_request_takes_the_priority_that_its_work_has_by_now() -> None:
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=2))
    order: list[str] = []
    urgent = False

    async def tagged(name: str, urgency: Callable[[], str] | None = None) -> None:
        urgency_var.set(urgency)
        async with pacer.slot(GROUP, PRIORITY_BACKFILL):
            order.append(name)
            pacer.record_success(GROUP)

    tasks = [asyncio.create_task(tagged(f"history {number}")) for number in range(3)]
    await settle()
    page = tagged("page", lambda: PRIORITY_INTERACTIVE if urgent else PRIORITY_BACKFILL)
    tasks.append(asyncio.create_task(page))
    await settle()
    served = len(order)
    assert served < 3
    vt.advance(0.5)  # the next one in the line sleeps until its token arrives
    await settle()
    urgent = True
    for _ in range(4):
        vt.advance(1.0)
        await settle()
    assert order[served] == "page" and sorted(order) == ["history 0", "history 1", "history 2", "page"]
    await asyncio.gather(*tasks)


async def test_priority_holds_while_the_connection_is_busy() -> None:
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=5))
    busy = asyncio.Event()
    order: list[str] = []

    async def request(name: str, priority: str, gate: asyncio.Event | None = None) -> None:
        async with pacer.slot(GROUP, priority):
            order.append(name)
            if gate is not None:
                await gate.wait()
            pacer.record_success(GROUP)

    tasks = [asyncio.create_task(request("slow", PRIORITY_POLLING, busy))]
    await settle()
    tasks.append(asyncio.create_task(request("polling", PRIORITY_POLLING)))
    await settle()
    tasks.append(asyncio.create_task(request("user", PRIORITY_INTERACTIVE)))
    await settle()
    busy.set()
    await asyncio.gather(*tasks)
    assert order == ["slow", "user", "polling"]


async def test_a_flood_of_user_requests_does_not_starve_polling() -> None:
    """Prices of open positions keep coming while somebody keeps the interactive queue full."""
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=1.0, burst=1))
    order: list[str] = []

    async def request(priority: str) -> None:
        async with pacer.slot(GROUP, priority):
            order.append(priority)
            pacer.record_success(GROUP)

    flood = [asyncio.create_task(request(PRIORITY_INTERACTIVE)) for _ in range(40)]
    await settle()
    polls = [asyncio.create_task(request(PRIORITY_POLLING)) for _ in range(3)]
    for _ in range(16):
        vt.advance(1.0)
        await settle()
    assert order.count(PRIORITY_POLLING) == 3
    assert order[:3] == [PRIORITY_INTERACTIVE] * 3
    for _ in range(40):
        vt.advance(1.0)
        await settle()
    await asyncio.gather(*flood, *polls)


async def test_waiting_requests_are_refused_as_soon_as_the_circuit_opens() -> None:
    vt = VirtualTime(auto=False)
    pacer = make_pacer(vt, GroupLimits(rate=0.1, burst=1))
    await call(pacer)
    waiting = [asyncio.create_task(call(pacer)) for _ in range(5)]
    await settle()
    pacer.record_blocked(GROUP, "HTTP 403")
    vt.advance(10.0)  # the time until the next token, not until the fifth one
    await settle()
    assert all(task.done() for task in waiting)
    outcomes = await asyncio.gather(*waiting, return_exceptions=True)
    assert all(isinstance(outcome, CircuitOpenError) for outcome in outcomes)


async def test_callers_of_the_fair_queue_take_turns() -> None:
    queue = FairQueue(3)
    order: list[str] = []
    release = asyncio.Event()

    async def ask(caller: int, name: str) -> None:
        async with queue.turn(caller):
            order.append(name)
            await release.wait()

    tasks = {
        name: asyncio.create_task(ask(caller, name))
        for caller, name in ((1, "a1"), (1, "a2"), (1, "a3"), (2, "b1"), (2, "b2"), (3, "c1"))
    }
    await settle()
    assert order == ["a1"]
    with pytest.raises(QueueFullError):
        await ask(1, "a4")
    tasks["b1"].cancel()  # leaves the queue
    release.set()
    await asyncio.gather(*tasks.values(), return_exceptions=True)
    assert order == ["a1", "a2", "b2", "c1", "a3"]
    assert [queue.waiting(caller) for caller in (1, 2, 3)] == [0, 0, 0]


async def test_a_turn_given_to_a_cancelled_request_goes_on_to_the_next() -> None:
    queue = FairQueue(5)
    served: list[int] = []

    async def ask(number: int) -> None:
        async with queue.turn(None):
            served.append(number)

    async with queue.turn(None):
        tasks = [asyncio.create_task(ask(number)) for number in range(4)]
        await settle()
        tasks[0].cancel()  # still in line when the turn is passed on
    tasks[1].cancel()  # its turn has come, but it has not run yet
    await asyncio.gather(*tasks, return_exceptions=True)
    assert served == [2, 3]
    async with asyncio.timeout(30), queue.turn(None):
        pass
