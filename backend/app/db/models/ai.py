"""AI features: chat threads, analyses, trading agents and their trials, trade proposals."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedMixin, TimestampMixin
from app.db.types import PK, DecimalText, JSONType, UTCDateTime


class ChatThread(Base, TimestampMixin):
    __tablename__ = "chat_threads"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="copilot", nullable=False)  # copilot | strategy
    context: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("llm_providers.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    #: Rolling summary and the ``seq`` up to which it replaces the raw history (compaction).
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    summary_upto_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ChatMessage(Base, CreatedMixin):
    """Append-only conversation history in the gateway's normalized form."""

    __tablename__ = "chat_messages"
    __table_args__ = (UniqueConstraint("thread_id", "seq"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("chat_threads.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant | tool
    parts: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    #: Verbatim provider-native assistant content, replayed only to the same provider and model.
    provider_raw: Mapped[Any | None] = mapped_column(JSONType)
    provider_key: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    stop_reason: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Analysis(Base, CreatedMixin):
    """An AI analyst report for one symbol."""

    __tablename__ = "analyses"
    __table_args__ = (
        Index("ix_analyses_user_id_id", "user_id", "id"),
        Index("ix_analyses_world_id_status", "world_id", "status"),
    )

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    world_id: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    as_of: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("llm_providers.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", nullable=False
    )  # queued|running|done|failed|refused|canceled
    horizon: Mapped[str] = mapped_column(String(16), default="swing", nullable=False)
    signal: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    report_md: Mapped[str] = mapped_column(Text, default="", nullable=False)
    data_pack: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    job_id: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AnalysisOutcome(Base, CreatedMixin):
    """What the price did in the first ``sessions`` sessions after an analysis. Written once, when it is known."""

    __tablename__ = "analysis_outcomes"
    __table_args__ = (UniqueConstraint("analysis_id", "sessions"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False)
    sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # done|no_price
    #: Copied from the signal, so that the scorecard need not read whole reports.
    rating: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(nullable=False)
    #: The session whose open is the first price after the analysis, and the last one that counts.
    entry_day: Mapped[date] = mapped_column(Date, nullable=False)
    exit_day: Mapped[date] = mapped_column(Date, nullable=False)
    #: Split-adjusted as of the day of writing.
    entry_price: Mapped[float | None] = mapped_column()
    exit_price: Mapped[float | None] = mapped_column()
    #: Fractions with dividends reinvested.
    symbol_return: Mapped[float | None] = mapped_column()
    benchmark_symbol: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    benchmark_return: Mapped[float | None] = mapped_column()


class Agent(Base, TimestampMixin):
    """An autonomous LLM trading agent bound to one paper account."""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, default="", nullable=False)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("llm_providers.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    #: universe, schedule, autonomy, budgets, risk limits (validated by ``app.ai`` models).
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="paused", nullable=False)  # active|paused|stopped|error
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_world_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    peak_equity: Mapped[float | None] = mapped_column()
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_agent_id_id", "agent_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id: Mapped[int] = mapped_column(Integer, nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)  # schedule | manual | replay
    world_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # running|done|failed|refused|skipped|canceled
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    decision: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    transcript: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    order_ids: Mapped[list[int]] = mapped_column(JSONType, default=list, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    steps: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AgentMemory(Base, CreatedMixin):
    """Notes an agent writes for its own future runs."""

    __tablename__ = "agent_memories"
    __table_args__ = (Index("ix_agent_memories_agent_id_id", "agent_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), nullable=False)
    world_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="journal", nullable=False)  # journal | lesson
    content: Mapped[str] = mapped_column(Text, nullable=False)


class AgentTrial(Base, CreatedMixin):
    """An agent repeated over the same market. What it was when the trial was started is frozen here."""

    __tablename__ = "agent_trials"
    __table_args__ = (Index("ix_agent_trials_user_id_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    #: The agent that was copied; the trial outlives it.
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), index=True)
    job_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(16), default="queued", nullable=False
    )  # queued|running|done|stopped|failed|canceled
    #: Why a trial ended before its last repetition.
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: The repetition at work and how many of its sessions are completed.
    current_repetition: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_session: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # --- the copy of the agent
    agent_name: Mapped[str] = mapped_column(String(100), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, default="", nullable=False)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("llm_providers.id", ondelete="SET NULL"))
    provider_name: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    model: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    #: Month ("YYYY-MM") up to which the model was trained, as far as the owner of the provider entered it.
    training_until: Mapped[str | None] = mapped_column(String(7))
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    account_kind: Mapped[str] = mapped_column(String(16), default="cash", nullable=False)
    account_settings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    starting_cash: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    # --- the market
    market: Mapped[str] = mapped_column(String(16), nullable=False)  # history | generated
    calendar: Mapped[str] = mapped_column(String(16), default="XNYS", nullable=False)
    #: Bar keys of the session before the first one and of the last one.
    start_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    end_ts: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    decide_every: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Secret seed of a generated market. Never shown to anybody.
    market_seed: Mapped[str | None] = mapped_column(String(64))
    #: Kind of the prices, ``real | generated | mixed``, for all repetitions and the alternatives; ``None``: started
    #: before it was recorded.
    price_kind: Mapped[str | None] = mapped_column(String(16))
    #: Equal for trials over the same market, dates, rhythm and cash.
    comparison_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    # --- the plan and what it is compared with
    repetitions: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Name, version and spec of the comparison strategy.
    strategy: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    #: The curves of the alternatives; ``None`` until they are computed.
    alternatives: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType)
    #: Tokens of all runs, those of repetitions that were not finished included.
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AgentTrialRepetition(Base):
    """A finished repetition of a trial. Its hidden world is gone when this row exists."""

    __tablename__ = "agent_trial_repetitions"
    __table_args__ = (UniqueConstraint("trial_id", "number"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    trial_id: Mapped[int] = mapped_column(ForeignKey("agent_trials.id", ondelete="CASCADE"), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    figures: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: Value of one unit invested at the start: the start and one value per session.
    curve: Mapped[list[float]] = mapped_column(JSONType, default=list, nullable=False)
    orders: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    runs: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    #: What to know about this repetition, such as a drawdown stop.
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    finished_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class TradeProposal(Base, CreatedMixin):
    """Orders proposed by the copilot or an agent that wait for the user's decision."""

    __tablename__ = "trade_proposals"
    __table_args__ = (Index("ix_trade_proposals_user_status", "user_id", "status"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)  # chat | agent
    source_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    orders: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: pending | approved | rejected | expired | executed | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    world_ts: Mapped[datetime | None] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
