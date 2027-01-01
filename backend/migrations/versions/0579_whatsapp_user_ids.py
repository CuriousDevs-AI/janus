"""WhatsApp customers without a phone number

WhatsApp usernames let a customer write without showing their number. Meta then names them only by
a business-scoped user id (up to 128 characters after the country, e.g. US.1349…).

- whatsapp_conversations.external_id: wide enough for that id (Messenger and Instagram ids share
  the column).
- whatsapp_conversations.username: the customer's WhatsApp username, to show.
- whatsapp_conversations.number_hidden: Meta does not give us their number now, so replies go to
  the id even where the CRM has a number.

Revision ID: 0579
Revises: 0578
"""

import sqlalchemy as sa
from alembic import op

revision = "0579"
down_revision = "0578"


def upgrade() -> None:
    op.alter_column(
        "whatsapp_conversations",
        "external_id",
        type_=sa.String(140),
        existing_type=sa.String(64),
        existing_nullable=True,
    )
    op.add_column("whatsapp_conversations", sa.Column("username", sa.String(80)))
    op.add_column(
        "whatsapp_conversations",
        sa.Column("number_hidden", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    # The same id may write to several of the company's numbers.
    op.create_index(
        "ix_whatsapp_conversations_external",
        "whatsapp_conversations",
        ["tenant_id", "external_id"],
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_whatsapp_conversations_external", "whatsapp_conversations")
    op.drop_column("whatsapp_conversations", "number_hidden")
    op.drop_column("whatsapp_conversations", "username")
    # Ids that do not fit the old column cannot be kept.
    op.execute(
        "UPDATE whatsapp_conversations SET external_id = NULL WHERE length(external_id) > 64"
    )
    op.alter_column(
        "whatsapp_conversations",
        "external_id",
        type_=sa.String(64),
        existing_type=sa.String(140),
        existing_nullable=True,
    )
