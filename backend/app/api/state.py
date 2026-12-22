"""The application context: every long-lived object of one running application.

It is created in the lifespan (:mod:`app.main`), stored on ``app.state.context`` and handed to routers by
:func:`app.api.deps.get_context`, to job handlers through ``JobContext.app`` and to start-up hooks.

Other packages fill the named slots (``market_data``, ``simulator``, ``llm_factory``) and the generic ``services``
dictionary from their start-up hooks. Tests replace any of them with fakes through
``create_app(context_overrides={...})``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, fields
from typing import Any

from app.core.config import Settings
from app.core.events import Event, EventBus
from app.core.ratelimit import RateLimiter
from app.core.security import SecretBox
from app.db.session import Database
from app.identity.runtime_settings import RuntimeSettings
from app.identity.service import IdentityService
from app.jobs.procpool import ProcessRunner
from app.jobs.runner import JobRunner
from app.jobs.scheduler import Scheduler
from app.marketdata.api import MarketData

__all__ = ["AppContext", "RateLimits"]


class RateLimits:
    """Named token buckets. Packages add their own with :meth:`define`.

    Predefined, per client address: ``auth`` (every request that checks or sets a password), ``auth_failures`` (those
    of them that failed) and ``register`` (attempts to create an account). A school or an office has one address for
    everybody, so right passwords must not use up what is left for guessing.

    Predefined, per user: ``write`` (ordinary writes), ``expensive`` (heavy reads and job creation), ``model`` (model
    calls), ``join`` (attempts with the join code of a competition: far too few to find one by guessing), ``standings``
    (standings of competitions, which clients ask for again whenever a clock moves).
    """

    def __init__(self) -> None:
        self._limiters: dict[str, RateLimiter] = {}
        self.define("auth", capacity=300, period_seconds=300)
        self.define("auth_failures", capacity=30, period_seconds=300)
        self.define("register", capacity=120, period_seconds=3600)
        self.define("write", capacity=120, period_seconds=60)
        self.define("expensive", capacity=30, period_seconds=60)
        self.define("model", capacity=20, period_seconds=60)
        self.define("join", capacity=10, period_seconds=600)
        self.define("standings", capacity=60, period_seconds=60)

    def define(self, name: str, *, capacity: int, period_seconds: float) -> RateLimiter:
        """Create or replace the bucket ``name`` (``capacity`` requests per ``period_seconds``)."""
        limiter = RateLimiter(capacity, period_seconds)
        self._limiters[name] = limiter
        return limiter

    def get(self, name: str) -> RateLimiter:
        try:
            return self._limiters[name]
        except KeyError:
            raise KeyError(f"rate limit {name!r} is not defined") from None

    def reset(self) -> None:
        for limiter in self._limiters.values():
            limiter.reset()


@dataclass(eq=False)
class AppContext:
    settings: Settings
    db: Database
    bus: EventBus
    secret_box: SecretBox
    runtime: RuntimeSettings
    identity: IdentityService
    jobs: JobRunner
    scheduler: Scheduler
    processes: ProcessRunner
    limits: RateLimits = field(default_factory=RateLimits)
    #: Seconds between heartbeat comments on the event stream.
    stream_heartbeat_seconds: float = 15.0
    #: Predicates ``(user_id, event) -> bool`` for broadcast events (those without a recipient) on the
    #: event stream: a broadcast reaches a user only when every filter accepts it.
    broadcast_filters: list[Callable[[int, Event], bool]] = field(default_factory=list)
    #: Called with the id of a user who was just disabled or deleted (:meth:`end_user_work`); packages add a hook
    #: that ends what they are doing for the user.
    user_end_hooks: list[Callable[[int], Awaitable[None]]] = field(default_factory=list)
    #: Feature flags reported by ``GET /meta``; packages add their own.
    features: dict[str, bool] = field(default_factory=dict)
    #: ``app.marketdata.api.MarketData`` implementation, set by the market data package.
    market_data: Any = None
    #: The simulator service, set by the simulation package.
    simulator: Any = None
    #: The LLM client factory / gateway, set by the LLM package.
    llm_factory: Any = None
    #: Anything else, by name (``ctx.services["quant"]``); see :meth:`service`.
    services: dict[str, Any] = field(default_factory=dict)

    @property
    def sources_answering(self) -> bool:
        """Whether the sources of prices for US stocks answered when they were last asked. While they do not, prices
        keep their last value and orders wait."""
        market_data = self.market_data
        return market_data.answering() if isinstance(market_data, MarketData) else True

    @property
    def data_mode(self) -> str:
        """The market data mode in effect: ``live``, ``hybrid`` or ``synthetic``, and ``connecting`` while the
        sources have not answered yet."""
        market_data = self.market_data
        return market_data.mode if isinstance(market_data, MarketData) else self.settings.market_data_mode

    @property
    def effective_settings(self) -> Settings:
        """Settings with the administrator's run-time overrides applied."""
        return self.runtime.effective()

    def service(self, name: str) -> Any:
        """A registered service; raises a clear error when the owning package did not start."""
        try:
            return self.services[name]
        except KeyError:
            raise RuntimeError(f"service {name!r} is not available in this application") from None

    async def end_user_work(self, user_id: int) -> None:
        """End everything in progress for a user: event streams, jobs and what the packages registered.

        Call it after the user was disabled or deleted in the database. Work that begins later looks at the
        user's status itself, so nothing slips through in between.
        """
        self.bus.end_user(user_id)
        await self.jobs.cancel_user_jobs(user_id)
        self.jobs.interrupt_user_jobs(user_id)  # those whose rows went with the user
        for hook in self.user_end_hooks:
            await hook(user_id)

    def apply_overrides(self, overrides: dict[str, Any]) -> None:
        """Replace context attributes (by attribute name) or generic services (any other name)."""
        attributes = {f.name for f in fields(self)}
        for name, value in overrides.items():
            if name in attributes:
                setattr(self, name, value)
            else:
                self.services[name] = value
