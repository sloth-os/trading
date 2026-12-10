"""AI features: chat threads, analyses, trading agents, trade proposals."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedMixin, TimestampMixin
from app.db.types import PK, JSONType, UTCDateTime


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
    __table_args__ = (Index("ix_analyses_user_id_id", "user_id", "id"),)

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
    )  # queued|running|done|failed|refused
    horizon: Mapped[str] = mapped_column(String(16), default="swing", nullable=False)
    signal: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    report_md: Mapped[str] = mapped_column(Text, default="", nullable=False)
    data_pack: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    job_id: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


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
