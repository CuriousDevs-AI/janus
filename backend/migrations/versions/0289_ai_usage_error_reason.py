"""Each failed AI call keeps the provider's own reason, not only its error code.

ai_usage.error_code says what kind of failure it was (ai_rate_limited, ai_provider_error); the
reason ("Tool call validation failed: … did not match schema") is what makes it fixable. It is the
provider's words, cut short and with anything like a key removed (ai/gateway._reason). The table's
existing grants and row-level security cover the new column.

Revision ID: 0289
Revises: 0280
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0289"
down_revision: str = "0280"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_usage", sa.Column("error_detail", sa.String(300), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_usage", "error_detail")
