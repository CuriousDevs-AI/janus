"""Enterprise single sign-on and user provisioning (janus_api/sso).

- sso_settings: one row per company: which identity provider (Google Workspace, Microsoft Entra
  or a SAML 2.0 IdP), whether a password still works (owners always keep one), and just-in-time
  accounts with a default role. `key` is the company's public SAML address part.
- sso_domains: email domains a company claims, each proved by a DNS TXT record. A verified domain
  belongs to one company only (the partial unique index).
- sso_logins: one sign-in in progress (state, the browser's key, the SAML request id), single use.
- scim_tokens: bearer tokens for the company's SCIM endpoint; only the sha256 is stored.
- scim_links: the IdP's externalId for a provisioned person or group (a Janus team).
- sessions.via: how a session was signed in ('password', 'sso', 'invitation'), so a company that
  requires single sign-on can tell its own SSO sessions apart.
- SECURITY DEFINER lookups for the steps that run before a company is known.

Revision ID: 0360
Revises: 0340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0360"
down_revision: str = "0340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("sso_settings", "sso_domains", "sso_logins", "scim_tokens", "scim_links")
FUNCTIONS = (
    "sso_domain_tenant(text)",
    "sso_key_tenant(text)",
    "sso_login_tenant(text)",
    "scim_token_tenant(text)",
    "sso_password_allowed(bigint)",
)


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _ts(name: str, *, default: bool = False, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if default else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "sso_settings",
        _id(),
        _tenant(),
        sa.Column("key", sa.String(32), nullable=False, unique=True),
        sa.Column("provider", sa.String(12), nullable=False, server_default="none"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("microsoft_tenant_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("saml_metadata_url", sa.String(1000), nullable=False, server_default=""),
        sa.Column("saml_idp_entity_id", sa.String(500), nullable=False, server_default=""),
        sa.Column("saml_idp_sso_url", sa.String(1000), nullable=False, server_default=""),
        sa.Column(
            "saml_idp_certs", postgresql.ARRAY(sa.Text), nullable=False, server_default="{}"
        ),
        sa.Column("allow_password", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("jit_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("jit_role_id", sa.BigInteger, sa.ForeignKey("roles.id")),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id")),
        _ts("created_at", default=True, nullable=False),
        _ts("updated_at", default=True, nullable=False),
        sa.CheckConstraint(
            "provider IN ('none', 'google', 'microsoft', 'saml')", name="ck_sso_settings_provider"
        ),
        sa.UniqueConstraint("tenant_id", name="uq_sso_settings_tenant"),
    )
    op.create_table(
        "sso_domains",
        _id(),
        _tenant(),
        sa.Column("domain", sa.String(253), nullable=False),
        sa.Column("token", sa.String(64), nullable=False),
        _ts("verified_at"),
        _ts("last_checked_at"),
        sa.Column("last_error", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        _ts("created_at", default=True, nullable=False),
        sa.UniqueConstraint("tenant_id", "domain", name="uq_sso_domains_company"),
        sa.CheckConstraint("domain = lower(domain)", name="ck_sso_domains_lower"),
    )
    op.create_index(
        "uq_sso_domains_verified",
        "sso_domains",
        ["domain"],
        unique=True,
        postgresql_where=sa.text("verified_at IS NOT NULL"),
    )
    op.create_table(
        "sso_logins",
        _id(),
        _tenant(),
        sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(12), nullable=False),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("saml_request_id", sa.String(80), nullable=False, server_default=""),
        sa.Column("login_hint", sa.String(320), nullable=False, server_default=""),
        # Set once the IdP's SAML response was checked at the ACS; the browser then finishes.
        sa.Column("asserted_email", sa.String(320)),
        _ts("expires_at", nullable=False),
        _ts("used_at"),
        _ts("created_at", default=True, nullable=False),
    )
    op.create_index("ix_sso_logins_expiry", "sso_logins", ["tenant_id", "expires_at"])
    op.create_table(
        "scim_tokens",
        _id(),
        _tenant(),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("label", sa.String(80), nullable=False, server_default=""),
        sa.Column("hint", sa.String(12), nullable=False, server_default=""),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        _ts("created_at", default=True, nullable=False),
        _ts("last_used_at"),
        _ts("revoked_at"),
    )
    op.create_table(
        "scim_links",
        _id(),
        _tenant(),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("local_id", sa.BigInteger, nullable=False),
        sa.Column("external_id", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_via", sa.String(8), nullable=False, server_default="scim"),
        _ts("created_at", default=True, nullable=False),
        sa.CheckConstraint("kind IN ('user', 'group')", name="ck_scim_links_kind"),
        sa.CheckConstraint("created_via IN ('scim', 'jit', 'linked')", name="ck_scim_links_via"),
        sa.UniqueConstraint("tenant_id", "kind", "local_id", name="uq_scim_links_local"),
    )
    op.add_column(
        "sessions",
        sa.Column("via", sa.String(12), nullable=False, server_default="password"),
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE ON sso_settings TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON sso_domains TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON sso_logins TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON scim_tokens TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON scim_links TO janus_app")
    # Nothing here for janus_worker: finished sign-ins are tidied away as new ones start.

    # --- Lookups before a company is known: each returns a company id or a yes/no, nothing else.
    op.execute(
        """CREATE FUNCTION public.sso_domain_tenant(email_domain text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT d.tenant_id FROM public.sso_domains d
       WHERE d.domain = lower(email_domain) AND d.verified_at IS NOT NULL
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.sso_key_tenant(sso_key text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.tenant_id FROM public.sso_settings s WHERE s.key = sso_key
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.sso_login_tenant(hashed_state text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT l.tenant_id FROM public.sso_logins l
       WHERE l.state_hash = hashed_state AND l.used_at IS NULL AND l.expires_at > now()
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.scim_token_tenant(hashed_token text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT t.tenant_id FROM public.scim_tokens t
       WHERE t.token_hash = hashed_token AND t.revoked_at IS NULL
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.sso_password_allowed(company bigint) RETURNS boolean
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT NOT EXISTS (
        SELECT 1 FROM public.sso_settings s
         WHERE s.tenant_id = company AND s.enabled AND NOT s.allow_password
      )
    $$"""
    )
    for fn in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_app")


def downgrade() -> None:
    for fn in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS public.{fn}")
    op.drop_column("sessions", "via")
    # Dropping the tables removes every grant this migration gave on them.
    for table in reversed(TABLES):
        op.drop_table(table)
