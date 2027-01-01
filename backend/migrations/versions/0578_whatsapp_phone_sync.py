"""WhatsApp numbers kept on the phone: contacts and past chats asked for in time

- whatsapp_connections.phone_sync / phone_sync_at: Meta gives 24 hours after a number that stays
  on the WhatsApp Business app is connected to ask for its contacts and past chats; otherwise the
  number has to be taken off and connected again. The worker asks, tries again when Meta does not
  answer, and keeps how far it is here. phone_sync_at is the next try (none: nothing to do).
- claim_whatsapp_phone_sync(): the next number to ask for, across companies.
- whatsapp_accounts_of(waba): also numbers Meta has switched off (source 'available'), so "your
  account is back" finds them. Numbers disconnected in Janus stay out.

Revision ID: 0578
Revises: 0577
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0578"
down_revision = "0577"


def _accounts_of(condition: str) -> None:
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION public.whatsapp_accounts_of(waba text)
        RETURNS TABLE(tenant_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT DISTINCT w.tenant_id FROM public.whatsapp_connections w
          JOIN public.source_connections s
            ON s.tenant_id = w.tenant_id AND s.id = w.connection_id
          WHERE w.waba_id = waba AND w.provider = 'meta_es' AND {condition}
        $$
        """
    )


def upgrade() -> None:
    op.add_column("whatsapp_connections", sa.Column("phone_sync", JSONB))
    op.add_column("whatsapp_connections", sa.Column("phone_sync_at", sa.DateTime(timezone=True)))
    op.execute("GRANT UPDATE (phone_sync, phone_sync_at) ON whatsapp_connections TO janus_worker")
    op.execute(
        """
        CREATE FUNCTION public.claim_whatsapp_phone_sync()
        RETURNS TABLE(tenant_id bigint, id bigint)
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.whatsapp_connections c SET phone_sync_at = now() + interval '5 minutes'
          WHERE c.id = (
            SELECT w.id FROM public.whatsapp_connections w
            JOIN public.source_connections s
              ON s.tenant_id = w.tenant_id AND s.id = w.connection_id
            WHERE w.phone_sync_at <= now() AND s.status = 'connected'
            ORDER BY w.phone_sync_at, w.id
            LIMIT 1 FOR UPDATE OF w SKIP LOCKED
          )
          RETURNING c.tenant_id, c.id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_whatsapp_phone_sync() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_whatsapp_phone_sync() TO janus_worker")
    _accounts_of("s.status <> 'disconnected'")


def downgrade() -> None:
    _accounts_of("s.status = 'connected'")
    op.execute("DROP FUNCTION IF EXISTS public.claim_whatsapp_phone_sync()")
    op.drop_column("whatsapp_connections", "phone_sync_at")
    op.drop_column("whatsapp_connections", "phone_sync")
