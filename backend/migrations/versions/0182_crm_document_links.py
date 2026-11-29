"""Links on CRM records live with the record's files, under the record's access rules.

Until now a link pasted on a lead, deal or customer went into the company-wide browser store
janus.record-documents.v1 (workspace_state): any member could read every link, and a rep's link
never reached the server at all (the store needs settings:manage to save) while the screen said
"Document added". From here a CRM record's documents are crm_attachments rows: kind 'file' (an
upload, as before) or 'link' (a URL, with a title, an optional note and a document category).

The links already saved in the store for leads, deals and customers move into crm_attachments,
with who added them (matched by name among the company's members, else whoever last saved the
store) and the day they were added. Moved entries leave the store; entries for invoices,
dispatches and credit notes stay there, as do CRM entries that cannot be placed (malformed, or a
record that no longer exists), so nothing is lost. Running it twice adds nothing twice.

Revision ID: 0182
Revises: 0181
"""

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0182"
down_revision: str = "0181"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STORE_KEY = "janus.record-documents.v1"
# The store's record kinds that are CRM records, and the attachment entity type each becomes.
CRM_KINDS = {"lead": "lead", "deal": "deal", "customer": "contact"}
IST = timezone(timedelta(hours=5, minutes=30))
_URL = re.compile(r"^https?://\S+$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _documents(data: Any) -> list[Any] | None:
    """The documents list inside a saved zustand store ({"state": {"documents": [...]}})."""
    if not isinstance(data, dict):
        return None
    state = data.get("state", data)
    if not isinstance(state, dict):
        return None
    docs = state.get("documents")
    return docs if isinstance(docs, list) else None


def _added_on(value: Any) -> datetime | None:
    """The day a document was added (the store keeps "YYYY-MM-DD"), as noon in India."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        if _DAY.match(text):
            day = datetime.strptime(text, "%Y-%m-%d")
            return day.replace(hour=12, tzinfo=IST)
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def split_documents(data: Any) -> tuple[list[dict[str, Any]], list[Any]]:
    """Split a saved store into the CRM links to move and the entries that stay.

    Returns (moves, kept). Each move has entity_type, entity_id, title, url, note, category,
    added_by (a display name), added_at (datetime or None) and original (the entry itself, so a
    move that cannot be placed can be put back). Entries for other areas, and CRM entries that are
    malformed (no numeric record id, no name, a URL that is not http(s)), are kept as they are.
    """
    docs = _documents(data)
    if docs is None:
        return [], []
    moves: list[dict[str, Any]] = []
    kept: list[Any] = []
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("recordKind") not in CRM_KINDS:
            kept.append(doc)
            continue
        record_id = str(doc.get("recordId", "")).strip()
        title = str(doc.get("name") or "").strip()
        url = str(doc.get("link") or "").strip()
        malformed = not record_id.isdigit() or int(record_id) <= 0 or not title
        if malformed or (url and not _URL.match(url)):
            kept.append(doc)
            continue
        category = doc.get("kind")
        category = category.strip()[:40] if isinstance(category, str) else ""
        note = doc.get("notes")
        moves.append(
            {
                "entity_type": CRM_KINDS[doc["recordKind"]],
                "entity_id": int(record_id),
                "title": title[:255],
                "url": url[:2048] or None,
                "note": note.strip() if isinstance(note, str) else "",
                "category": category or None,
                "added_by": str(doc.get("addedBy") or "").strip(),
                "added_at": _added_on(doc.get("date")),
                "original": doc,
            }
        )
    return moves, kept


def with_documents(data: Any, documents: list[Any]) -> dict[str, Any]:
    """The saved store with its documents replaced; version 1 tells browsers CRM kinds are gone."""
    out = dict(data) if isinstance(data, dict) else {}
    if isinstance(out.get("state"), dict):
        out["state"] = {**out["state"], "documents": documents}
        out["version"] = 1
    else:
        out["documents"] = documents
    return out


def upgrade() -> None:
    op.add_column(
        "crm_attachments",
        sa.Column("kind", sa.String(10), nullable=False, server_default="file"),
    )
    op.add_column("crm_attachments", sa.Column("url", sa.String(2048)))
    op.add_column(
        "crm_attachments", sa.Column("note", sa.Text, nullable=False, server_default="")
    )
    op.add_column("crm_attachments", sa.Column("category", sa.String(40)))
    op.create_check_constraint(
        "ck_crm_attachments_kind", "crm_attachments", "kind IN ('file', 'link')"
    )
    move_store_links(op.get_bind())


TABLES = {"lead": "leads", "deal": "deals", "contact": "contacts"}


def move_store_links(bind: sa.engine.Connection) -> None:
    """Moves the store's CRM links into crm_attachments; safe to run again (tests call it)."""
    stores = bind.execute(
        sa.text(
            "SELECT id, tenant_id, data, updated_by, updated_at FROM workspace_state "
            "WHERE store_key = :key FOR UPDATE"
        ),
        {"key": STORE_KEY},
    ).all()
    for store_id, tenant_id, data, updated_by, updated_at in stores:
        if isinstance(data, str):
            data = json.loads(data)
        moves, _kept = split_documents(data)
        if not moves:
            continue
        moved: set[int] = set()
        members = {
            str(name).strip().lower(): user_id
            for user_id, name in bind.execute(
                sa.text(
                    "SELECT u.id, u.name FROM users u JOIN memberships m ON m.user_id = u.id "
                    "WHERE m.tenant_id = :t ORDER BY m.id"
                ),
                {"t": tenant_id},
            ).all()
            if name
        }
        for move in moves:
            table = TABLES[move["entity_type"]]
            exists = bind.execute(
                sa.text(f"SELECT 1 FROM {table} WHERE tenant_id = :t AND id = :id"),
                {"t": tenant_id, "id": move["entity_id"]},
            ).first()
            if not exists:
                # The record is gone: keep the entry where it was rather than lose it.
                continue
            moved.add(id(move["original"]))
            bind.execute(
                sa.text(
                    """
                    INSERT INTO crm_attachments (tenant_id, entity_type, entity_id, filename,
                        content_type, size_bytes, storage_key, uploaded_by, created_at, kind,
                        url, note, category)
                    SELECT CAST(:t AS bigint), CAST(:etype AS varchar), CAST(:eid AS bigint),
                        CAST(:title AS varchar), 'text/uri-list', 0, '', CAST(:by AS bigint),
                        CAST(:at AS timestamptz), 'link', CAST(:url AS varchar),
                        CAST(:note AS text), CAST(:category AS varchar)
                    WHERE NOT EXISTS (
                        SELECT 1 FROM crm_attachments a
                        WHERE a.tenant_id = CAST(:t AS bigint)
                          AND a.entity_type = CAST(:etype AS varchar)
                          AND a.entity_id = CAST(:eid AS bigint)
                          AND a.kind = 'link' AND a.filename = CAST(:title AS varchar)
                          AND COALESCE(a.url, '') = COALESCE(CAST(:url AS varchar), '')
                    )
                    """
                ),
                {
                    "t": tenant_id,
                    "etype": move["entity_type"],
                    "eid": move["entity_id"],
                    "title": move["title"],
                    "by": members.get(move["added_by"].lower(), updated_by),
                    "at": move["added_at"] or updated_at,
                    "url": move["url"],
                    "note": move["note"],
                    "category": move["category"],
                },
            )
        if not moved:
            continue
        bind.execute(
            sa.text(
                "UPDATE workspace_state SET data = CAST(:data AS jsonb), version = version + 1 "
                "WHERE id = :id"
            ),
            {
                "data": json.dumps(
                    with_documents(data, [d for d in _documents(data) or [] if id(d) not in moved])
                ),
                "id": store_id,
            },
        )


def downgrade() -> None:
    # Links have no place in the old table: they go with the columns that describe them.
    op.execute("DELETE FROM crm_attachments WHERE kind = 'link'")
    op.drop_constraint("ck_crm_attachments_kind", "crm_attachments", type_="check")
    for column in ("category", "note", "url", "kind"):
        op.drop_column("crm_attachments", column)
