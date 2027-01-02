"""A copy of the business's own records, for its Owner: one ZIP of spreadsheets (CSV).

What goes in is a fixed list of the business's records: customers and sales, money, people, stock,
projects, support and its company details. What never goes in: passwords, sign-in and API keys,
encrypted secrets and bank account numbers, and the team's chat, which is people's own messages.
Each export is written to the audit log with who asked, and each download with who took it.

The ZIP is built by the worker (business/export_jobs.py), not in the request: rows are read and
written a chunk at a time straight into a file, so a company of any size neither times out nor
fills the memory.
"""

import asyncio
import csv
import importlib
import io
import json
import pkgutil
import re
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, BinaryIO

from sqlalchemy import Select, Table, select
from sqlalchemy.ext.asyncio import AsyncSession

import janus_api
from janus_api.auth.models import User
from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.org.models import Membership, Role, Tenant
from janus_api.org.service import membership

# Folder in the ZIP, then the tables that go in it. A table missing here is not exported.
SECTIONS: dict[str, tuple[str, ...]] = {
    "sales": ("leads", "contacts", "deals", "customer_calls"),
    "finance": (
        "finance_invoices",
        "finance_invoice_lines",
        "finance_payments",
        "finance_credit_notes",
        "finance_bills",
        "finance_bill_payments",
        "finance_debit_notes",
        "finance_bank_lines",
        "finance_budget_lines",
        "finance_budget_movements",
        "finance_fund_requests",
        "finance_expenses",
        "finance_petty_cash_top_ups",
        "finance_bank_movements",
        "finance_budget_plans",
        "finance_close_reviews",
        "finance_settings",
        "finance_payroll_postings",
        "finance_history_customers",
        "finance_history_months",
        "vendor_bank_accounts",
    ),
    "people": ("hr_payslips",),
    "stock": (
        "ops_items",
        "ops_batches",
        "ops_movements",
        "ops_adjustments",
        "ops_counts",
        "ops_count_lines",
        "ops_purchase_orders",
        "ops_po_lines",
        "ops_requisitions",
        "ops_dispatches",
        "ops_dispatch_lines",
        "ops_returns",
        "ops_transfers",
    ),
    "projects": (
        "projects",
        "project_milestones",
        "project_tasks",
        "project_timesheets",
        "project_allocations",
        "project_change_requests",
    ),
    "support": (
        "support_tickets",
        "support_ticket_entries",
        "whatsapp_conversations",
        "whatsapp_messages",
        "it_changes",
        "it_software_requests",
        "it_policies",
        "it_policy_acknowledgements",
    ),
    "company": (
        "company_registrations",
        "compliance_profiles",
        "compliance_filings",
        "company_documents",
        "company_rules",
        "portfolio_targets",
        "portfolio_knowledge",
        "automation_workflows",
    ),
}
# Lists the saved workspaces only copy from the tables above (MIRRORED in
# lib/stores/merge-copies.ts). The copy can be old or empty, so it is left out.
COPIED = {
    "janus.finance.v1": {
        "invoices",
        "creditNotes",
        "budgetLines",
        "fundRequests",
        "bills",
        "expenses",
        "pettyCashTopUps",
        "bankEntries",
        "bankLines",
        "openingCash",
        "shareCapital",
        "closeReviews",
        "plans",
    },
    "janus.operations.v1": {
        "items",
        "batches",
        "movements",
        "adjustments",
        "dispatches",
        "returns",
        "transfers",
        "counts",
        "purchaseOrders",
        "requisitions",
    },
    "janus.it.v1": {"changes", "softwareRequests", "itPolicies"},
}
# Columns that are never written out, by name: secrets, sign-in material, encrypted values and
# the internal keys that only stop a request being saved twice.
HIDDEN = re.compile(
    r"(secret|password|token|_hash$|hash_|encrypted|ciphertext|idempotency_key|callback|tenant_id$)"
)
README = """Your business's records from Janus
====================================

Exported {when} by {who} for {company}.

Each folder holds spreadsheets (CSV) that open in Excel, Google Sheets or Numbers:

  sales/      leads, contacts, deals and calls
  finance/    invoices, payments, credit notes, bills, expenses, bank and cash, budgets, payroll
  people/     employees, leave, attendance and the rest of HR (one file per kind), and payslips
  stock/      items, batches, stock movements, purchase orders, dispatches, returns and transfers
  projects/   projects, milestones, tasks, timesheets and change requests
  support/    support tickets and WhatsApp conversations
  company/    registration, filings, documents (their details; the files stay in Janus), rules
  members.csv everyone with access, with their role
  app-data/   the rest of what the workspaces keep, as JSON

Amounts ending in _paise are in paise: divide by 100 for rupees.

Not included, on purpose: passwords, sign-in and API keys, encrypted secrets and bank account
numbers, and your team's chat messages.
"""


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict | list):
        return json.dumps(_scrub(value), ensure_ascii=False, default=str)
    return str(value)


def _scrub(value: Any) -> Any:
    """The same value with any secret-looking key removed, at any depth."""
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items() if not HIDDEN.search(str(key))}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _own(store: str, data: Any) -> Any:
    """What a workspace keeps itself: its saved copy without the lists the sheets have."""
    copied = COPIED.get(store)
    if not copied or not isinstance(data, dict) or not isinstance(data.get("state"), dict):
        return data
    kept = {key: value for key, value in data["state"].items() if key not in copied}
    return {**data, "state": kept}


def _line(values: list[str]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(values)
    return out.getvalue()


def _lines(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


# With a byte-order mark, Excel reads ₹ and Indian names correctly.
BOM = "﻿"
# Records that point at a contact also carry who it is, so the sheet reads on its own.
WITH_CONTACT = {"leads", "customer_calls"}
# Rows are read and written this many at a time, so memory stays the same for any size of company.
CHUNK_ROWS = 2000
# Besides one file per table: HR's records, the member list and the workspaces' own data.
EXTRA_STEPS = 3

# (files done, files in all, rows written so far)
Progress = Callable[[int, int, int], Awaitable[None]]


async def _ignore(tables_done: int, tables_total: int, rows: int) -> None:
    return None


@dataclass
class Built:
    name: str
    rows: int
    tables: int


class _Writer:
    """Writes the ZIP's files a chunk of rows at a time and reports how far it has got. The
    compressing runs in a thread, so the worker keeps serving its other jobs meanwhile."""

    def __init__(self, archive: zipfile.ZipFile, progress: Progress, total: int) -> None:
        self.archive, self.progress, self.total = archive, progress, total
        self.done = 0
        self.rows = 0

    async def text(self, path: str, body: str) -> None:
        await asyncio.to_thread(self.archive.writestr, path, body)

    async def rows_of(
        self,
        db: AsyncSession,
        path: str,
        header: list[str],
        query: Select[Any],
        convert: Callable[[Any], list[str]],
    ) -> int:
        count = 0
        entry = self.archive.open(path, "w", force_zip64=True)
        try:
            await asyncio.to_thread(entry.write, (BOM + _line(header)).encode())
            result = await db.stream(query.execution_options(yield_per=CHUNK_ROWS))
            async for part in result.partitions(CHUNK_ROWS):
                await asyncio.to_thread(entry.write, _lines([convert(row) for row in part]))
                count += len(part)
                self.rows += len(part)
                await self.progress(self.done, self.total, self.rows)
        finally:
            await asyncio.to_thread(entry.close)
        return count

    async def step(self) -> None:
        self.done += 1
        await self.progress(self.done, self.total, self.rows)


def _load_models() -> None:
    """The worker imports only what its jobs use, so tables such as hr_records would be missing
    from the metadata there; load every area's models before planning the sheets."""
    for area in pkgutil.iter_modules(janus_api.__path__):
        name = f"janus_api.{area.name}.models"
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name != name:
                raise


def _plan() -> list[tuple[str, Table]]:
    _load_models()
    tables = Base.metadata.tables
    return [
        (folder, tables[name])
        for folder, names in SECTIONS.items()
        for name in names
        if name in tables and "tenant_id" in tables[name].columns
    ]


def _table_query(table: Table, tenant_id: int) -> tuple[list[str], Select[Any]]:
    columns = [column for column in table.columns if not HIDDEN.search(column.name)]
    header = [column.name for column in columns]
    query = select(*columns).where(table.c.tenant_id == tenant_id)
    if table.name in WITH_CONTACT:
        contacts = Base.metadata.tables["contacts"]
        extra = [contacts.c.name, contacts.c.phone_e164, contacts.c.email, contacts.c.company]
        query = query.add_columns(*extra).outerjoin(contacts, contacts.c.id == table.c.contact_id)
        header += ["contact_name", "contact_phone", "contact_email", "contact_company"]
    if "id" in table.columns:
        query = query.order_by(table.c.id)
    return header, query


def _row(row: Any) -> list[str]:
    return [_cell(value) for value in row]


def _hr_item(row: Any) -> dict[str, Any]:
    item = _scrub({"key": row.key, **(row.data or {}), "updated_at": row.updated_at})
    return item if isinstance(item, dict) else {}


async def _hr(db: AsyncSession, out: _Writer, tenant_id: int, counts: dict[str, int]) -> None:
    """HR keeps each employee, leave request and day's attendance as a document: one sheet per
    kind, a column per field. Each kind is read twice (its columns first, then its rows), so a
    long attendance history is never held in memory."""
    hr = Base.metadata.tables["hr_records"]
    kinds = list(
        await db.scalars(
            select(hr.c.kind).where(hr.c.tenant_id == tenant_id).distinct().order_by(hr.c.kind)
        )
    )
    for kind in kinds:
        query = (
            select(hr.c.key, hr.c.data, hr.c.updated_at)
            .where(hr.c.tenant_id == tenant_id, hr.c.kind == kind)
            .order_by(hr.c.key)
        )
        header: list[str] = []
        seen: set[str] = set()
        result = await db.stream(query.execution_options(yield_per=CHUNK_ROWS))
        async for part in result.partitions(CHUNK_ROWS):
            for row in part:
                for key in _hr_item(row):
                    if key not in seen:
                        seen.add(key)
                        header.append(key)

        def convert(row: Any, header: list[str] = header) -> list[str]:
            item = _hr_item(row)
            return [_cell(item.get(key)) for key in header]

        counts[f"hr_{kind}"] = await out.rows_of(db, f"people/{kind}.csv", header, query, convert)


async def build(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    target: BinaryIO,
    progress: Progress = _ignore,
) -> Built:
    """Writes the ZIP into `target` (an open file) and returns its file name and row count.

    Only the business's Owner may export it. The worker checks this again when it builds, so
    someone who stopped being Owner after asking gets nothing. Run it in one read-only
    REPEATABLE READ transaction, so every sheet shows the same moment.
    """
    _, role = await membership(db, user_id, tenant_id)
    if role.name != "owner":
        raise ApiError("forbidden", "Only the business's Owner can export all of its records.", 403)
    tenant = await db.get(Tenant, tenant_id)
    who = await db.scalar(select(User.name).where(User.id == user_id))
    if tenant is None or who is None:
        raise ApiError("not_found", "Business not found.", 404)
    plan = _plan()
    counts: dict[str, int] = {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        out = _Writer(archive, progress, len(plan) + EXTRA_STEPS)
        stamp = now()
        await out.text(
            "README.txt",
            README.format(when=stamp.strftime("%d %b %Y, %H:%M UTC"), who=who, company=tenant.name),
        )
        for folder, table in plan:
            header, query = _table_query(table, tenant_id)
            counts[table.name] = await out.rows_of(
                db, f"{folder}/{table.name}.csv", header, query, _row
            )
            await out.step()
        await _hr(db, out, tenant_id, counts)
        await out.step()
        people = (
            select(User.name, User.email, Role.name.label("role"), Membership.status)
            .join(Membership, Membership.user_id == User.id)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id)
            .order_by(User.name)
        )
        await out.rows_of(db, "members.csv", ["name", "email", "role", "status"], people, _row)
        await out.step()
        state = Base.metadata.tables["workspace_state"]
        result = await db.stream(
            select(state.c.store_key, state.c.data)
            .where(state.c.tenant_id == tenant_id)
            .execution_options(yield_per=20)
        )
        async for row in result:
            await out.text(
                f"app-data/{row.store_key}.json",
                json.dumps(
                    _scrub(_own(row.store_key, row.data)), ensure_ascii=False, indent=1, default=str
                ),
            )
        await out.step()
    slug = re.sub(r"[^a-z0-9]+", "-", tenant.name.lower()).strip("-") or "business"
    name = f"{slug}-janus-export-{now().date().isoformat()}.zip"
    return Built(name=name, rows=sum(counts.values()), tables=len(counts))
