from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class AICredential(Base):
    __tablename__ = "ai_credentials"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider"),
        CheckConstraint(
            "provider IN ('openai', 'anthropic', 'gemini', 'openai_compatible', 'openrouter',"
            " 'groq', 'cerebras', 'mistral', 'sambanova', 'github', 'nvidia', 'huggingface')",
            name="ai_credentials_provider_check",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(160))
    secret_encrypted: Mapped[str] = mapped_column(String)
    key_last_four: Mapped[str] = mapped_column(String(4))
    base_url: Mapped[str | None] = mapped_column(String(2048))
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIUsage(Base):
    __tablename__ = "ai_usage"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0 AND total_tokens >= 0"),
        CheckConstraint("cost_usd >= 0"),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(160))
    feature: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 10))
    error_code: Mapped[str | None] = mapped_column(String(80))
    # The provider's own reason for a failure, short and with anything like a key removed.
    error_detail: Mapped[str | None] = mapped_column(String(300))
    latency_ms: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AIConversation(Base):
    __tablename__ = "ai_conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ai_conversations_tenant"),
        CheckConstraint("status IN ('active', 'archived')", name="ai_conversations_status_check"),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="active")
    stored: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIMessage(Base):
    __tablename__ = "ai_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="ai_messages_role_check"),
    )
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ai_conversations.id", ondelete="CASCADE"), index=True
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata_", type_=sa.JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeCollection(Base):
    __tablename__ = "knowledge_collections"
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    access_scope: Mapped[str] = mapped_column(String(200), default="everyone")
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeSource(Base):
    """One thing the company taught Janus: a file, a web page, pasted text or a one-line fact.
    It is searched only once its passages are ready (see janus_api.knowledge)."""

    __tablename__ = "knowledge_sources"
    __table_args__ = (
        CheckConstraint(
            "type IN ('file', 'url', 'text', 'fact')",
            name="knowledge_sources_type_check",
        ),
        CheckConstraint(
            "status IN ('processing', 'ready', 'failed', 'outdated', 'needs_review')",
            name="knowledge_sources_status_check",
        ),
        CheckConstraint(
            "access_scope IN ('everyone', 'internal')", name="knowledge_sources_scope_check"
        ),
        CheckConstraint(
            "embed_state IN ('pending', 'done', 'skipped', 'failed')",
            name="knowledge_sources_embed_state_check",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    collection_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("knowledge_collections.id", ondelete="SET NULL")
    )
    type: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(300))
    # The text as added (text and facts), or as read from the file or page.
    content: Mapped[str | None] = mapped_column(Text)
    file_path: Mapped[str | None] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(String(1000))
    # pdf, docx, xlsx, csv, txt or html.
    format: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="processing")
    # Why it failed, in plain words for the person who added it.
    error: Mapped[str | None] = mapped_column(String(500))
    # 'internal': never quoted to customers (chat suggestions), still used inside the company.
    access_scope: Mapped[str] = mapped_column(String(200), default="everyone")
    # The workspace whose AI may use it (knowledge/areas.py), or "company" for every workspace.
    area: Mapped[str] = mapped_column(String(30), default="company", server_default="company")
    # "provider:model:size" every passage is embedded with, once all are (semantic search).
    embedding_model: Mapped[str | None] = mapped_column(String(120))
    # The worker's knowledge lane embeds what is pending (knowledge/embed.py); "skipped": the
    # company has no embedding-capable key.
    embed_state: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending"
    )
    embed_attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    embed_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    embed_error: Mapped[str | None] = mapped_column(String(300))
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1)
    language: Mapped[str | None] = mapped_column(String(10))
    # Waits for a person with knowledge:manage to approve it once read (Settings: review).
    review: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeChunk(Base):
    """One passage of a source, with where it came from (p. 3, Sheet1 rows 2-21)."""

    __tablename__ = "knowledge_chunks"
    source_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("knowledge_sources.id", ondelete="CASCADE"), index=True
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    chunk_index: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300), default="")
    location: Mapped[str | None] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column("metadata_", type_=sa.JSON)
    # Generated by Postgres: the title (weight A) and the passage, 'simple' config.
    search: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('simple', coalesce(title, '')), 'A') || "
            "setweight(to_tsvector('simple', content), 'D')",
            persisted=True,
        ),
        deferred=True,
    )
    # The passage's meaning as numbers, from the company's embedding model (knowledge/embed.py).
    embedding: Mapped[list[float] | None] = mapped_column(ARRAY(REAL), deferred=True)
    embedding_model: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeFile(Base):
    """The uploaded file of a source, kept in Postgres like company documents. Only re-indexing
    reads `data`."""

    __tablename__ = "knowledge_files"
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("knowledge_sources.id", ondelete="CASCADE"), unique=True
    )
    filename: Mapped[str] = mapped_column(String(200))
    content_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class KnowledgeHit(Base):
    """A passage an AI answer was given, for "used in N answers"."""

    __tablename__ = "knowledge_hits"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    source_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("knowledge_sources.id", ondelete="CASCADE")
    )
    chunk_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("knowledge_chunks.id", ondelete="SET NULL")
    )
    feature: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIAgent(Base):
    __tablename__ = "ai_agents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_ai_agents_tenant_key"),
        CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'archived')",
            name="ai_agents_status_check",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    scope: Mapped[str] = mapped_column(String(40), default="business")
    read_scopes: Mapped[list[Any] | None] = mapped_column(type_=sa.JSON, default=list)
    actions: Mapped[list[Any] | None] = mapped_column(type_=sa.JSON, default=list)
    approval_mode: Mapped[str] = mapped_column(String(40), default="every_action")
    system_prompt: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(60))
    trigger_config: Mapped[dict[str, Any] | None] = mapped_column(type_=sa.JSON)
    limits: Mapped[dict[str, Any] | None] = mapped_column(type_=sa.JSON)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AIAgentRun(Base):
    __tablename__ = "ai_agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'pending_approval', 'rejected')",
            name="ai_agent_runs_status_check",
        ),
    )
    agent_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ai_agents.id", ondelete="CASCADE"), index=True
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    trigger_event: Mapped[dict[str, Any] | None] = mapped_column(type_=sa.JSON)
    result: Mapped[dict[str, Any] | None] = mapped_column(type_=sa.JSON)
    actions_taken: Mapped[int] = mapped_column(Integer, default=0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    approved_by: Mapped[int | None] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AIMemory(Base):
    __tablename__ = "ai_memory"
    __table_args__ = (
        CheckConstraint(
            "type IN ('preference', 'context', 'instruction', 'fact')",
            name="ai_memory_type_check",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    workspace_id: Mapped[str | None] = mapped_column(String(40))
    type: Mapped[str] = mapped_column(String(40))
    content: Mapped[str] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AIAction(Base):
    """A change Janus Intelligence proposed in someone's chat; it happens only once they approve
    it, and only as they could make it themselves (migration 0280: private to its asker)."""

    __tablename__ = "ai_actions"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(BigInteger)
    workspace: Mapped[str] = mapped_column(String(40), default="crm-sales")
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    summary: Mapped[str] = mapped_column(Text)
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(20), default="proposed")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(10), default="rules")
    conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
