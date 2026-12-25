"""Request and response models of the simulator routes: worlds, accounts, orders, leaderboard.

Exact values (cash, quantities, order and fill prices, cost basis) travel as decimal strings; analytics
(returns, equity curve points, performance metrics) are JSON numbers. Fields ending in ``_ts`` are world
time, fields ending in ``_at`` wall time.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from app.api.schemas.common import ApiModel, DailyRatio, DecimalStr, RequestModel, UtcDateTime

__all__ = [
    "AccountCreateIn",
    "AccountDetailOut",
    "AccountOut",
    "AccountUpdateIn",
    "AutomationOut",
    "BenchmarkOut",
    "BracketIn",
    "BracketLegIn",
    "CanceledOut",
    "CashIn",
    "ClosePositionIn",
    "EquityCurveOut",
    "EquityPointOut",
    "FillOut",
    "HabitsOut",
    "LeaderboardEntryOut",
    "LeaderboardOut",
    "LedgerEntryOut",
    "MetricsOut",
    "OrderDetailOut",
    "OrderEventOut",
    "OrderIn",
    "OrderLegOut",
    "OrderOut",
    "OrderPreviewOut",
    "OrderRemarkOut",
    "OrderReplaceIn",
    "PerformanceOut",
    "PlayIn",
    "PositionLimitOut",
    "PositionOut",
    "ResetIn",
    "RunToIn",
    "ScenarioOut",
    "StepIn",
    "StepOut",
    "TradeOut",
    "TradeStatsOut",
    "TrailIn",
    "WorldCreateIn",
    "WorldOut",
    "WorldUpdateIn",
]

Name = Annotated[str, Field(min_length=1, max_length=100)]
PositiveDecimal = Annotated[DecimalStr, Field(gt=0)]

OrderSide = Literal["buy", "sell"]
OrderKind = Literal["market", "limit", "stop", "stop_limit", "trailing_stop"]
OrderTif = Literal["day", "gtc", "ioc", "fok"]


# --- worlds -----------------------------------------------------------------------------------------


class WorldOut(ApiModel):
    id: int
    kind: Literal["live", "replay"]
    name: str
    status: Literal["running", "paused", "finished"]
    #: What the replay stepper is doing: ``idle``, ``stepping`` or ``settling`` (automations at work).
    phase: str
    data_mode: Literal["market", "synthetic"]
    calendar: str
    #: The world's present: the wall clock (live) or the close of the last completed session (replay).
    now_ts: UtcDateTime
    last_session: date | None
    start: date | None
    end: date | None
    #: Sessions per second while auto-playing.
    speed: float
    #: The caller's own replay world: they open accounts in it, change and delete it.
    owned: bool
    #: Whether the caller moves the clock: the owner, in the world of a competition its organizer and administrators.
    can_control: bool
    #: The competition the world exists for.
    competition_id: int | None
    created_at: UtcDateTime | None


class WorldCreateIn(RequestModel):
    name: Annotated[str, Field(max_length=100)] = ""
    #: First visible session. Required unless ``scenario`` is given.
    start: date | None = None
    end: date | None = None
    data_mode: Literal["market", "synthetic"] = "market"
    calendar: Literal["XNYS", "24x7"] = "XNYS"
    speed: Annotated[float, Field(gt=0)] = 1.0
    #: Key of a preset from ``GET /worlds/scenarios``; supplies the dates and the name.
    scenario: Annotated[str | None, Field(max_length=64)] = None


class WorldUpdateIn(RequestModel):
    name: Name | None = None
    speed: Annotated[float | None, Field(gt=0)] = None
    #: A new end date; an explicit ``null`` removes the end.
    end: date | None = None


class ScenarioOut(ApiModel):
    key: str
    name: str
    start: date
    end: date
    description: str


class StepIn(RequestModel):
    steps: Annotated[int, Field(ge=1, le=260)] = 1


class StepOut(ApiModel):
    world: WorldOut
    #: Sessions actually completed by this call.
    steps: int
    finished: bool
    #: True when the world caught up with the real present and cannot advance further yet.
    at_present: bool


class PlayIn(RequestModel):
    speed: Annotated[float | None, Field(gt=0)] = None


class RunToIn(RequestModel):
    date: date


# --- accounts ---------------------------------------------------------------------------------------


class AutomationOut(ApiModel):
    #: ``bot`` | ``agent`` | ...
    kind: str
    ref_id: str


class PositionOut(ApiModel):
    symbol: str
    #: Signed: negative for a short position.
    qty: DecimalStr
    cost_basis: DecimalStr
    avg_cost: DecimalStr
    mark: DecimalStr | None
    market_value: DecimalStr
    unrealized_pnl: DecimalStr
    realized_pnl: DecimalStr
    opened_ts: UtcDateTime
    #: A dividend that is on the balance already although quotes still contain it: the share goes ex with the next
    #: session, or has not traded since it did (negative for a short position). `mark` and the values are without it.
    #: `null` when there is none.
    dividend_ahead: DecimalStr | None


PriceKind = Literal["real", "generated", "mixed"]


class StandstillOut(ApiModel):
    """The account trades at another kind of prices than the server has now. Nothing happens on it, and it is valued
    at the prices of its latest snapshot; its owner can read, close or reset it."""

    kind: PriceKind
    #: The kind that the server has now.
    current: PriceKind
    #: The time of the figures; `null` when it was never valued.
    as_of_ts: UtcDateTime | None
    #: The reason in one or two sentences.
    message: str


class AccountOut(ApiModel):
    id: int
    world_id: int
    world_kind: Literal["live", "replay"]
    #: The present of the account's world.
    world_now_ts: UtcDateTime
    name: str
    kind: Literal["cash", "margin"]
    currency: str
    status: Literal["active", "closed"]
    is_public: bool
    competition_id: int | None
    starting_cash: DecimalStr
    net_deposits: DecimalStr
    cash: DecimalStr
    equity: DecimalStr
    buying_power: DecimalStr
    reserved: DecimalStr
    long_value: DecimalStr
    short_value: DecimalStr
    unrealized_pnl: DecimalStr
    realized_pnl: DecimalStr
    fees_paid: DecimalStr
    dividends: DecimalStr
    financing: DecimalStr
    #: Equity minus the money paid in.
    net_pnl: DecimalStr
    #: Simple return on the money paid in (a fraction).
    total_return: float | None
    initial_requirement: DecimalStr
    maintenance_requirement: DecimalStr
    margin_call: bool
    margin_call_since_ts: UtcDateTime | None
    #: Symbols valued at cost because no price was available.
    stale_symbols: list[str]
    open_orders: int
    positions_count: int
    reset_count: int
    blown_up_count: int
    #: The trading rules in effect (commission, slippage, shorting, margin rates, liquidity guard).
    settings: dict[str, Any]
    automation: AutomationOut | None
    #: Kind of the prices of real symbols it trades at, set by its first order for one; `null` before that.
    price_kind: PriceKind | None
    #: Set while the account stands still.
    standstill: StandstillOut | None
    created_at: UtcDateTime


class AccountDetailOut(AccountOut):
    positions: list[PositionOut]


class AccountCreateIn(RequestModel):
    name: Name
    world_id: int = 1
    kind: Literal["cash", "margin"] = "cash"
    #: Defaults to the installation's starting cash.
    starting_cash: PositiveDecimal | None = None
    settings: dict[str, Any] | None = None
    #: Opt in to the public leaderboard (live world only, with a starting cash of at least 1,000).
    is_public: bool = False


class AccountUpdateIn(RequestModel):
    name: Name | None = None
    #: Merged over the current rules.
    settings: dict[str, Any] | None = None
    is_public: bool | None = None


class ResetIn(RequestModel):
    starting_cash: PositiveDecimal | None = None


class CashIn(RequestModel):
    action: Literal["deposit", "withdraw"]
    amount: PositiveDecimal
    memo: Annotated[str, Field(max_length=200)] = ""


# --- orders -----------------------------------------------------------------------------------------


class BracketLegIn(RequestModel):
    """An exit at an absolute ``price`` or at a ``pct`` distance from the entry fill (0.05 = 5%)."""

    price: PositiveDecimal | None = None
    pct: PositiveDecimal | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.price is None) == (self.pct is None):
            raise ValueError("give exactly one of price and pct")
        return self


class TrailIn(RequestModel):
    amount: PositiveDecimal | None = None
    #: 0.05 = 5 %.
    percent: PositiveDecimal | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.amount is None) == (self.percent is None):
            raise ValueError("give exactly one of amount and percent")
        return self


class BracketIn(RequestModel):
    stop_loss: BracketLegIn | None = None
    take_profit: BracketLegIn | None = None
    trailing_stop: TrailIn | None = None

    @model_validator(mode="after")
    def _one_protective_stop(self) -> Self:
        if self.stop_loss is not None and self.trailing_stop is not None:
            raise ValueError("a bracket has either a stop_loss or a trailing_stop, not both")
        if self.stop_loss is None and self.take_profit is None and self.trailing_stop is None:
            raise ValueError("a bracket needs at least one leg")
        return self


class OrderIn(RequestModel):
    symbol: Annotated[str, Field(min_length=1, max_length=32)]
    side: OrderSide
    type: OrderKind = "market"
    qty: PositiveDecimal | None = None
    #: Market orders only: an amount of money instead of a quantity.
    notional: PositiveDecimal | None = None
    limit_price: PositiveDecimal | None = None
    stop_price: PositiveDecimal | None = None
    trail_amount: PositiveDecimal | None = None
    trail_percent: PositiveDecimal | None = None
    tif: OrderTif = "day"
    reduce_only: bool = False
    #: Idempotency key, unique per account: a repeated submission returns the original order.
    client_order_id: Annotated[str | None, Field(min_length=1, max_length=64)] = None
    note: Annotated[str, Field(max_length=4000)] = ""
    bracket: BracketIn | None = None


class OrderReplaceIn(RequestModel):
    qty: PositiveDecimal | None = None
    limit_price: PositiveDecimal | None = None
    stop_price: PositiveDecimal | None = None
    trail_amount: PositiveDecimal | None = None
    trail_percent: PositiveDecimal | None = None

    @model_validator(mode="after")
    def _something_changes(self) -> Self:
        if not self.model_fields_set or all(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("give at least one value to change")
        return self


class ClosePositionIn(RequestModel):
    #: Part of the position to close; the whole position when omitted.
    qty: PositiveDecimal | None = None
    note: Annotated[str, Field(max_length=4000)] = ""


class OrderLegOut(ApiModel):
    """An order without its bracket legs."""

    id: int
    account_id: int
    symbol: str
    client_order_id: str | None
    side: OrderSide
    type: OrderKind
    qty: DecimalStr | None
    notional: DecimalStr | None
    limit_price: DecimalStr | None
    stop_price: DecimalStr | None
    trail_amount: DecimalStr | None
    trail_percent: DecimalStr | None
    tif: OrderTif
    status: Literal["held", "new", "partially_filled", "filled", "canceled", "expired", "rejected"]
    filled_qty: DecimalStr
    avg_fill_price: DecimalStr | None
    #: The latest visible price when the order was accepted.
    ref_price: DecimalStr | None
    reduce_only: bool
    parent_order_id: int | None
    oco_group: str | None
    reject_reason: str
    source: str
    source_ref: str
    note: str
    submitted_ts: UtcDateTime
    expires_ts: UtcDateTime | None
    closed_ts: UtcDateTime | None


class OrderOut(OrderLegOut):
    #: Bracket children created with the order (status ``held`` until the parent fills).
    legs: list[OrderLegOut] = Field(default_factory=list)


class OrderEventOut(ApiModel):
    id: int
    ts: UtcDateTime
    #: accepted | activated | triggered | fill | replaced | canceled | expired | rejected
    kind: str
    data: dict[str, Any]


class FillOut(ApiModel):
    id: int
    order_id: int
    account_id: int
    symbol: str
    side: OrderSide
    qty: DecimalStr
    price: DecimalStr
    notional: DecimalStr
    commission: DecimalStr
    realized_pnl: DecimalStr
    ts: UtcDateTime
    #: Time of the quote or bar that produced the fill.
    market_ts: UtcDateTime | None


class OrderDetailOut(OrderOut):
    events: list[OrderEventOut]
    fills: list[FillOut]


class PositionLimitOut(ApiModel):
    """What the largest position allowed in a competition leaves for an order like the one previewed."""

    max_position_pct: float
    #: That share of the present equity.
    max_value: DecimalStr
    #: Largest quantity the rule accepts now, working orders counted as filled. Buying power may allow less.
    max_qty: DecimalStr


class ConcentrationRemarkOut(ApiModel):
    """With this order and the working ones the position is a large part of the account."""

    kind: Literal["concentration"]
    symbol: str
    #: Fractions of the equity: the position, and the share from which on it is remarked for this instrument.
    share: float
    threshold: float


class LosingPositionRemarkOut(ApiModel):
    """The order enlarges a position that stands at a loss."""

    kind: Literal["losing_position"]
    symbol: str
    #: Loss relative to the average cost, a positive fraction.
    loss: float
    avg_cost: DecimalStr
    price: DecimalStr


class WinnerSoldRemarkOut(ApiModel):
    """The order reduces a winner while a loser has been held much longer."""

    kind: Literal["winner_sold"]
    symbol: str
    gain: float
    held_days: int
    loser_symbol: str
    loser_loss: float
    loser_held_days: int


class ManyRoundTripsRemarkOut(ApiModel):
    """The account has completed many round trips lately, whatever the symbol of this order."""

    kind: Literal["many_round_trips"]
    sessions: int
    round_trips: int
    #: There were more executions than are looked at: the figures are lower bounds.
    at_least: bool
    #: Commissions and slippage, and their share of the present equity.
    costs: DecimalStr
    costs_pct: float


OrderRemarkOut = Annotated[
    ConcentrationRemarkOut | LosingPositionRemarkOut | WinnerSoldRemarkOut | ManyRoundTripsRemarkOut,
    Field(discriminator="kind"),
]


class OrderPreviewOut(ApiModel):
    #: False when the simulator would reject the order; see ``reject_reason``.
    accepted: bool
    reject_reason: str
    reject_details: dict[str, Any]
    symbol: str
    ref_price: DecimalStr | None
    est_price: DecimalStr | None
    est_qty: DecimalStr | None
    est_notional: DecimalStr | None
    est_commission: DecimalStr | None
    #: Estimated change of cash when the order fills (negative for a purchase).
    est_cash_effect: DecimalStr | None
    buying_power_before: DecimalStr
    buying_power_after: DecimalStr
    executes: Literal["next_quote", "next_session_open", "next_bar"]
    warnings: list[str]
    #: ``null`` where no such rule applies to the order.
    position_limit: PositionLimitOut | None
    #: Facts about the account that bear on this order, the most relevant first; none while the user has switched
    #: them off (preference ``order_remarks``).
    remarks: list[OrderRemarkOut]


class CanceledOut(ApiModel):
    canceled: int


class LedgerEntryOut(ApiModel):
    id: int
    account_id: int
    ts: UtcDateTime
    #: deposit | withdrawal | trade | commission | dividend | interest | borrow_fee | adjustment | reset
    kind: str
    amount: DecimalStr
    balance_after: DecimalStr
    ref_type: str
    ref_id: str
    memo: str


class TradeOut(ApiModel):
    """A round trip: from opening a position in one direction until it is flat again."""

    symbol: str
    direction: Literal["long", "short"]
    qty: DecimalStr
    entry_ts: UtcDateTime
    exit_ts: UtcDateTime | None
    entry_price: DecimalStr
    exit_price: DecimalStr | None
    realized_pnl: DecimalStr
    fees: DecimalStr
    net_pnl: DecimalStr
    is_open: bool
    holding_seconds: float | None


# --- analytics --------------------------------------------------------------------------------------


class EquityPointOut(ApiModel):
    ts: UtcDateTime
    kind: Literal["eod", "intraday"]
    equity: float
    cash: float
    long_value: float
    short_value: float
    net_flow: float


class EquityCurveOut(ApiModel):
    account_id: int
    range: str
    points: list[EquityPointOut]


class MetricsOut(ApiModel):
    periods: int
    total_return: float
    cagr: float | None
    volatility: DailyRatio
    sharpe: DailyRatio
    sortino: DailyRatio
    #: A non-positive fraction (-0.12 = 12 % below the previous peak).
    max_drawdown: float
    best_period: float | None
    worst_period: float | None


class TradeStatsOut(ApiModel):
    closed: int
    open: int
    wins: int
    losses: int
    #: This and the profit factor are null for fewer than 20 closed round trips.
    win_rate: float | None
    profit_factor: float | None
    average_win: float | None
    average_loss: float | None
    average_holding_days: float | None


class BenchmarkOut(ApiModel):
    symbol: str
    metrics: MetricsOut
    excess_return: float
    beta: DailyRatio
    correlation: DailyRatio
    #: Growth of one unit, aligned with the report's ``timestamps``.
    curve: list[float]


class PerformanceOut(ApiModel):
    account_id: int
    start_ts: UtcDateTime | None
    end_ts: UtcDateTime | None
    start_equity: float | None
    end_equity: float | None
    net_flow: float
    metrics: MetricsOut
    trades: TradeStatsOut
    benchmark: BenchmarkOut | None
    timestamps: list[UtcDateTime]
    #: Time-weighted growth of one unit at each timestamp.
    curve: list[float]


class LargestPositionOut(ApiModel):
    symbol: str
    #: Absolute market value, and its share of the equity (``null`` without equity).
    value: DecimalStr
    share: float | None


class HabitsOut(ApiModel):
    """How an account trades. Counts and sums are always given; the other figures are ``null`` until enough round trips
    (``minimum``) are closed, the two shares also while they rest on fewer winners or losers than that."""

    account_id: int
    minimum: int
    #: The first execution considered, and whether it is the first one of the account.
    since_ts: UtcDateTime | None
    complete: bool
    executions: int
    #: Closed round trips, and those that ended with a gain or a loss after commissions.
    closed: int
    winners: int
    losers: int
    #: Open positions that stand at a gain or a loss.
    open_winners: int
    open_losers: int
    largest: LargestPositionOut | None
    #: Value of all purchases and sales; commissions and slippage.
    traded_value: DecimalStr
    costs: DecimalStr
    #: Both relative to the average equity of the period.
    turnover: float | None
    costs_pct: float | None
    #: Median holding time.
    winners_held_days: float | None
    losers_held_days: float | None
    #: Closed winners out of all winners, closed and open; the same for losers.
    gains_realized: float | None
    losses_realized: float | None


# --- leaderboard ------------------------------------------------------------------------------------


class LeaderboardEntryOut(ApiModel):
    rank: int
    account_id: int
    account_name: str
    #: The owner's display name (their user name when none is set).
    trader: str
    #: Time-weighted return over the period (a fraction).
    return_pct: float
    #: A non-positive fraction.
    max_drawdown: float
    sharpe: DailyRatio
    #: Completed sessions inside the period.
    sessions: int
    #: Completed sessions of the whole record.
    age_sessions: int
    #: Records the trader has begun on the leaderboard with all accounts, those that are not there any more included.
    attempts: int
    since_ts: UtcDateTime
    is_mine: bool


class LeaderboardOut(ApiModel):
    period: Literal["1m", "3m", "ytd", "all"]
    #: Accounts younger than this many sessions are not ranked.
    min_sessions: int
    generated_at: UtcDateTime
    entries: list[LeaderboardEntryOut]
    #: The caller's public accounts whose record is still too short to be ranked.
    pending_account_ids: list[int]
