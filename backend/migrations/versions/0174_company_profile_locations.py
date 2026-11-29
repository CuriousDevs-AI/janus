"""One company record, and its locations as typed rows.

The company's legal name, website, email, phone and address were kept twice: on the tenant (the
old Organization Profile) and in company_registrations (the Portfolio's record). From here the
registration holds them, so any value only the tenant had is copied across where the registration
is empty; nothing is lost. The tenant's copies stay in place but are no longer read.

Offices, warehouses and branches were one untyped browser document (workspace_state
janus.locations.v1). They become company_locations rows with a checked GSTIN and one primary.
Each company's existing locations are imported with the same numbers (`ref`), so stock that
Operations recorded against a location keeps pointing at it. A GST note that is not a valid GSTIN
is not imported as one; the old document is left untouched, so it can still be read.

Revision ID: 0174
Revises: 0151
"""

import json
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0174"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
STATE_CODES = {f"{n:02d}" for n in range(1, 39)} - {"25", "28"}


def _valid_gstin(value: str) -> bool:
    if not GSTIN.match(value) or value[:2] not in STATE_CODES:
        return False
    total = 0
    for index, char in enumerate(value[:14]):
        product = CHARSET.index(char) * (1 if index % 2 == 0 else 2)
        total += product // 36 + product % 36
    return CHARSET[(36 - total % 36) % 36] == value[14]


def _copy_identity() -> None:
    bind = op.get_bind()
    tenants = bind.execute(
        sa.text(
            "SELECT t.id, t.legal_name, t.website, t.contact_email, t.contact_phone, t.address, "
            "(SELECT m.user_id FROM memberships m JOIN roles r ON r.id = m.role_id "
            " WHERE m.tenant_id = t.id AND r.name = 'owner' ORDER BY m.id LIMIT 1) AS owner "
            "FROM tenants t WHERE coalesce(t.legal_name, '') <> '' OR coalesce(t.website, '') <> ''"
            " OR coalesce(t.contact_email, '') <> '' OR coalesce(t.contact_phone, '') <> ''"
            " OR coalesce(t.address, '') <> ''"
        )
    ).all()
    for row in tenants:
        email = (row.contact_email or "").strip()
        values = {
            "legal_name": (row.legal_name or "").strip()[:160] or None,
            "website": (row.website or "").strip()[:200] or None,
            "email": email[:320] if EMAIL.match(email) else None,
            "phone": (row.contact_phone or "").strip()[:32] or None,
            "registered_address": (row.address or "").strip()[:400] or None,
        }
        exists = bind.execute(
            sa.text("SELECT id FROM company_registrations WHERE tenant_id = :t"), {"t": row.id}
        ).scalar()
        if exists is None:
            if row.owner is None or not any(values.values()):
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO company_registrations (tenant_id, legal_name, website, email, "
                    "phone, registered_address, directors, updated_by) VALUES (:t, :legal_name, "
                    ":website, :email, :phone, :registered_address, '[]'::jsonb, :owner)"
                ),
                {"t": row.id, "owner": row.owner, **values},
            )
            continue
        # Only where the registration has nothing: its own values always win.
        bind.execute(
            sa.text(
                "UPDATE company_registrations SET "
                "legal_name = coalesce(nullif(legal_name, ''), :legal_name), "
                "website = coalesce(nullif(website, ''), :website), "
                "email = coalesce(nullif(email, ''), :email), "
                "phone = coalesce(nullif(phone, ''), :phone), "
                "registered_address = coalesce(nullif(registered_address, ''), "
                ":registered_address) WHERE tenant_id = :t"
            ),
            {"t": row.id, **values},
        )


def _import_locations() -> None:
    bind = op.get_bind()
    documents = bind.execute(
        sa.text(
            "SELECT tenant_id, data, updated_by FROM workspace_state "
            "WHERE store_key = 'janus.locations.v1'"
        )
    ).all()
    for doc in documents:
        data = doc.data if isinstance(doc.data, dict) else json.loads(doc.data or "{}")
        state = data.get("state") if isinstance(data.get("state"), dict) else data
        items = state.get("locations") if isinstance(state, dict) else None
        if not isinstance(items, list):
            continue
        seen_names: set[str] = set()
        seen_refs: set[int] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:120]
            ref = item.get("id")
            if not name or name.lower() in seen_names:
                continue
            if not isinstance(ref, int) or ref < 1 or ref in seen_refs or ref > 2**62:
                ref = max(seen_refs, default=0) + 1
            kind = str(item.get("kind") or "office").strip().lower()
            note = str(item.get("gst") or "").strip().upper().replace(" ", "")
            gstin = note if _valid_gstin(note) else None
            seen_names.add(name.lower())
            seen_refs.add(ref)
            bind.execute(
                sa.text(
                    "INSERT INTO company_locations (tenant_id, ref, name, kind, address, city, "
                    "state_code, gstin, is_primary, created_by) VALUES (:t, :ref, :name, :kind, "
                    ":address, '', :state, :gstin, false, :by)"
                ),
                {
                    "t": doc.tenant_id,
                    "ref": ref,
                    "name": name,
                    "kind": kind if kind in ("office", "warehouse", "branch") else "office",
                    "address": str(item.get("address") or "").strip()[:400],
                    "state": gstin[:2] if gstin else None,
                    "gstin": gstin,
                    "by": doc.updated_by,
                },
            )


def upgrade() -> None:
    op.create_table(
        "company_locations",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ref", sa.BigInteger, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("address", sa.String(400), nullable=False, server_default=""),
        sa.Column("city", sa.String(80), nullable=False, server_default=""),
        sa.Column("state_code", sa.String(2)),
        sa.Column("pincode", sa.String(6)),
        sa.Column("gstin", sa.String(15)),
        sa.Column("is_primary", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        # A removed location is kept out of every list but its number is never given again, so
        # stock recorded against it never shows up at a new location.
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "ref", name="uq_company_locations_ref"),
        sa.CheckConstraint(
            "kind IN ('office', 'warehouse', 'branch')", name="ck_company_locations_kind"
        ),
        sa.CheckConstraint(
            "gstin IS NULL OR gstin ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'",
            name="ck_company_locations_gstin",
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_company_locations_name "
        "ON company_locations (tenant_id, lower(name)) WHERE removed_at IS NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_company_locations_primary ON company_locations (tenant_id) "
        "WHERE is_primary AND removed_at IS NULL"
    )
    op.execute("ALTER TABLE company_locations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE company_locations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON company_locations "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON company_locations TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE company_locations_id_seq TO janus_app")
    op.execute("GRANT SELECT ON company_locations TO janus_worker")
    _copy_identity()
    _import_locations()


def downgrade() -> None:
    op.drop_table("company_locations")
