"""Data types of the simulation engine.

The engine is pure: it works on these plain dataclasses, performs no I/O and knows nothing about the
database. The backtester keeps them in memory; the simulator services load them from and store them to the
ORM. Exact values are ``Decimal``; market data arrives as floats and is converted at the fill boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.core.money import QTY_CRYPTO, QTY_FRACTIONAL, QTY_WHOLE, ZERO, D


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"
    TRAILING_STOP = "trailing_stop"


class TimeInForce(StrEnum):
    DAY = "day"
    GTC = "gtc"
    IOC = "ioc"
    FOK = "fok"


class OrderStatus(StrEnum):
    HELD = "held"  # bracket child waiting for its parent to fill
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    EXPIRED = "expired"
    REJECTED = "rejected"


WORKING_STATUSES = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
OPEN_STATUSES = frozenset({OrderStatus.HELD, OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
CLOSED_STATUSES = frozenset({OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.EXPIRED, OrderStatus.REJECTED})


class RejectReason(StrEnum):
    ACCOUNT_CLOSED = "account_closed"
    WORLD_FINISHED = "world_finished"
    TOO_MANY_ORDERS = "too_many_open_orders"
    NOT_TRADABLE = "not_tradable"
    NO_MARKET_DATA = "no_market_data"
    CURRENCY_MISMATCH = "currency_mismatch"
    INVALID_ORDER = "invalid_order"
    INVALID_QUANTITY = "invalid_quantity"
    FRACTIONAL_NOT_ALLOWED = "fractional_not_allowed"
    INVALID_PRICE = "invalid_price"
    INVALID_TIF = "invalid_time_in_force"
    LIQUIDITY_GUARD = "liquidity_guard"
    INSUFFICIENT_POSITION = "insufficient_position"
    NOT_SHORTABLE = "not_shortable"
    SHORTING_DISABLED = "shorting_disabled"
    INSUFFICIENT_BUYING_POWER = "insufficient_buying_power"
    INSUFFICIENT_FUNDS = "insufficient_funds"
    NOTHING_TO_REDUCE = "nothing_to_reduce"
    MARGIN_CALL = "margin_call_reduce_only"
    NOTIONAL_TOO_SMALL = "notional_too_small"
    DUPLICATE_CLIENT_ORDER_ID = "duplicate_client_order_id"
    COMPETITION_NOT_STARTED = "competition_not_started"
    COMPETITION_ENDED = "competition_ended"
    COMPETITION_SYMBOL = "competition_symbol_not_allowed"
    COMPETITION_AUTOMATION = "competition_automation_not_allowed"
    COMPETITION_POSITION = "competition_position_too_large"
    COMPETITION_PRICE = "competition_price_too_low"
    LEADERBOARD_SYMBOL = "leaderboard_symbol_not_allowed"
    SPLIT_PENDING = "split_pending"


@dataclass(frozen=True, slots=True)
class CommissionModel:
    """``none`` | ``per_share`` (rate per share) | ``percent`` (rate = fraction of notional) | ``flat``."""

    kind: str = "none"
    rate: Decimal = ZERO
    minimum: Decimal = ZERO
    #: Cap as a fraction of the trade's notional (``per_share`` only), e.g. 0.01 = 1 %.
    max_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AccountSettings:
    """Trading rules of one account (parsed from ``accounts.settings``)."""

    commission: CommissionModel = CommissionModel()
    slippage_bps: Decimal = Decimal("1")
    crypto_slippage_bps: Decimal = Decimal("5")
    #: Half-spread added to market fills when the data source has no bid/ask.
    spread_bps: Decimal = ZERO
    allow_fractional: bool = True
    allow_short: bool = False
    initial_margin: Decimal = Decimal("0.5")
    maintenance_long: Decimal = Decimal("0.25")
    maintenance_short: Decimal = Decimal("0.30")
    margin_rate_apr: Decimal = Decimal("0.08")
    borrow_rate_apr: Decimal = Decimal("0.01")
    liquidity_guard: bool = False
    #: ``touch``: a limit fills when the bar reaches it; ``through``: the bar must trade through it.
    limit_fill: str = "touch"
    #: Maximum share of a bar's volume one order may take (``None`` = unlimited liquidity).
    max_participation: Decimal | None = None
    max_open_orders: int = 200

    @staticmethod
    def from_dict(raw: dict[str, Any] | None) -> AccountSettings:
        raw = dict(raw or {})
        comm = raw.pop("commission", None) or {}
        commission = CommissionModel(
            kind=str(comm.get("kind", "none")),
            rate=D(comm.get("rate", "0")),
            minimum=D(comm.get("minimum", "0")),
            max_pct=None if comm.get("max_pct") in (None, "") else D(comm["max_pct"]),
        )
        defaults = AccountSettings()
        kwargs: dict[str, Any] = {"commission": commission}
        for name in (
            "slippage_bps",
            "crypto_slippage_bps",
            "spread_bps",
            "initial_margin",
            "maintenance_long",
            "maintenance_short",
            "margin_rate_apr",
            "borrow_rate_apr",
        ):
            if raw.get(name) is not None:
                kwargs[name] = D(raw[name])
        for name in ("allow_fractional", "allow_short", "liquidity_guard"):
            if raw.get(name) is not None:
                kwargs[name] = bool(raw[name])
        if raw.get("limit_fill") in ("touch", "through"):
            kwargs["limit_fill"] = raw["limit_fill"]
        if raw.get("max_participation") not in (None, ""):
            kwargs["max_participation"] = D(raw["max_participation"])
        if raw.get("max_open_orders") is not None:
            kwargs["max_open_orders"] = int(raw["max_open_orders"])
        return AccountSettings(**{**{f: getattr(defaults, f) for f in defaults.__slots__}, **kwargs})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "commission": {
                "kind": self.commission.kind,
                "rate": str(self.commission.rate),
                "minimum": str(self.commission.minimum),
                "max_pct": None if self.commission.max_pct is None else str(self.commission.max_pct),
            }
        }
        for name in self.__slots__:
            if name == "commission":
                continue
            value = getattr(self, name)
            out[name] = str(value) if isinstance(value, Decimal) else value
        return out


@dataclass(frozen=True, slots=True)
class InstrumentInfo:
    symbol: str
    asset_class: str = "equity"  # equity | etf | index | crypto | synthetic
    currency: str = "USD"
    tradable: bool = True
    shortable: bool = True
    fractionable: bool = True
    #: 20-day average daily share volume, when known (liquidity guard).
    avg_daily_volume: float | None = None

    @property
    def is_crypto(self) -> bool:
        return self.asset_class == "crypto"

    def qty_quantum(self, settings: AccountSettings) -> Decimal:
        if self.is_crypto:
            return QTY_CRYPTO
        if settings.allow_fractional and self.fractionable:
            return QTY_FRACTIONAL
        return QTY_WHOLE

    def slippage_bps(self, settings: AccountSettings) -> Decimal:
        return settings.crypto_slippage_bps if self.is_crypto else settings.slippage_bps


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLCV bar. ``ts`` is the bar key (session date at 00:00 UTC for daily bars)."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True, slots=True)
class Quote:
    """A live quote. ``observed_at`` is when the platform fetched it; orders accepted after that
    instant can never be filled by it."""

    ts: datetime
    observed_at: datetime
    price: float
    bid: float | None = None
    ask: float | None = None
    #: True while the instrument's regular session is open (always true for 24×7 instruments).
    in_session: bool = True
    #: Official opening price of the current session, once known.
    session_open: float | None = None
    #: Start of the current regular session, when known.
    session_start: datetime | None = None


@dataclass(slots=True)
class Position:
    symbol: str
    #: Signed quantity: positive long, negative short.
    qty: Decimal
    #: Total opening cost of the open quantity (always >= 0).
    cost_basis: Decimal
    realized_pnl: Decimal
    opened_ts: datetime

    @property
    def avg_cost(self) -> Decimal:
        return ZERO if self.qty == 0 else self.cost_basis / abs(self.qty)


@dataclass(slots=True)
class Order:
    id: int
    symbol: str
    side: Side
    type: OrderType
    qty: Decimal | None
    notional: Decimal | None
    limit_price: Decimal | None
    stop_price: Decimal | None
    trail_amount: Decimal | None
    trail_percent: Decimal | None
    tif: TimeInForce
    status: OrderStatus
    submitted_ts: datetime
    trail_ref_price: Decimal | None = None
    filled_qty: Decimal = ZERO
    filled_notional: Decimal = Decimal("0.00")
    avg_fill_price: Decimal | None = None
    ref_price: Decimal | None = None
    triggered: bool = False
    reduce_only: bool = False
    parent_order_id: int | None = None
    oco_group: str | None = None
    reject_reason: str = ""
    source: str = "user"
    source_ref: str = ""
    note: str = ""
    client_order_id: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    expires_ts: datetime | None = None
    closed_ts: datetime | None = None

    @property
    def is_working(self) -> bool:
        return self.status in WORKING_STATUSES

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def remaining_qty(self) -> Decimal | None:
        """Quantity still to fill (``None`` for a notional order that has not filled yet)."""
        return None if self.qty is None else self.qty - self.filled_qty


@dataclass(frozen=True, slots=True)
class BracketLeg:
    """A protective exit attached to an entry order: an absolute ``price`` or a ``pct`` distance from
    the parent's fill price (0.05 = 5 %)."""

    price: Decimal | None = None
    pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class TrailSpec:
    amount: Decimal | None = None
    percent: Decimal | None = None  # 0.05 = 5 %


@dataclass(slots=True)
class OrderRequest:
    symbol: str
    side: Side
    type: OrderType = OrderType.MARKET
    qty: Decimal | None = None
    notional: Decimal | None = None
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    trail_amount: Decimal | None = None
    trail_percent: Decimal | None = None
    tif: TimeInForce = TimeInForce.DAY
    reduce_only: bool = False
    client_order_id: str | None = None
    source: str = "user"
    source_ref: str = ""
    note: str = ""
    stop_loss: BracketLeg | None = None
    take_profit: BracketLeg | None = None
    trailing_stop: TrailSpec | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    expires_ts: datetime | None = None


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: int
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    notional: Decimal
    commission: Decimal
    realized_pnl: Decimal
    ts: datetime
    market_ts: datetime | None


@dataclass(frozen=True, slots=True)
class CashEntry:
    ts: datetime
    #: deposit|withdrawal|trade|commission|dividend|interest|borrow_fee|adjustment|reset
    kind: str
    amount: Decimal
    balance_after: Decimal
    ref_type: str = ""
    ref_id: str = ""
    memo: str = ""


@dataclass(frozen=True, slots=True)
class OrderEvent:
    order_id: int
    ts: datetime
    kind: str  # accepted|activated|triggered|fill|replaced|canceled|expired|rejected
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Effects:
    """Everything an engine call changed, for persistence and notifications."""

    fills: list[Fill] = field(default_factory=list)
    cash: list[CashEntry] = field(default_factory=list)
    events: list[OrderEvent] = field(default_factory=list)
    #: Orders created by the call (the submitted order, bracket legs, liquidation orders).
    new_orders: list[Order] = field(default_factory=list)
    #: Ids of pre-existing orders whose fields changed.
    touched_orders: set[int] = field(default_factory=set)
    #: Symbols whose position changed (created, updated or closed).
    touched_symbols: set[str] = field(default_factory=set)
    account_changed: bool = False
    #: Human-readable notices for the account owner (margin call, liquidation, blow-up).
    notices: list[tuple[str, str]] = field(default_factory=list)

    def merge(self, other: Effects) -> None:
        self.fills.extend(other.fills)
        self.cash.extend(other.cash)
        self.events.extend(other.events)
        self.new_orders.extend(other.new_orders)
        self.touched_orders |= other.touched_orders
        self.touched_symbols |= other.touched_symbols
        self.account_changed = self.account_changed or other.account_changed
        self.notices.extend(other.notices)


@dataclass(slots=True)
class AccountState:
    """The mutable state of one account as the engine sees it."""

    kind: str  # cash | margin
    cash: Decimal
    settings: AccountSettings = AccountSettings()
    currency: str = "USD"
    realized_pnl: Decimal = Decimal("0.00")
    fees_paid: Decimal = Decimal("0.00")
    dividends: Decimal = Decimal("0.00")
    financing: Decimal = Decimal("0.00")
    net_deposits: Decimal = Decimal("0.00")
    margin_call_since_ts: datetime | None = None
    blown_up_count: int = 0
    positions: dict[str, Position] = field(default_factory=dict)
    #: Open orders (held and working) by id. Closed orders are removed by the caller when convenient.
    orders: dict[int, Order] = field(default_factory=dict)
    #: Allocates ids for orders the engine creates itself. The simulator service hands out
    #: placeholders and rewrites them when the rows are inserted.
    next_order_id: int = 1

    def allocate_order_id(self) -> int:
        value = self.next_order_id
        self.next_order_id += 1
        return value

    def working_orders(self) -> list[Order]:
        return [o for o in self.orders.values() if o.is_working]

    def open_orders(self) -> list[Order]:
        return [o for o in self.orders.values() if o.is_open]


@dataclass(frozen=True, slots=True)
class Valuation:
    cash: Decimal
    long_value: Decimal
    short_value: Decimal  # positive number
    equity: Decimal
    unrealized_pnl: Decimal
    #: Cash (cash account) or margin capacity (margin account) not yet committed to working orders.
    buying_power: Decimal
    reserved: Decimal
    initial_requirement: Decimal
    maintenance_requirement: Decimal
    margin_call: bool
    #: Symbols valued at cost because no mark was available.
    stale_symbols: tuple[str, ...] = ()

    @property
    def gross_value(self) -> Decimal:
        return self.long_value + self.short_value
