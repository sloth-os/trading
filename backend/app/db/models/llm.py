"""LLM provider profiles and usage metering."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import utcnow
from app.db.base import Base, TimestampMixin
from app.db.types import PK, JSONType, UTCDateTime


class LLMProvider(Base, TimestampMixin):
    """An LLM endpoint: protocol + base URL + encrypted key + default model.

    ``user_id IS NULL`` marks a system provider managed by administrators; when ``shared`` it can be
    used (never read) by every user, subject to the daily quota.
    """

    __tablename__ = "llm_providers"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)  # openai | anthropic | demo
    base_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    api_key_enc: Mapped[str] = mapped_column(Text, default="", nullable=False)
    api_key_hint: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    default_model: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    #: Month ("YYYY-MM") up to which the default model was trained, entered by the owner: no protocol reports it.
    training_until: Mapped[str | None] = mapped_column(String(7))
    models: Mapped[list[Any]] = mapped_column(JSONType, default=list, nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)


class LLMUsage(Base):
    """One row per model request: the basis of quotas and the usage page."""

    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_user_ts", "user_id", "ts"),)

    id: Mapped[int] = mapped_column(PK, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("llm_providers.id", ondelete="SET NULL"))
    #: True when the request ran on a shared system provider (counts against the daily quota).
    shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    feature: Mapped[str] = mapped_column(String(16), nullable=False)  # chat|analysis|strategy|agent|explain|test
    ref_type: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    ref_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)  # ok|error|refusal|canceled
    error_code: Mapped[str] = mapped_column(String(64), default="", nullable=False)
