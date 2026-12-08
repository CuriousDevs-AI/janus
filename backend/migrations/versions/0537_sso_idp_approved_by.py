"""Single sign-on remembers the Owner who chose its identity provider

The identity provider can sign in anyone on the company's verified domains. Choosing it is now the
Owner's, with their password, and the company keeps who did. A provider no Owner has confirmed
(every one set up before this) does not sign an Owner in until an Owner saves it again.
"""

import sqlalchemy as sa
from alembic import op

revision = "0537"
down_revision = "0536"


def upgrade() -> None:
    op.add_column(
        "sso_settings",
        sa.Column("idp_approved_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("sso_settings", "idp_approved_by")
