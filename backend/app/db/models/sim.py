"""Simulator: worlds, paper accounts, orders, fills, positions, cash ledger, snapshots, competitions.

Columns typed ``Decimal`` are exact (``DecimalText``). Columns ending in ``_ts`` hold *world* time (the
simulator clock of the account's world); ``*_at`` columns hold wall time.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import utcnow
from app.db.base import Base, CreatedMixin, TimestampMixin
from app.db.types import PK, DecimalText, JSONType, UTCDateTime

LIVE_WORLD_ID = 1


class World(Base, TimestampMixin):
    """A market timeline. World 1 is the live world; replay worlds have a virtual clock."""

    __tablename__ = "worlds"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # live | replay
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    data_mode: Mapped[str] = mapped_column(String(16), default="market", nullable=False)  # market | synthetic
    calendar: Mapped[str] = mapped_column(String(16), default="XNYS", nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), default="1d", nullable=False)
    start_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    end_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    #: Replay: key of the last completed bar (the world's "now" is that bar's close). NULL for live.
    cursor_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(16), default="paused", nullable=False)  # running|paused|finished
    #: Replay: what the stepper is doing right now.
    phase: Mapped[str] = mapped_column(String(16), default="idle", nullable=False)  # idle|stepping|settling
    speed: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)  # bars per second while playing
    seed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Secret seed of a generated market that exists in this world only (competitions, trials). Never shown to anybody.
    market_seed: Mapped[str | None] = mapped_column(String(64))
    #: Set on the hidden world of a trial's repetition (see :mod:`app.sim.hidden`). Not a foreign key: whoever
    #: deletes a trial deletes its world, and what a crash leaves behind is removed at the next start.
    trial_id: Mapped[int | None] = mapped_column(Integer, index=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    last_advanced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Account(Base, TimestampMixin):
    """A paper trading account."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="cash", nullable=False)  # cash | margin
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    starting_cash: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    cash: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    fees_paid: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    dividends: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    financing: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    net_deposits: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    #: Trading rules: commission, slippage, fractional, shorting, margin rates, liquidity guard …
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)  # active | closed
    #: Kind of the prices of real symbols the account trades at, set by its first order for one: ``real``,
    #: ``generated`` or ``mixed`` (hybrid mode). ``NULL``: it has only ever traded generated instruments, whose
    #: prices are the same in every mode, or nothing. See :mod:`app.sim.price_kind`.
    price_kind: Mapped[str | None] = mapped_column(String(16))
    #: Listed on the public leaderboard (live world only).
    is_public: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    margin_call_since_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    competition_id: Mapped[int | None] = mapped_column(ForeignKey("competitions.id", ondelete="SET NULL"))
    #: Replay: the last bar this account has processed (makes a world step restartable).
    last_bar_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reset_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    blown_up_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("account_id", "client_order_id"),
        Index("ix_orders_account_status", "account_id", "status"),
        Index("ix_orders_instrument_status", "instrument_id", "status"),
        Index("ix_orders_user_id_id", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    client_order_id: Mapped[str | None] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(8), nullable=False)  # buy | sell
    type: Mapped[str] = mapped_column(String(16), nullable=False)  # market|limit|stop|stop_limit|trailing_stop
    qty: Mapped[Decimal | None] = mapped_column(DecimalText)
    notional: Mapped[Decimal | None] = mapped_column(DecimalText)
    limit_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    trail_amount: Mapped[Decimal | None] = mapped_column(DecimalText)
    trail_percent: Mapped[Decimal | None] = mapped_column(DecimalText)
    trail_ref_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    tif: Mapped[str] = mapped_column(String(8), default="day", nullable=False)  # day | gtc | ioc | fok
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    filled_qty: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0"), nullable=False)
    filled_notional: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    avg_fill_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    #: Latest visible price when the order was accepted (reservations, audit).
    ref_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reduce_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    parent_order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    oco_group: Mapped[str | None] = mapped_column(String(32))
    reject_reason: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="user", nullable=False)  # user|copilot|agent|bot|api|system
    source_ref: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Bracket leg offsets relative to the parent fill, tags, and other small engine metadata.
    meta: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    submitted_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    expires_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class OrderEvent(Base, CreatedMixin):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    #: accepted | activated | triggered | fill | replaced | canceled | expired | rejected
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)


class Fill(Base, CreatedMixin):
    """An execution. Immutable."""

    __tablename__ = "fills"
    __table_args__ = (Index("ix_fills_account_id_id", "account_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    qty: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    price: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    notional: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    commission: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    #: Timestamp of the quote or bar that produced the fill.
    market_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Position(Base):
    """Signed quantity plus the total opening cost of that quantity. Deleted when flat."""

    __tablename__ = "positions"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    qty: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    cost_basis: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalText, default=Decimal("0.00"), nullable=False)
    #: The price of the latest equity snapshot. It values the account while that stands still.
    last_price: Mapped[Decimal | None] = mapped_column(DecimalText)
    opened_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class CashTransaction(Base, CreatedMixin):
    """The cash ledger. ``accounts.cash`` always equals the latest ``balance_after``."""

    __tablename__ = "cash_transactions"
    __table_args__ = (Index("ix_cash_transactions_account_id_id", "account_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    #: deposit|withdrawal|trade|commission|dividend|interest|borrow_fee|adjustment|reset
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    ref_type: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    ref_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    memo: Mapped[str] = mapped_column(String(200), default="", nullable=False)


class EquitySnapshot(Base):
    """Account valuation over time (floats; analytics only)."""

    __tablename__ = "equity_snapshots"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), default="eod", nullable=False)  # intraday | eod | flow
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    cash: Mapped[float] = mapped_column(Float, nullable=False)
    long_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    short_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    #: Net external cash flow (deposits − withdrawals) since the previous end-of-day snapshot; the movement
    #: itself for a snapshot taken at one (``flow``).
    net_flow: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    #: When the prices were made, in epoch seconds by symbol: those of all shares for a movement, for the other kinds
    #: only those from before the session (usually none). It tells a dividend that is booked later whether they contain it.
    priced_at: Mapped[dict[str, float] | None] = mapped_column(JSON(none_as_null=True))


class Competition(Base, CreatedMixin):
    """A game on equal terms: every member trades one account with the same cash, rules and market."""

    __tablename__ = "competitions"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: The live world, or the replay world that exists for this competition (it has no owner).
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id", ondelete="CASCADE"), nullable=False)
    #: The organizer. The competition goes on without one.
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    starting_cash: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    account_kind: Mapped[str] = mapped_column(String(16), default="cash", nullable=False)
    #: Fixed at creation (see :class:`app.sim.competition_rules.CompetitionRules`).
    rules: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: The window in the live world (wall time). In a replay world the world's clock decides.
    start_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    end_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    visibility: Mapped[str] = mapped_column(String(16), default="public", nullable=False)  # public | private
    join_code_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)  # scheduled|running|finished
    #: The prices every account is valued at in the end, by symbol; stored before the first account is.
    closing_prices: Mapped[dict[str, str] | None] = mapped_column(JSONType)
    #: The final standings. Written once.
    final_standings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class CompetitionMember(Base):
    __tablename__ = "competition_members"

    competition_id: Mapped[int] = mapped_column(ForeignKey("competitions.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    #: When the member left a running competition, and what the account was worth then.
    withdrawn_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    withdrawn_equity: Mapped[Decimal | None] = mapped_column(DecimalText)
