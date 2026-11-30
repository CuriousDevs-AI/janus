"""Customer chats, phase 5: email in the same inbox.

A mailbox is a channel account like a WhatsApp number (whatsapp_connections keeps its name for
now; `channel` says which it is), so routing, owners, SLA, notes, collaborators and the live feed
work for email unchanged.

- whatsapp_connections.channel: 'whatsapp' or 'email'; provider 'email' (SMTP out, forwarded
  mail in).
- subject on chats (the latest) and on messages, for threading and the reply line.

Revision ID: 0135
Revises: 0134
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0135"
down_revision: str = "0134"
branch_labels = None
depends_on = None

OLD = ("meta", "meta_es", "360dialog", "gupshup", "wati", "doubletick", "aisensy", "interakt")


def _providers(values: tuple[str, ...]) -> None:
    op.drop_constraint("ck_whatsapp_connections_provider", "whatsapp_connections", type_="check")
    op.create_check_constraint(
        "ck_whatsapp_connections_provider",
        "whatsapp_connections",
        "provider IN (" + ", ".join(f"'{p}'" for p in values) + ")",
    )


def upgrade() -> None:
    op.add_column(
        "whatsapp_connections",
        sa.Column("channel", sa.String(10), nullable=False, server_default="whatsapp"),
    )
    op.create_check_constraint(
        "ck_whatsapp_connections_channel",
        "whatsapp_connections",
        "channel IN ('whatsapp', 'email') AND (channel = 'email') = (provider = 'email')",
    )
    _providers((*OLD, "email"))
    op.add_column("whatsapp_conversations", sa.Column("subject", sa.String(500)))
    op.add_column("whatsapp_messages", sa.Column("subject", sa.String(500)))


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM whatsapp_connections WHERE channel = 'email') "
        "THEN RAISE EXCEPTION 'Remove email mailboxes first'; END IF; END $$"
    )
    op.drop_column("whatsapp_messages", "subject")
    op.drop_column("whatsapp_conversations", "subject")
    _providers(OLD)
    op.drop_constraint("ck_whatsapp_connections_channel", "whatsapp_connections", type_="check")
    op.drop_column("whatsapp_connections", "channel")
