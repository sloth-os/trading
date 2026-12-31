"""Shared market reference data: instruments, bars, corporate actions, quotes, news, watchlists."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import utcnow
from app.db.base import Base, CreatedMixin, TimestampMixin
from app.db.types import PK, JSONType, UTCDateTime


class Instrument(Base, TimestampMixin):
    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    #: Canonical symbol, upper case: ``AAPL``, ``BRK.B``, ``^SPX``, ``BTC-USD``, ``SYN-ALFA``.
    symbol: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False)  # equity|etf|index|crypto|synthetic
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="America/New_York", nullable=False)
    calendar: Mapped[str] = mapped_column(String(16), default="XNYS", nullable=False)  # XNYS | 24x7
    tradable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    shortable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    fractionable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: Provider-specific symbols, e.g. ``{"nasdaq": "BRK.B"}``.
    provider_symbols: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)


class BarSeries(Base):
    """Coverage bookkeeping for the bar cache of one instrument and timeframe."""

    __tablename__ = "bar_series"

    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    coverage_start: Mapped[datetime | None] = mapped_column(UTCDateTime)
    coverage_end: Mapped[datetime | None] = mapped_column(UTCDateTime)
    refreshed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    actions_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Bar(Base):
    """OHLCV bar. Canonical basis: split-adjusted, not dividend-adjusted.

    Daily bars are keyed by the session date at 00:00 UTC, intraday bars by the bar's start instant.
    """

    __tablename__ = "bars"

    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, primary_key=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (UniqueConstraint("instrument_id", "ex_date", "kind"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), index=True, nullable=False
    )
    ex_date: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # split | dividend
    #: split: ratio new/old shares; dividend: cash per share on the split-adjusted basis.
    value: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    #: split: since when the bars that are given out carry it, when that was not midnight of the ex-date in New York:
    #: nobody knew of it then, or there were no bars before (1970: they have always carried it). NULL: since midnight.
    carried_from: Mapped[datetime | None] = mapped_column(UTCDateTime)


class QuoteSnapshot(Base):
    """Last known quote per instrument (also cached in memory)."""

    __tablename__ = "quote_snapshots"

    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    bid: Mapped[float | None] = mapped_column(Float)
    ask: Mapped[float | None] = mapped_column(Float)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    prev_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    market_state: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class NewsItem(Base):
    """A headline from an external source. Always treated as untrusted text."""

    __tablename__ = "news_items"
    __table_args__ = (Index("ix_news_items_symbol_published", "symbol", "published_at"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    published_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class Fundamentals(Base):
    __tablename__ = "fundamentals"

    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # profile | financials
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    as_of: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class ProviderState(Base):
    """Health and throttling state of a market-data provider (shown to administrators)."""

    __tablename__ = "provider_state"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    ok_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    cooldown_until: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Watchlist(Base, CreatedMixin):
    __tablename__ = "watchlists"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"

    watchlist_id: Mapped[int] = mapped_column(ForeignKey("watchlists.id", ondelete="CASCADE"), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
