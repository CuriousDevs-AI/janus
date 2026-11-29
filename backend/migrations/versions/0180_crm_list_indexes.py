"""Indexes for the CRM lists people open all day, and for searching customers by any part of a
name, phone, email or company.

- leads: by customer (every customer page and merge), by stage (the board and stage filters, newest
  first), by follow-up day and by last activity (the two lead sorts).
- deals: by stage and by last change (the board and "recently updated").
- Searching with "contains" (ILIKE '%text%') cannot use an ordinary index; trigram indexes let it
  find the rows without reading every customer. pg_trgm is already installed (migration 0141).

Activities already have (tenant, assigned_to, completed_at, due_at) and one per lead, deal and
customer, so nothing is added there. Each index is created only if missing.

Revision ID: 0180
Revises: 0151
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0180"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES = (
    ("ix_leads_tenant_contact", "leads (tenant_id, contact_id)"),
    ("ix_leads_tenant_stage_id", "leads (tenant_id, stage, id)"),
    ("ix_leads_tenant_follow_up", "leads (tenant_id, next_follow_up_on, id)"),
    ("ix_leads_tenant_last_activity", "leads (tenant_id, last_activity_at, id)"),
    ("ix_deals_tenant_stage", "deals (tenant_id, stage)"),
    ("ix_deals_tenant_updated", "deals (tenant_id, updated_at)"),
    ("ix_contacts_name_trgm", "contacts USING gin (name gin_trgm_ops)"),
    ("ix_contacts_phone_trgm", "contacts USING gin (phone_e164 gin_trgm_ops)"),
    ("ix_contacts_email_trgm", "contacts USING gin (email gin_trgm_ops)"),
    ("ix_contacts_company_trgm", "contacts USING gin (company gin_trgm_ops)"),
    ("ix_leads_requirement_trgm", "leads USING gin (requirement gin_trgm_ops)"),
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for name, target in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")


def downgrade() -> None:
    for name, _ in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
