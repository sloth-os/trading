"""Orders: preview, submission, replacement, cancellation and the account's trading history.

The engine validates and books everything; this service supplies what the engine needs from the world
(instrument, reference price, prices of the holdings, timestamps) and stores what it decides. Nothing
fills at submission: in the live world an order is only filled by a quote observed after its acceptance,
in a replay world it waits for the next bar.
"""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.money import ZERO, floor_to, money
from app.db.models.sim import CashTransaction, Fill
from app.db.models.sim import Order as OrderRow
from app.db.models.sim import OrderEvent as OrderEventRow
from app.engine import book
from app.engine.costs import apply_slippage, commission_for
from app.engine.matching import trailing_stop_level
from app.engine.types import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    AccountState,
    Effects,
    InstrumentInfo,
    OrderEvent,
    OrderRequest,
    OrderStatus,
    OrderType,
    RejectReason,
    Side,
    TimeInForce,
)
from app.engine.types import Order as EngineOrder
from app.marketdata.api import ModeControl
from app.marketdata.types import InstrumentRef
from app.sim import corporate, leaderboard_rules
from app.sim.access import AccountContext, account_row, announce, mutation, open_account, world_view
from app.sim.competition_rules import CompetitionRules, OrderLimit, order_limit, reducing_only, refusal
from app.sim.deps import SimDeps
from app.sim.mapping import LoadedAccount, load_state, persist
from app.sim.offers import is_offer
from app.sim.price_kind import bind, keep_kind, standstill
from app.sim.remarks import Remark, recent_trading, remarks_for
from app.sim.snapshots import RoundTrip, round_trips

__all__ = [
    "GTC_DAYS",
    "ORDER_SOURCES",
    "OrderDetail",
    "OrderPreview",
    "OrderRejected",
    "OrderReplace",
    "OrderResult",
    "OrderService",
    "PositionLimit",
]

#: A good-till-cancelled order expires after this many calendar days.
GTC_DAYS: Final = 90
#: Who may be recorded as the origin of a submitted order (``system`` is reserved for the simulator).
ORDER_SOURCES: Final = ("user", "copilot", "agent", "bot", "api")
MAX_PAGE: Final = 500
_MAX_TRADE_FILLS: Final = 50_000
_MAX_NOTE: Final = 4000
_MAX_REF: Final = 64
_MAX_MAGNITUDE: Final = Decimal("1000000000000")
_MIN_EXPONENT: Final = -10
_OPEN_VALUES: Final = tuple(status.value for status in OPEN_STATUSES)
_CLOSED_VALUES: Final = tuple(status.value for status in CLOSED_STATUSES)
_PRICE_FIELDS: Final = ("limit_price", "stop_price", "trail_amount", "trail_percent")

#: What the preview says about an order whose stop the market has passed already.
_STOP_REACHED: Final = "The stop is already reached: the order executes at the next price."
_STOP_LIMIT_REACHED: Final = "The stop is already reached: the order works as a limit order from the next price on."

_REJECT_MESSAGES: Final[dict[str, str]] = {
    RejectReason.ACCOUNT_CLOSED: "The account is closed.",
    RejectReason.WORLD_FINISHED: "This world has finished; no further orders are accepted.",
    RejectReason.TOO_MANY_ORDERS: "The account has too many open orders.",
    RejectReason.NOT_TRADABLE: "This instrument cannot be traded.",
    RejectReason.NO_MARKET_DATA: "No price is available for this instrument in this world.",
    RejectReason.CURRENCY_MISMATCH: "The instrument is not quoted in the account currency.",
    RejectReason.INVALID_ORDER: "The combination of order fields is not valid.",
    RejectReason.INVALID_QUANTITY: "The quantity is not valid.",
    RejectReason.FRACTIONAL_NOT_ALLOWED: "Fractional quantities are not allowed here.",
    RejectReason.INVALID_PRICE: (
        "A price of the order is missing or does not fit. For a purchase the take-profit must be above the entry price "
        "and the stop-loss below it, for a sale the other way round."
    ),
    RejectReason.INVALID_TIF: "This time in force is not available for the order type.",
    RejectReason.LIQUIDITY_GUARD: (
        "The liquidity guard refuses the order: the position would be too large for the usual volume, or the price of "
        "the share is below 1.00."
    ),
    RejectReason.INSUFFICIENT_POSITION: "The account does not hold enough to sell and cannot go short.",
    RejectReason.NOT_SHORTABLE: "This instrument cannot be sold short.",
    RejectReason.SHORTING_DISABLED: "Short selling is not enabled on this account.",
    RejectReason.INSUFFICIENT_BUYING_POWER: "The buying power does not cover this order.",
    RejectReason.INSUFFICIENT_FUNDS: "The account cannot afford this order.",
    RejectReason.NOTHING_TO_REDUCE: "There is no position this order could reduce.",
    RejectReason.MARGIN_CALL: "The account is in a margin call: only orders that reduce positions are accepted.",
    RejectReason.NOTIONAL_TOO_SMALL: "The amount is too small to buy any quantity.",
    RejectReason.COMPETITION_NOT_STARTED: "The competition has not started yet; orders are accepted from its start on.",
    RejectReason.COMPETITION_ENDED: "The competition has ended; no further orders are accepted.",
    RejectReason.COMPETITION_SYMBOL: "This instrument is not on the list of the competition.",
    RejectReason.COMPETITION_AUTOMATION: "The rules of the competition do not allow bots or AI agents to trade.",
    RejectReason.COMPETITION_POSITION: (
        "The position would be larger than the rules of the competition allow. Orders that are still working count "
        "as filled."
    ),
    RejectReason.COMPETITION_PRICE: (
        "The price is below the lowest one that the rules of the competition allow. Only orders that reduce a "
        "position are accepted."
    ),
    RejectReason.LEADERBOARD_SYMBOL: (
        "Accounts on the public leaderboard do not trade generated instruments. Only orders that reduce a position are "
        "accepted."
    ),
    RejectReason.SPLIT_PENDING: (
        "The instrument was split, and the split is not on the books of the account yet. Orders are accepted again "
        "once it is; open ones can be canceled."
    ),
}


class OrderRejected(ValidationFailed):
    """The simulator refused an order. ``code`` is the reject reason; the attempt is stored when
    ``details`` carries an ``order_id``."""

    def __init__(self, reason: str, *, order_id: int | None = None, data: dict[str, Any] | None = None) -> None:
        details: dict[str, Any] = {key: value for key, value in (data or {}).items() if key != "reason"}
        details["reject_reason"] = reason
        if order_id is not None:
            details["order_id"] = order_id
        super().__init__(_REJECT_MESSAGES.get(reason, "The order was rejected."), code=reason, details=details)
        self.reason = reason
        self.order_id = order_id


@dataclass(frozen=True, slots=True)
class OrderResult:
    order: OrderRow
    #: Bracket legs created with the order (held until it fills).
    legs: list[OrderRow] = field(default_factory=list)
    #: True when ``client_order_id`` matched an earlier submission and that order is returned.
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class OrderDetail:
    order: OrderRow
    legs: list[OrderRow]
    events: list[OrderEventRow]
    fills: list[Fill]


@dataclass(frozen=True, slots=True)
class OrderReplace:
    """New values of a working order; ``None`` keeps the current value."""

    qty: Decimal | None = None
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    trail_amount: Decimal | None = None
    trail_percent: Decimal | None = None

    @property
    def empty(self) -> bool:
        return all(getattr(self, name) is None for name in ("qty", *_PRICE_FIELDS))


@dataclass(frozen=True, slots=True)
class PositionLimit:
    """What the largest position allowed in a competition leaves for an order like the one previewed."""

    max_position_pct: Decimal
    #: That share of the present equity.
    max_value: Decimal
    #: Largest quantity the rule accepts now, working orders counted as filled. Buying power may allow less.
    max_qty: Decimal


@dataclass(frozen=True, slots=True)
class OrderPreview:
    """What submitting the order now would do. Nothing is written."""

    accepted: bool
    #: Machine-readable reason when the order would be rejected, with the engine's details.
    reject_reason: str
    reject_details: dict[str, Any]
    symbol: str
    ref_price: Decimal | None
    #: Price per unit to expect (see :func:`_expected_price`).
    est_price: Decimal | None
    est_qty: Decimal | None
    est_notional: Decimal | None
    est_commission: Decimal | None
    #: Estimated cash effect: negative for a purchase, positive for sale proceeds.
    est_cash_effect: Decimal | None
    buying_power_before: Decimal
    buying_power_after: Decimal
    #: When the order can first execute.
    executes: str
    warnings: list[str] = field(default_factory=list)
    #: ``None`` where no such rule applies to the order.
    position_limit: PositionLimit | None = None
    #: Factual remarks on the order, the most relevant first (only when asked for).
    remarks: list[Remark] = field(default_factory=list)


@dataclass(slots=True)
class _Prepared:
    """A request with everything the engine needs from the world, read before the account guard."""

    request: OrderRequest
    instrument: InstrumentRef
    ref_price: Decimal | None
    avg_daily_volume: float | None
    #: Name of the source of the reference price.
    source: str = ""
    #: When the last trade was, if the order cannot fill at its price.
    last_trade: datetime | None = None


def _check_number(name: str, value: Decimal | None) -> None:
    if value is None:
        return
    exponent = value.as_tuple().exponent
    if (
        not value.is_finite()
        or abs(value) >= _MAX_MAGNITUDE
        or (isinstance(exponent, int) and exponent < _MIN_EXPONENT)
    ):
        message = f"{name} is not a usable number."
        raise ValidationFailed(
            message, code="invalid_order", details={"fields": [{"field": name, "message": message, "type": "invalid"}]}
        )


def _check_request(request: OrderRequest) -> None:
    """Reject what must not reach the engine or the database at all (nothing is stored)."""
    for name in ("qty", "notional", *_PRICE_FIELDS):
        _check_number(name, getattr(request, name))
    for leg_name in ("stop_loss", "take_profit"):
        leg = getattr(request, leg_name)
        if leg is not None:
            _check_number(f"{leg_name}.price", leg.price)
            _check_number(f"{leg_name}.pct", leg.pct)
    if request.trailing_stop is not None:
        _check_number("trailing_stop.amount", request.trailing_stop.amount)
        _check_number("trailing_stop.percent", request.trailing_stop.percent)
    if request.source not in ORDER_SOURCES:
        raise ValidationFailed("Unknown order source.", code="invalid_order")
    if request.client_order_id is not None and not 1 <= len(request.client_order_id) <= _MAX_REF:
        raise ValidationFailed("client_order_id must have 1 to 64 characters.", code="invalid_client_order_id")
    if len(request.source_ref) > _MAX_REF or len(request.note) > _MAX_NOTE:
        raise ValidationFailed("The order's note or source reference is too long.", code="invalid_order")


def _expected_price(order: EngineOrder, ref_price: Decimal, slippage_bps: Decimal) -> tuple[Decimal, str]:
    """The price per unit to expect of ``order`` with the market at ``ref_price``, and a remark when its stop is
    reached already.

    A limit counts as it is: the order accepts nothing worse. A stop counts at its price, a trailing one at the level
    it has now. An order whose stop is reached executes at the market price instead.
    """
    if order.type is OrderType.TRAILING_STOP:
        stop = trailing_stop_level(dataclasses.replace(order, trail_ref_price=ref_price))
    else:
        stop = order.stop_price if order.type in (OrderType.STOP, OrderType.STOP_LIMIT) else None
    reached = stop is not None and (ref_price >= stop if order.side is Side.BUY else ref_price <= stop)
    if order.type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and order.limit_price is not None:
        return order.limit_price, _STOP_LIMIT_REACHED if reached else ""
    base = stop if stop and not reached else ref_price
    return apply_slippage(base, order.side, slippage_bps), _STOP_REACHED if reached else ""


def _waits_for_a_trade(symbol: str, last: datetime, opened: datetime | None, now: datetime) -> str:
    """What the preview says when the latest price, of ``last``, is no offer although the session has ``opened``."""
    if opened is not None and last < opened:
        return f"There is no price of {symbol} from this session yet: the order waits for the first one."
    minutes = int((now - last).total_seconds() // 60)
    return f"The last known trade of {symbol} was {minutes} minutes ago: the order waits for the next one."


def _page(limit: int) -> int:
    return max(1, min(limit, MAX_PAGE))


class OrderService:
    def __init__(self, deps: SimDeps) -> None:
        self._deps = deps
        #: Called after an order was accepted or replaced in the live world (wakes the live cycle).
        self.on_live_order: Callable[[], None] | None = None

    # ------------------------------------------------------------------ preparing a request

    def _expiry(self, request: OrderRequest, instrument: InstrumentRef, context: AccountContext) -> datetime | None:
        """When a new order lapses on its own: a ``day`` order at the close of the current (or next)
        session of the live world, a ``gtc`` order after :data:`GTC_DAYS` days. Replay ``day`` orders
        are expired by the bar that follows them."""
        if request.expires_ts is not None:
            return request.expires_ts
        view = context.world
        if request.tif is TimeInForce.GTC:
            return view.now + timedelta(days=GTC_DAYS)
        if request.tif is TimeInForce.DAY and view.is_live:
            calendar = context.market.calendar_for(instrument)
            session = calendar.session_at(view.now) or calendar.session_at(calendar.next_open(view.now))
            return None if session is None else session.close
        return None

    async def _prepare(self, context: AccountContext, request: OrderRequest) -> _Prepared:
        _check_request(request)
        market = context.market
        context.mode = await self._deps.market_data.ready()
        instrument = await market.resolve(request.symbol)
        marks, made = await market.marks_and_times([instrument.symbol])
        ref_price = marks.get(instrument.symbol)
        if (still := standstill(context.account.price_kind, self._deps.market_data.mode)) is not None:
            # The account traded when its holdings were priced: the order is not judged by prices of two kinds.
            raise still.refusal()
        context.price(marks, made)
        volume = await market.avg_daily_volume(instrument.symbol) if context.guarded else None
        normalized = dataclasses.replace(
            request,
            symbol=instrument.symbol,
            meta=dict(request.meta),
            expires_ts=self._expiry(request, instrument, context),
        )
        quote = self._deps.market_data.cached_quote(instrument.symbol)
        prepared = _Prepared(normalized, instrument, ref_price, volume)
        if quote is not None:
            prepared.source = quote.source
            if not is_offer(quote, context.market.calendar_for(instrument), context.world.now):
                prepared.last_trade = quote.ts
        return prepared

    @staticmethod
    def _barred(loaded: LoadedAccount, context: AccountContext, symbol: str, source: str) -> RejectReason | None:
        """Why the world, the competition or the books of the account take no such order at present."""
        if loaded.state.settings.liquidity_guard and not context.guarded:
            # It was put on the leaderboard since the order was prepared, without the volume that the guard asks for.
            raise Conflict("The rules of the account have changed in this moment. Try again.", code="account_changed")
        barred = None
        if context.competition is not None:
            barred = refusal(context.competition, context.world, symbol=symbol, source=source)
        elif context.world.finished:
            barred = RejectReason.WORLD_FINISHED
        if barred is None and symbol in context.world.missing(loaded.account.id):
            # The books count the old shares, and the market deals in new ones.
            barred = RejectReason.SPLIT_PENDING
        return barred

    @staticmethod
    def _limit(
        loaded: LoadedAccount,
        state: AccountState,
        request: OrderRequest,
        instrument: InstrumentInfo,
        ref_price: Decimal | None,
        context: AccountContext,
    ) -> OrderLimit | None:
        """What the rules of the competition or the leaderboard leave for ``request`` on the books ``state``."""
        if context.competition is not None:
            rules = CompetitionRules.of(context.competition)
            return order_limit(rules, state, request, instrument, ref_price, context.marks)
        reason = leaderboard_rules.refusal(loaded.account, instrument.symbol, context.market.mode)
        return None if reason is None else reducing_only(reason, state, request, instrument, ref_price)

    @staticmethod
    def _engine_submit(
        loaded: LoadedAccount,
        prepared: _Prepared,
        context: AccountContext,
        effects: Effects,
        expected_proceeds: Decimal = ZERO,
    ) -> EngineOrder:
        """Run the engine's acceptance on ``loaded``. A finished world rejects like a closed account, and so does
        a competition whose rules or window do not allow the order, each with its own reason."""
        view = context.world
        request = prepared.request
        info = loaded.add_instrument(prepared.instrument, prepared.avg_daily_volume)
        barred = OrderService._barred(loaded, context, request.symbol, request.source)
        limit = None
        if barred is None:
            limit = OrderService._limit(loaded, loaded.state, request, info, prepared.ref_price, context)
        explanation: dict[str, str] = {}
        if limit is not None and limit.refusal is not None:
            barred, explanation = limit.refusal, limit.details
        order = book.submit_order(
            loaded.state,
            prepared.request,
            info,
            prepared.ref_price,
            context.marks,
            view.now,
            effects,
            account_active=loaded.active and barred is None,
            extra_buying_power=expected_proceeds,
        )
        # The end of a competition closes its accounts, but the end is what the member wants to know.
        explains = loaded.active or barred is RejectReason.COMPETITION_ENDED
        if order.status is OrderStatus.REJECTED and barred is not None and explains:
            order.reject_reason = barred.value
            effects.events[:] = [
                OrderEvent(event.order_id, event.ts, event.kind, {"reason": order.reject_reason, **explanation})
                if event.order_id == order.id and event.kind == "rejected"
                else event
                for event in effects.events
            ]
        if order.status is not OrderStatus.REJECTED and limit is not None and limit.reduce_only:
            order.reduce_only = True
        return order

    @staticmethod
    def _reject_data(effects: Effects, order: EngineOrder) -> dict[str, Any]:
        for event in effects.events:
            if event.order_id == order.id and event.kind == "rejected":
                return dict(event.data)
        return {}

    # ------------------------------------------------------------------ preview and submit

    async def preview(
        self, user_id: int, account_id: int, request: OrderRequest, *, with_remarks: bool = False
    ) -> OrderPreview:
        """Validate the order and estimate its cost, fee and buying-power effect without writing.
        ``with_remarks`` adds what :mod:`app.sim.remarks` has to say about an acceptable order."""
        while True:
            context = await open_account(self._deps, user_id, account_id)
            if context.still is not None:
                raise context.still.refusal()
            prepared = await self._prepare(context, request)
            async with self._deps.db.read_session() as session:
                loaded = await load_state(session, account_id, user_id=user_id)
                world = await world_view(self._deps, session, context.world.id)
            if world.basis(account_id, context.quoted) == context.world.basis(account_id, context.quoted):
                break  # otherwise the prices count other shares than the books
        state = loaded.state
        before = book.valuation(state, context.marks)
        effects = Effects()
        known = loaded.add_instrument(prepared.instrument, prepared.avg_daily_volume)
        limit = self._limit(loaded, state, prepared.request, known, prepared.ref_price, context)
        order = self._engine_submit(loaded, prepared, context, effects)
        accepted = order.status is not OrderStatus.REJECTED
        after = book.valuation(state, context.marks)

        info = loaded.instruments[prepared.instrument.symbol]
        req = prepared.request
        warnings: list[str] = []
        est_price = est_qty = est_notional = est_commission = est_cash = None
        if prepared.ref_price is not None:
            est_price, reached = _expected_price(order, prepared.ref_price, info.slippage_bps(state.settings))
            if reached:
                warnings.append(reached)
            if req.qty is not None:
                est_qty = req.qty
            elif req.notional is not None and est_price > 0:
                est_qty = floor_to(req.notional / est_price, info.qty_quantum(state.settings))
            if est_qty is not None and est_qty > 0:
                est_notional = money(est_qty * est_price)
                est_commission = commission_for(state.settings.commission, est_qty, est_price, est_notional)
                gross = -est_notional if req.side is Side.BUY else est_notional
                est_cash = gross - est_commission

        view = context.world
        if view.is_live:
            calendar = context.market.calendar_for(prepared.instrument)
            in_progress = calendar.session_at(view.now)
            if in_progress is not None:
                executes = "next_quote"
                if prepared.last_trade is not None:
                    opened = None if info.is_crypto else in_progress.open
                    warnings.append(_waits_for_a_trade(info.symbol, prepared.last_trade, opened, view.now))
            else:
                executes = "next_session_open"
                warnings.append("The market is closed: the order waits for the next session.")
        else:
            executes = "next_bar"
        if state.margin_call_since_ts is not None:
            warnings.append("The account is in a margin call.")
        remarks: list[Remark] = []
        if with_remarks and accepted and prepared.ref_price is not None:
            async with self._deps.db.read_session() as session:
                recent = await recent_trading(session, account_id, state, context.market.calendar, view.now)
            remarks = remarks_for(state, req, prepared.instrument, prepared.ref_price, context.marks, view.now, recent)
        return OrderPreview(
            accepted=accepted,
            reject_reason="" if accepted else order.reject_reason,
            reject_details={} if accepted else self._reject_data(effects, order),
            symbol=prepared.instrument.symbol,
            ref_price=prepared.ref_price,
            est_price=est_price,
            est_qty=est_qty,
            est_notional=est_notional,
            est_commission=est_commission,
            est_cash_effect=est_cash,
            buying_power_before=before.buying_power,
            buying_power_after=after.buying_power if accepted else before.buying_power,
            executes=executes,
            warnings=warnings,
            position_limit=self._position_limit(context, limit),
            remarks=remarks,
        )

    @staticmethod
    def _position_limit(context: AccountContext, limit: OrderLimit | None) -> PositionLimit | None:
        if context.competition is None or limit is None:
            return None
        share = CompetitionRules.of(context.competition).max_position_pct
        return None if share is None else PositionLimit(share, money(limit.max_value), limit.max_qty)

    @staticmethod
    async def _by_client_id(session: AsyncSession, account_id: int, client_order_id: str) -> OrderResult | None:
        row = await session.scalar(
            select(OrderRow).where(OrderRow.account_id == account_id, OrderRow.client_order_id == client_order_id)
        )
        if row is None:
            return None
        legs = (
            await session.scalars(select(OrderRow).where(OrderRow.parent_order_id == row.id).order_by(OrderRow.id))
        ).all()
        return OrderResult(order=row, legs=list(legs), duplicate=True)

    async def submit(
        self, user_id: int, account_id: int, request: OrderRequest, *, expected_proceeds: Decimal = ZERO
    ) -> OrderResult:
        """Submit an order (with optional bracket legs on the request).

        Idempotent on ``client_order_id``: a repeated submission returns the original order (or raises
        its rejection again). A rejected order is stored with its reason and raises
        :class:`OrderRejected` (HTTP 422, ``code`` = reason).
        Unknown symbols raise ``NotFound(code="unknown_symbol")`` and store nothing.

        ``expected_proceeds`` counts as buying power for this order only: what sells submitted just before
        it will bring in at the same open. The funds check at fill time is unaffected.
        """
        deps = self._deps
        prepared: list[_Prepared] = []

        async def prepare(context: AccountContext) -> None:
            prepared.append(await self._prepare(context, request))

        kinds: dict[str, str] | None = None
        async with mutation(deps, user_id, account_id, prepare=prepare) as context:
            item = prepared[-1]
            earlier: OrderResult | None = None
            async with deps.db.write_session() as session:
                if request.client_order_id is not None:
                    earlier = await self._by_client_id(session, account_id, request.client_order_id)
                if earlier is None:
                    loaded = await load_state(session, account_id, user_id=user_id)
                    effects = Effects()
                    order = self._engine_submit(loaded, item, context, effects, expected_proceeds)
                    reject_data = self._reject_data(effects, order)
                    accepted = order.status is not OrderStatus.REJECTED
                    if accepted:
                        market_data = deps.market_data
                        await bind(session, loaded.account, order.symbol, context.mode, lambda: market_data.mode)
                    persisted = await persist(session, loaded, effects)
                    if accepted:
                        kinds = await keep_kind(session, deps, order.symbol, item.source)
            if kinds is not None and isinstance(deps.market_data, ModeControl):
                deps.market_data.hold_kinds(kinds)
        if earlier is not None:
            if earlier.order.status == OrderStatus.REJECTED.value:
                raise OrderRejected(earlier.order.reject_reason, order_id=earlier.order.id)
            return earlier
        await announce(deps, persisted)
        row, legs = persisted.new_orders[0], persisted.new_orders[1:]
        if row.status == OrderStatus.REJECTED.value:
            raise OrderRejected(row.reject_reason, order_id=row.id, data=reject_data)
        if context.world.is_live and self.on_live_order is not None:
            self.on_live_order()
        return OrderResult(order=row, legs=legs)

    # ------------------------------------------------------------------ replace and cancel

    @staticmethod
    def _open_order(loaded: LoadedAccount, order_id: int) -> EngineOrder | None:
        order = loaded.state.orders.get(order_id)
        return order if order is not None and order.is_open else None

    @staticmethod
    def _check_owner_may_change(order: EngineOrder) -> None:
        if book.is_liquidation(order):
            raise Conflict(
                "This order ends a margin call and cannot be changed or canceled. "
                "Close positions to restore the margin, or deposit cash if the account takes deposits.",
                code="liquidation_order",
            )

    @staticmethod
    async def _not_open(session: AsyncSession, account_id: int, order_id: int) -> Exception:
        row = await session.get(OrderRow, order_id)
        if row is None or row.account_id != account_id:
            return NotFound("Order not found.", code="order_not_found")
        return Conflict("The order is no longer open.", code="order_not_open")

    @staticmethod
    def _replacement_request(order: EngineOrder, changes: OrderReplace) -> OrderRequest:
        """The order as it would be submitted anew with ``changes`` applied (remaining quantity only)."""
        if order.qty is None:
            raise OrderRejected(RejectReason.INVALID_ORDER.value, data={"detail": "an amount order cannot be replaced"})
        qty = order.qty if changes.qty is None else changes.qty
        if order.filled_qty > 0 and not order.filled_qty < qty <= order.qty:
            raise OrderRejected(
                RejectReason.INVALID_QUANTITY.value,
                data={"detail": "a partially filled order can only reduce its remaining quantity"},
            )
        relevant = {
            OrderType.MARKET: (),
            OrderType.LIMIT: ("limit_price",),
            OrderType.STOP: ("stop_price",),
            OrderType.STOP_LIMIT: ("limit_price", "stop_price"),
            OrderType.TRAILING_STOP: ("trail_amount", "trail_percent"),
        }[order.type]
        for name in _PRICE_FIELDS:
            if getattr(changes, name) is not None and name not in relevant:
                raise OrderRejected(
                    RejectReason.INVALID_PRICE.value, data={"detail": f"{name} does not apply to this order type"}
                )
        values = {name: getattr(order, name) for name in _PRICE_FIELDS}
        for name in relevant:
            if getattr(changes, name) is not None:
                values[name] = getattr(changes, name)
        if order.type is OrderType.TRAILING_STOP:
            if changes.trail_amount is not None and changes.trail_percent is None:
                values["trail_percent"] = None
            elif changes.trail_percent is not None and changes.trail_amount is None:
                values["trail_amount"] = None
        return OrderRequest(
            symbol=order.symbol,
            side=order.side,
            type=order.type,
            qty=qty - order.filled_qty,
            tif=order.tif,
            reduce_only=order.reduce_only,
            source=order.source,
            source_ref=order.source_ref,
            expires_ts=order.expires_ts,
            **values,
        )

    async def replace(
        self, user_id: int, account_id: int, order_id: int, changes: OrderReplace, *, source: str = "user"
    ) -> OrderRow:
        """Change the quantity or prices of an open order, keeping its id.

        The change is validated as a cancel followed by a new submission (same checks, same buying
        power rules); when that would be rejected, :class:`OrderRejected` is raised and the order stays
        as it was. A replaced order counts as accepted anew: earlier quotes can no longer fill it. In a competition
        both the source of the order and ``source``, which changes it, must be allowed to trade.
        """
        deps = self._deps
        if changes.empty:
            raise ValidationFailed("Nothing to change.", code="invalid_order")
        for name in ("qty", *_PRICE_FIELDS):
            _check_number(name, getattr(changes, name))

        async def prepare(context: AccountContext) -> None:
            if context.guarded:
                async with deps.db.read_session() as session:
                    symbol = await session.scalar(
                        select(OrderRow.symbol).where(OrderRow.id == order_id, OrderRow.account_id == account_id)
                    )
                await context.read_volumes([] if symbol is None else [symbol])

        async with (
            mutation(deps, user_id, account_id, prepare=prepare) as context,
            deps.db.write_session() as session,
        ):
            loaded = await load_state(session, account_id, user_id=user_id)
            order = self._open_order(loaded, order_id)
            if order is None:
                raise await self._not_open(session, account_id, order_id)
            self._check_owner_may_change(order)
            request = self._replacement_request(order, changes)
            view = context.world
            for by in (order.source, source):
                barred = self._barred(loaded, context, order.symbol, by)
                if barred is not None:
                    raise OrderRejected(barred.value, order_id=order_id)
            if order.status is OrderStatus.HELD:
                self._check_held_leg(order_id, request)
            else:
                self._validate_replacement(loaded, order, request, context)
            before = {name: getattr(order, name) for name in ("qty", *_PRICE_FIELDS)}
            order.qty = (request.qty or ZERO) + order.filled_qty
            for name in _PRICE_FIELDS:
                setattr(order, name, getattr(request, name))
            changed = {
                name: {"from": None if old is None else str(old), "to": str(getattr(order, name))}
                for name, old in before.items()
                if old != getattr(order, name)
            }
            if not changed:
                return loaded.order_rows[order_id]
            if order.status is OrderStatus.HELD:
                if changed.keys() & set(_PRICE_FIELDS):
                    # An absolute price replaces the offset from the parent's fill price. It is one of this moment:
                    # a split that is told later leaves it alone.
                    order.meta = {key: value for key, value in order.meta.items() if key != "pct"}
                    order.submitted_ts = view.now
            else:
                ref_price = context.quoted.get(order.symbol) or order.ref_price
                order.submitted_ts = view.now
                order.ref_price = ref_price
                if order.type is OrderType.TRAILING_STOP:
                    order.trail_ref_price = ref_price
                if "stop_price" in changed:
                    order.triggered = False
            effects = Effects()
            effects.touched_orders.add(order_id)
            effects.events.append(OrderEvent(order_id, view.now, "replaced", changed))
            persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        if context.world.is_live and self.on_live_order is not None:
            self.on_live_order()
        return persisted.orders[0]

    @staticmethod
    def _check_held_leg(order_id: int, request: OrderRequest) -> None:
        """A held bracket leg is validated by the engine when its parent fills; until then only the
        plain value ranges can be checked."""
        values = [request.qty, *(getattr(request, name) for name in _PRICE_FIELDS)]
        if any(value is not None and value <= 0 for value in values) or (
            request.trail_percent is not None and request.trail_percent >= 1
        ):
            raise OrderRejected(RejectReason.INVALID_PRICE.value, order_id=order_id)

    def _validate_replacement(
        self, loaded: LoadedAccount, order: EngineOrder, request: OrderRequest, context: AccountContext
    ) -> None:
        """Let the engine judge the replacement on a copy of the books without the old order."""
        view = context.world
        instrument = dataclasses.replace(
            loaded.instruments[order.symbol], avg_daily_volume=context.volumes.get(order.symbol)
        )
        trial = copy.deepcopy(loaded.state)
        effects = Effects()
        book.cancel_order(trial, order.id, view.now, effects, reason="replaced")
        ref_price = context.quoted.get(order.symbol) or order.ref_price
        limit = self._limit(loaded, trial, request, instrument, ref_price, context)
        if limit is not None and limit.refusal is not None:
            raise OrderRejected(limit.refusal.value, order_id=order.id, data=dict(limit.details))
        attempt = book.submit_order(
            trial,
            request,
            instrument,
            ref_price,
            context.marks,
            view.now,
            effects,
            account_active=loaded.active,
        )
        if attempt.status is OrderStatus.REJECTED:
            raise OrderRejected(attempt.reject_reason, order_id=order.id, data=self._reject_data(effects, attempt))
        if limit is not None and limit.reduce_only:
            order.reduce_only = True

    async def cancel(self, user_id: int, account_id: int, order_id: int) -> OrderRow:
        """Cancel an open order (and its held bracket legs)."""
        deps = self._deps
        async with mutation(deps, user_id, account_id) as context, deps.db.write_session() as session:
            loaded = await load_state(session, account_id, user_id=user_id)
            order = self._open_order(loaded, order_id)
            if order is None:
                raise await self._not_open(session, account_id, order_id)
            self._check_owner_may_change(order)
            effects = Effects()
            book.cancel_order(loaded.state, order_id, context.world.now, effects)
            persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        return next(row for row in persisted.orders if row.id == order_id)

    async def cancel_all(self, user_id: int, account_id: int, *, symbol: str | None = None) -> int:
        """Cancel every open order of the account (optionally of one symbol) except forced liquidations.
        Returns the count."""
        deps = self._deps
        async with mutation(deps, user_id, account_id) as context:
            if symbol is not None:
                symbol = (await context.market.resolve(symbol)).symbol
            async with deps.db.write_session() as session:
                loaded = await load_state(session, account_id, user_id=user_id)
                effects = Effects()
                book.cancel_all(loaded.state, context.world.now, effects, symbol=symbol, keep_liquidation=True)
                persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        return len(persisted.orders)

    async def close_position(
        self,
        user_id: int,
        account_id: int,
        symbol: str,
        *,
        qty: Decimal | None = None,
        source: str = "user",
        note: str = "",
    ) -> OrderResult:
        """Flatten a position with a reduce-only market order.

        Closing the whole position (``qty=None``) first cancels the other open orders on the symbol, in
        the same transaction, so nothing can re-open it. A forced liquidation stays: were it replaced by
        this order, the owner could cancel this one and so call the liquidation off. When this order is
        rejected, all others stay: one of them may be the stop that protects the position.
        """
        deps = self._deps
        _check_number("qty", qty)
        prepared: list[_Prepared] = []

        async def prepare(context: AccountContext) -> None:
            # Side and quantity are set from the position once the books are loaded.
            draft = OrderRequest(
                symbol=symbol, side=Side.SELL, qty=Decimal(1), reduce_only=True, source=source, note=note
            )
            prepared.append(await self._prepare(context, draft))

        async with mutation(deps, user_id, account_id, prepare=prepare) as context:
            item = prepared[-1]
            async with deps.db.write_session() as session:
                loaded = await load_state(session, account_id, user_id=user_id)
                position = loaded.state.positions.get(item.instrument.symbol)
                if position is None:
                    raise NotFound("There is no position in this instrument.", code="position_not_found")
                if qty is not None and not ZERO < qty <= abs(position.qty):
                    raise OrderRejected(RejectReason.INVALID_QUANTITY.value)
                item.request = dataclasses.replace(
                    item.request,
                    side=Side.SELL if position.qty > 0 else Side.BUY,
                    qty=abs(position.qty) if qty is None else qty,
                )
                effects = Effects()
                if qty is None:
                    book.cancel_all(
                        loaded.state,
                        context.world.now,
                        effects,
                        reason="position_closed",
                        symbol=position.symbol,
                        keep_liquidation=True,
                    )
                order = self._engine_submit(loaded, item, context, effects)
                if order.status is OrderStatus.REJECTED and qty is None:
                    loaded, effects = await load_state(session, account_id, user_id=user_id), Effects()
                    order = self._engine_submit(loaded, item, context, effects)
                reject_data = self._reject_data(effects, order)
                persisted = await persist(session, loaded, effects)
        await announce(deps, persisted)
        row = persisted.new_orders[0]
        if row.status == OrderStatus.REJECTED.value:
            raise OrderRejected(row.reject_reason, order_id=row.id, data=reject_data)
        if context.world.is_live and self.on_live_order is not None:
            self.on_live_order()
        return OrderResult(order=row)

    # ------------------------------------------------------------------ reading

    async def detail(self, user_id: int, account_id: int, order_id: int) -> OrderDetail:
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            row = await session.get(OrderRow, order_id)
            if row is None or row.account_id != account_id:
                raise NotFound("Order not found.", code="order_not_found")
            legs = await session.scalars(
                select(OrderRow).where(OrderRow.parent_order_id == order_id).order_by(OrderRow.id)
            )
            events = await session.scalars(
                select(OrderEventRow).where(OrderEventRow.order_id == order_id).order_by(OrderEventRow.id)
            )
            fills = await session.scalars(select(Fill).where(Fill.order_id == order_id).order_by(Fill.id))
            return OrderDetail(order=row, legs=list(legs), events=list(events), fills=list(fills))

    async def fills(
        self,
        user_id: int,
        account_id: int,
        *,
        symbol: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[Sequence[Fill], int | None]:
        """Executions, newest first, with the cursor of the next page (``None`` at the end)."""
        query = select(Fill).where(Fill.account_id == account_id)
        if symbol is not None:
            query = query.where(Fill.symbol == symbol.strip().upper())
        if before_id is not None:
            query = query.where(Fill.id < before_id)
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            rows = (await session.scalars(query.order_by(Fill.id.desc()).limit(_page(limit) + 1))).all()
        return _cut(rows, _page(limit))

    async def ledger(
        self,
        user_id: int,
        account_id: int,
        *,
        kind: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[Sequence[CashTransaction], int | None]:
        """The cash ledger, newest first, with the cursor of the next page."""
        query = select(CashTransaction).where(CashTransaction.account_id == account_id)
        if kind is not None:
            query = query.where(CashTransaction.kind == kind)
        if before_id is not None:
            query = query.where(CashTransaction.id < before_id)
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            rows = (await session.scalars(query.order_by(CashTransaction.id.desc()).limit(_page(limit) + 1))).all()
        return _cut(rows, _page(limit))

    async def trades(self, user_id: int, account_id: int, *, symbol: str | None = None) -> list[RoundTrip]:
        """Round trips reconstructed from the fills, most recently opened first."""
        query = select(Fill).where(Fill.account_id == account_id)
        if symbol is not None:
            query = query.where(Fill.symbol == symbol.strip().upper())
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            rows = (await session.scalars(query.order_by(Fill.id.desc()).limit(_MAX_TRADE_FILLS))).all()
            splits = await corporate.split_marks(session, account_id)
        trips = round_trips(list(reversed(rows)), splits)
        return sorted(trips, key=lambda trip: trip.entry_ts, reverse=True)

    # Defined last: inside the class body the name ``list`` then still means the built-in type.
    async def list(
        self,
        user_id: int,
        account_id: int,
        *,
        status: str = "all",
        symbol: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ) -> tuple[Sequence[OrderRow], int | None]:
        """Orders, newest first (``status``: ``open`` | ``closed`` | ``all``), with the next cursor."""
        if status not in ("open", "closed", "all"):
            raise ValidationFailed("status must be open, closed or all.", code="invalid_status")
        query = select(OrderRow).where(OrderRow.account_id == account_id)
        if status != "all":
            query = query.where(OrderRow.status.in_(_OPEN_VALUES if status == "open" else _CLOSED_VALUES))
        if symbol is not None:
            query = query.where(OrderRow.symbol == symbol.strip().upper())
        if before_id is not None:
            query = query.where(OrderRow.id < before_id)
        async with self._deps.db.read_session() as session:
            await account_row(session, user_id, account_id)
            rows = (await session.scalars(query.order_by(OrderRow.id.desc()).limit(_page(limit) + 1))).all()
        return _cut(rows, _page(limit))


def _cut[T: (OrderRow, Fill, CashTransaction)](rows: Sequence[T], limit: int) -> tuple[Sequence[T], int | None]:
    """The page and the id to pass as ``before_id`` for the next one."""
    if len(rows) <= limit:
        return rows, None
    page = rows[:limit]
    return page, page[-1].id
