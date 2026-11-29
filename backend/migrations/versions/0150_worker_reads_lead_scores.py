"""The worker reads lead scores, for the Sales Morning Agent's "best leads to call".

The agent runs in the worker at 9 each morning and lists each salesperson's open leads by score,
as Janus Intelligence does on the page.

Revision ID: 0150
Revises: 0149
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0150"
down_revision: str = "0149"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON crm_lead_scores TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON crm_lead_scores FROM janus_worker")
