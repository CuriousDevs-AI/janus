"""Knowledge can be for the HR team only.

HR & People knowledge is for every employee (each member opens HR for their own records), which
is right for leave rules and the handbook but not for pay bands or cases. "hr-private" is HR's
own knowledge: read by people who see the company's HR (hr:read), managed by hr:manage.

Revision ID: 0146
Revises: 0145
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0146"
down_revision: str = "0145"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = (
    "company",
    "crm-sales",
    "customer-support",
    "hr-people",
    "finance-accounting",
    "projects-delivery",
    "operations-inventory",
    "it-infrastructure",
)
AFTER = (*BEFORE, "hr-private")


def _check(areas: tuple[str, ...]) -> None:
    op.drop_constraint("ck_knowledge_sources_area", "knowledge_sources", type_="check")
    op.create_check_constraint(
        "ck_knowledge_sources_area",
        "knowledge_sources",
        "area IN (" + ", ".join(f"'{a}'" for a in areas) + ")",
    )


def upgrade() -> None:
    _check(AFTER)


def downgrade() -> None:
    # HR-only knowledge goes back to HR & People rather than being lost.
    op.execute("UPDATE knowledge_sources SET area = 'hr-people' WHERE area = 'hr-private'")
    _check(BEFORE)
