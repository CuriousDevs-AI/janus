"""Knowledge belongs to a workspace (or the whole company).

Each source gets an area: one of the workspaces whose AI may use it, or "company" for knowledge
every workspace shares. Existing sources become company-wide, so nothing that answered before
stops answering; a manager can move each one to its workspace.

Revision ID: 0145
Revises: 0144
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0145"
down_revision: str = "0144"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AREAS = (
    "company",
    "crm-sales",
    "customer-support",
    "hr-people",
    "finance-accounting",
    "projects-delivery",
    "operations-inventory",
    "it-infrastructure",
)


def upgrade() -> None:
    op.add_column(
        "knowledge_sources",
        sa.Column("area", sa.String(30), nullable=False, server_default="company"),
    )
    op.create_check_constraint(
        "ck_knowledge_sources_area",
        "knowledge_sources",
        "area IN (" + ", ".join(f"'{a}'" for a in AREAS) + ")",
    )
    op.create_index("ix_knowledge_sources_area", "knowledge_sources", ["tenant_id", "area"])


def downgrade() -> None:
    op.drop_index("ix_knowledge_sources_area", table_name="knowledge_sources")
    op.drop_constraint("ck_knowledge_sources_area", "knowledge_sources", type_="check")
    op.drop_column("knowledge_sources", "area")
