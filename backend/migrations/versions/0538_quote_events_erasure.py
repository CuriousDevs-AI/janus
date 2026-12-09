"""A privacy erasure may take the customer out of a quote's history

Quote events stay append-only. Inside a privacy erasure (janus.erase on, set by
crm/quotes_privacy.py for its own transaction) an event may lose the address and browser it was
seen from, and a customer's name and email, and nothing else.
"""

from alembic import op

revision = "0538"
down_revision = "0537"

FUNCTION = """CREATE OR REPLACE FUNCTION public.crm_quote_events_append_only() RETURNS trigger
  LANGUAGE plpgsql AS $$
  BEGIN
    IF TG_OP = 'DELETE' AND current_setting('janus.purge', true) = 'on' THEN
      RETURN OLD;
    END IF;
    IF TG_OP = 'UPDATE' AND current_setting('janus.erase', true) = 'on'
       AND NEW.ip IS NULL AND NEW.user_agent IS NULL
       AND (to_jsonb(NEW) - 'ip' - 'user_agent' - 'actor_label' - 'details')
         = (to_jsonb(OLD) - 'ip' - 'user_agent' - 'actor_label' - 'details') THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'crm_quote_events is append-only';
  END $$"""

BEFORE = """CREATE OR REPLACE FUNCTION public.crm_quote_events_append_only() RETURNS trigger
  LANGUAGE plpgsql AS $$
  BEGIN
    IF TG_OP = 'DELETE' AND current_setting('janus.purge', true) = 'on' THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'crm_quote_events is append-only';
  END $$"""


def upgrade() -> None:
    op.execute(FUNCTION)


def downgrade() -> None:
    op.execute(BEFORE)
