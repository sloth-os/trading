"""How packages plug into the application without editing :mod:`app.main`.

A package exposes ``register(registry: Registry) -> None`` in a module of its own and adds that module's
name to ``app.main.PLUGIN_MODULES`` (one line). Inside ``register`` it declares:

* services: an async ``start(ctx)`` hook (and optionally ``stop(ctx)``) that builds the package's
  long-lived objects and stores them on the :class:`~app.api.state.AppContext`. Services start in
  registration order and stop in reverse order;
* job handlers, per job kind;
* periodic tasks for the scheduler.

Routers are listed in :mod:`app.api.routers`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.jobs.runner import JobHandler

if TYPE_CHECKING:
    from app.api.state import AppContext

__all__ = ["JobRegistration", "PeriodicRegistration", "Registry", "ServiceHook", "ServiceRegistration"]

ServiceHook = Callable[["AppContext"], Awaitable[None]]
PeriodicHook = Callable[["AppContext"], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ServiceRegistration:
    name: str
    start: ServiceHook
    stop: ServiceHook | None
    begin: ServiceHook | None = None


@dataclass(frozen=True, slots=True)
class JobRegistration:
    kind: str
    handler: JobHandler
    timeout_seconds: float | None
    lane_size: int | None = None


@dataclass(frozen=True, slots=True)
class PeriodicRegistration:
    name: str
    func: PeriodicHook
    interval_seconds: float
    jitter_seconds: float
    run_immediately: bool


@dataclass
class Registry:
    services: list[ServiceRegistration] = field(default_factory=list)
    jobs: list[JobRegistration] = field(default_factory=list)
    periodic: list[PeriodicRegistration] = field(default_factory=list)

    def add_service(
        self, name: str, start: ServiceHook, stop: ServiceHook | None = None, *, begin: ServiceHook | None = None
    ) -> None:
        """Register a start-up hook (and its shutdown counterpart).

        The server answers requests as soon as every ``start`` has returned, so none may wait for a data source.
        ``begin`` starts the work that needs market data: it runs after all ``start`` hooks, once it is decided
        whether prices are real or generated.
        """
        if any(service.name == name for service in self.services):
            raise ValueError(f"service {name!r} is already registered")
        self.services.append(ServiceRegistration(name, start, stop, begin))

    def add_job_handler(
        self, kind: str, handler: JobHandler, *, timeout_seconds: float | None = None, lane_size: int | None = None
    ) -> None:
        """Register the handler of a job kind (see :class:`app.jobs.runner.JobRunner`)."""
        if any(job.kind == kind for job in self.jobs):
            raise ValueError(f"job kind {kind!r} is already registered")
        self.jobs.append(JobRegistration(kind, handler, timeout_seconds, lane_size))

    def add_periodic(
        self,
        name: str,
        func: PeriodicHook,
        *,
        interval_seconds: float,
        jitter_seconds: float = 0.0,
        run_immediately: bool = False,
    ) -> None:
        """Register a periodic task; it runs only when ``settings.scheduler_enabled`` is true."""
        if any(task.name == name for task in self.periodic):
            raise ValueError(f"periodic task {name!r} is already registered")
        self.periodic.append(PeriodicRegistration(name, func, interval_seconds, jitter_seconds, run_immediately))
