"""The company's audit trail, read back for its Owner and administrators in words.

Everything is already recorded as it happens (audit.service.record). Reading a page and refreshing a
sign-in are left out: they are thousands of rows a day and say nothing about who changed what.

Every filter (area, person, dates) runs in SQL, so an old event is found however many newer ones
there are, and each page says where the next one starts.
"""

import csv
import io
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, and_, func, not_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import AuditLog
from janus_api.audit.service import BY_CUSTOMER, customer_named
from janus_api.audit.words import WORDS
from janus_api.crm.field_security import hide_details

IST = ZoneInfo("Asia/Kolkata")
Area = Literal[
    "sign-in",
    "sales",
    "chats",
    "money",
    "people",
    "hr",
    "workflows",
    "settings",
    "support",
    "operations",
    "projects",
    "it",
    "privacy",
    "other",
]
# Reads and token refreshes: recorded for security, not shown as changes.
QUIET = ("portfolio.company_read", "auth.refresh")
# Each area is the actions whose first part (before the first dot) is one of these. Workflows are
# the business.automation* actions, which are otherwise Business settings.
PREFIXES: dict[str, tuple[str, ...]] = {
    "sign-in": ("auth",),
    "sales": (
        "lead",
        "deal",
        "crm",
        "contact",
        "activity",
        "tag",
        "goal",
        "forecast",
        "quote",
        "product",
        "csv",
        "account",
        "source",
        "api",
        "price_book",
        "import",
        "email_tracking",
        "booking",
        "booking_page",
        "calendar",
        "calls",
    ),
    "chats": ("whatsapp", "channel", "chat"),
    "money": ("finance", "billing", "vendor_bank"),
    "people": ("invitation", "membership", "team", "role"),
    "hr": ("hr",),
    "settings": (
        "business",
        "organization",
        "workspace",
        "portfolio",
        "org",
        "ai",
        "report",
        "knowledge",
        "company",
        "api_key",
        "developer_key",
        "webhook",
        "plugin",
    ),
    "support": ("support",),
    "operations": ("operations",),
    "projects": ("project", "project_timeline", "projects"),
    "it": ("it",),
    "privacy": ("privacy",),
}
AREA_OF_PREFIX = {prefix: area for area, prefixes in PREFIXES.items() for prefix in prefixes}
WORKFLOWS = "business.automation"
# The most rows one CSV download holds; the note in the file says when there were more.
EXPORT_LIMIT = 50_000


class Detail(BaseModel):
    label: str
    value: str


class AuditEvent(BaseModel):
    id: str
    at: str
    area: Area
    what: str
    action: str
    who: str | None
    whoId: str | None = None
    ip: str | None
    details: list[Detail] = []


class AuditPage(BaseModel):
    events: list[AuditEvent]
    # Pass as `before` for the next (older) page; None when this is the last page.
    next: str | None


class Filters(BaseModel):
    area: Area | None = None
    user_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None


def _words(action: str) -> str:
    if action in WORDS:
        return WORDS[action]
    record, _, name = action.partition(".")
    name = name.replace("_", " ").replace(".", " ")
    # "lead.updated" says what changed only with its record: "Lead updated", not "Updated".
    if " " not in name:
        name = f"{record.replace('_', ' ')} {name}"
    return name[:1].upper() + name[1:]


def _area(action: str) -> Area:
    if action.startswith(WORKFLOWS):
        return "workflows"
    return AREA_OF_PREFIX.get(action.split(".", 1)[0], "other")  # type: ignore[return-value]


def _area_clause(area: str) -> ColumnElement[bool]:
    prefix = func.split_part(AuditLog.action, ".", 1)
    workflows = AuditLog.action.startswith(WORKFLOWS, autoescape=True)
    if area == "workflows":
        return workflows
    if area == "other":
        return not_(prefix.in_(list(AREA_OF_PREFIX)))
    clause = prefix.in_(PREFIXES[area])
    return and_(clause, not_(workflows)) if area == "settings" else clause


def _query(tenant_id: int, filters: Filters) -> Select[tuple[AuditLog]]:
    query = select(AuditLog).where(AuditLog.tenant_id == tenant_id, AuditLog.action.not_in(QUIET))
    if filters.area:
        query = query.where(_area_clause(filters.area))
    if filters.user_id:
        query = query.where(AuditLog.user_id == filters.user_id)
    # Dates are whole days in India.
    if filters.date_from:
        query = query.where(AuditLog.created_at >= datetime.combine(filters.date_from, time(), IST))
    if filters.date_to:
        end = datetime.combine(filters.date_to + timedelta(days=1), time(), IST)
        query = query.where(AuditLog.created_at < end)
    return query


# What a detail's key means, in words. Anything else is worded from the key itself.
LABELS = {
    "workspace_id": "Workspace number",
    "type": "Workspace",
    "fields": "What changed",
    "store": "Records",
    "kind": "Kind of record",
    "key": "Record",
    "category": "Settings",
    "from_stage": "From stage",
    "to_stage": "To stage",
    "from_tenant": "Added from company number",
    "membership_id": "Member number",
    "role": "Role",
    "email": "Email",
    "years": "Keep for (years)",
    "previous_years": "Was kept for (years)",
    "rows": "Rows",
    "version": "Version",
    "saves": "Saves",
    # Company registration (org/company.py registration_changes).
    "pan": "PAN",
    "tan": "TAN",
    "cin": "CIN",
    "udyam": "Udyam number",
    "epfCode": "EPF code",
    "esiCode": "ESI code",
    "ptState": "Professional tax state",
}
WORKSPACE_NAMES = {
    "crm_sales": "CRM & Sales",
    "hr_people": "HR & People",
    "finance_accounting": "Finance & Accounting",
    "projects_delivery": "Projects & Delivery",
    "customer_support": "Customer Support & Success",
    "operations_inventory": "Operations & Inventory",
    "it_infrastructure": "IT & Infrastructure",
}
STORES = {
    "janus.finance.v1": "Finance",
    "janus.period-lock.v1": "Locked accounting periods",
    "janus.vendors.v1": "Vendors",
    "janus.operations.v1": "Operations",
    "janus.projects.v1": "Projects",
    "janus.renewals.v1": "Renewals",
    "janus.feedback.v1": "Customer feedback",
    "janus.locations.v1": "Company locations",
    "janus.workflow-rules.v1": "Approval rules",
    "janus.it.v1": "IT",
    "janus.record-documents.v1": "Documents on records",
    "janus.crm-records.v1": "Support and CRM",
    "janus.pipeline.v1": "Sales pipeline",
}
# Never shown, whatever was recorded under these names.
SECRET = re.compile(r"secret|token|password|hash|otp|api_key|credential", re.IGNORECASE)


def _label(key: str) -> str:
    if key in LABELS:
        return LABELS[key]
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key).replace("_", " ").strip().lower()
    if words.endswith(" id"):
        words = words[:-3] + " number"
    return words[:1].upper() + words[1:]


def _value(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    # A list (activity.updated "fields") reads as words, not as its Python form.
    text_value = ",".join(map(str, value)) if isinstance(value, list) else str(value)
    if key == "type" and text_value in WORKSPACE_NAMES:
        return WORKSPACE_NAMES[text_value]
    if key == "store" and text_value in STORES:
        return STORES[text_value]
    if key == "fields":
        parts = [
            re.sub(r"(?<=[a-z])(?=[A-Z])", " ", part).lower() for part in text_value.split(",")
        ]
        return ", ".join(part.replace("_", " ").strip() for part in parts if part.strip())
    return text_value[:300]


def details_out(details: dict[str, Any] | None) -> list[Detail]:
    return [
        Detail(label=_label(key), value=_value(key, value))
        for key, value in (details or {}).items()
        if not SECRET.search(key) and key != BY_CUSTOMER and value not in (None, "")
    ]


async def _people(db: AsyncSession, rows: list[AuditLog]) -> dict[int, Any]:
    from janus_api.auth.service import user_directory

    return await user_directory(db, sorted({row.user_id for row in rows if row.user_id}))


# A step on an HR record, as HR's own trail names it.
HR_STEPS = {
    "requested": "Asked for",
    "applied": "Applied for",
    "submitted": "Submitted",
    "approved": "Approved",
    "approved_by_manager": "Approved, as manager,",
    "rejected": "Rejected",
    "withdrawn": "Withdrew",
    "cancelled_by_hr": "Cancelled",
    "recorded_by_hr": "Recorded",
    "marked_paid": "Marked as paid",
    "clarification_requested": "Asked a question on",
    "clarification_answered": "Answered a question on",
}
# An HR record changed or deleted, by kind; a kind not named here reads "an HR record".
HR_RECORDS = {
    "employee": "the employee record",
    "document": "a document",
    "document_extra": "a document",
    "onboarding": "a joining task",
    "onboarding_note": "a joining note",
    "attendance": "an attendance record",
    "regularisation": "an attendance correction",
    "letter": "a letter request",
    "review": "a review",
    "leave": "the leave",
    "expense": "an expense claim",
    "expense_evidence": "an expense claim",
    "leave_adjustment": "a leave balance",
    "exit": "the exit record",
    "career": "a career change",
    "candidate": "the candidate record",
    "candidate_detail": "the candidate record",
    "payroll_issue": "a payroll issue",
}
PAYROLL_STEPS = {
    "start": "Started the payroll for {}",
    "submit": "Sent the payroll for {} for approval",
    "return": "Sent the payroll for {} back to draft",
    "approve": "Approved the payroll for {}",
    "lock": "Locked the payroll for {} and published its payslips",
    "reopen": "Opened the locked payroll for {} again",
}
SSO_PROVIDERS = {"google": "Google", "microsoft": "Microsoft", "okta": "Okta"}


def _said(row: AuditLog) -> str | None:
    """Events whose details complete the sentence: HR steps, privacy requests, single sign-on."""
    d = row.details or {}
    request_id = str(d.get("request_id", ""))
    reference = f"DPR-{int(request_id):05d}" if request_id.isdigit() else ""
    match row.action:
        case "hr.step_recorded" if d.get("record"):
            step = str(d.get("step", ""))
            verb = HR_STEPS.get(step) or f"{step.replace('_', ' ').capitalize()}:"
            return f"{verb} {d['record']}"
        case "hr.payroll_step" if d.get("step") in PAYROLL_STEPS:
            return PAYROLL_STEPS[str(d["step"])].format(d.get("month", ""))
        case "hr.record_saved" | "hr.record_deleted" if d.get("person"):
            verb = "Changed" if row.action == "hr.record_saved" else "Deleted"
            thing = HR_RECORDS.get(str(d.get("kind", "")), "an HR record")
            return f"{verb} {thing} of {d['person']}"
        case "privacy.request_updated" if reference and d.get("changes"):
            return f"Changed privacy request {reference}: {d['changes']}"
        case "privacy.export_downloaded" if reference:
            return f"Downloaded the data export for privacy request {reference}"
        case "privacy.request_received" if reference:
            return f"Privacy request {reference} came in"
        case "privacy.request_verified" if reference:
            return f"The requester confirmed their email for privacy request {reference}"
        case "privacy.request_created" if reference:
            return f"Recorded privacy request {reference}"
        case "organization.sso_updated" if d.get("provider"):
            provider = str(d["provider"])
            if provider == "none":
                return "Switched off single sign-on"
            return f"Set single sign-on to {SSO_PROVIDERS.get(provider, provider.title())}"
    return None


async def _sentences(db: AsyncSession, tenant_id: int, rows: list[AuditLog]) -> dict[int, str]:
    """Access events (invitations, roles, extra access, teams) worded with the names involved, and
    the events whose details complete their sentence."""
    from janus_api.org.access_log import access_words

    said = {row.id: words for row in rows if (words := _said(row))}
    return said | await access_words(db, tenant_id, rows)


def _event(
    row: AuditLog,
    people: dict[int, Any],
    said: dict[int, str] | None = None,
    hidden: frozenset[str] = frozenset(),
) -> AuditEvent:
    return AuditEvent(
        id=str(row.id),
        at=row.created_at.isoformat(),
        area=_area(row.action),
        what=(said or {}).get(row.id) or _words(row.action),
        action=row.action,
        # A write made with a company API key (developers/keys.py) shows the key as who did it,
        # and a customer's own answer on a quote link (audit.service.as_customer) the customer.
        who=f"API key {row.details['api_key']}"
        if (row.details or {}).get("api_key")
        else customer_named(row.details)
        or (people[row.user_id].name if row.user_id in people else None),
        whoId=str(row.user_id) if row.user_id else None,
        ip=row.ip,
        details=details_out(hide_details(row.action, row.details or {}, hidden)),
    )


async def events(
    db: AsyncSession,
    tenant_id: int,
    filters: Filters,
    before: int | None,
    limit: int,
    hidden: frozenset[str] = frozenset(),
) -> AuditPage:
    """`hidden`: the CRM fields hidden from the reader's role; their values read as Hidden."""
    query = _query(tenant_id, filters)
    if before:
        query = query.where(AuditLog.id < before)
    rows = list((await db.scalars(query.order_by(AuditLog.id.desc()).limit(limit + 1))).all())
    more = len(rows) > limit
    rows = rows[:limit]
    people = await _people(db, rows)
    said = await _sentences(db, tenant_id, rows)
    return AuditPage(
        events=[_event(row, people, said, hidden) for row in rows],
        next=str(rows[-1].id) if more and rows else None,
    )


async def export_csv(
    db: AsyncSession, tenant_id: int, filters: Filters, hidden: frozenset[str] = frozenset()
) -> tuple[str, int, bool]:
    """The filtered trail as CSV (newest first), how many rows it holds, and whether it was cut."""
    rows = list(
        (
            await db.scalars(
                _query(tenant_id, filters).order_by(AuditLog.id.desc()).limit(EXPORT_LIMIT + 1)
            )
        ).all()
    )
    truncated = len(rows) > EXPORT_LIMIT
    rows = rows[:EXPORT_LIMIT]
    people = await _people(db, rows)
    said = await _sentences(db, tenant_id, rows)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["When (India time)", "Who", "Email", "What", "Area", "From", "Details"])
    for row in rows:
        event = _event(row, people, said, hidden)
        person = people.get(row.user_id) if row.user_id else None
        writer.writerow(
            [
                row.created_at.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S"),
                event.who or "Janus",
                person.email if person else "",
                event.what,
                event.area,
                event.ip or "",
                "; ".join(f"{item.label}: {item.value}" for item in event.details),
            ]
        )
    if truncated:
        writer.writerow([])
        writer.writerow(
            [
                f"Only the newest {EXPORT_LIMIT:,} events are in this file. "
                "Narrow the dates to download older ones."
            ]
        )
    return out.getvalue(), len(rows), truncated


# --- How long the trail is kept ---

RETENTION_YEARS = (1, 2, 7)


async def retention_years(db: AsyncSession, tenant_id: int) -> int:
    years = await db.scalar(
        text("SELECT audit_retention_years FROM tenants WHERE id = :tenant"), {"tenant": tenant_id}
    )
    return int(years or 7)


async def set_retention_years(db: AsyncSession, tenant_id: int, years: int) -> int:
    """Saves the setting and removes what is now older than it. Returns how many were removed."""
    await db.execute(
        text("UPDATE tenants SET audit_retention_years = :years WHERE id = :tenant"),
        {"years": years, "tenant": tenant_id},
    )
    return await purge(db)


async def purge(db: AsyncSession) -> int:
    """Removes the current company's events older than it keeps them. Only this database function
    can delete from the trail; the app itself never can."""
    return int(await db.scalar(text("SELECT public.purge_audit_log()")) or 0)
