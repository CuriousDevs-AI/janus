"""Two-step sign-in, the company's sign-in policy, and admins seeing members' sessions.

- users: an authenticator secret (encrypted with the app's encryption key), when two-step was
  switched on, the last 30-second step used (so a code cannot be replayed), and the hashes of the
  one-time recovery codes.
- tenants: whether the Owner requires two-step sign-in for everyone, and after how many minutes
  without use a device is signed out (NULL: only the 30-day session limit, as before).
- sessions: someone who manages members may see and end the sessions of this company (the rows
  whose tenant is this company), checked in the database.

Revision ID: 0171
Revises: 0151
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0171"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.Text, nullable=True))
    op.add_column("users", sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger, nullable=True))
    op.add_column(
        "users",
        sa.Column("recovery_codes", ARRAY(sa.String(64)), server_default="{}", nullable=False),
    )
    op.add_column(
        "tenants",
        sa.Column("require_two_step", sa.Boolean, server_default=sa.false(), nullable=False),
    )
    op.add_column("tenants", sa.Column("idle_timeout_minutes", sa.Integer, nullable=True))
    # Whether the person signed in may manage this company's members. SECURITY DEFINER so the
    # policy below does not recurse through the RLS of memberships and roles.
    op.execute("""CREATE FUNCTION public.app_manages_members() RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT EXISTS (
          SELECT 1 FROM public.memberships m JOIN public.roles r ON r.id = m.role_id
          WHERE m.tenant_id = app_tenant() AND m.user_id = app_user()
            AND m.status = 'active' AND 'members:manage' = ANY(r.permissions)
        )
        $$""")
    op.execute("REVOKE ALL ON FUNCTION public.app_manages_members() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.app_manages_members() TO janus_app")
    op.execute(
        "CREATE POLICY admin_reads_sessions ON sessions FOR SELECT "
        "USING (tenant_id = app_tenant() AND app_manages_members())"
    )
    op.execute(
        "CREATE POLICY admin_ends_sessions ON sessions FOR UPDATE "
        "USING (tenant_id = app_tenant() AND app_manages_members()) "
        "WITH CHECK (tenant_id = app_tenant() AND app_manages_members())"
    )


def downgrade() -> None:
    op.execute("DROP POLICY admin_ends_sessions ON sessions")
    op.execute("DROP POLICY admin_reads_sessions ON sessions")
    op.execute("DROP FUNCTION public.app_manages_members()")
    op.drop_column("tenants", "idle_timeout_minutes")
    op.drop_column("tenants", "require_two_step")
    op.drop_column("users", "recovery_codes")
    op.drop_column("users", "totp_last_step")
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_secret")
