"""Company notification defaults: what the Owner or an admin sets for everyone in the company.

Three layers decide what reaches a person, for each kind and channel: Janus's own defaults (in
the code, crm/notification_prefs.py), then the company's defaults (this table, one row per
company), then the person's own choice (user_notification_prefs, migration 0250). A company may
also lock the bell or the browser notification on for a kind, so nobody switches it off.

The company row keeps only what differs from Janus's defaults, and a person's row now keeps only
what they changed: a company change reaches everyone who did not choose otherwise. Until now a
person's row held every kind and channel as soon as they saved once, so here each saved value
equal to Janus's default is taken out of their row. With no company defaults before this
migration, such a value is what that person would get anyway, and it cannot be told apart from
"never touched": they keep getting exactly what they got, and from now on they follow the company.

Revision ID: 0270
Revises: 0260
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0270"
down_revision: str = "0260"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "tenant_id = app_tenant()"
# Janus's defaults when this migration was written (crm/notification_prefs.py DEFAULTS).
JANUS_DEFAULTS: dict[str, dict[str, bool]] = {
    "lead_assigned": {"in_app": True, "push": True, "email": False},
    "quote_viewed": {"in_app": True, "push": False, "email": False},
    "quote_accepted": {"in_app": True, "push": False, "email": False},
    "quote_declined": {"in_app": True, "push": False, "email": False},
    "customer_waiting": {"in_app": True, "push": True},
}


def _only_changed(prefs: object) -> dict[str, dict[str, bool]]:
    out: dict[str, dict[str, bool]] = {}
    if not isinstance(prefs, dict):
        return out
    for kind, channels in prefs.items():
        if not isinstance(channels, dict):
            continue
        defaults = JANUS_DEFAULTS.get(kind)
        kept = {
            channel: value
            for channel, value in channels.items()
            if isinstance(value, bool) and (defaults is None or defaults.get(channel) != value)
        }
        if kept:
            out[kind] = kept
    return out


def upgrade() -> None:
    op.create_table(
        "company_notification_defaults",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("prefs", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "locked", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "jsonb_typeof(prefs) = 'object' AND jsonb_typeof(locked) = 'object'",
            name="ck_company_notification_defaults",
        ),
    )
    op.execute("ALTER TABLE company_notification_defaults ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE company_notification_defaults FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_defaults ON company_notification_defaults "
        f"USING ({TENANT}) WITH CHECK ({TENANT})"
    )
    # Everyone in the company reads them (their own choices are shown against them); only the
    # Owner and admins change them, which the API checks (settings:manage).
    op.execute("GRANT SELECT, INSERT, UPDATE ON company_notification_defaults TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE company_notification_defaults_id_seq TO janus_app")
    # The worker reads them, with the recipient's context set, before pushing or emailing.
    op.execute("GRANT SELECT ON company_notification_defaults TO janus_worker")

    # People's saved rows keep only what differs from Janus's defaults (see above). The table is
    # forced under row-level security even for its owner; lifted for this one pass only.
    op.execute("ALTER TABLE user_notification_prefs NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, prefs FROM user_notification_prefs")).all()
    for row_id, prefs in rows:
        kept = _only_changed(prefs)
        if kept != prefs:
            bind.execute(
                sa.text(
                    "UPDATE user_notification_prefs SET prefs = CAST(:p AS jsonb) WHERE id = :i"
                ),
                {"p": json.dumps(kept), "i": row_id},
            )
    op.execute("ALTER TABLE user_notification_prefs FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    # People's rows stay as they are: the code before this reads a missing value as its default.
    op.execute("REVOKE SELECT ON company_notification_defaults FROM janus_worker")
    op.execute(
        "REVOKE USAGE, SELECT ON SEQUENCE company_notification_defaults_id_seq FROM janus_app"
    )
    op.execute("REVOKE SELECT, INSERT, UPDATE ON company_notification_defaults FROM janus_app")
    op.drop_table("company_notification_defaults")
