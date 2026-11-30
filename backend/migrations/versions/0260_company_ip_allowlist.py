"""Approved networks for a company: while switched on, signing in and every signed-in request
must come from one of the listed addresses or ranges (auth/ip_allowlist.py).

Kept on the company row, next to its other sign-in rules (require_two_step, idle_timeout_minutes,
0171), so the check rides on the query the API already makes for those on every request. The
tenants table is already under forced RLS (tenant_access) and granted to janus_app, so no new
policy or grant is needed.

Revision ID: 0260
Revises: 0250
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0260"
down_revision: str = "0250"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("ip_allowlist_enabled", sa.Boolean, server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "tenants",
        sa.Column("ip_allowlist", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
    )
    op.create_check_constraint(
        "tenants_ip_allowlist_list",
        "tenants",
        "jsonb_typeof(ip_allowlist) = 'array' AND jsonb_array_length(ip_allowlist) <= 100",
    )


def downgrade() -> None:
    op.drop_constraint("tenants_ip_allowlist_list", "tenants", type_="check")
    op.drop_column("tenants", "ip_allowlist")
    op.drop_column("tenants", "ip_allowlist_enabled")
