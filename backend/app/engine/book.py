"""Account-level simulation rules: order acceptance, execution, accounting, margin, corporate actions.

Every function takes an :class:`AccountState`, mutates it, and records what changed in an
:class:`Effects` object. Nothing here performs I/O or reads a clock: the caller supplies market data and
timestamps. The same code therefore runs inside the backtester (in memory) and behind the simulator
services (state loaded from and saved to the database).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, Decimal

from app.core.money import CTX, ZERO, D, div, floor_to, is_multiple, money, mul
from app.engine.costs import commission_for, price_tick, to_price
from app.engine.matching import Match, match_bar, match_quote
from app.engine.types import (
    AccountState,
    Bar,
    BracketLeg,
    CashEntry,
    Effects,
    Fill,
    InstrumentInfo,
    Order,
    OrderEvent,
    OrderRequest,
    OrderStatus,
    OrderType,
    Position,
    Quote,
    RejectReason,
    Side,
    TimeInForce,
    Valuation,
)

#: How far above its price the target of a purchase may lie (1,000 %).
MAX_TARGET = Decimal("10")
#: Memo of the ledger row with which an account without positions is relieved of its debt.
WRITTEN_OFF = "negative balance written off"
WRITE_OFF_REVERSED = "written off for shares that a split had taken away before"

_CENT0 = Decimal("0.00")
_ONE = Decimal("1")
_PRICE_BUFFER = Decimal("1.02")  # head-room for orders without a limit price
_ADV_FRACTION = Decimal("0.10")
_MIN_GUARD_PRICE = Decimal("1.00")
_LIQUIDATION_BUFFER = Decimal("1.10")
_PRICE_DP = Decimal("0.00000001")
_DAYS = Decimal("360")


# --------------------------------------------------------------------------------------------------
# Valuation and buying power
# --------------------------------------------------------------------------------------------------


def _mark(pos: Position, marks: Mapping[str, Decimal]) -> tuple[Decimal, bool]:
    mark = marks.get(pos.symbol)
    if mark is None or mark <= 0:
        return pos.avg_cost, True
    return mark, False


def _estimate_price(order: Order) -> Decimal:
    """Conservative per-share price estimate of a working order (for reservations)."""
    if order.type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and order.limit_price is not None:
        return order.limit_price
    ref = order.ref_price or ZERO
    if order.type is OrderType.STOP and order.stop_price is not None:
        ref = max(ref, order.stop_price)
    return mul(ref, _PRICE_BUFFER)


def _opening_notional(state: AccountState, order: Order) -> Decimal:
    """Estimated notional by which a working order would *increase* exposure."""
    if order.reduce_only or not order.is_working:
        return _CENT0
    if order.qty is None:
        return max(_CENT0, (order.notional or ZERO) - order.filled_notional)
    remaining = order.qty - order.filled_qty
    pos = state.positions.get(order.symbol)
    held = pos.qty if pos is not None else ZERO
    if order.side is Side.BUY:
        opening = remaining - max(ZERO, -held)
    else:
        opening = remaining - max(ZERO, held)
        if state.kind != "margin":
            opening = ZERO  # a cash account cannot open shorts; such a sell only reduces
    if opening <= 0:
        return _CENT0
    return money(mul(opening, _estimate_price(order)))


def reserved_notional(state: AccountState, exclude_order_id: int | None = None) -> Decimal:
    total = _CENT0
    for order in state.orders.values():
        if order.id == exclude_order_id:
            continue
        if state.kind != "margin" and order.side is not Side.BUY:
            continue
        total += _opening_notional(state, order)
    return total


def valuation(
    state: AccountState, marks: Mapping[str, Decimal], exclude_order_id: int | None = None, *, exact: bool = False
) -> Valuation:
    """Value the account at ``marks`` (symbol → price). Positions without a mark are valued at cost.

    With ``exact`` they are not rounded to cents: returns are measured on what they are worth, or half a cent would
    be a large gain of a tiny account."""
    long_value = _CENT0
    short_value = _CENT0
    unrealized = _CENT0
    stale: list[str] = []
    for pos in state.positions.values():
        mark, is_stale = _mark(pos, marks)
        if is_stale:
            stale.append(pos.symbol)
        value = mul(abs(pos.qty), mark)
        if not exact:
            value = money(value)
        if pos.qty > 0:
            long_value += value
            unrealized += value - pos.cost_basis
        else:
            short_value += value
            unrealized += pos.cost_basis - value
    equity = state.cash + long_value - short_value
    reserved = reserved_notional(state, exclude_order_id)
    s = state.settings
    if state.kind == "margin":
        initial = money(mul(s.initial_margin, long_value + short_value))
        maintenance = money(mul(s.maintenance_long, long_value) + mul(s.maintenance_short, short_value))
        excess = equity - initial - money(mul(s.initial_margin, reserved))
        buying_power = max(_CENT0, money(div(excess, s.initial_margin))) if s.initial_margin > 0 else _CENT0
        margin_call = (long_value + short_value) > 0 and equity < maintenance
    else:
        initial = long_value
        maintenance = _CENT0
        buying_power = max(_CENT0, state.cash - reserved)
        margin_call = False
    return Valuation(
        cash=state.cash,
        long_value=long_value,
        short_value=short_value,
        equity=equity,
        unrealized_pnl=unrealized,
        buying_power=buying_power,
        reserved=reserved,
        initial_requirement=initial,
        maintenance_requirement=maintenance,
        margin_call=margin_call,
        stale_symbols=tuple(stale),
    )


def can_short(state: AccountState, instrument: InstrumentInfo) -> RejectReason | None:
    if state.kind != "margin" or not state.settings.allow_short:
        return RejectReason.SHORTING_DISABLED
    if not instrument.shortable:
        return RejectReason.NOT_SHORTABLE
    return None


# --------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------


def _event(effects: Effects, order: Order, ts: datetime, kind: str, **data: object) -> None:
    effects.events.append(OrderEvent(order.id, ts, kind, dict(data)))


def _touch(effects: Effects, order: Order) -> None:
    if not any(o is order for o in effects.new_orders):
        effects.touched_orders.add(order.id)


def _post_cash(
    state: AccountState,
    effects: Effects,
    ts: datetime,
    kind: str,
    amount: Decimal,
    ref_type: str = "",
    ref_id: str = "",
    memo: str = "",
) -> None:
    state.cash = state.cash + amount
    effects.cash.append(CashEntry(ts, kind, amount, state.cash, ref_type, ref_id, memo))
    effects.account_changed = True


def _close_order(order: Order, status: OrderStatus, ts: datetime, reason: str = "") -> None:
    order.status = status
    order.closed_ts = ts
    if reason and not order.reject_reason:
        order.reject_reason = reason


def _children(state: AccountState, parent: Order) -> list[Order]:
    return [o for o in state.orders.values() if o.parent_order_id == parent.id]


def working_qty(
    state: AccountState, symbol: str, side: Side, price: Decimal, *, with_reduce_only: bool = False
) -> Decimal:
    """Quantity still to trade by the working orders on one side of a symbol. Amount orders count at ``price``.

    Reduce-only orders never trade beyond the position and are left out; ``with_reduce_only`` counts those that
    were submitted as orders of their own (neither bracket legs nor forced liquidations).
    """
    total = ZERO
    for order in state.orders.values():
        if not order.is_working or order.side is not side or order.symbol != symbol:
            continue
        if order.reduce_only and (not with_reduce_only or order.parent_order_id is not None or is_liquidation(order)):
            continue
        remaining = order.remaining_qty
        total += div((order.notional or ZERO) - order.filled_notional, price) if remaining is None else remaining
    return total


def side_exposure(state: AccountState, symbol: str, side: Side, price: Decimal) -> Decimal:
    """The position that ``side`` of a symbol has when its working orders are filled; negative: only less of the other."""
    pos = state.positions.get(symbol)
    held = ZERO if pos is None else pos.qty
    return (held if side is Side.BUY else -held) + working_qty(state, symbol, side, price)


def guard_objection(
    instrument: InstrumentInfo, qty: Decimal, price: Decimal, avg_daily_volume: float | None
) -> str | None:
    """What the liquidity guard has against a position of ``qty``; ``None`` if nothing. The price of one coin says
    nothing about its market."""
    if qty <= 0:
        return None
    if price < _MIN_GUARD_PRICE and not instrument.is_crypto:
        return "price below 1.00"
    if avg_daily_volume is not None and 0 < mul(D(avg_daily_volume), _ADV_FRACTION) < qty:
        return "position above 10% of the average daily volume"
    return None


# --------------------------------------------------------------------------------------------------
# Order acceptance
# --------------------------------------------------------------------------------------------------


def _shape_error(req: OrderRequest, quantum: Decimal) -> RejectReason | None:
    if (req.qty is None) == (req.notional is None):
        return RejectReason.INVALID_QUANTITY
    if req.qty is not None:
        if req.qty <= 0:
            return RejectReason.INVALID_QUANTITY
        if not is_multiple(req.qty, quantum):
            return RejectReason.FRACTIONAL_NOT_ALLOWED if quantum == _ONE else RejectReason.INVALID_QUANTITY
    if req.notional is not None:
        if req.type is not OrderType.MARKET or req.notional <= 0:
            return RejectReason.INVALID_QUANTITY
    for price in (req.limit_price, req.stop_price, req.trail_amount):
        if price is not None and price <= 0:
            return RejectReason.INVALID_PRICE
    need_limit = req.type in (OrderType.LIMIT, OrderType.STOP_LIMIT)
    need_stop = req.type in (OrderType.STOP, OrderType.STOP_LIMIT)
    if need_limit != (req.limit_price is not None) or need_stop != (req.stop_price is not None):
        return RejectReason.INVALID_PRICE
    if req.type is OrderType.TRAILING_STOP:
        if (req.trail_amount is None) == (req.trail_percent is None):
            return RejectReason.INVALID_PRICE
        if req.trail_percent is not None and not (ZERO < req.trail_percent < _ONE):
            return RejectReason.INVALID_PRICE
    elif req.trail_amount is not None or req.trail_percent is not None:
        return RejectReason.INVALID_PRICE
    if req.tif in (TimeInForce.IOC, TimeInForce.FOK) and req.type not in (OrderType.MARKET, OrderType.LIMIT):
        return RejectReason.INVALID_TIF
    has_bracket = req.stop_loss is not None or req.take_profit is not None or req.trailing_stop is not None
    if has_bracket:
        if req.reduce_only or req.type is OrderType.TRAILING_STOP:
            return RejectReason.INVALID_ORDER
        if req.stop_loss is not None and req.trailing_stop is not None:
            return RejectReason.INVALID_ORDER
        for leg, furthest in ((req.stop_loss, None), (req.take_profit, MAX_TARGET if req.side is Side.BUY else None)):
            if leg is None:
                continue
            if (leg.price is None) == (leg.pct is None):
                return RejectReason.INVALID_PRICE
            if leg.price is not None and leg.price <= 0:
                return RejectReason.INVALID_PRICE
            # A price can rise by more than 100 %, but it cannot fall that far.
            if leg.pct is not None and not (ZERO < leg.pct < _ONE or (furthest and _ONE <= leg.pct <= furthest)):
                return RejectReason.INVALID_PRICE
        if req.trailing_stop is not None:
            t = req.trailing_stop
            if (t.amount is None) == (t.percent is None):
                return RejectReason.INVALID_PRICE
            if (t.amount is not None and t.amount <= 0) or (t.percent is not None and not (ZERO < t.percent < _ONE)):
                return RejectReason.INVALID_PRICE
    return None


def _bracket_side_error(req: OrderRequest, ref_price: Decimal) -> RejectReason | None:
    """Absolute bracket prices must lie on the correct side of the expected entry price."""
    entry = req.limit_price or req.stop_price or ref_price
    buy = req.side is Side.BUY
    sl, tp = req.stop_loss, req.take_profit
    if sl is not None and sl.price is not None and ((buy and sl.price >= entry) or (not buy and sl.price <= entry)):
        return RejectReason.INVALID_PRICE
    if tp is not None and tp.price is not None and ((buy and tp.price <= entry) or (not buy and tp.price >= entry)):
        return RejectReason.INVALID_PRICE
    return None


def submit_order(
    state: AccountState,
    req: OrderRequest,
    instrument: InstrumentInfo,
    ref_price: Decimal | None,
    marks: Mapping[str, Decimal],
    ts: datetime,
    effects: Effects,
    *,
    account_active: bool = True,
    extra_buying_power: Decimal = ZERO,
) -> Order:
    """Validate ``req`` and add the resulting order (and its bracket legs) to the book.

    ``ref_price`` is the latest price visible in the account's world and ``marks`` the prices of the
    account's holdings. The returned order has status ``new``, or ``rejected`` with a reason; rejected
    orders are reported through ``effects`` too so that the attempt is recorded.

    ``extra_buying_power`` is credited in the buying-power check of this order only. A batch that sells
    before it buys (a portfolio rebalance) passes the expected proceeds of the sells it has already
    submitted; the funds check at fill time is unaffected, so the account still cannot overspend.
    """
    settings = state.settings
    quantum = instrument.qty_quantum(settings)
    order = Order(
        id=state.allocate_order_id(),
        symbol=instrument.symbol,
        side=req.side,
        type=req.type,
        qty=req.qty,
        notional=None if req.notional is None else money(req.notional),
        limit_price=req.limit_price,
        stop_price=req.stop_price,
        trail_amount=req.trail_amount,
        trail_percent=req.trail_percent,
        tif=req.tif,
        status=OrderStatus.NEW,
        submitted_ts=ts,
        ref_price=ref_price,
        reduce_only=req.reduce_only,
        source=req.source,
        source_ref=req.source_ref,
        note=req.note,
        client_order_id=req.client_order_id,
        meta=dict(req.meta),
        expires_ts=req.expires_ts,
    )
    effects.new_orders.append(order)

    def reject(reason: RejectReason, **data: object) -> Order:
        _close_order(order, OrderStatus.REJECTED, ts, reason.value)
        _event(effects, order, ts, "rejected", reason=reason.value, **data)
        return order

    if not account_active:
        return reject(RejectReason.ACCOUNT_CLOSED)
    if sum(1 for o in state.orders.values() if o.is_open) >= settings.max_open_orders:
        return reject(RejectReason.TOO_MANY_ORDERS)
    if not instrument.tradable:
        return reject(RejectReason.NOT_TRADABLE)
    if instrument.currency != state.currency:
        return reject(RejectReason.CURRENCY_MISMATCH)
    if ref_price is None or ref_price <= 0:
        return reject(RejectReason.NO_MARKET_DATA)
    shape = _shape_error(req, quantum)
    if shape is not None:
        return reject(shape)
    bracket_error = _bracket_side_error(req, ref_price)
    if bracket_error is not None:
        return reject(bracket_error)

    pos = state.positions.get(instrument.symbol)
    held = pos.qty if pos is not None else ZERO
    est_price = _estimate_price(order)
    est_qty = req.qty if req.qty is not None else div(order.notional or ZERO, ref_price)
    buy = req.side is Side.BUY

    if settings.liquidity_guard and not req.reduce_only:
        resulting = side_exposure(state, order.symbol, order.side, ref_price) + est_qty
        objection = guard_objection(instrument, resulting, ref_price, instrument.avg_daily_volume)
        if objection is not None:
            return reject(RejectReason.LIQUIDITY_GUARD, detail=objection)

    if req.reduce_only:
        reducible = max(ZERO, -held) if buy else max(ZERO, held)
        if reducible <= 0:
            return reject(RejectReason.NOTHING_TO_REDUCE)
    else:
        if state.margin_call_since_ts is not None:
            reducible = max(ZERO, -held) if buy else max(ZERO, held)
            working = working_qty(state, order.symbol, order.side, ref_price, with_reduce_only=True)
            if est_qty > reducible - working:
                return reject(RejectReason.MARGIN_CALL)
            # The position may have shrunk (a forced liquidation), or an amount may buy more, when it fills.
            order.reduce_only = True
        if not buy:
            available = max(ZERO, held) - working_qty(state, order.symbol, Side.SELL, ref_price)
            if est_qty > available:
                short_error = can_short(state, instrument)
                if short_error is not None:
                    if short_error is RejectReason.NOT_SHORTABLE:
                        return reject(short_error)
                    return reject(RejectReason.INSUFFICIENT_POSITION, available=str(max(ZERO, available)))
        opening_qty = est_qty - (max(ZERO, -held) if buy else max(ZERO, held))
        if opening_qty > 0 and (buy or state.kind == "margin"):
            opening = money(mul(opening_qty, est_price)) if req.qty is not None else (order.notional or _CENT0)
            val = valuation(state, marks)
            if state.kind == "margin":
                required = opening
            else:
                required = opening + commission_for(settings.commission, opening_qty, est_price, opening)
            available_power = val.buying_power + max(ZERO, extra_buying_power)
            if required > available_power:
                return reject(
                    RejectReason.INSUFFICIENT_BUYING_POWER,
                    required=str(required),
                    available=str(available_power),
                )

    if order.type is OrderType.TRAILING_STOP:
        order.trail_ref_price = ref_price
    state.orders[order.id] = order
    _event(effects, order, ts, "accepted", ref_price=str(ref_price))
    _add_bracket_legs(state, order, req, effects, ts)
    return order


def _add_bracket_legs(state: AccountState, parent: Order, req: OrderRequest, effects: Effects, ts: datetime) -> None:
    legs: list[tuple[str, OrderType, BracketLeg | None]] = []
    if req.stop_loss is not None:
        legs.append(("stop_loss", OrderType.STOP, req.stop_loss))
    if req.take_profit is not None:
        legs.append(("take_profit", OrderType.LIMIT, req.take_profit))
    if req.trailing_stop is not None:
        legs.append(("trailing_stop", OrderType.TRAILING_STOP, None))
    if not legs:
        return
    group = f"oco-{parent.id}"
    exit_side = Side.SELL if parent.side is Side.BUY else Side.BUY
    for name, kind, leg in legs:
        child = Order(
            id=state.allocate_order_id(),
            symbol=parent.symbol,
            side=exit_side,
            type=kind,
            qty=parent.qty,
            notional=None,
            limit_price=leg.price if (leg is not None and kind is OrderType.LIMIT) else None,
            stop_price=leg.price if (leg is not None and kind is OrderType.STOP) else None,
            trail_amount=req.trailing_stop.amount if (kind is OrderType.TRAILING_STOP and req.trailing_stop) else None,
            trail_percent=req.trailing_stop.percent
            if (kind is OrderType.TRAILING_STOP and req.trailing_stop)
            else None,
            tif=TimeInForce.GTC,
            status=OrderStatus.HELD,
            submitted_ts=ts,
            ref_price=parent.ref_price,
            reduce_only=True,
            parent_order_id=parent.id,
            oco_group=group,
            source=parent.source,
            source_ref=parent.source_ref,
            meta={"leg": name, **({"pct": str(leg.pct)} if leg is not None and leg.pct is not None else {})},
        )
        state.orders[child.id] = child
        effects.new_orders.append(child)
        _event(effects, child, ts, "accepted", leg=name, parent=parent.id)


def cancel_order(state: AccountState, order_id: int, ts: datetime, effects: Effects, reason: str = "user") -> bool:
    """Cancel an open order and its held bracket legs. Returns False when it was not open."""
    order = state.orders.get(order_id)
    if order is None or not order.is_open:
        return False
    _cancel(state, order, ts, effects, reason)
    return True


def _cancel(
    state: AccountState,
    order: Order,
    ts: datetime,
    effects: Effects,
    reason: str,
    status: OrderStatus = OrderStatus.CANCELED,
) -> None:
    _close_order(order, status, ts, reason if status is OrderStatus.CANCELED and reason not in ("user", "") else "")
    _touch(effects, order)
    _event(effects, order, ts, "expired" if status is OrderStatus.EXPIRED else "canceled", reason=reason)
    if order.filled_qty > 0:
        _activate_children(state, order, ts, effects)
    else:
        for child in _children(state, order):
            if child.status is OrderStatus.HELD:
                _cancel(
                    state, child, ts, effects, "parent_" + ("expired" if status is OrderStatus.EXPIRED else "canceled")
                )


def is_liquidation(order: Order) -> bool:
    """Whether the system placed the order to end a margin call (see :func:`evaluate_margin`)."""
    return bool(order.meta.get("liquidation"))


def cancel_all(
    state: AccountState,
    ts: datetime,
    effects: Effects,
    reason: str = "user",
    symbol: str | None = None,
    *,
    keep_liquidation: bool = False,
) -> int:
    def selected(order: Order) -> bool:
        return (symbol is None or order.symbol == symbol) and not (keep_liquidation and is_liquidation(order))

    count = 0
    for order in list(state.orders.values()):
        if order.is_open and order.parent_order_id is None and selected(order):
            _cancel(state, order, ts, effects, reason)
            count += 1
    for order in list(state.orders.values()):  # activated legs whose parent is already closed
        if order.is_working and selected(order):
            _cancel(state, order, ts, effects, reason)
            count += 1
    return count


# --------------------------------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------------------------------


def _notional(qty: Decimal, price: Decimal, buy: bool) -> Decimal:
    """The cash value of a trade, rounded to cents away from the trader. Rounded to the nearest cent, a
    purchase worth less than half a cent would be free, and any number of them can be made."""
    return mul(qty, price).quantize(_CENT0, rounding=ROUND_UP if buy else ROUND_DOWN, context=CTX)


def apply_fill(
    state: AccountState,
    order: Order,
    qty: Decimal,
    price: Decimal,
    ts: datetime,
    market_ts: datetime | None,
    effects: Effects,
) -> Fill:
    """Book one execution: cash, ledger, position, realized P&L and the order's fill state."""
    buy = order.side is Side.BUY
    notional = _notional(qty, price, buy)
    commission = commission_for(state.settings.commission, qty, price, notional)
    if state.kind != "margin":  # a cash account cannot owe money: the fee is limited to what is there
        commission = min(commission, max(_CENT0, state.cash - notional if buy else state.cash + notional))
    signed = qty if buy else -qty
    realized = _CENT0
    pos = state.positions.get(order.symbol)

    if pos is None:
        state.positions[order.symbol] = Position(order.symbol, signed, notional, _CENT0, ts)
    elif (pos.qty > 0) == buy:
        pos.qty += signed
        pos.cost_basis += notional
    else:
        held = abs(pos.qty)
        closing = min(qty, held)
        closing_notional = notional if closing == qty else _notional(closing, price, buy)
        removed = pos.cost_basis if closing == held else money(div(mul(pos.cost_basis, closing), held))
        realized = closing_notional - removed if pos.qty > 0 else removed - closing_notional
        pos.cost_basis -= removed
        pos.qty += closing if buy else -closing
        pos.realized_pnl += realized
        if pos.qty == 0:
            del state.positions[order.symbol]
            rest = qty - closing
            if rest > 0:  # crossed through zero: the remainder opens the opposite position
                state.positions[order.symbol] = Position(
                    order.symbol, rest if buy else -rest, notional - closing_notional, _CENT0, ts
                )
    effects.touched_symbols.add(order.symbol)

    _post_cash(
        state,
        effects,
        ts,
        "trade",
        -notional if buy else notional,
        "order",
        str(order.id),
        f"{order.side.value} {qty} {order.symbol} @ {price}",
    )
    if commission > 0:
        _post_cash(state, effects, ts, "commission", -commission, "order", str(order.id))
        state.fees_paid += commission
    state.realized_pnl += realized

    # The average of the prices, not of the notionals: those are rounded to cents, which would distort the
    # price of a small quantity.
    traded = mul(order.avg_fill_price or ZERO, order.filled_qty) + mul(price, qty)
    order.filled_qty += qty
    order.filled_notional += notional
    order.avg_fill_price = div(traded, order.filled_qty).quantize(_PRICE_DP, rounding=ROUND_HALF_EVEN, context=CTX)
    _touch(effects, order)

    fill = Fill(order.id, order.symbol, order.side, qty, price, notional, commission, realized, ts, market_ts)
    effects.fills.append(fill)
    _event(effects, order, ts, "fill", qty=str(qty), price=str(price), realized_pnl=str(realized))
    return fill


def _max_affordable(
    state: AccountState,
    order: Order,
    qty: Decimal,
    price: Decimal,
    quantum: Decimal,
    marks: Mapping[str, Decimal],
) -> Decimal:
    """Largest quantity ≤ ``qty`` the account can afford at ``price`` (0 when none).

    Closing quantity is always affordable. Cash accounts must keep cash ≥ 0 after the fill; margin
    accounts must meet the initial margin requirement on the post-trade portfolio.
    """
    pos = state.positions.get(order.symbol)
    held = pos.qty if pos is not None else ZERO
    buy = order.side is Side.BUY
    closing = min(qty, max(ZERO, -held) if buy else max(ZERO, held))
    if state.kind != "margin" and not buy:
        return qty  # selling held shares never needs funds

    s = state.settings
    others_long = _CENT0
    others_short = _CENT0
    for p in state.positions.values():
        if p.symbol == order.symbol:
            continue
        mark, _ = _mark(p, marks)
        value = money(mul(abs(p.qty), mark))
        if p.qty > 0:
            others_long += value
        else:
            others_short += value

    def ok(q: Decimal) -> bool:
        notional = _notional(q, price, buy)
        fee = commission_for(s.commission, q, price, notional)
        cash_after = state.cash - notional - fee if buy else state.cash + notional - fee
        if state.kind != "margin":
            return cash_after >= 0
        new_qty = held + q if buy else held - q
        value = money(mul(abs(new_qty), price))
        long_v = others_long + (value if new_qty > 0 else _CENT0)
        short_v = others_short + (value if new_qty < 0 else _CENT0)
        equity = cash_after + long_v - short_v
        return equity >= mul(s.initial_margin, long_v + short_v)

    if ok(qty):
        return qty
    lo = int(floor_to(closing, quantum) / quantum)  # closing part: always allowed
    hi = int(qty / quantum)
    if lo >= hi:
        return closing
    while hi - lo > 1:  # invariant: lo affordable (or the closing floor), hi not affordable
        mid = (lo + hi) // 2
        if ok(quantum * mid):
            lo = mid
        else:
            hi = mid
    best = quantum * lo
    if best > closing:
        return best
    return closing if closing > 0 else (best if lo > 0 and ok(best) else ZERO)


def _execute(
    state: AccountState,
    order: Order,
    instrument: InstrumentInfo,
    match: Match,
    ts: datetime,
    market_ts: datetime | None,
    marks: Mapping[str, Decimal],
    effects: Effects,
    volume: float | None = None,
) -> Fill | None:
    """Turn a price match into a fill, applying quantity rules. Returns the fill, if any."""
    price = match.fill_price
    assert price is not None
    settings = state.settings
    quantum = instrument.qty_quantum(settings)
    if order.qty is None:
        want = floor_to(div((order.notional or ZERO) - order.filled_notional, price), quantum)
        if want <= 0:
            _cancel(state, order, ts, effects, RejectReason.NOTIONAL_TOO_SMALL.value)
            return None
    else:
        want = order.qty - order.filled_qty
    full = want
    pos = state.positions.get(order.symbol)
    held = pos.qty if pos is not None else ZERO
    buy = order.side is Side.BUY
    clipped = False  # a sell limited to the held quantity because the account cannot go short

    if order.reduce_only:
        want = min(want, max(ZERO, -held) if buy else max(ZERO, held))
        if want <= 0:
            _cancel(state, order, ts, effects, RejectReason.NOTHING_TO_REDUCE.value)
            return None
        full = want
    elif not buy and can_short(state, instrument) is not None:
        if want > max(ZERO, held):
            want, clipped = max(ZERO, held), True
        if want <= 0:
            _cancel(state, order, ts, effects, RejectReason.INSUFFICIENT_POSITION.value)
            return None

    capped = False
    if settings.max_participation is not None and volume is not None:
        cap = floor_to(mul(D(max(volume, 0.0)), settings.max_participation), quantum)
        if cap < want:
            want, capped = cap, True
        if want <= 0:
            if order.tif in (TimeInForce.IOC, TimeInForce.FOK):
                _cancel(state, order, ts, effects, "no_liquidity")
            return None

    affordable = _max_affordable(state, order, want, price, quantum, marks)
    short_of_funds = affordable < want
    want = affordable
    if order.tif is TimeInForce.FOK and want < full:
        _cancel(state, order, ts, effects, "fok_not_fillable")
        return None
    if want <= 0:
        _cancel(state, order, ts, effects, RejectReason.INSUFFICIENT_FUNDS.value)
        return None

    fill = apply_fill(state, order, want, price, ts, market_ts, effects)

    if order.qty is None:
        left = floor_to(div((order.notional or ZERO) - order.filled_notional, price), quantum)
        done = left <= 0 or not (capped or short_of_funds or clipped)
    else:
        done = order.filled_qty >= order.qty
    if order.reduce_only and want == full and not capped:
        done = True
    if done:
        _close_order(order, OrderStatus.FILLED, ts)
        _activate_children(state, order, ts, effects)
        _cancel_oco_siblings(state, order, ts, effects)
    else:
        order.status = OrderStatus.PARTIALLY_FILLED
        if short_of_funds:
            _cancel(state, order, ts, effects, RejectReason.INSUFFICIENT_FUNDS.value)
        elif clipped:
            _cancel(state, order, ts, effects, RejectReason.INSUFFICIENT_POSITION.value)
        elif order.tif is TimeInForce.IOC:
            _cancel(state, order, ts, effects, "ioc_remainder")
    _cleanup_reduce_only(state, order.symbol, ts, effects)
    return fill


def _activate_children(state: AccountState, parent: Order, ts: datetime, effects: Effects) -> None:
    """Release held bracket legs once the parent is done (filled, or closed after a partial fill)."""
    entry = parent.avg_fill_price
    for child in _children(state, parent):
        if child.status is not OrderStatus.HELD:
            continue
        if entry is None or parent.filled_qty <= 0:
            _cancel(state, child, ts, effects, "parent_unfilled")
            continue
        long_entry = parent.side is Side.BUY
        pct = child.meta.get("pct")
        if pct is not None:
            p = D(pct)
            if child.type is OrderType.STOP:
                level = mul(entry, _ONE - p if long_entry else _ONE + p)
                child.stop_price = level.quantize(price_tick(level), rounding=ROUND_HALF_EVEN, context=CTX)
            elif child.type is OrderType.LIMIT:
                level = mul(entry, _ONE + p if long_entry else _ONE - p)
                child.limit_price = level.quantize(price_tick(level), rounding=ROUND_HALF_EVEN, context=CTX)
        if child.type is OrderType.TRAILING_STOP:
            child.trail_ref_price = entry
        child.qty = parent.filled_qty
        child.status = OrderStatus.NEW
        child.submitted_ts = ts
        child.ref_price = entry
        _touch(effects, child)
        _event(effects, child, ts, "activated", entry=str(entry))


def _cancel_oco_siblings(state: AccountState, order: Order, ts: datetime, effects: Effects) -> None:
    if order.oco_group is None:
        return
    for other in list(state.orders.values()):
        if other is not order and other.oco_group == order.oco_group and other.is_open:
            _cancel(state, other, ts, effects, "oco")


def _cleanup_reduce_only(state: AccountState, symbol: str, ts: datetime, effects: Effects) -> None:
    """Cancel working reduce-only orders that no longer have anything to reduce."""
    pos = state.positions.get(symbol)
    held = pos.qty if pos is not None else ZERO
    for order in list(state.orders.values()):
        if order.symbol != symbol or not order.reduce_only or not order.is_working:
            continue
        reducible = held > 0 if order.side is Side.SELL else held < 0
        if not reducible:
            _cancel(state, order, ts, effects, "position_closed")


def _apply_non_fill(order: Order, match: Match, ts: datetime, effects: Effects) -> None:
    if match.triggered and not order.triggered:
        order.triggered = True
        _touch(effects, order)
        _event(effects, order, ts, "triggered", reason=match.reason)
    if match.new_trail_ref is not None:
        order.trail_ref_price = match.new_trail_ref
        _touch(effects, order)


def _order_sort_key(order: Order) -> tuple[int, int]:
    return (0 if order.side is Side.SELL else 1, order.id)


def _turn(order: Order, match: Match) -> int:
    """When inside a bar an order has its turn. The open comes first: market orders, then what the opening price
    has reached already (a gap). Nobody can tell from a bar which of the other levels was reached first: stops
    go before limits, which is the worse outcome."""
    if order.type is OrderType.MARKET:
        return 0
    if match.at_open:
        return 1
    stop = order.type in (OrderType.STOP, OrderType.TRAILING_STOP) or (
        order.type is OrderType.STOP_LIMIT and not order.triggered
    )
    return 2 if stop else 3


def _bar_sort_key(state: AccountState, order: Order, match: Match) -> tuple[int, int, int]:
    """Sells and buy-to-covers before the other buys, because they free the funds; on each side as the bar goes."""
    side, number = _order_sort_key(order)
    pos = state.positions.get(order.symbol)
    if pos is not None and pos.qty < 0:
        side = 0
    return (side, _turn(order, match), number)


def process_bar(
    state: AccountState,
    instruments: Mapping[str, InstrumentInfo],
    bars: Mapping[str, Bar],
    marks: Mapping[str, Decimal],
    open_ts: datetime,
    close_ts: datetime,
    effects: Effects,
) -> None:
    """Match every working order against this step's bars (sells before buys).

    ``marks`` are the prices used for affordability checks on *other* holdings (previous closes).
    Fills at the open are stamped ``open_ts``; everything else ``close_ts``. Orders accepted at or
    after ``open_ts`` are not eligible for this bar, and those whose time was over by then expire.
    """
    expire_orders(state, open_ts, effects)
    todo = [
        (order, _match_on_bar(state, instruments[order.symbol], order, bars[order.symbol]))
        for order in state.orders.values()
        if order.is_working and order.symbol in bars and order.submitted_ts < open_ts
    ]
    todo.sort(key=lambda item: _bar_sort_key(state, *item))
    for order, match in todo:
        if order.is_working:  # not cancelled as a side effect of an earlier fill in this bar
            _trade_on_bar(state, instruments, order, match, bars[order.symbol], marks, open_ts, close_ts, effects)
    settle_negative_cash(state, close_ts, effects)


def _match_on_bar(
    state: AccountState,
    instrument: InstrumentInfo,
    order: Order,
    bar: Bar,
    entry_price: Decimal | None = None,
    favorable_ok: bool = True,
) -> Match:
    return match_bar(
        order,
        bar,
        slippage_bps=instrument.slippage_bps(state.settings),
        limit_fill=state.settings.limit_fill,
        entry_price=entry_price,
        favorable_ok=favorable_ok,
    )


def _trade_on_bar(
    state: AccountState,
    instruments: Mapping[str, InstrumentInfo],
    order: Order,
    match: Match,
    bar: Bar,
    marks: Mapping[str, Decimal],
    open_ts: datetime,
    close_ts: datetime,
    effects: Effects,
) -> None:
    """Do what ``match`` says about ``order``; ``open_ts`` is the time of a fill at the open."""
    instrument = instruments[order.symbol]
    _apply_non_fill(order, match, close_ts, effects)
    if match.cancel:
        _cancel(state, order, close_ts, effects, match.reason or "not_marketable")
        return
    if match.fill_price is None:
        return
    ts = open_ts if match.at_open else close_ts
    fill = _execute(state, order, instrument, match, ts, bar.ts, marks, effects, volume=bar.volume)
    if fill is None or order.is_open:
        return
    # Bracket legs released by this fill see the rest of the bar (see the same-bar child rule).
    legs = [
        (leg, _match_on_bar(state, instrument, leg, bar, entry_price=fill.price, favorable_ok=match.at_open))
        for leg in _children(state, order)
        if leg.is_working
    ]
    legs.sort(key=lambda item: (_turn(*item), item[0].id))
    for leg, reached in legs:
        if leg.is_working:
            _trade_on_bar(state, instruments, leg, reached, bar, marks, close_ts, close_ts, effects)


def end_of_bar(state: AccountState, ts: datetime, effects: Effects, *, closed: Collection[str] = ()) -> None:
    """Bar-driven worlds: expire DAY orders that had their session, and anything past ``expires_ts``.

    ``closed`` are symbols whose market held no session on this bar (exchange-traded instruments on a weekend
    bar of a 24x7 instrument): their orders keep waiting for the next session.
    """
    for order in list(state.orders.values()):
        if not order.is_working or order.symbol in closed:
            continue
        if order.submitted_ts >= ts:
            continue
        if order.tif in (TimeInForce.IOC, TimeInForce.FOK):
            _cancel(state, order, ts, effects, "not_marketable")
        elif order.tif is TimeInForce.DAY or (order.expires_ts is not None and order.expires_ts <= ts):
            _cancel(state, order, ts, effects, "expired", OrderStatus.EXPIRED)


def expire_orders(state: AccountState, now: datetime, effects: Effects) -> None:
    """Expire orders whose ``expires_ts`` has passed."""
    for order in list(state.orders.values()):
        if order.is_working and order.expires_ts is not None and order.expires_ts <= now:
            _cancel(state, order, now, effects, "expired", OrderStatus.EXPIRED)


def process_quote(
    state: AccountState,
    instrument: InstrumentInfo,
    quote: Quote,
    marks: Mapping[str, Decimal],
    ts: datetime,
    effects: Effects,
) -> None:
    """Match the account's working orders on one symbol against a quote (sells before buys).

    An order is only eligible for a quote observed at or after its acceptance. Orders that were
    waiting when the current session opened are first evaluated against the official opening price
    (gap rule), then against the quote itself.
    """
    if not quote.in_session:
        return
    settings = state.settings
    todo = sorted(
        (o for o in state.orders.values() if o.is_working and o.symbol == instrument.symbol), key=_order_sort_key
    )
    for order in todo:
        if not order.is_working or quote.observed_at < order.submitted_ts:
            continue
        candidates: list[Quote] = []
        session_key = quote.session_start.isoformat() if quote.session_start is not None else None
        if (
            session_key is not None
            and quote.session_open is not None
            and order.submitted_ts < quote.session_start  # type: ignore[operator]
            and order.meta.get("open_checked") != session_key
        ):
            candidates.append(Quote(ts=quote.session_start, observed_at=quote.observed_at, price=quote.session_open))  # type: ignore[arg-type]
            order.meta = {**order.meta, "open_checked": session_key}
            _touch(effects, order)
        candidates.append(quote)
        for candidate in candidates:
            if not order.is_working:
                break
            match = match_quote(
                order, candidate, slippage_bps=instrument.slippage_bps(settings), spread_bps=settings.spread_bps
            )
            _apply_non_fill(order, match, ts, effects)
            if match.cancel:
                _cancel(state, order, ts, effects, match.reason or "not_marketable")
                break
            if match.fill_price is not None:
                _execute(state, order, instrument, match, ts, candidate.ts, marks, effects)
    settle_negative_cash(state, ts, effects)


# --------------------------------------------------------------------------------------------------
# Cash movements, corporate actions, financing
# --------------------------------------------------------------------------------------------------


def adjust_cash(
    state: AccountState, amount: Decimal, kind: str, ts: datetime, effects: Effects, memo: str = ""
) -> None:
    """Deposit (``amount`` > 0) or withdraw virtual cash. The caller validates availability."""
    amount = money(amount)
    _post_cash(state, effects, ts, kind, amount, memo=memo)
    if kind in ("deposit", "withdrawal"):
        state.net_deposits += amount


def apply_dividend(
    state: AccountState,
    symbol: str,
    per_share: Decimal,
    ts: datetime,
    effects: Effects,
    *,
    qty: Decimal | None = None,
    ref: tuple[str, str] | None = None,
) -> Decimal:
    """Credit (long) or debit (short) a cash dividend. Returns the signed amount.

    ``qty`` is the signed quantity entitled to it when that is not the present position, ``ref`` the
    reference of the ledger row (type and id; the instrument by default).
    """
    if qty is None:
        pos = state.positions.get(symbol)
        qty = ZERO if pos is None else pos.qty
    amount = money(mul(qty, per_share))
    if amount == 0:
        return _CENT0
    ref_type, ref_id = ref or ("instrument", symbol)
    _post_cash(state, effects, ts, "dividend", amount, ref_type, ref_id, f"{per_share} per share on {qty}")
    state.dividends += amount
    return amount


def closed_beyond(held: Decimal, settled_qty: Decimal, ratio: Decimal) -> Decimal:
    """The signed quantity with which a position has been closed beyond what it was, because nobody knew of a reverse
    split: ``held`` is the present one and ``settled_qty`` what was traded since the split took effect. Zero when the
    present position follows from them."""
    before = held - settled_qty
    exact = mul(before, ratio) + settled_qty
    return exact if exact * before < 0 and exact * held <= 0 else ZERO


def apply_split(
    state: AccountState,
    instrument: InstrumentInfo,
    ratio: Decimal,
    ts: datetime,
    effects: Effects,
    cash_in_lieu_price: Decimal | None = None,
    *,
    effective: datetime | None = None,
    ordered_before: datetime | None = None,
    settled_qty: Decimal = ZERO,
    closed_at: Decimal | None = None,
    written_off: Decimal = ZERO,
) -> tuple[Decimal, Decimal]:
    """Adjust a position and its open orders for a split (``ratio`` = new shares per old share).

    ``effective`` is the instant from which the instrument trades on the new basis. With ``ordered_before`` an order
    accepted later is left alone. ``settled_qty`` is the signed quantity traded since ``effective``: it is on the new
    basis already, and only what was held before is multiplied, also when the position has been closed or reversed
    meanwhile. When it was closed with more shares than it had on that basis (:func:`closed_beyond`), what it got or paid
    for them is taken back at ``closed_at``, their average price, together with the debt that was ``written_off``
    because of them.

    Returns the signed fraction of a new share that the account could not keep and the cash posted for it.
    """
    paid_out = (ZERO, _CENT0)
    if ratio <= 0 or ratio == 1:
        return paid_out
    symbol = instrument.symbol
    quantum = instrument.qty_quantum(state.settings)
    pos = state.positions.get(symbol)
    held = pos.qty if pos is not None else ZERO
    before = held - settled_qty
    exact = mul(before, ratio) + settled_qty
    beyond = closed_beyond(held, settled_qty, ratio)
    if before != 0 and pos is None and exact * before > 0:
        # Sold as if it were everything; the shares that are left have borne their cost in that sale already.
        pos = state.positions[symbol] = Position(symbol, ZERO, _CENT0, _CENT0, effective or ts)
    if before != 0 and pos is not None:
        if exact * held <= 0:
            if exact * before <= 0:  # more was closed on the new basis than the position had become
                exact = ZERO
            realized = -pos.cost_basis if held > 0 else pos.cost_basis
            pos.cost_basis = _CENT0
            pos.realized_pnl += realized
            state.realized_pnl += realized
        kept = floor_to(exact, quantum)
        fraction = abs(exact) - abs(kept)
        if fraction > 0:
            # Fractional remainder is paid out (long) or bought in (short) at the post-split price.
            price = cash_in_lieu_price or div(pos.cost_basis, abs(exact))
            value = money(mul(fraction, price))
            removed = money(div(mul(pos.cost_basis, fraction), abs(exact)))
            realized = value - removed if exact > 0 else removed - value
            pos.cost_basis -= removed
            pos.realized_pnl += realized
            state.realized_pnl += realized
            paid_out = (exact - kept, value if exact > 0 else -value)
            _post_cash(
                state,
                effects,
                ts,
                "adjustment",
                paid_out[1],
                "instrument",
                symbol,
                "cash in lieu of fractional shares",
            )
        pos.qty = kept
        if pos.qty == 0:
            del state.positions[symbol]
        effects.touched_symbols.add(symbol)
    if beyond and closed_at is not None:
        value = money(mul(beyond, closed_at))
        state.realized_pnl += value
        memo = "shares closed that a split had taken away before"
        _post_cash(state, effects, ts, "adjustment", value, "instrument", symbol, memo)
        if (owed := min(written_off, value)) > 0:
            _post_cash(state, effects, ts, "adjustment", -owed, memo=WRITE_OFF_REVERSED)
    exhausted: list[Order] = []  # orders for less than one new share
    for order in state.orders.values():
        if order.symbol != symbol or not order.is_open:
            continue
        if ordered_before is not None and order.submitted_ts >= ordered_before:
            continue
        if order.qty is not None:
            remaining = floor_to(mul(order.qty - order.filled_qty, ratio), quantum)
            order.filled_qty = floor_to(mul(order.filled_qty, ratio), quantum)
            order.qty = order.filled_qty + remaining
            if remaining <= 0:
                exhausted.append(order)
        for name in ("limit_price", "stop_price", "trail_amount", "trail_ref_price", "ref_price", "avg_fill_price"):
            value = getattr(order, name)
            if value is not None:
                adjusted = div(value, ratio)
                setattr(order, name, adjusted.quantize(price_tick(adjusted), rounding=ROUND_HALF_EVEN, context=CTX))
        _touch(effects, order)
        _event(effects, order, ts, "replaced", reason="split", ratio=str(ratio))
    for order in exhausted:
        if order.is_working:
            _cancel(state, order, ts, effects, "split")
    _cleanup_reduce_only(state, symbol, ts, effects)
    return paid_out


def accrue_financing(
    state: AccountState,
    marks: Mapping[str, Decimal],
    days: int,
    ts: datetime,
    effects: Effects,
    *,
    later_flows: Decimal = ZERO,
) -> None:
    """Post margin interest on a negative cash balance and borrow fees on short market value.

    ``later_flows`` is the part of the cash balance that was booked after the close.
    """
    if state.kind != "margin" or days <= 0:
        return
    s = state.settings
    balance = state.cash - later_flows
    if balance < 0 and s.margin_rate_apr > 0:
        interest = money(div(mul(mul(-balance, s.margin_rate_apr), Decimal(days)), _DAYS))
        if interest > 0:
            _post_cash(state, effects, ts, "interest", -interest, memo=f"{days}d margin interest")
            state.financing -= interest
    if s.borrow_rate_apr > 0:
        short_value = _CENT0
        for pos in state.positions.values():
            if pos.qty < 0:
                mark, _ = _mark(pos, marks)
                short_value += money(mul(-pos.qty, mark))
        fee = money(div(mul(mul(short_value, s.borrow_rate_apr), Decimal(days)), _DAYS))
        if fee > 0:
            _post_cash(state, effects, ts, "borrow_fee", -fee, memo=f"{days}d stock borrow")
            state.financing -= fee


def settle_negative_cash(state: AccountState, ts: datetime, effects: Effects) -> None:
    """An account with no positions cannot owe money: write the deficit off and record the blow-up."""
    if state.positions or state.cash >= 0:
        return
    deficit = -state.cash
    _post_cash(state, effects, ts, "adjustment", deficit, memo=WRITTEN_OFF)
    state.blown_up_count += 1
    effects.notices.append(
        ("blown_up", f"The account lost more than its equity; a deficit of {deficit} was written off.")
    )


# --------------------------------------------------------------------------------------------------
# Margin
# --------------------------------------------------------------------------------------------------


def evaluate_margin(
    state: AccountState,
    instruments: Mapping[str, InstrumentInfo],
    marks: Mapping[str, Decimal],
    ts: datetime,
    effects: Effects,
    *,
    liquidate: bool,
) -> Valuation:
    """Maintain the margin-call flag and, when ``liquidate`` is set and the call persists, create
    forced-liquidation orders.

    The caller decides when the grace period is over (the next bar in replay worlds; the next session
    open or 60 minutes in the live world) and passes ``liquidate=True`` from then on.
    """
    val = valuation(state, marks)
    if state.kind != "margin":
        return val
    if not val.margin_call:
        if state.margin_call_since_ts is not None:
            state.margin_call_since_ts = None
            effects.account_changed = True
        for order in list(state.orders.values()):  # the deficit is gone: nothing more has to be sold
            if order.is_working and is_liquidation(order):
                _cancel(state, order, ts, effects, "margin_restored")
        return val
    if state.margin_call_since_ts is None:
        state.margin_call_since_ts = ts
        effects.account_changed = True
        effects.notices.append(
            ("margin_call", f"Equity {val.equity} is below the maintenance requirement {val.maintenance_requirement}.")
        )
        return val
    if not liquidate:
        return val
    # An order that is still waiting (a halted instrument) does not hold up the sale of the other positions.
    in_flight = {o.symbol for o in state.orders.values() if o.is_working and is_liquidation(o)}
    if state.positions.keys() <= in_flight:
        return val

    for order in list(state.orders.values()):
        if order.is_open and not order.reduce_only and order.parent_order_id is None:
            _cancel(state, order, ts, effects, "margin_liquidation")
    if val.equity <= 0 or val.maintenance_requirement <= 0:
        fraction = _ONE
    else:
        keep = div(val.equity, mul(val.maintenance_requirement, _LIQUIDATION_BUFFER))
        fraction = min(_ONE, max(ZERO, _ONE - keep))
    for pos in list(state.positions.values()):
        instrument = instruments.get(pos.symbol)
        if instrument is None or pos.symbol in in_flight:
            continue
        quantum = instrument.qty_quantum(state.settings)
        steps = (mul(abs(pos.qty), fraction) / quantum).to_integral_value(rounding=ROUND_CEILING)
        qty = min(abs(pos.qty), steps * quantum)
        if qty <= 0:
            continue
        order = Order(
            id=state.allocate_order_id(),
            symbol=pos.symbol,
            side=Side.SELL if pos.qty > 0 else Side.BUY,
            type=OrderType.MARKET,
            qty=qty,
            notional=None,
            limit_price=None,
            stop_price=None,
            trail_amount=None,
            trail_percent=None,
            tif=TimeInForce.GTC,
            status=OrderStatus.NEW,
            submitted_ts=ts,
            ref_price=marks.get(pos.symbol),
            reduce_only=True,
            source="system",
            note="margin liquidation",
            meta={"liquidation": True},
        )
        state.orders[order.id] = order
        effects.new_orders.append(order)
        _event(effects, order, ts, "accepted", reason="margin_liquidation")
    effects.notices.append(("liquidation", "Positions are being reduced to restore the margin requirement."))
    return val


# --------------------------------------------------------------------------------------------------
# Helpers for callers
# --------------------------------------------------------------------------------------------------


def marks_from_bars(bars: Mapping[str, Bar], field: str = "close") -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for symbol, bar in bars.items():
        price = to_price(getattr(bar, field))
        if price is not None:
            out[symbol] = price
    return out


def remap_order_ids(state: AccountState, effects: Effects, mapping: Mapping[int, int]) -> None:
    """Replace placeholder order ids by real ones after the caller has inserted the new rows."""
    if not mapping:
        return
    for order in list(state.orders.values()) + effects.new_orders:
        if order.id in mapping:
            order.id = mapping[order.id]
        if order.parent_order_id in mapping:
            order.parent_order_id = mapping[order.parent_order_id]  # type: ignore[index]
        if order.oco_group and order.oco_group.startswith("oco-"):
            try:
                old = int(order.oco_group[4:])
            except ValueError:
                continue
            if old in mapping:
                order.oco_group = f"oco-{mapping[old]}"
    state.orders = {o.id: o for o in state.orders.values()}
    effects.fills[:] = [
        Fill(
            mapping.get(f.order_id, f.order_id),
            f.symbol,
            f.side,
            f.qty,
            f.price,
            f.notional,
            f.commission,
            f.realized_pnl,
            f.ts,
            f.market_ts,
        )
        for f in effects.fills
    ]
    for index, noted in enumerate(effects.events):
        data = noted.data
        if data.get("parent") in mapping:  # an exit names its entry
            data = {**data, "parent": mapping[data["parent"]]}
        effects.events[index] = OrderEvent(mapping.get(noted.order_id, noted.order_id), noted.ts, noted.kind, data)
    effects.cash[:] = [
        CashEntry(
            c.ts,
            c.kind,
            c.amount,
            c.balance_after,
            c.ref_type,
            str(mapping.get(int(c.ref_id), c.ref_id))
            if c.ref_type == "order" and c.ref_id.lstrip("-").isdigit()
            else c.ref_id,
            c.memo,
        )
        for c in effects.cash
    ]
    effects.touched_orders = {mapping.get(i, i) for i in effects.touched_orders}
