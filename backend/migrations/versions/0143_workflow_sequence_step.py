"""The workflow step "Add to a sequence" runs in the worker: it may add enrolments.

Revision ID: 0143
Revises: 0142
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0143"
down_revision: str = "0142"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT INSERT ON crm_sequence_enrollments TO janus_worker")
    op.execute("GRANT USAGE ON SEQUENCE crm_sequence_enrollments_id_seq TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE USAGE ON SEQUENCE crm_sequence_enrollments_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT ON crm_sequence_enrollments FROM janus_worker")
