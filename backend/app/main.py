"""The application factory.

``create_app()`` builds the FastAPI application; its lifespan creates the
:class:`~app.api.state.AppContext`, migrates the database and starts the registered services.

Extending the application
    * routers: add one line to ``app.api.routers.ROUTERS``;
    * services, job handlers and periodic tasks: expose ``register(registry)`` in a module of the package
      and add that module's name to :data:`PLUGIN_MODULES` (see :mod:`app.api.registry`).

Run with ``uvicorn app.main:app``; the module-level ``app`` is created on first access.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import signal
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from types import FrameType
from typing import Any

from fastapi import FastAPI
from sqlalchemy import NullPool, func, select
from starlette.responses import FileResponse, Response

from app.api.cookies import outdated_cookies
from app.api.errors import install_error_handlers
from app.api.middleware import BodySizeLimitMiddleware, RequestContextMiddleware
from app.api.migrations import upgrade_database
from app.api.registry import PeriodicRegistration, Registry, ServiceRegistration
from app.api.routers import API_V1_PREFIX, include_routers
from app.api.routers.system import product_version
from app.api.state import AppContext
from app.core.config import ConfigurationError, Settings, get_settings, production_config_errors
from app.core.errors import NotFound
from app.core.events import EventBus
from app.core.logging import setup_logging
from app.core.security import make_secret_box
from app.db.models import LIVE_WORLD_ID, World
from app.db.session import Database, make_database, make_engine
from app.identity.runtime_settings import RuntimeSettings
from app.identity.service import IdentityService
from app.jobs.procpool import ProcessRunner
from app.jobs.retention import delete_outdated
from app.jobs.runner import JobRunner
from app.jobs.scheduler import Scheduler
from app.marketdata.types import MODE_CONNECTING

__all__ = ["PLUGIN_MODULES", "build_registry", "create_app"]

log = logging.getLogger(__name__)

#: Modules exposing ``register(registry: Registry) -> None``, in start-up order. One line per package.
PLUGIN_MODULES: tuple[str, ...] = (
    "app.llm.factory",  # ctx.llm_factory: guarded HTTP client and LLM clients
    "app.sim.service",  # ctx.simulator (and ctx.market_data when no other package provided it)
    "app.workbench.plugin",  # strategies, backtest and optimization jobs, bots (needs the simulator)
    "app.ai.plugin",  # LLM providers, usage metering, strategy builder, analyst (needs all of the above)
    "app.sim.playback",  # playing replay worlds go on; last, because their steps call bots and agents
)

_SESSION_PURGE_INTERVAL_SECONDS = 6 * 3600.0
_RETENTION_INTERVAL_SECONDS = 24 * 3600.0
_LOCK_FILE_NAME = "server.lock"
#: The key of the advisory lock that a server holds in a PostgreSQL database: any number of our own.
_DATABASE_LOCK = 7_301_522_640


def build_registry(modules: tuple[str, ...] | None = None) -> Registry:
    """Collect what the core and every plugin module register."""
    registry = Registry()

    async def purge_sessions(ctx: AppContext) -> None:
        await ctx.identity.purge_expired_sessions()

    registry.add_periodic(
        "identity.purge_sessions", purge_sessions, interval_seconds=_SESSION_PURGE_INTERVAL_SECONDS, jitter_seconds=300
    )

    async def apply_retention(ctx: AppContext) -> None:
        await delete_outdated(ctx.db, ctx.settings)

    registry.add_periodic(
        "system.retention", apply_retention, interval_seconds=_RETENTION_INTERVAL_SECONDS, run_immediately=True
    )
    for module_name in PLUGIN_MODULES if modules is None else modules:
        importlib.import_module(module_name).register(registry)
    return registry


async def ensure_live_world(db: Database, settings: Settings) -> None:
    """World 1 is the live market; it exists in every database."""
    async with db.write_session() as session:
        if await session.get(World, LIVE_WORLD_ID) is not None:
            return
        world = World(
            kind="live",
            name="Live market",
            data_mode="synthetic" if settings.market_data_mode == "synthetic" else "market",
            status="running",
        )
        if await session.scalar(select(func.count()).select_from(World)):
            world.id = LIVE_WORLD_ID
        session.add(world)
        await session.flush()
        if world.id != LIVE_WORLD_ID:
            raise RuntimeError(f"the live world must have id {LIVE_WORLD_ID}, the database assigned {world.id}")


def _periodic(ctx: AppContext, task: PeriodicRegistration) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        await task.func(ctx)

    return run


def _prepare_data_dir(settings: Settings) -> None:
    """A new data directory is private to the server's user; the mode of an existing one is the operator's."""
    Path(settings.data_dir).mkdir(mode=0o700, parents=True, exist_ok=True)


def _check_production_config(settings: Settings) -> None:
    errors = production_config_errors(settings)
    if errors:
        for error in errors:
            log.error("unsafe production configuration: %s", error)
        raise ConfigurationError("refusing to start with SQ_ENV=prod: " + "; ".join(errors))


@contextlib.contextmanager
def _single_server_process(settings: Settings) -> Iterator[None]:
    """In production, hold an exclusive lock on the data directory for as long as the server runs.

    Schedulers, rate limits and the event bus live in this process, so a second server process on the same
    data (more workers, a second container on the volume) must not start.
    """
    if settings.env != "prod":
        yield
        return
    import fcntl  # POSIX only; development on other systems never gets here

    _prepare_data_dir(settings)
    lock_path = Path(settings.data_dir) / _LOCK_FILE_NAME
    with open(lock_path, "a", encoding="ascii") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ConfigurationError(
                f"another server process already holds {lock_path}: run exactly one process (one worker, one "
                "replica) per data directory"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.asynccontextmanager
async def _single_server_on_database(settings: Settings) -> AsyncIterator[None]:
    """In production, the same for a PostgreSQL database, which a second server can reach from a data directory of
    its own (while an update replaces one container by another, for example)."""
    if settings.env != "prod" or settings.is_sqlite:
        yield
        return
    engine = make_engine(settings.resolved_database_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with engine.connect() as connection:
        if not await connection.scalar(select(func.pg_try_advisory_lock(_DATABASE_LOCK))):
            raise ConfigurationError(
                "another server process already works on the database: run exactly one process (one worker, one "
                "replica) per database"
            )
        yield


@contextlib.contextmanager
def _streams_end_on_stop_signal(bus: EventBus) -> Iterator[None]:
    """Close the event streams as soon as the process is told to stop.

    The web server finishes open responses before it runs the application's shutdown. An event stream never
    finishes by itself, so one open browser tab would hold up every stop until the grace period runs out.
    The server's own handlers stay in charge: they are called right after.
    """
    loop = asyncio.get_running_loop()
    replaced: dict[signal.Signals, Callable[[int, FrameType | None], Any]] = {}

    def chained(
        server_handler: Callable[[int, FrameType | None], Any],
    ) -> Callable[[int, FrameType | None], None]:
        def handler(signum: int, frame: FrameType | None) -> None:
            loop.call_soon_threadsafe(bus.close)
            server_handler(signum, frame)

        return handler

    for signum in (signal.SIGINT, signal.SIGTERM):
        current = signal.getsignal(signum)
        if callable(current) and threading.current_thread() is threading.main_thread():
            signal.signal(signum, chained(current))
            replaced[signum] = current
    try:
        yield
    finally:
        for signum, original in replaced.items():
            signal.signal(signum, original)


async def _build_context(settings: Settings) -> AppContext:
    """Create the core objects and bring the database to the current schema."""
    _prepare_data_dir(settings)
    db = make_database(settings)
    try:
        await upgrade_database(db)
        runtime = RuntimeSettings(settings, db)
        await runtime.load()
        bus = EventBus()
        return AppContext(
            settings=settings,
            db=db,
            bus=bus,
            secret_box=make_secret_box(settings),
            runtime=runtime,
            identity=IdentityService(db, runtime.effective, bus),
            jobs=JobRunner(db, bus, settings, per_user_limit=lambda: runtime.effective().max_concurrent_jobs_per_user),
            scheduler=Scheduler(enabled=settings.scheduler_enabled, db=db),
            processes=ProcessRunner(settings.resolved_worker_processes),
        )
    except BaseException:
        await db.dispose()
        raise


async def _begin_work(ctx: AppContext, registry: Registry) -> None:
    """Start what trades, computes or records with market prices: it must know whether they are real."""
    for service in registry.services:
        if service.begin is not None:
            await service.begin(ctx)
    await ctx.jobs.start(ctx)
    await ctx.scheduler.start()


async def _begin_when_ready(ctx: AppContext, registry: Registry) -> None:
    """:func:`_begin_work` as soon as the data sources have answered; requests are served meanwhile."""
    try:
        await ctx.market_data.ready()
        await _begin_work(ctx, registry)
    except Exception:
        # The same failure while nobody is served yet ends the start.
        log.critical("the background work could not be started: restart the server", exc_info=True)


@contextlib.asynccontextmanager
async def _running_context(
    settings: Settings, registry: Registry, overrides: dict[str, Any]
) -> AsyncIterator[AppContext]:
    ctx = await _build_context(settings)
    owned_db = ctx.db
    started: list[ServiceRegistration] = []
    waiting: asyncio.Task[None] | None = None
    try:
        # Overrides are applied before the hooks (so hooks see the fakes) and again afterwards (so a
        # hook cannot replace them).
        ctx.apply_overrides(overrides)
        await ctx.identity.ensure_bootstrap_admin()
        await ensure_live_world(ctx.db, settings)
        for job in registry.jobs:
            ctx.jobs.register(job.kind, job.handler, timeout_seconds=job.timeout_seconds, lane_size=job.lane_size)
        for task in registry.periodic:
            ctx.scheduler.add(
                task.name,
                _periodic(ctx, task),
                interval_seconds=task.interval_seconds,
                jitter_seconds=task.jitter_seconds,
                run_immediately=task.run_immediately,
            )
        for service in registry.services:
            await service.start(ctx)
            started.append(service)
        ctx.apply_overrides(overrides)
        if ctx.data_mode == MODE_CONNECTING:
            waiting = asyncio.create_task(_begin_when_ready(ctx, registry), name="begin-work")
        else:
            await _begin_work(ctx, registry)
        yield ctx
    finally:
        if waiting is not None:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
        await _shutdown_step("scheduler", ctx.scheduler.stop())
        await _shutdown_step("job runner", ctx.jobs.stop())
        for service in reversed(started):
            if service.stop is not None:
                await _shutdown_step(f"service {service.name}", service.stop(ctx))
        await _shutdown_step("database", owned_db.dispose())
        if ctx.db is not owned_db:
            await _shutdown_step("database", ctx.db.dispose())


async def _shutdown_step(what: str, step: Awaitable[None]) -> None:
    """Shutdown continues past a failing component."""
    try:
        await step
    except Exception:
        log.exception("stopping the %s failed", what)


def _file_below(root: Path, relative: str) -> Path | None:
    """The existing file ``relative`` names inside ``root``; never one outside it, whatever the path says."""
    try:
        candidate = (root / relative).resolve()
        return candidate if candidate.is_relative_to(root) and candidate.is_file() else None
    except (OSError, ValueError):  # not a file name at all: too long, or with a null byte
        return None


def _install_static_client(app: FastAPI, static_dir: Path) -> None:
    """Serve the built web client: real files as they are, ``index.html`` for client-side routes."""
    root = static_dir.resolve()
    index = root / "index.html"

    async def serve_client(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise NotFound("Not found.")
        if (candidate := _file_below(root, full_path)) is not None:
            immutable = full_path.startswith("assets/")
            cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
            return FileResponse(candidate, headers={"Cache-Control": cache})
        if "." in full_path.rsplit("/", 1)[-1]:
            raise NotFound("Not found.")  # a missing file, not a client-side route
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})

    app.add_api_route("/{full_path:path}", serve_client, methods=["GET"], include_in_schema=False)


def create_app(settings: Settings | None = None, *, context_overrides: dict[str, Any] | None = None) -> FastAPI:
    """Build the application.

    ``context_overrides`` replaces :class:`AppContext` attributes by name (``market_data``, ``simulator``,
    ``llm_factory``, ...) or adds entries to ``AppContext.services``; tests use it to inject fakes.
    Nothing is started before the lifespan runs.
    """
    settings = settings or get_settings()
    registry = build_registry()
    overrides = dict(context_overrides or {})

    @contextlib.asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if settings.env != "test":
            setup_logging(settings.log_level, settings.log_json)
        _check_production_config(settings)
        async with contextlib.AsyncExitStack() as stack:
            stack.enter_context(_single_server_process(settings))
            await stack.enter_async_context(_single_server_on_database(settings))
            ctx = await stack.enter_async_context(_running_context(settings, registry, overrides))
            stack.enter_context(_streams_end_on_stop_signal(ctx.bus))
            application.state.context = ctx
            try:
                yield
            finally:
                application.state.context = None

    docs_url = f"{API_V1_PREFIX}/docs" if settings.docs_served else None
    app = FastAPI(
        title=settings.app_name,
        version=product_version(),
        description="Multi-user AI quantitative trading platform on simulated money.",
        lifespan=lifespan,
        openapi_url=f"{API_V1_PREFIX}/openapi.json",
        docs_url=docs_url,
        redoc_url=None,
        generate_unique_id_function=lambda route: route.name,
    )
    app.state.context = None
    app.state.registry = registry
    install_error_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(
        RequestContextMiddleware,
        docs_paths=(docs_url,) if docs_url else (),
        hsts=settings.cookies_secure,
        outdated_cookies=outdated_cookies(settings),
    )
    include_routers(app)
    if settings.static_dir:
        static_dir = Path(settings.static_dir)
        if (static_dir / "index.html").is_file():
            _install_static_client(app, static_dir)
        else:
            log.warning("SQ_STATIC_DIR=%s has no index.html: the web client is not served", static_dir)
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Create the module-level ``app`` on first access (``uvicorn app.main:app``)."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
