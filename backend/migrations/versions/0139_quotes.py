"""Quotes, finished: lines in paise with unit and HSN, GST at any rate with equal CGST/SGST halves,
supply type and place of supply, frozen sent versions, events, settings, numbering, approval, a
public accept/decline link, expiry and reminders.

- GST rates become numeric(5,2) on deal lines and invoice lines (0.25, 1.5 and the 40% slab).
- finance_invoice_lines: discount_paise (a quote's discounts carried before tax) and the line's own
  taxable/CGST/SGST/IGST; finance_invoices: supply_type, place of supply and buyer GSTIN.
  Old invoices keep their stored figures (null line figures); only new documents use equal halves.
- crm_quotes: paise totals (rupee columns kept in step for one release), owner, issue date, supply
  type, place of supply code, bill-to and ship-to, quote discount, terms, approval, public link
  (only its sha256), view counts, acceptance evidence, cancel/decline/expiry, reminders.
- crm_quote_items: tenant_id with a composite key to its quote (RLS by tenant_id like every other
  table), position, unit, details, unit price in paise, discount kind and value, per-line tax.
- crm_quote_versions: the frozen document of every sent version, its sha256 and PDF key.
- crm_quote_events: append-only log (updates refused; deletes only during a company purge).
- crm_quote_settings (one row per company) and crm_quote_series (numbers per financial year).
- quote_token_tenant(hash): the public link finds its company (SECURITY DEFINER, like calls).
- claim_quote_expiry() / claim_quote_reminder(): the worker takes one due quote at a time.

Revision ID: 0139
Revises: 0137
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0139"
down_revision: str = "0137"
branch_labels = None
depends_on = None

RATES = "0, 0.1, 0.25, 1.5, 3, 5, 6, 12, 18, 28, 40"
NEW_TABLES = ("crm_quote_events", "crm_quote_settings", "crm_quote_series")
STATUSES = "'draft', 'sent', 'accepted', 'rejected', 'expired', 'cancelled'"
SUPPLY = "'b2b', 'b2c', 'sez_with_tax', 'sez_lut', 'export_with_tax', 'export_lut', 'deemed_export'"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS tenant_access ON {table}")
    op.execute(
        f"CREATE POLICY tenant_access ON {table} USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )


def _sequence_grant(table: str, role: str) -> None:
    op.execute(
        f"""DO $$ DECLARE s text; BEGIN
          FOR s IN SELECT seq.relname FROM pg_class seq
            JOIN pg_depend d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            WHERE seq.relkind = 'S' AND t.relname = '{table}'
          LOOP EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %I TO {role}', s); END LOOP;
        END $$"""
    )


def upgrade() -> None:
    # --- GST rates as decimals -----------------------------------------------------------------
    op.alter_column(
        "crm_deal_items",
        "gst_rate",
        type_=sa.Numeric(5, 2),
        server_default="18",
        postgresql_using="gst_rate::numeric(5,2)",
    )
    op.add_column("crm_deal_items", sa.Column("unit", sa.String(10)))
    op.drop_constraint("ck_crm_deal_items_gst", "crm_deal_items", type_="check")
    op.create_check_constraint("ck_crm_deal_items_gst", "crm_deal_items", f"gst_rate IN ({RATES})")
    op.drop_constraint("ck_invoice_lines_gst", "finance_invoice_lines", type_="check")
    op.alter_column(
        "finance_invoice_lines",
        "gst_rate",
        type_=sa.Numeric(5, 2),
        postgresql_using="gst_rate::numeric(5,2)",
    )
    op.create_check_constraint(
        "ck_invoice_lines_gst", "finance_invoice_lines", "gst_rate >= 0 AND gst_rate <= 40"
    )
    op.add_column(
        "finance_invoice_lines",
        sa.Column("discount_paise", sa.BigInteger, nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_invoice_lines_discount", "finance_invoice_lines", "discount_paise >= 0"
    )
    for name in ("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise"):
        op.add_column("finance_invoice_lines", sa.Column(name, sa.BigInteger))
    op.add_column("finance_invoice_lines", sa.Column("unit", sa.String(10)))
    op.add_column(
        "finance_invoices",
        sa.Column("supply_type", sa.String(20), nullable=False, server_default="b2b"),
    )
    op.add_column("finance_invoices", sa.Column("pos_state_code", sa.String(2)))
    op.add_column("finance_invoices", sa.Column("buyer_gstin", sa.String(15)))

    # --- Quotes --------------------------------------------------------------------------------
    op.drop_constraint("ck_crm_quotes_status", "crm_quotes", type_="check")
    op.create_check_constraint("ck_crm_quotes_status", "crm_quotes", f"status IN ({STATUSES})")
    op.create_unique_constraint("uq_crm_quotes_tenant_id", "crm_quotes", ["tenant_id", "id"])
    columns: list[sa.Column[object]] = [
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("issued_on", sa.Date),
        sa.Column("supply_type", sa.String(20), nullable=False, server_default="b2b"),
        sa.Column("pos_state_code", sa.String(2)),
        sa.Column("bill_to", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("ship_to", postgresql.JSONB),
        sa.Column("quote_discount_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("gross_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("taxable_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("cgst_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("sgst_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("igst_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("total_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("terms", sa.Text, nullable=False, server_default=""),
        sa.Column("payment_terms", sa.Text, nullable=False, server_default=""),
        sa.Column("delivery_terms", sa.Text, nullable=False, server_default=""),
        sa.Column("lock_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("max_discount_pct", sa.Numeric(6, 2), nullable=False, server_default="0"),
        sa.Column("blended_discount_pct", sa.Numeric(6, 2), nullable=False, server_default="0"),
        sa.Column("approval_state", sa.String(12), nullable=False, server_default="not_needed"),
        sa.Column("approval_for_hash", sa.String(64)),
        sa.Column("approval_requested_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("approval_requested_at", sa.DateTime(timezone=True)),
        sa.Column("approved_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("approval_note", sa.Text),
        sa.Column("public_token_hash", sa.String(64)),
        sa.Column("first_viewed_at", sa.DateTime(timezone=True)),
        sa.Column("last_viewed_at", sa.DateTime(timezone=True)),
        sa.Column("view_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("link_window_at", sa.DateTime(timezone=True)),
        sa.Column("link_gets", sa.Integer, nullable=False, server_default="0"),
        sa.Column("link_posts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("sent_channel", sa.String(12)),
        sa.Column("sent_conversation_id", sa.BigInteger),
        sa.Column("accepted_via", sa.String(12)),
        sa.Column("accepted_by_name", sa.String(120)),
        sa.Column("accepted_contact", sa.String(320)),
        sa.Column("acceptance_ip", sa.String(64)),
        sa.Column("acceptance_ua", sa.String(512)),
        sa.Column("accepted_version", sa.Integer),
        sa.Column("accepted_doc_sha256", sa.String(64)),
        sa.Column("accepted_note", sa.Text),
        sa.Column("declined_at", sa.DateTime(timezone=True)),
        sa.Column("decline_reason", sa.Text),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("cancel_reason", sa.Text),
        sa.Column("expired_at", sa.DateTime(timezone=True)),
        sa.Column("reminders_paused", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("reminders_sent", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_reminder_at", sa.DateTime(timezone=True)),
    ]
    for column in columns:
        op.add_column("crm_quotes", column)
    op.create_check_constraint("ck_crm_quotes_supply", "crm_quotes", f"supply_type IN ({SUPPLY})")
    op.create_check_constraint(
        "ck_crm_quotes_approval",
        "crm_quotes",
        "approval_state IN ('not_needed', 'required', 'pending', 'approved', 'rejected')",
    )
    op.create_check_constraint("ck_crm_quotes_discount", "crm_quotes", "quote_discount_paise >= 0")
    op.execute(
        "UPDATE crm_quotes SET taxable_paise = round(taxable * 100),"
        " cgst_paise = round(cgst * 100),"
        " sgst_paise = round(sgst * 100), igst_paise = round(igst * 100),"
        " total_paise = round(total * 100), gross_paise = round(taxable * 100),"
        " owner_id = created_by,"
        " issued_on = CASE WHEN sent_at IS NOT NULL"
        "   THEN (sent_at AT TIME ZONE 'Asia/Kolkata')::date END"
    )
    op.create_index(
        "uq_crm_quotes_public_token",
        "crm_quotes",
        ["public_token_hash"],
        unique=True,
        postgresql_where=sa.text("public_token_hash IS NOT NULL"),
    )
    op.create_index(
        "ix_crm_quotes_sent_validity",
        "crm_quotes",
        ["valid_until"],
        postgresql_where=sa.text("status = 'sent' AND valid_until IS NOT NULL"),
    )
    op.create_index("ix_crm_quotes_tenant_created", "crm_quotes", ["tenant_id", "created_at"])

    # --- Quote lines ---------------------------------------------------------------------------
    op.add_column("crm_quote_items", sa.Column("tenant_id", sa.BigInteger))
    op.execute(
        "UPDATE crm_quote_items i SET tenant_id = q.tenant_id"
        " FROM crm_quotes q WHERE q.id = i.quote_id"
    )
    op.alter_column("crm_quote_items", "tenant_id", nullable=False)
    op.alter_column("crm_quote_items", "quantity", type_=sa.Numeric(12, 3))
    item_columns: list[sa.Column[object]] = [
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
        sa.Column("kind", sa.String(6), nullable=False, server_default="item"),
        sa.Column("product_id", sa.BigInteger, sa.ForeignKey("crm_products.id")),
        sa.Column("details", sa.Text, nullable=False, server_default=""),
        sa.Column("unit", sa.String(10)),
        sa.Column("unit_price_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("discount_kind", sa.String(6), nullable=False, server_default="pct"),
        sa.Column("discount_value", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("gross_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("discount_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("taxable_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("cgst_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("sgst_paise", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("igst_paise", sa.BigInteger, nullable=False, server_default="0"),
    ]
    for column in item_columns:
        op.add_column("crm_quote_items", column)
    # Old lines: the same figures they were priced at (rate after discount x quantity).
    op.execute(
        """UPDATE crm_quote_items i SET
          position = n.pos,
          unit_price_paise = round(i.unit_price * 100),
          discount_value = i.discount_pct,
          gross_paise = round(i.quantity * round(i.unit_price * 100)),
          taxable_paise = round(i.quantity * round(i.unit_price * (100 - i.discount_pct))),
          discount_paise = round(i.quantity * round(i.unit_price * 100))
            - round(i.quantity * round(i.unit_price * (100 - i.discount_pct)))
        FROM (SELECT id, row_number() OVER (PARTITION BY quote_id ORDER BY id) - 1 AS pos
              FROM crm_quote_items) n
        WHERE n.id = i.id"""
    )
    op.execute(
        """UPDATE crm_quote_items i SET
          cgst_paise = CASE WHEN q.same_state
            THEN round(i.taxable_paise * i.tax_pct / 200) ELSE 0 END,
          sgst_paise = CASE WHEN q.same_state
            THEN round(i.taxable_paise * i.tax_pct / 200) ELSE 0 END,
          igst_paise = CASE WHEN q.same_state
            THEN 0 ELSE round(i.taxable_paise * i.tax_pct / 100) END
        FROM crm_quotes q WHERE q.id = i.quote_id"""
    )
    op.execute(
        "UPDATE crm_quotes SET gross_paise = taxable_paise + coalesce((SELECT sum(discount_paise)"
        " FROM crm_quote_items i WHERE i.quote_id = crm_quotes.id), 0)"
    )
    op.drop_constraint("crm_quote_items_quote_id_fkey", "crm_quote_items", type_="foreignkey")
    op.create_foreign_key(
        "fk_crm_quote_items_quote",
        "crm_quote_items",
        "crm_quotes",
        ["tenant_id", "quote_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_crm_quote_items_quote", "crm_quote_items", ["tenant_id", "quote_id"])
    op.create_check_constraint(
        "ck_crm_quote_items_kind", "crm_quote_items", "kind IN ('item', 'charge')"
    )
    op.create_check_constraint(
        "ck_crm_quote_items_gst", "crm_quote_items", f"tax_pct IN ({RATES})"
    )
    op.create_check_constraint(
        "ck_crm_quote_items_discount_kind", "crm_quote_items", "discount_kind IN ('pct', 'amount')"
    )
    op.create_check_constraint(
        "ck_crm_quote_items_money",
        "crm_quote_items",
        "unit_price_paise >= 0 AND discount_value >= 0 AND taxable_paise >= 0",
    )
    op.execute("DROP POLICY IF EXISTS quote_access ON crm_quote_items")
    _rls("crm_quote_items")

    # --- Versions: what the customer was sent ----------------------------------------------------
    for column in (
        sa.Column("document", postgresql.JSONB),
        sa.Column("sha256", sa.String(64)),
        sa.Column("pdf_key", sa.String(300)),
        sa.Column("issued_on", sa.Date),
        sa.Column("sent_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("crm_quote_versions", column)

    # --- Events, settings, numbering -------------------------------------------------------------
    op.create_table(
        "crm_quote_events",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("quote_id", sa.BigInteger, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("channel", sa.String(12)),
        sa.Column("message_id", sa.BigInteger),
        sa.Column("actor_user_id", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("actor_label", sa.String(160)),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(512)),
        sa.Column(
            "details", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            ["crm_quotes.tenant_id", "crm_quotes.id"],
            name="fk_crm_quote_events_quote",
        ),
    )
    op.create_index(
        "ix_crm_quote_events_quote", "crm_quote_events", ["tenant_id", "quote_id", "id"]
    )
    op.execute(
        """CREATE FUNCTION public.crm_quote_events_append_only() RETURNS trigger
      LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP = 'DELETE' AND current_setting('janus.purge', true) = 'on' THEN
          RETURN OLD;
        END IF;
        RAISE EXCEPTION 'crm_quote_events is append-only';
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER trg_crm_quote_events_append_only"
        " BEFORE UPDATE OR DELETE ON crm_quote_events"
        " FOR EACH ROW EXECUTE FUNCTION public.crm_quote_events_append_only()"
    )
    op.create_table(
        "crm_quote_settings",
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("prefix", sa.String(10), nullable=False, server_default="QT"),
        sa.Column("fy_series", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("default_validity_days", sa.Integer, nullable=False, server_default="15"),
        sa.Column("default_terms", sa.Text, nullable=False, server_default=""),
        sa.Column("default_payment_terms", sa.Text, nullable=False, server_default=""),
        sa.Column("default_delivery_terms", sa.Text, nullable=False, server_default=""),
        sa.Column("approval_above_pct", sa.Numeric(5, 2)),
        sa.Column("bank_name", sa.String(120)),
        sa.Column("bank_account_name", sa.String(160)),
        sa.Column("bank_account_number", sa.String(34)),
        sa.Column("bank_ifsc", sa.String(11)),
        sa.Column("bank_branch", sa.String(120)),
        sa.Column("upi_id", sa.String(80)),
        sa.Column("signatory_name", sa.String(120)),
        sa.Column("signatory_title", sa.String(120)),
        sa.Column("reminders_on", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("remind_days_before", sa.Integer, nullable=False, server_default="3"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.CheckConstraint(
            "default_validity_days BETWEEN 1 AND 365", name="ck_crm_quote_settings_validity"
        ),
        sa.CheckConstraint(
            "approval_above_pct IS NULL OR (approval_above_pct >= 0 AND approval_above_pct < 100)",
            name="ck_crm_quote_settings_approval",
        ),
        sa.CheckConstraint(
            "remind_days_before BETWEEN 1 AND 30", name="ck_crm_quote_settings_remind"
        ),
    )
    op.create_table(
        "crm_quote_series",
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("series", sa.String(20), primary_key=True),
        sa.Column("next_value", sa.Integer, nullable=False),
    )
    for table in NEW_TABLES:
        _rls(table)
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")
    _sequence_grant("crm_quote_events", "janus_app")

    # --- The public link and the worker --------------------------------------------------------
    op.execute(
        """CREATE FUNCTION public.quote_token_tenant(hashed_token text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT q.tenant_id FROM public.crm_quotes q
      WHERE q.public_token_hash = hashed_token AND q.status <> 'cancelled'
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.quote_token_tenant(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.quote_token_tenant(text) TO janus_app")
    op.execute(
        """CREATE FUNCTION public.claim_quote_expiry()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT q.id, q.tenant_id FROM public.crm_quotes q
      WHERE q.status = 'sent' AND q.valid_until IS NOT NULL
        AND q.valid_until < (now() AT TIME ZONE 'Asia/Kolkata')::date
      ORDER BY q.valid_until, q.id LIMIT 1 FOR UPDATE OF q SKIP LOCKED
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.claim_quote_reminder()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT q.id, q.tenant_id FROM public.crm_quotes q
      LEFT JOIN public.crm_quote_settings s ON s.tenant_id = q.tenant_id
      WHERE q.status = 'sent' AND q.valid_until IS NOT NULL AND NOT q.reminders_paused
        AND coalesce(s.reminders_on, true) AND q.reminders_sent < 2
        AND q.sent_channel IN ('email', 'whatsapp')
        AND q.valid_until >= (now() AT TIME ZONE 'Asia/Kolkata')::date
        AND q.valid_until - coalesce(s.remind_days_before, 3)
            <= (now() AT TIME ZONE 'Asia/Kolkata')::date
        AND q.sent_at < now() - interval '1 day'
        AND (q.last_reminder_at IS NULL OR q.last_reminder_at < now() - interval '1 day')
      ORDER BY q.valid_until, q.id LIMIT 1 FOR UPDATE OF q SKIP LOCKED
    $$"""
    )
    for fn in ("claim_quote_expiry()", "claim_quote_reminder()"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_worker")
    op.execute("GRANT SELECT, UPDATE ON crm_quotes TO janus_worker")
    op.execute("GRANT SELECT ON crm_quote_settings, crm_quote_versions TO janus_worker")
    op.execute("GRANT SELECT, INSERT ON crm_quote_events TO janus_worker")
    _sequence_grant("crm_quote_events", "janus_worker")


def downgrade() -> None:
    op.execute("REVOKE ALL ON crm_quotes FROM janus_worker")
    op.execute("REVOKE ALL ON crm_quote_versions FROM janus_worker")
    op.execute("DROP FUNCTION IF EXISTS public.claim_quote_reminder()")
    op.execute("DROP FUNCTION IF EXISTS public.claim_quote_expiry()")
    op.execute("DROP FUNCTION IF EXISTS public.quote_token_tenant(text)")
    op.drop_table("crm_quote_series")
    op.drop_table("crm_quote_settings")
    op.execute("DROP TRIGGER IF EXISTS trg_crm_quote_events_append_only ON crm_quote_events")
    op.drop_table("crm_quote_events")
    op.execute("DROP FUNCTION IF EXISTS public.crm_quote_events_append_only()")
    for name in ("sent_at", "sent_by", "issued_on", "pdf_key", "sha256", "document"):
        op.drop_column("crm_quote_versions", name)

    op.execute("DROP POLICY IF EXISTS tenant_access ON crm_quote_items")
    op.execute(
        "CREATE POLICY quote_access ON crm_quote_items "
        "USING (EXISTS (SELECT 1 FROM crm_quotes q WHERE q.id = quote_id)) "
        "WITH CHECK (EXISTS (SELECT 1 FROM crm_quotes q WHERE q.id = quote_id))"
    )
    for name in (
        "ck_crm_quote_items_gst",
        "ck_crm_quote_items_money",
        "ck_crm_quote_items_discount_kind",
        "ck_crm_quote_items_kind",
    ):
        op.drop_constraint(name, "crm_quote_items", type_="check")
    op.drop_index("ix_crm_quote_items_quote", table_name="crm_quote_items")
    op.drop_constraint("fk_crm_quote_items_quote", "crm_quote_items", type_="foreignkey")
    op.create_foreign_key(
        "crm_quote_items_quote_id_fkey",
        "crm_quote_items",
        "crm_quotes",
        ["quote_id"],
        ["id"],
        ondelete="CASCADE",
    )
    for name in (
        "igst_paise",
        "sgst_paise",
        "cgst_paise",
        "taxable_paise",
        "discount_paise",
        "gross_paise",
        "discount_value",
        "discount_kind",
        "unit_price_paise",
        "unit",
        "details",
        "product_id",
        "kind",
        "position",
        "tenant_id",
    ):
        op.drop_column("crm_quote_items", name)
    op.alter_column(
        "crm_quote_items",
        "quantity",
        type_=sa.Numeric(10, 2),
        postgresql_using="round(quantity, 2)",
    )

    op.drop_index("ix_crm_quotes_tenant_created", table_name="crm_quotes")
    op.drop_index("ix_crm_quotes_sent_validity", table_name="crm_quotes")
    op.drop_index("uq_crm_quotes_public_token", table_name="crm_quotes")
    for name in ("ck_crm_quotes_discount", "ck_crm_quotes_approval", "ck_crm_quotes_supply"):
        op.drop_constraint(name, "crm_quotes", type_="check")
    for name in (
        "last_reminder_at",
        "reminders_sent",
        "reminders_paused",
        "expired_at",
        "cancel_reason",
        "cancelled_at",
        "decline_reason",
        "declined_at",
        "accepted_note",
        "accepted_doc_sha256",
        "accepted_version",
        "acceptance_ua",
        "acceptance_ip",
        "accepted_contact",
        "accepted_by_name",
        "accepted_via",
        "sent_conversation_id",
        "sent_channel",
        "link_posts",
        "link_gets",
        "link_window_at",
        "view_count",
        "last_viewed_at",
        "first_viewed_at",
        "public_token_hash",
        "approval_note",
        "approved_at",
        "approved_by",
        "approval_requested_at",
        "approval_requested_by",
        "approval_for_hash",
        "approval_state",
        "blended_discount_pct",
        "max_discount_pct",
        "lock_version",
        "delivery_terms",
        "payment_terms",
        "terms",
        "total_paise",
        "igst_paise",
        "sgst_paise",
        "cgst_paise",
        "taxable_paise",
        "gross_paise",
        "quote_discount_paise",
        "ship_to",
        "bill_to",
        "pos_state_code",
        "supply_type",
        "issued_on",
        "owner_id",
        "title",
    ):
        op.drop_column("crm_quotes", name)
    op.drop_constraint("uq_crm_quotes_tenant_id", "crm_quotes", type_="unique")
    op.execute("UPDATE crm_quotes SET status = 'rejected' WHERE status = 'cancelled'")
    op.drop_constraint("ck_crm_quotes_status", "crm_quotes", type_="check")
    op.create_check_constraint(
        "ck_crm_quotes_status",
        "crm_quotes",
        "status IN ('draft', 'sent', 'accepted', 'rejected', 'expired')",
    )

    op.drop_column("finance_invoices", "buyer_gstin")
    op.drop_column("finance_invoices", "pos_state_code")
    op.drop_column("finance_invoices", "supply_type")
    op.drop_column("finance_invoice_lines", "unit")
    for name in ("igst_paise", "sgst_paise", "cgst_paise", "taxable_paise"):
        op.drop_column("finance_invoice_lines", name)
    op.drop_constraint("ck_invoice_lines_discount", "finance_invoice_lines", type_="check")
    op.drop_column("finance_invoice_lines", "discount_paise")
    op.drop_constraint("ck_invoice_lines_gst", "finance_invoice_lines", type_="check")
    op.alter_column(
        "finance_invoice_lines",
        "gst_rate",
        type_=sa.Integer,
        postgresql_using="round(gst_rate)::integer",
    )
    op.create_check_constraint(
        "ck_invoice_lines_gst", "finance_invoice_lines", "gst_rate >= 0 AND gst_rate <= 28"
    )
    op.drop_constraint("ck_crm_deal_items_gst", "crm_deal_items", type_="check")
    op.drop_column("crm_deal_items", "unit")
    op.alter_column(
        "crm_deal_items",
        "gst_rate",
        type_=sa.Integer,
        server_default="18",
        postgresql_using="round(gst_rate)::integer",
    )
    op.create_check_constraint(
        "ck_crm_deal_items_gst", "crm_deal_items", "gst_rate IN (0, 3, 5, 12, 18, 28)"
    )
