"""The worker reads only the user columns it needs

Company backups (0420) granted the worker SELECT on the whole users table, which includes password
hashes, 2-step secrets and recovery codes, though backups never read users (member lists come from
memberships, and user ids are kept as they are on restore). The worker keeps the columns granted
on purpose: id and name (0132), email and phone (0138), email_verified_at (0250).
"""

from alembic import op

revision = "0543"
down_revision = "0542"

COLUMNS = "id, name, email, phone, email_verified_at"


def _only_named_columns() -> None:
    # A table-level REVOKE also drops column grants, so the named columns are granted again.
    op.execute("REVOKE SELECT ON public.users FROM janus_worker")
    op.execute(f"GRANT SELECT ({COLUMNS}) ON public.users TO janus_worker")


def upgrade() -> None:
    _only_named_columns()
    op.execute("DELETE FROM company_backup_worker_grants WHERE object = 'users' AND kind = 'table'")


def downgrade() -> None:
    _only_named_columns()
