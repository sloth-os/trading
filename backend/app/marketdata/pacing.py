"""Pacing of outbound market data requests: token buckets, concurrency limits and circuit breakers.

Every upstream host belongs to a *host group* (usually the host name). Per group the :class:`Pacer` keeps

* a token bucket (sustained rate and burst) shared by three priorities: ``interactive`` requests go
  before ``polling`` requests, which go before ``backfill`` requests; a backfill request additionally only
  takes a token while the bucket is at least half full, so bulk downloads never drain the budget of
  user-facing work. After three requests in a row that overtook one of a lower priority, the oldest of
  those goes first, so a flood of user requests cannot stop the poller. Work under an :class:`IdleWork`
  nobody waits for (loading data ahead) goes after all of them and has no such right. A request whose
  work becomes more urgent while it waits (a chart joins a download) takes the better priority at once;
* a concurrency limit (plus one global limit across all groups). A token is taken only when the request
  can go out: requests that queue behind a slow answer do not leave as a burst afterwards;
* a circuit breaker: rate limiting opens it at once (``Retry-After`` wins, otherwise an exponential
  cool-down), a block opens it for hours, repeated ordinary failures open it with an exponential
  cool-down. After the cool-down one probe request is admitted (*half-open*): success closes the
  circuit, failure re-opens it for longer.

:class:`FairQueue` puts requests that many users may cause (lookups of new symbols, searches) in one line in
which the users take turns, before they compete for the tokens of a host.

The defaults are deliberately conservative: the public sources are undocumented, so the platform stays
well below anything that was observed to work. Nothing here retries or evades a block.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Hashable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from app.core.clock import utcnow
from app.marketdata.providers.base import (
    PRIORITY_BACKFILL,
    PRIORITY_INTERACTIVE,
    PRIORITY_POLLING,
    UnavailableError,
)

STATE_CLOSED: Final = "closed"
STATE_OPEN: Final = "open"
STATE_HALF_OPEN: Final = "half_open"

REASON_RATE_LIMITED: Final = "rate_limited"
REASON_BLOCKED: Final = "blocked"
REASON_FAILURES: Final = "failures"

_PRIORITY_RANK: Final[Mapping[str, int]] = {PRIORITY_INTERACTIVE: 0, PRIORITY_POLLING: 1, PRIORITY_BACKFILL: 2}
_IDLE_RANK: Final = 3
#: Requests that may overtake waiting ones of a lower priority before the oldest of those is served.
_MAX_OVERTAKING: Final = 3
_TOKEN_EPSILON: Final = 1e-9
_MIN_WAIT_SECONDS: Final = 0.001
_MAX_ERROR_TEXT: Final = 300


@dataclass(slots=True)
class IdleWork:
    """Work done ahead of any demand. Its requests go out only when no other request waits for the host,
    until somebody asks for the result: then ``wanted`` is set and they count as ordinary backfill."""

    wanted: bool = False


#: The idle work the current task belongs to; tasks inherit it from the task that starts them.
idle_work_var: Final[ContextVar[IdleWork | None]] = ContextVar("idle_work", default=None)
#: The priority that the requests of the current task have by now. A request that waits for its turn takes it when it
#: is more urgent than the one it was sent with.
urgency_var: Final[ContextVar[Callable[[], str] | None]] = ContextVar("urgency", default=None)


@dataclass(frozen=True, slots=True)
class GroupLimits:
    """Budget of one host group."""

    #: Sustained requests per second.
    rate: float
    #: Bucket size: requests that may go out back to back after an idle period.
    burst: int = 1
    concurrency: int = 1
    connect_timeout: float = 5.0
    read_timeout: float = 10.0

    def __post_init__(self) -> None:
        if self.rate <= 0 or self.burst < 1 or self.concurrency < 1:
            raise ValueError("rate must be positive, burst and concurrency at least 1")


#: Conservative defaults per host group (see docs/research/01-market-data.md, section 7.6).
DEFAULT_GROUP_LIMITS: Final[Mapping[str, GroupLimits]] = {
    "api.nasdaq.com": GroupLimits(rate=1 / 2, burst=2, read_timeout=10.0),
    "www.nasdaq.com": GroupLimits(rate=1 / 2, burst=2, read_timeout=10.0),
    "www.nasdaqtrader.com": GroupLimits(rate=1 / 10, burst=1, read_timeout=30.0),
    "qt.gtimg.cn": GroupLimits(rate=1 / 3, burst=2, read_timeout=5.0),
    "web.ifzq.gtimg.cn": GroupLimits(rate=1 / 3, burst=1, read_timeout=15.0),
    "smartbox.gtimg.cn": GroupLimits(rate=1 / 3, burst=2, read_timeout=5.0),
    "www.sec.gov": GroupLimits(rate=2.0, burst=5, concurrency=2, read_timeout=20.0),
    "data.sec.gov": GroupLimits(rate=2.0, burst=5, concurrency=2, read_timeout=20.0),
    "fred.stlouisfed.org": GroupLimits(rate=1 / 2, burst=2, read_timeout=20.0),
    "home.treasury.gov": GroupLimits(rate=1 / 5, burst=1, read_timeout=30.0),
    "markets.newyorkfed.org": GroupLimits(rate=1 / 2, burst=2, read_timeout=10.0),
    "api.frankfurter.dev": GroupLimits(rate=1 / 2, burst=2, read_timeout=10.0),
    "api.exchange.coinbase.com": GroupLimits(rate=3.0, burst=6, concurrency=2, connect_timeout=3.0, read_timeout=5.0),
    "api.kraken.com": GroupLimits(rate=1.0, burst=2, connect_timeout=3.0, read_timeout=5.0),
    "www.bitstamp.net": GroupLimits(rate=1.0, burst=2, connect_timeout=3.0, read_timeout=5.0),
}

#: Budget of a host group nobody configured: one request every three seconds.
UNKNOWN_GROUP_LIMITS: Final = GroupLimits(rate=1 / 3, burst=1)


@dataclass(frozen=True, slots=True)
class CircuitPolicy:
    """When a circuit opens and for how long (seconds)."""

    #: Consecutive ordinary failures that open the circuit.
    failure_threshold: int = 5
    #: The circuit also opens when more than ``window_failure_ratio`` of the last ``window`` calls failed.
    window: int = 20
    window_failure_ratio: float = 0.5
    failure_cooldown: float = 60.0
    failure_cooldown_max: float = 900.0
    rate_limit_cooldown: float = 60.0
    rate_limit_cooldown_max: float = 1800.0
    block_cooldown: float = 6 * 3600.0
    #: Upper bound for a ``Retry-After`` value an upstream may impose.
    retry_after_max: float = 24 * 3600.0


class CircuitOpenError(UnavailableError):
    """The host group is cooling down; no request was sent."""

    def __init__(self, group: str, reason: str, retry_after: float) -> None:
        super().__init__(f"{group}: circuit open ({reason}), retry in {retry_after:.0f} s")
        self.group = group
        self.reason = reason
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class GroupSnapshot:
    """State of one host group for the status page."""

    group: str
    state: str
    reason: str
    cooldown_until: datetime | None
    tokens: float
    rate: float
    burst: int
    concurrency: int
    in_flight: int
    waiting: int
    ok_count: int
    error_count: int
    consecutive_failures: int
    last_ok_at: datetime | None
    last_error_at: datetime | None
    last_error: str


@dataclass(frozen=True, slots=True, eq=False)
class _Waiter:
    """A request that waits for its turn. Its rank may improve while it waits."""

    number: int
    priority: str
    work: IdleWork | None
    urgency: Callable[[], str] | None

    @property
    def rank(self) -> int:
        if self.work is not None and not self.work.wanted:
            return _IDLE_RANK
        rank = _PRIORITY_RANK[self.priority]
        return rank if self.urgency is None else min(rank, _PRIORITY_RANK[self.urgency()])


@dataclass(slots=True)
class _Group:
    name: str
    limits: GroupLimits
    tokens: float
    refilled_at: float
    waiters: list[_Waiter] = field(default_factory=list)
    #: Consecutive admissions that overtook a waiting request of a lower priority.
    overtaking: int = 0
    #: Set whenever a request leaves the queue or finishes, then replaced.
    turn: asyncio.Event = field(default_factory=asyncio.Event)
    in_flight: int = 0
    state: str = STATE_CLOSED
    reason: str = ""
    open_until: float = 0.0
    probing: bool = False
    consecutive_failures: int = 0
    failure_strikes: int = 0
    rate_limit_strikes: int = 0
    recent: deque[bool] = field(default_factory=deque)
    ok_count: int = 0
    error_count: int = 0
    last_ok_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str = ""


class Pacer:
    """Token buckets, concurrency limits and circuit breakers keyed by host group.

    Usage (this is what :class:`app.marketdata.http.HttpFetcher` does)::

        async with pacer.slot(group, priority):      # raises CircuitOpenError while cooling down
            ... send the request ...
            pacer.record_success(group)               # or record_failure / record_rate_limited / record_blocked

    ``monotonic`` and ``sleep`` are injectable so tests can run on virtual time.
    """

    def __init__(
        self,
        limits: Mapping[str, GroupLimits] | None = None,
        *,
        default_limits: GroupLimits = UNKNOWN_GROUP_LIMITS,
        policy: CircuitPolicy | None = None,
        max_concurrency: int = 8,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._limits: dict[str, GroupLimits] = {**DEFAULT_GROUP_LIMITS, **(limits or {})}
        self._default_limits = default_limits
        self._policy = policy or CircuitPolicy()
        self._global = asyncio.Semaphore(max_concurrency)
        self._monotonic = monotonic
        self._sleep = sleep
        self._clock = clock
        self._groups: dict[str, _Group] = {}
        self._tickets = itertools.count()

    # ------------------------------------------------------------------ configuration

    def limits_for(self, group: str) -> GroupLimits:
        return self._limits.get(group, self._default_limits)

    def _group(self, name: str) -> _Group:
        group = self._groups.get(name)
        if group is None:
            limits = self.limits_for(name)
            group = _Group(
                name=name,
                limits=limits,
                tokens=float(limits.burst),
                refilled_at=self._monotonic(),
            )
            self._groups[name] = group
        return group

    # ------------------------------------------------------------------ admission

    @contextlib.asynccontextmanager
    async def slot(self, group: str, priority: str = PRIORITY_INTERACTIVE) -> AsyncIterator[None]:
        """Waits for a token and a concurrency slot of ``group``.

        Raises :class:`CircuitOpenError` while the group's circuit is open. The caller
        reports the outcome of its request with one of the ``record_*`` methods before leaving the block.
        """
        if priority not in _PRIORITY_RANK:
            raise ValueError(f"unknown priority {priority!r}")
        state = self._group(group)
        self._check(state)
        await self._take_turn(state, priority)
        try:
            async with self._global:
                probe = self._admit(state)
                try:
                    yield
                finally:
                    if probe and state.state == STATE_HALF_OPEN:
                        # The probe ended without a recorded outcome (cancelled): let the next request probe.
                        state.probing = False
        finally:
            state.in_flight -= 1
            self._wake(state)

    def check(self, group: str) -> None:
        """Raises :class:`CircuitOpenError` when a request to ``group`` would be refused right now."""
        self._check(self._group(group))

    def is_open(self, group: str) -> bool:
        """True while the circuit of ``group`` refuses requests (cooling down or probing)."""
        state = self._groups.get(group)
        if state is None:
            return False
        try:
            self._check(state)
        except CircuitOpenError:
            return True
        return False

    def _check(self, state: _Group) -> None:
        if state.state == STATE_CLOSED:
            return
        remaining = state.open_until - self._monotonic()
        if state.state == STATE_OPEN and remaining > 0:
            raise CircuitOpenError(state.name, state.reason, remaining)
        if state.probing:
            raise CircuitOpenError(state.name, state.reason, 1.0)

    def _admit(self, state: _Group) -> bool:
        """Final gate before a request goes out; returns True when the request is the half-open probe."""
        self._check(state)
        if state.state == STATE_CLOSED:
            return False
        state.state = STATE_HALF_OPEN
        state.probing = True
        return True

    def _refill(self, state: _Group) -> None:
        now = self._monotonic()
        elapsed = max(0.0, now - state.refilled_at)
        state.tokens = min(float(state.limits.burst), state.tokens + elapsed * state.limits.rate)
        state.refilled_at = now

    @staticmethod
    def _head(state: _Group) -> _Waiter:
        """The waiting request whose turn it is."""
        ranks = {waiter: waiter.rank for waiter in state.waiters}
        first = min(state.waiters, key=lambda waiter: (ranks[waiter], waiter.number))
        if state.overtaking >= _MAX_OVERTAKING:
            overtaken = [waiter for waiter, rank in ranks.items() if ranks[first] < rank < _IDLE_RANK]
            if overtaken:
                return min(overtaken, key=lambda waiter: waiter.number)
        return first

    @staticmethod
    def _wake(state: _Group) -> None:
        turn, state.turn = state.turn, asyncio.Event()
        turn.set()

    async def _take_turn(self, state: _Group, priority: str) -> None:
        """Waits until the request may go out, then takes a token and a place in ``in_flight``.

        Raises :class:`CircuitOpenError` when the circuit opens in the meantime.
        """
        waiter = _Waiter(next(self._tickets), priority, idle_work_var.get(), urgency_var.get())
        state.waiters.append(waiter)
        try:
            while True:
                self._check(state)
                if self._head(state) is not waiter or state.in_flight >= state.limits.concurrency:
                    await state.turn.wait()
                    continue
                self._refill(state)
                rank = waiter.rank
                # A backfill request needs the bucket at least half full (and at least one whole token).
                backfill = rank >= _PRIORITY_RANK[PRIORITY_BACKFILL]
                needed = max(1.0, state.limits.burst / 2) if backfill else 1.0
                if state.tokens + _TOKEN_EPSILON >= needed:
                    state.tokens = max(0.0, state.tokens - 1.0)
                    state.in_flight += 1
                    others = [other.rank for other in state.waiters if other is not waiter]
                    overtook = all(rank <= other for other in others) and any(
                        rank < other < _IDLE_RANK for other in others
                    )
                    state.overtaking = state.overtaking + 1 if overtook else 0
                    return
                await self._sleep(max(_MIN_WAIT_SECONDS, (needed - state.tokens) / state.limits.rate))
                if self._head(state) is not waiter:
                    self._wake(state)  # another request has become more urgent meanwhile and waits for a sign
        finally:
            state.waiters.remove(waiter)
            self._wake(state)

    # ------------------------------------------------------------------ outcomes

    def record_success(self, group: str) -> None:
        state = self._group(group)
        state.ok_count += 1
        state.last_ok_at = self._clock()
        self._remember(state, ok=True)
        state.consecutive_failures = 0
        if state.state == STATE_OPEN and state.open_until > self._monotonic():
            return  # a late answer to a request sent before the circuit opened
        state.state = STATE_CLOSED
        state.reason = ""
        state.probing = False
        state.failure_strikes = 0
        state.rate_limit_strikes = 0

    def record_failure(self, group: str, detail: str = "") -> None:
        """An ordinary failure: timeout, connection error, HTTP 5xx, unusable body."""
        state = self._group(group)
        self._note_error(state, detail or "unavailable")
        state.consecutive_failures += 1
        policy = self._policy
        failures = sum(1 for ok in state.recent if not ok)
        window_tripped = len(state.recent) >= policy.window and failures > policy.window * policy.window_failure_ratio
        if state.state == STATE_HALF_OPEN or (
            state.state == STATE_CLOSED and (state.consecutive_failures >= policy.failure_threshold or window_tripped)
        ):
            state.failure_strikes += 1
            cooldown = min(policy.failure_cooldown * 2 ** (state.failure_strikes - 1), policy.failure_cooldown_max)
            self._open(state, REASON_FAILURES, cooldown)

    def record_rate_limited(self, group: str, retry_after: float | None = None, detail: str = "") -> None:
        """HTTP 429 or a quota message: the circuit opens at once. ``retry_after`` (seconds) wins over
        the exponential cool-down."""
        state = self._group(group)
        self._note_error(state, detail or "rate limited")
        state.rate_limit_strikes += 1
        policy = self._policy
        if retry_after is not None and retry_after > 0:
            cooldown = min(max(retry_after, 1.0), policy.retry_after_max)
        else:
            cooldown = min(
                policy.rate_limit_cooldown * 2 ** (state.rate_limit_strikes - 1), policy.rate_limit_cooldown_max
            )
        self._open(state, REASON_RATE_LIMITED, cooldown)

    def record_blocked(self, group: str, detail: str = "") -> None:
        """HTTP 403 / 451 or a challenge page: the circuit opens for hours."""
        state = self._group(group)
        self._note_error(state, detail or "blocked")
        self._open(state, REASON_BLOCKED, self._policy.block_cooldown)

    def reset(self, group: str | None = None) -> None:
        """Closes the circuit of ``group`` (all groups when ``None``): an operator's manual override."""
        for state in self._groups.values():
            if group is None or state.name == group:
                state.state = STATE_CLOSED
                state.reason = ""
                state.probing = False
                state.consecutive_failures = 0
                state.failure_strikes = 0
                state.rate_limit_strikes = 0
                state.recent.clear()

    def _open(self, state: _Group, reason: str, cooldown: float) -> None:
        until = self._monotonic() + cooldown
        if state.state == STATE_OPEN and state.open_until > until:
            until = state.open_until  # never shorten a cool-down that is already running
            reason = state.reason
        state.state = STATE_OPEN
        state.reason = reason
        state.open_until = until
        state.probing = False

    def _note_error(self, state: _Group, detail: str) -> None:
        state.error_count += 1
        state.last_error_at = self._clock()
        state.last_error = detail[:_MAX_ERROR_TEXT]
        self._remember(state, ok=False)

    def _remember(self, state: _Group, *, ok: bool) -> None:
        state.recent.append(ok)
        while len(state.recent) > self._policy.window:
            state.recent.popleft()

    # ------------------------------------------------------------------ status

    def snapshot(self) -> list[GroupSnapshot]:
        """Current state of every host group that was used, sorted by name."""
        now = self._monotonic()
        wall = self._clock()
        out: list[GroupSnapshot] = []
        for state in sorted(self._groups.values(), key=lambda item: item.name):
            self._refill(state)
            cooling = state.state == STATE_OPEN and state.open_until > now
            if state.state == STATE_CLOSED:
                shown = STATE_CLOSED
            else:
                shown = STATE_OPEN if cooling else STATE_HALF_OPEN
            out.append(
                GroupSnapshot(
                    group=state.name,
                    state=shown,
                    reason=state.reason,
                    cooldown_until=wall + timedelta(seconds=state.open_until - now) if cooling else None,
                    tokens=round(state.tokens, 3),
                    rate=state.limits.rate,
                    burst=state.limits.burst,
                    concurrency=state.limits.concurrency,
                    in_flight=state.in_flight,
                    waiting=len(state.waiters),
                    ok_count=state.ok_count,
                    error_count=state.error_count,
                    consecutive_failures=state.consecutive_failures,
                    last_ok_at=state.last_ok_at,
                    last_error_at=state.last_error_at,
                    last_error=state.last_error,
                )
            )
        return out


class QueueFullError(Exception):
    """The caller has too many requests waiting already."""


class FairQueue:
    """Lets one request at a time through. Callers take turns, whatever number of requests each has waiting;
    the requests of one caller keep their order."""

    def __init__(self, max_per_caller: int) -> None:
        self._max_per_caller = max_per_caller
        #: Waiting requests by caller; the first caller is the next one to be served.
        self._lines: dict[Hashable, deque[asyncio.Future[None]]] = {}
        #: Requests per caller, waiting or running.
        self._held: Counter[Hashable] = Counter()
        self._busy = False

    def waiting(self, caller: Hashable) -> int:
        """Requests of ``caller`` in the queue, the running one included."""
        return self._held[caller]

    @contextlib.asynccontextmanager
    async def turn(self, caller: Hashable) -> AsyncIterator[None]:
        """Waits for the caller's turn; raises :class:`QueueFullError` when too many of its requests wait."""
        if self._held[caller] >= self._max_per_caller:
            raise QueueFullError
        self._held[caller] += 1
        try:
            await self._wait(caller)
            try:
                yield
            finally:
                self._pass_on()
        finally:
            self._held[caller] -= 1
            if not self._held[caller]:
                del self._held[caller]

    async def _wait(self, caller: Hashable) -> None:
        if not self._busy:
            self._busy = True
            return
        turn = asyncio.get_running_loop().create_future()
        self._lines.setdefault(caller, deque()).append(turn)
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():
                self._pass_on()  # cancelled just after its turn had come
            raise

    def _pass_on(self) -> None:
        """Gives the turn to the next caller, who then goes to the end of the round."""
        while self._lines:
            caller = next(iter(self._lines))
            line = self._lines.pop(caller)
            while line and line[0].cancelled():
                line.popleft()
            if not line:
                continue
            line.popleft().set_result(None)
            if line:
                self._lines[caller] = line
            return
        self._busy = False
