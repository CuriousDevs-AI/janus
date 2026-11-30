"""Call intelligence tables (migration 0440)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base

# Where a recording stands. The first four are work still to do (the worker claims them).
WORKING = ("waiting", "fetching", "transcribing", "summarizing")
STATUSES = (*WORKING, "done", "failed", "no_ai_key", "unreachable", "no_link", "off", "skipped")


class CallIntelSettings(Base):
    """One company's call transcription settings. No row: transcription is off."""

    __tablename__ = "call_intel_settings"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    which_calls: Mapped[str] = mapped_column(String(10), default="connected")
    min_seconds: Mapped[int] = mapped_column(SmallInteger, default=30)
    language: Mapped[str] = mapped_column(String(10), default="auto")
    summary_language: Mapped[str] = mapped_column(String(10), default="en")
    keep_audio_days: Mapped[int | None] = mapped_column(SmallInteger)
    record_browser_calls: Mapped[bool] = mapped_column(Boolean, default=False)
    trackers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CallRecording(Base):
    """One call's recording, its transcript, summary and insights."""

    __tablename__ = "call_recordings"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    activity_id: Mapped[int] = mapped_column(BigInteger)
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    lead_id: Mapped[int | None] = mapped_column(BigInteger)
    deal_id: Mapped[int | None] = mapped_column(BigInteger)
    agent_id: Mapped[int | None] = mapped_column(BigInteger)
    plugin_connection_id: Mapped[int | None] = mapped_column(BigInteger)
    provider: Mapped[str] = mapped_column(String(30), default="")
    source: Mapped[str] = mapped_column(String(10), default="telephony")
    direction: Mapped[str | None] = mapped_column(String(10))
    answered: Mapped[bool | None] = mapped_column(Boolean)
    call_seconds: Mapped[int | None] = mapped_column(Integer)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_ref: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="waiting")
    reason: Mapped[str | None] = mapped_column(String(300))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    storage_key: Mapped[str | None] = mapped_column(String(255))
    mime_type: Mapped[str | None] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    audio_seconds: Mapped[int | None] = mapped_column(Integer)
    channels: Mapped[int | None] = mapped_column(SmallInteger)
    audio_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    language: Mapped[str | None] = mapped_column(String(20))
    segments: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    speaker_method: Mapped[str | None] = mapped_column(String(12))
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    insights: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    stt_provider: Mapped[str | None] = mapped_column(String(30))
    stt_model: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
