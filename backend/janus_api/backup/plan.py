"""What a company backup holds, in what order, and what it leaves out on purpose.

Every table that belongs to a company is in a backup unless it is listed in LEFT_OUT, with the
reason the Owner is shown. Tables are ordered so a table comes after the tables it points at, which
is the order a restore inserts them in (and the reverse is the order it clears them).
"""

import importlib
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Table

import janus_api
from janus_api.core.db import Base

FORMAT = "janus-company-backup"
VERSION = 1

# Left out of every backup, grouped by why. Shown to the Owner as is.
LEFT_OUT: dict[str, tuple[str, tuple[str, ...]]] = {
    "secrets": (
        "Sign-in keys and connections: AI keys, API keys, WhatsApp, email, calendar and plugin "
        "sign-ins, sending domains and bank account numbers. Connect them again after a restore.",
        (
            "ai_credentials",
            "api_keys",
            "calendar_connections",
            "calendar_feeds",
            "calendar_busy",
            "calendar_event_links",
            "plugin_connections",
            "plugin_pull_state",
            "plugin_routes",
            "whatsapp_connections",
            "meta_pages",
            "sending_domains",
            "marketplace_state",
            "import_oauth_states",
            "push_subscriptions",
            "vendor_bank_accounts",
            "developer_keys",
            "developer_key_windows",
            "developer_idempotency",
            "webhook_endpoints",
            "scim_tokens",
        ),
    ),
    "access": (
        "Who can get in: members, invitations, teams and signed-in devices. A restored company "
        "starts with you as its Owner; invite the others again.",
        (
            "sessions",
            "invitations",
            "memberships",
            "roles",
            "teams",
            "team_members",
            # Single sign-on: a verified domain belongs to one company only; set it up again.
            "sso_settings",
            "sso_domains",
            "sso_logins",
            "scim_links",
        ),
    ),
    "history": (
        "Logs and work in progress: the audit log, delivery logs, workflow run history, AI usage, "
        "notifications, import history and background jobs.",
        (
            "audit_log",
            "jobs",
            "raw_events",
            "messages_outbound",
            "notification_events",
            "automation_executions",
            "automation_notices",
            "automation_scans",
            "automation_trigger_marks",
            "ai_usage",
            "ai_agent_runs",
            "knowledge_hits",
            "booking_attempts",
            "chat_agent_status",
            "chat_events",
            "business_exports",
            "data_imports",
            "data_import_issues",
            "data_import_links",
            "form_rate_limits",
            "channel_votes",
            "crm_activity_digests",
            "crm_email_tracking",
            "crm_email_tracking_links",
            "crm_duplicate_groups",
            "crm_record_briefs",
            "webhook_deliveries",
            "crm_quote_sign_otps",
            "stored_file_removals",
        ),
    ),
    "personal": (
        "Each person's own things: AI chats, saved views, pinned reports and notification choices.",
        (
            "ai_actions",
            "ai_conversations",
            "ai_messages",
            "ai_memory",
            "crm_saved_views",
            "user_notification_prefs",
            "business_report_pins",
        ),
    ),
    "team_chat": (
        "Team Chat: the team's own messages, spaces and calls.",
        (
            "team_attachments",
            "team_call_events",
            "team_message_seen",
            "team_messages",
            "team_presence",
            "team_reactions",
            "team_responses",
            "team_saved_messages",
            "team_scheduled_messages",
            "team_signals",
            "team_space_favourites",
            "team_space_members",
            "team_space_mutes",
            "team_spaces",
            "team_voice_presence",
        ),
    ),
}
# Backups, restores and sandboxes themselves.
OWN = frozenset(
    {"company_backup_settings", "company_backups", "company_data_jobs", "company_sandboxes"}
)
EXCLUDED = frozenset(name for _, names in LEFT_OUT.values() for name in names) | OWN

# Columns never written into an archive: secrets and one-time links. On restore they are left
# empty, or given a fresh random value nobody knows where the column must have one.
SECRET = re.compile(
    r"(secret|password|encrypted|ciphertext|token_hash|manage_hash|public_token_hash|"
    r"approval_for_hash|state_hash|key_hash|refresh_hash|callback_token|access_token|verify_hash|"
    r"refresh_token|verify_token)"
)
# Stored files, by table and column: the archive carries one copy of each file (a key in two
# columns, like a quote's PDF and its signed record's original, is one file), and a restore stores
# it again and points every column that held the old key at the new one. Not here: export and
# import files (their tables are not backed up) and knowledge_sources.file_path (never written).
FILE_COLUMNS: dict[str, tuple[str, ...]] = {
    "chat_media": ("storage_key",),
    "crm_attachments": ("storage_key",),
    "crm_quote_versions": ("pdf_key",),
    "crm_quote_esign": ("original_pdf_key", "signed_pdf_key"),
    "crm_quote_signatures": ("signature_key",),
    "call_recordings": ("storage_key",),
    "hr_files": ("storage_key",),
}
# Public addresses that are unique across every company: a restored copy gets a new one.
NEW_SLUG = {
    ("booking_pages", "slug"),
    ("crm_web_forms", "slug"),
    ("privacy_settings", "public_key"),
}
# Ids kept in columns without a foreign key, remapped like one when the table is restored.
SOFT_REFS = {
    "crm_id": "crm_workspaces",
    "deal_id": "deals",
    "contact_id": "contacts",
    "lead_id": "leads",
    "quote_id": "crm_quotes",
    "conversation_id": "whatsapp_conversations",
    "sequence_id": "crm_sequences",
    "workflow_id": "automation_workflows",
    "template_id": "message_templates",
    "page_id": "booking_pages",
    "activity_id": "crm_activities",
    "sent_conversation_id": "whatsapp_conversations",
    # Lead sources, WhatsApp numbers and call accounts name their plugin sign-in without a foreign
    # key here (the database has one). Sign-ins are never copied, so the link is cleared, not kept.
    "plugin_connection_id": "plugin_connections",
}
# Ids kept without a foreign key in one table's column, remapped like one. "role" means the
# company's roles (matched by name). 0 in such a column means "none" and stays 0.
TABLE_SOFT_REFS: dict[tuple[str, str], str] = {
    ("crm_custom_records", "object_id"): "crm_custom_objects",
    ("crm_custom_record_links", "record_id"): "crm_custom_records",
    ("crm_field_rules", "role_id"): "role",
    ("booking_pages", "whatsapp_template_id"): "message_templates",
    ("crm_web_forms", "connection_id"): "source_connections",
    ("crm_quote_events", "message_id"): "whatsapp_messages",
    # 0 is the company's own scoring model; any other value is a CRM workspace's.
    ("crm_scoring_versions", "crm_key"): "crm_workspaces",
    ("crm_scoring_learned", "crm_key"): "crm_workspaces",
}
ENTITY_TABLES = {
    "lead": "leads",
    "leads": "leads",
    "contact": "contacts",
    "contacts": "contacts",
    "customer": "contacts",
    "deal": "deals",
    "deals": "deals",
    "account": "crm_accounts",
    "accounts": "crm_accounts",
    "company": "crm_accounts",
}
# Records whose kind says which table an id belongs to: (kind column, id column, kind -> table).
POLYMORPHIC: dict[str, tuple[str, str, dict[str, str]]] = {
    "crm_custom_field_vals": ("entity_type", "entity_id", ENTITY_TABLES),
    "crm_attachments": ("entity_type", "entity_id", ENTITY_TABLES),
    "crm_price_book_links": ("record_kind", "record_id", ENTITY_TABLES),
    "crm_custom_record_links": (
        "target_type",
        "target_id",
        {**ENTITY_TABLES, "record": "crm_custom_records"},
    ),
}


@dataclass(frozen=True)
class JsonRef:
    """Record ids kept inside a JSON column. Anywhere in the value (at any depth), a dict's `keys`
    hold an id, or a list of ids, of `target`; `when` limits it to dicts whose sibling key has one
    of the given values; `prefix` is for ids written as text ("cf:12"). An id the restore cannot
    translate is removed: the key is dropped, a list loses that entry, or with drop="item" the
    whole dict leaves the list it is in (a rule about a field that is gone)."""

    keys: tuple[str, ...]
    target: str
    when: tuple[str, tuple[str, ...]] | None = None
    prefix: str = ""
    drop: str = "key"


_WORKFLOW_TRIGGER = (
    JsonRef(("workspaceId",), "crm_workspaces"),
    JsonRef(("numberId",), "source_connections"),
)
_WORKFLOW_ACTIONS = (
    JsonRef(("templateId",), "message_templates"),
    JsonRef(("sequenceId",), "crm_sequences"),
    # An If/else rule on the lead's or deal's CRM workspace compares with its id.
    JsonRef(("value",), "crm_workspaces", when=("field", ("lead.workspace", "deal.workspace"))),
)
# Ids inside JSON columns, translated once every table is in. Users are the same in every company,
# and stages, tags and custom object fields are named by key, so those need nothing.
JSON_REFS: dict[tuple[str, str], tuple[JsonRef, ...]] = {
    ("contacts", "merged_from"): (JsonRef(("id",), "contacts"),),
    ("automation_workflows", "trigger"): _WORKFLOW_TRIGGER,
    ("automation_workflows", "actions"): _WORKFLOW_ACTIONS,
    ("automation_workflow_versions", "trigger"): _WORKFLOW_TRIGGER,
    ("automation_workflow_versions", "actions"): _WORKFLOW_ACTIONS,
    ("crm_reports", "spec"): (
        JsonRef(("value",), "crm_workspaces", when=("field", ("workspace",))),
    ),
    ("crm_page_layouts", "sections"): (
        JsonRef(("fields",), "crm_custom_field_defs", prefix="cf:"),
    ),
    ("crm_scoring_versions", "rules"): (
        JsonRef(("fieldId",), "crm_custom_field_defs", drop="item"),
    ),
    ("crm_sequences", "settings"): (
        JsonRef(("whatsappNumberId", "mailboxId"), "source_connections"),
    ),
}
# Custom records keep their lookup fields' ids in `values`, as the object's own field list says
# (restore.py): a lookup links to a lead, deal, customer or another object's record.
LOOKUP_TABLES = {
    "lead": "leads",
    "deal": "deals",
    "customer": "contacts",
    "contact": "contacts",
    "record": "crm_custom_records",
}


def remap_json(
    value: Any, refs: tuple[JsonRef, ...], translate: Callable[[str, int], int | None]
) -> tuple[Any, int]:
    """The value with every declared id translated, and how many ids were removed because they
    could not be. `translate(table, old id)` gives the new id, or None."""
    removed = 0

    def one(raw: Any, ref: JsonRef) -> tuple[bool, Any]:
        """(kept, new value) for one id as stored: a number, digits, or prefix and digits."""
        nonlocal removed
        if raw is None or raw == "" or isinstance(raw, bool):
            return True, raw
        text_id = str(raw)
        if ref.prefix:
            if not text_id.startswith(ref.prefix):
                return True, raw  # another kind of entry (a custom object field's key)
            text_id = text_id[len(ref.prefix) :]
        if not text_id.isdigit():
            return True, raw  # a word such as "unassigned"
        new = translate(ref.target, int(text_id))
        if new is None:
            removed += 1
            return False, None
        if ref.prefix:
            return True, f"{ref.prefix}{new}"
        return True, new if isinstance(raw, int) else str(new)

    def walk(node: Any) -> tuple[bool, Any]:
        if isinstance(node, list):
            out = []
            for item in node:
                kept, new = walk(item)
                if kept:
                    out.append(new)
            return True, out
        if not isinstance(node, dict):
            return True, node
        current = dict(node)
        for ref in refs:
            if ref.when is not None and current.get(ref.when[0]) not in ref.when[1]:
                continue
            for key in ref.keys:
                if key not in current:
                    continue
                raw = current[key]
                if isinstance(raw, list):
                    items = []
                    for item in raw:
                        kept, new = one(item, ref)
                        if kept:
                            items.append(new)
                    current[key] = items
                    continue
                kept, new = one(raw, ref)
                if kept:
                    current[key] = new
                elif ref.drop == "item":
                    return False, None
                else:
                    del current[key]
        for key, child in list(current.items()):
            if isinstance(child, list | dict):
                current[key] = walk(child)[1]
        return True, current

    return walk(value)[1], removed


# For a sandbox with sample records: at most this many of the newest rows of each, plus what they
# point at. 0: only the rows the sampled records point at.
SAMPLE = {
    "leads": 200,
    "deals": 200,
    "contacts": 200,
    "crm_accounts": 200,
    "crm_activities": 300,
    "customer_calls": 100,
    "whatsapp_conversations": 100,
    "support_tickets": 100,
    "finance_invoices": 100,
    "finance_bills": 100,
    "finance_payments": 100,
    "crm_quotes": 100,
    "projects": 50,
    "ops_movements": 200,
    "ingest_receipts": 0,
    "csv_imports": 0,
}


@dataclass(frozen=True)
class Reference:
    """Where a column's value points: a table's id, the company itself, or nowhere we remap."""

    kind: str  # "table", "tenant", "membership", "role" or "keep"
    table: str = ""


def load_models() -> None:
    """The worker imports only what its jobs use; load every area's models first."""
    for area in pkgutil.iter_modules(janus_api.__path__):
        name = f"janus_api.{area.name}.models"
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name != name:
                raise


def _targets(table: Table) -> set[str]:
    found = set()
    for key in table.foreign_keys:
        target = key.target_fullname.split(".")[0]
        if target != table.name:
            found.add(target)
    for (name, _column), target in TABLE_SOFT_REFS.items():
        if name == table.name and target != table.name:
            found.add(target)
    return found


def tables() -> list[Table]:
    """Every company table a backup covers, parents before the tables that point at them."""
    load_models()
    every = Base.metadata.tables
    wanted = {
        name: table
        for name, table in every.items()
        if "tenant_id" in table.columns and name not in EXCLUDED
    }
    ordered: list[Table] = []
    state: dict[str, int] = {}

    def visit(name: str) -> None:
        if state.get(name) is not None:
            return  # done, or a cycle: the restore fills such links in afterwards
        state[name] = 0
        for target in sorted(_targets(wanted[name])):
            if target in wanted:
                visit(target)
        state[name] = 1
        ordered.append(wanted[name])

    for name in sorted(wanted):
        visit(name)
    return ordered


def left_out() -> list[dict[str, object]]:
    return [
        {"group": group, "reason": reason, "tables": list(names)}
        for group, (reason, names) in LEFT_OUT.items()
    ]


def _column_reference(table: Table, column: str, seen: set[tuple[str, str]]) -> Reference:
    if (table.name, column) in seen:
        return Reference("keep")
    seen.add((table.name, column))
    if column == "tenant_id":
        return Reference("tenant")
    every = Base.metadata.tables
    for key in table.foreign_keys:
        if key.parent.name != column:
            continue
        target_table, _, target_column = key.target_fullname.partition(".")
        if target_table == "tenants":
            return Reference("keep")
        if target_table == "memberships":
            return Reference("membership")
        if target_table == "roles":
            return Reference("role")
        if target_table not in every or "tenant_id" not in every[target_table].columns:
            return Reference("keep")  # users and shared lists: the same everywhere
        if target_column == "tenant_id":
            return Reference("tenant")
        if target_column == "id":
            return Reference("table", target_table)
        # Part of a composite key (a message's connection is its conversation's connection):
        # follow that column to where it points.
        return _column_reference(every[target_table], target_column, seen)
    declared = TABLE_SOFT_REFS.get((table.name, column))
    if declared == "role":
        return Reference("role")
    if declared and declared in every:
        return Reference("table", declared)
    soft = SOFT_REFS.get(column)
    if soft and soft != table.name and soft in every:
        return Reference("table", soft)
    return Reference("keep")


def references(table: Table) -> dict[str, Reference]:
    """Each column of the table that holds an id to remap on restore, and where it points."""
    out: dict[str, Reference] = {}
    for column in table.columns:
        if column.name == "id":
            continue
        reference = _column_reference(table, column.name, set())
        if reference.kind != "keep":
            out[column.name] = reference
    return out
