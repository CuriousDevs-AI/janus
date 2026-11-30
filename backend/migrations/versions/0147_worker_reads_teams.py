"""The worker reads team membership, so a manager's workflow acts only within his team.

A workflow runs as the person who published it; a manager's runs skip records outside his team
(business/engine.in_reach), which needs to know who is in that team.

Revision ID: 0147
Revises: 0146
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0147"
down_revision: str = "0146"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON team_members TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON team_members FROM janus_worker")
