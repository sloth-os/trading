"""Quant workbench: strategies, backtests, optimizations, bots."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedMixin, TimestampMixin
from app.db.types import PK, JSONType, UTCDateTime


class Strategy(Base, TimestampMixin):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), default="private", nullable=False)  # private | public
    forked_from_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id", ondelete="SET NULL"))
    tags: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: Backtests of all versions that ran to a result, those of parameter searches included. Never falls.
    tries: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)


class StrategyVersion(Base, CreatedMixin):
    """Immutable history of a strategy's spec."""

    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("strategy_id", "version"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    note: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="user", nullable=False)  # user|ai|template|fork|optimizer


class Backtest(Base, CreatedMixin):
    __tablename__ = "backtests"
    __table_args__ = (Index("ix_backtests_user_id_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id", ondelete="SET NULL"))
    strategy_version: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(150), default="", nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", nullable=False
    )  # queued|running|done|failed|canceled
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: ``strategies.tries`` before this one; NULL until it is done and for a strategy that was not saved.
    earlier_tries: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    job_id: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class BacktestArtifact(Base):
    """Large backtest outputs, loaded on demand."""

    __tablename__ = "backtest_artifacts"

    backtest_id: Mapped[int] = mapped_column(ForeignKey("backtests.id", ondelete="CASCADE"), primary_key=True)
    equity: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    trades: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    orders: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    series: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    extras: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    logs: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)


class Optimization(Base, CreatedMixin):
    __tablename__ = "optimizations"
    __table_args__ = (Index("ix_optimizations_user_id_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(150), default="", nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: Large and only on the page of the search: read with ``undefer`` where it is shown.
    trials: Mapped[list[Any]] = mapped_column(
        JSONType, default=list, nullable=False, deferred=True, deferred_raiseload=True
    )
    #: Windows, parameter paths, figures and curve of a walk-forward analysis; read like ``trials``.
    walk_forward: Mapped[dict[str, Any] | None] = mapped_column(JSONType, deferred=True, deferred_raiseload=True)
    #: As in ``backtests``, and the backtests of this search itself.
    earlier_tries: Mapped[int | None] = mapped_column(Integer)
    own_tries: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    job_id: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Deployment(Base, TimestampMixin):
    """A rule-based bot: one strategy version bound to one paper account."""

    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id", ondelete="SET NULL"))
    strategy_version: Mapped[int | None] = mapped_column(Integer)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    symbols: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)  # active|paused|stopped|error
    state: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: When the bot was last started, or moved to other decision hours. Earlier bars are not decided on.
    active_since: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_run_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class DeploymentRun(Base):
    __tablename__ = "deployment_runs"
    __table_args__ = (Index("ix_deployment_runs_deployment_id_id", "deployment_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    deployment_id: Mapped[int] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False)
    world_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # done | failed | skipped
    signals: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    order_ids: Mapped[list[int]] = mapped_column(JSONType, default=list, nullable=False)
    log: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
