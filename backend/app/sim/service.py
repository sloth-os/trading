"""The simulator: one object that owns the simulator services and their background tasks.

Application code reaches everything through ``AppContext.simulator``:

* ``simulator.worlds`` / ``.accounts`` / ``.orders`` — the user-facing services (every method takes the
  acting user's id first; another user's resource answers 404);
* ``simulator.replay`` — the clock of replay worlds; ``simulator.live`` — the live cycle;
* ``simulator.competitions`` — games on equal terms among the users;
* ``simulator.automation`` — hooks and claims for bots and agents;
* ``simulator.market(view)`` — market data as a world sees it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy import select

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.events import EventBus
from app.db.models.identity import User
from app.db.models.sim import LIVE_WORLD_ID
from app.db.session import Database
from app.marketdata.api import MarketData, ModeControl
from app.sim.access import market_for
from app.sim.accounts import AccountService
from app.sim.automation import AutomationService
from app.sim.competitions import CompetitionService
from app.sim.deps import Notifier, SimDeps
from app.sim.guard import Guard
from app.sim.live import LiveCycle
from app.sim.market_view import WorldMarket
from app.sim.orders import OrderService
from app.sim.price_kind import PriceKinds
from app.sim.reading import readable_world
from app.sim.replay import ReplayService
from app.sim.standings import delete_old_valuations
from app.sim.worlds import WorldService, WorldView

if TYPE_CHECKING:
    from app.api.registry import Registry
    from app.api.state import AppContext

__all__ = ["Simulator", "register"]

log = logging.getLogger(__name__)

_OWNED_MARKET_DATA: Final = "sim.owned_market_data"
_DAY_SECONDS: Final = 24 * 3600.0


class Simulator:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        market_data: MarketData,
        event_bus: EventBus,
        *,
        clock: Callable[[], datetime] = utcnow,
        settings_provider: Callable[[], Settings] | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        """``settings_provider`` supplies the settings with run-time overrides (per-user limits);
        ``clock`` is the live world's time; ``notifier`` delivers margin calls and similar notices."""
        self._deps = SimDeps(
            settings=settings_provider or (lambda: settings),
            db=db,
            market_data=market_data,
            bus=event_bus,
            guard=Guard(),
            clock=clock,
            notify=notifier,
        )
        self.worlds = WorldService(self._deps)
        self.accounts = AccountService(self._deps)
        self.orders = OrderService(self._deps)
        self.automation = AutomationService(self._deps)
        self.replay = ReplayService(self._deps, self.worlds, self.automation)
        self.live = LiveCycle(self._deps, self.automation)
        self.competitions = CompetitionService(self._deps, self.replay, self.automation, self.live)
        self.orders.on_live_order = self.live.kick
        #: Set by :meth:`follow_mode`; without it the mode of the market data is fixed.
        self.price_kinds: PriceKinds | None = None
        self._started = False

    @property
    def market_data(self) -> MarketData:
        return self._deps.market_data

    def now(self) -> datetime:
        """The time of the live world: the wall clock."""
        return self._deps.clock()

    def follow_mode(self, control: ModeControl) -> PriceKinds:
        """Let the accounts take part in the choice between real and generated prices."""
        kinds = PriceKinds(self._deps, control)
        kinds.on_change = self.live.prices_changed
        self.price_kinds = kinds
        return kinds

    @property
    def guard(self) -> Guard:
        """The locks of the books and the clocks."""
        return self._deps.guard

    def set_notifier(self, notifier: Notifier | None) -> None:
        self._deps.notify = notifier

    def market(self, view: WorldView, *, at_once: bool = False) -> WorldMarket:
        """Market data clipped to ``view``'s clock; ``at_once`` for a page that shows its prices."""
        return market_for(self._deps, view, at_once=at_once)

    async def market_for(
        self, user_id: int | None, world_id: int = LIVE_WORLD_ID, *, at_once: bool = False
    ) -> WorldMarket:
        """The market of a world the user may read (404 for another user's replay world)."""
        return self.market(await self.world(user_id, world_id), at_once=at_once)

    async def world(self, user_id: int | None, world_id: int) -> WorldView:
        """A world as of now for whoever may read it (404 for another user's replay world)."""
        return await readable_world(self._deps, user_id, world_id)

    def follow_competitions(self) -> None:
        """From now on competitions start and end by their clocks. Follows the registration of the automation
        runners: at the end of a competition the bots and agents of its accounts are stopped."""
        self.live.after_tick = self.competitions.clock.sweep
        self.live.kick()

    async def start(self, *, live_loop: bool = True, resume_worlds: bool = True) -> None:
        """Recover replay worlds and start the background tasks. ``live_loop=False`` leaves the live
        cycle to explicit :meth:`LiveCycle.tick` calls (tests, one-shot tools). With
        ``resume_worlds=False`` playing replay worlds wait for :meth:`ReplayService.resume`, which must
        follow the registration of the automation runners."""
        if self._started:
            return
        self._started = True
        await self.replay.start()
        if resume_worlds:
            await self.replay.resume()
        await self.live.start(run_loop=live_loop)

    async def stop(self) -> None:
        """Cancel every task the simulator started and wait for them to end."""
        if not self._started:
            return
        self._started = False
        await self.live.stop()
        await self.competitions.clock.stop()
        await self.replay.stop()


async def _start(ctx: AppContext) -> None:
    if ctx.market_data is None:
        # No other package provided the market data facade: build the standard one.
        from app.marketdata.registry import build_market_data

        market_data = build_market_data(ctx.settings, ctx.db, ctx.bus)
        ctx.market_data = market_data
        ctx.services[_OWNED_MARKET_DATA] = market_data

    async def notify(user_id: int, kind: str, title: str, body: str, account_id: int) -> None:
        await ctx.identity.notify(user_id, kind, title, body, ref_type="account", ref_id=account_id)

    simulator = Simulator(
        ctx.settings,
        ctx.db,
        ctx.market_data,
        ctx.bus,
        settings_provider=lambda: ctx.effective_settings,
        notifier=notify,
    )
    if isinstance(ctx.market_data, ModeControl):

        async def tell_administrators(title: str, body: str) -> None:
            async with ctx.db.read_session() as session:
                query = select(User.id).where(User.role == "admin", User.status == "active").order_by(User.id)
                administrators = list(await session.scalars(query))
            for user_id in administrators:
                await ctx.identity.notify(user_id, "real_prices_available", title, body, ref_type="market_data")

        kinds = simulator.follow_mode(ctx.market_data)
        kinds.tell_administrators = tell_administrators
        await kinds.start()
    owned = ctx.services.get(_OWNED_MARKET_DATA)
    if owned is not None:
        await owned.start()  # it decides on real or generated prices, and needs to know the accounts for that
    await simulator.start(live_loop=ctx.settings.scheduler_enabled, resume_worlds=False)

    async def notify_member(user_id: int, kind: str, title: str, body: str, competition_id: int) -> None:
        await ctx.identity.notify(user_id, kind, title, body, ref_type="competition", ref_id=competition_id)

    simulator.competitions.clock.notify = notify_member
    ctx.simulator = simulator
    ctx.features["simulator"] = True
    # Quote events are broadcast: deliver them only to users who hold or recently requested the symbol.
    ctx.broadcast_filters.append(simulator.live.accepts_event)


async def _stop(ctx: AppContext) -> None:
    simulator = ctx.simulator
    if isinstance(simulator, Simulator):
        if simulator.live.accepts_event in ctx.broadcast_filters:
            ctx.broadcast_filters.remove(simulator.live.accepts_event)
        await simulator.stop()
    owned = ctx.services.pop(_OWNED_MARKET_DATA, None)
    if owned is not None:
        await owned.stop()


async def _delete_old_valuations(ctx: AppContext) -> None:
    await delete_old_valuations(ctx.db, utcnow())


def register(registry: Registry) -> None:
    """Plug the simulator into the application (listed in ``app.main.PLUGIN_MODULES``)."""
    registry.add_service("simulator", _start, _stop)
    registry.add_periodic(
        "simulator.old_valuations", _delete_old_valuations, interval_seconds=_DAY_SECONDS, run_immediately=True
    )
