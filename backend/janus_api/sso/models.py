"""Single sign-on and SCIM provisioning tables (migration 0360)."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class SsoSettings(Base):
    __tablename__ = "sso_settings"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), unique=True)
    # The company's public part of its SAML addresses (metadata and ACS URLs).
    key: Mapped[str] = mapped_column(String(32), unique=True)
    provider: Mapped[str] = mapped_column(String(12), default="none", server_default="none")
    enabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    microsoft_tenant_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    saml_metadata_url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    saml_idp_entity_id: Mapped[str] = mapped_column(String(500), default="", server_default="")
    saml_idp_sso_url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    saml_idp_certs: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    # False: single sign-on is required; Owners still keep their password (the break-glass way in).
    allow_password: Mapped[bool] = mapped_column(default=True, server_default="true")
    jit_enabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    jit_role_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("roles.id"))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    # The Owner who last chose the identity provider, with their password. Until one has, the
    # provider cannot sign an Owner in.
    idp_approved_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SsoDomain(Base):
    __tablename__ = "sso_domains"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    domain: Mapped[str] = mapped_column(String(253))
    token: Mapped[str] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SsoLogin(Base):
    __tablename__ = "sso_logins"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    browser_hash: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(12))
    nonce: Mapped[str] = mapped_column(String(64))
    saml_request_id: Mapped[str] = mapped_column(String(80), default="", server_default="")
    login_hint: Mapped[str] = mapped_column(String(320), default="", server_default="")
    asserted_email: Mapped[str | None] = mapped_column(String(320))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScimToken(Base):
    __tablename__ = "scim_tokens"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[str] = mapped_column(String(80), default="", server_default="")
    # The token's last characters, so people can tell tokens apart; never enough to use one.
    hint: Mapped[str] = mapped_column(String(12), default="", server_default="")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScimLink(Base):
    __tablename__ = "scim_links"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(8))
    # The user id for kind "user", the team id for kind "group".
    local_id: Mapped[int] = mapped_column(BigInteger)
    external_id: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_via: Mapped[str] = mapped_column(String(8), default="scim", server_default="scim")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
