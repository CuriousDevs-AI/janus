"""The report builder (CRM & Sales → Reports): a person picks a source, columns, filters, a period,
up to two groupings and the sums to show, and Janus works the figures out on the server.

Nothing from the browser reaches SQL as text. A report is a `Spec` that names fields and operators
from the whitelists below (FIELDS, OPS); each field is a SQLAlchemy expression written here. Every
query starts from what the viewer may see today (crm_access.CrmScope, the same rule as the lists
and Sales Analytics), always with an explicit tenant filter on top of row-level security.

The answer is the same `Report` Janus Intelligence's chat reports use (core/reports.py), so the
page draws, exports (CSV) and prints it with the same components, and a chat report can be opened
here as a builder report. Periods use the same named periods (rp.named): this month, last
quarter, this or last financial year (India's April to March, or the company's own year).

Field-level security: `can_see_field` is the one place a field is checked for the viewer. The
catalog, columns, filters, groupings, sums and sorting all go through it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import (
    ColumnElement,
    Date,
    and_,
    case,
    cast,
    exists,
    func,
    not_,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.calls.models import CustomerCall
from janus_api.core import calendar as cal
from janus_api.core import reports as rp
from janus_api.core.errors import ApiError
from janus_api.core.reports import AskedPeriod, Report, ReportChart, ReportColumn
from janus_api.crm import analytics as engine
from janus_api.crm import field_security as fs
from janus_api.crm.crm_access import CrmScope, crm_scope
from janus_api.crm.models import Activity, Contact, CrmWorkspace, Deal, Lead
from janus_api.crm.quote_models import CrmQuote
from janus_api.crm.schemas import _SOURCE_LABELS
from janus_api.org.overview import company_calendar

Source = Literal["leads", "deals", "customers", "activities", "quotes", "calls"]
FieldType = Literal["text", "number", "money", "date", "datetime", "enum", "person", "bool"]
Op = Literal[
    "is",
    "is_not",
    "contains",
    "not_contains",
    "gt",
    "gte",
    "lt",
    "lte",
    "between",
    "before",
    "after",
    "in_period",
    "empty",
    "not_empty",
]
Summary = Literal["count", "sum", "avg", "min", "max"]
ChartType = Literal["table", "bar", "line", "pie", "funnel"]
Bucket = Literal["day", "week", "month", "quarter", "fy"]
Preset = Literal[
    "all",
    "today",
    "yesterday",
    "this_week",
    "last_week",
    "this_month",
    "last_month",
    "this_quarter",
    "last_quarter",
    "this_fy",
    "last_fy",
    "last_30_days",
    "last_90_days",
    "custom",
]

LIST_LIMIT = 500
GROUP_LIMIT = 500
PIVOT_SERIES = 8
SOURCE_LABELS: dict[str, str] = {
    "leads": "Leads",
    "deals": "Deals",
    "customers": "Customers",
    "activities": "Activities and tasks",
    "quotes": "Quotes",
    "calls": "Calls",
}
OPS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "text": ("is", "is_not", "contains", "not_contains", "empty", "not_empty"),
    "number": ("is", "is_not", "gt", "gte", "lt", "lte", "between", "empty", "not_empty"),
    "money": ("is", "is_not", "gt", "gte", "lt", "lte", "between", "empty", "not_empty"),
    "date": ("is", "before", "after", "between", "in_period", "empty", "not_empty"),
    "datetime": ("is", "before", "after", "between", "in_period", "empty", "not_empty"),
    "enum": ("is", "is_not", "empty", "not_empty"),
    "person": ("is", "is_not", "empty", "not_empty"),
    "bool": ("is",),
}
OP_LABELS: dict[str, str] = {
    "is": "is",
    "is_not": "is not",
    "contains": "contains",
    "not_contains": "does not contain",
    "gt": "more than",
    "gte": "at least",
    "lt": "less than",
    "lte": "at most",
    "between": "between",
    "before": "before",
    "after": "after",
    "in_period": "in",
    "empty": "is empty",
    "not_empty": "is not empty",
}
PRESET_LABELS: dict[str, str] = {
    "all": "All time",
    "today": "Today",
    "yesterday": "Yesterday",
    "this_week": "This week",
    "last_week": "Last week",
    "this_month": "This month",
    "last_month": "Last month",
    "this_quarter": "This quarter",
    "last_quarter": "Last quarter",
    "this_fy": "This financial year",
    "last_fy": "Last financial year",
    "last_30_days": "Last 30 days",
    "last_90_days": "Last 90 days",
    "custom": "Between dates",
}
BUCKET_LABELS: dict[str, str] = {
    "day": "day",
    "week": "week",
    "month": "month",
    "quarter": "quarter",
    "fy": "financial year",
}
LEAD_STAGES = {
    "new": "New",
    "contacted": "Contacted",
    "qualified": "Qualified",
    "converted": "Converted",
    "lost": "Lost",
}
ACTIVITY_KINDS = {
    "call": "Call",
    "meeting": "Meeting",
    "email": "Email",
    "task": "Task",
    "note": "Note",
}
PRIORITIES = {"low": "Low", "normal": "Normal", "high": "High"}
QUOTE_STATUSES = {
    "draft": "Draft",
    "sent": "Sent",
    "accepted": "Accepted",
    "rejected": "Rejected",
    "expired": "Expired",
    "cancelled": "Cancelled",
}
DEAL_TYPES = {"new": "New business", "renewal": "Renewal", "upsell": "Upsell"}
FORECAST = {
    "pipeline": "Pipeline",
    "best_case": "Best case",
    "commit": "Commit",
    "closed": "Closed",
    "omitted": "Omitted",
}
CALL_METHODS = {"phone": "Phone", "browser": "Browser call"}
CALL_DIRECTIONS = {"outbound": "Outgoing", "inbound": "Incoming"}
CALL_STATUSES = {"logged": "Logged", "ringing": "Ringing", "live": "Live", "ended": "Ended"}
CALL_OUTCOMES = {
    "connected": "Connected",
    "no_answer": "No answer",
    "busy": "Busy",
    "voicemail": "Voicemail",
    "wrong_number": "Wrong number",
}
TASK_STATUS = {"open": "Open", "overdue": "Overdue", "done": "Done"}


# ── The whitelist of fields ──
@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    type: FieldType
    expr: Any  # a SQLAlchemy expression over the source's tables
    # Fixed labels for an enum's values; "stage", "lead_stage", "source", "workspace" and
    # "lost" are looked up per company when the report runs.
    options: dict[str, str] | str | None = None
    group: bool = True
    # Opens the record from a list row (only on the first column).
    note: str | None = None


def _customer_name(contact: Any = Contact) -> Any:
    return func.coalesce(func.nullif(contact.company, ""), contact.name)


def _task_status() -> Any:
    return case(
        (Activity.completed_at.is_not(None), "done"),
        (and_(Activity.due_at.is_not(None), Activity.due_at < func.now()), "overdue"),
        else_="open",
    )


FIELDS: dict[str, dict[str, FieldDef]] = {
    "leads": {
        f.key: f
        for f in [
            FieldDef("name", "Name", "text", Contact.name, group=False),
            FieldDef("company", "Company", "text", Contact.company),
            FieldDef("phone", "Phone", "text", Contact.phone_e164, group=False),
            FieldDef("email", "Email", "text", Contact.email, group=False),
            FieldDef("stage", "Stage", "enum", Lead.stage, "lead_stage"),
            FieldDef("source", "Source", "enum", Lead.source, "source"),
            FieldDef("owner", "Owner", "person", Lead.owner_id),
            FieldDef("campaign", "Campaign", "text", Lead.campaign),
            FieldDef("workspace", "Pipeline", "enum", Lead.crm_id, "workspace"),
            FieldDef("lost_reason", "Lost reason", "enum", Lead.lost_category, "lost"),
            FieldDef("created_at", "Came in", "datetime", Lead.created_at),
            FieldDef("last_activity_at", "Last activity", "datetime", Lead.last_activity_at),
            FieldDef("next_follow_up_on", "Next follow-up", "date", Lead.next_follow_up_on),
            FieldDef("lost_at", "Lost on", "datetime", Lead.lost_at),
        ]
    },
    "deals": {
        f.key: f
        for f in [
            FieldDef("name", "Deal", "text", Deal.name, group=False),
            FieldDef("customer", "Customer", "text", _customer_name()),
            FieldDef("amount", "Amount", "money", Deal.amount, group=False),
            FieldDef("stage", "Stage", "enum", Deal.stage, "stage"),
            FieldDef("owner", "Owner", "person", func.coalesce(Deal.owner_id, Lead.owner_id)),
            FieldDef("source", "Lead source", "enum", Lead.source, "source"),
            FieldDef("deal_type", "Deal type", "enum", Deal.deal_type, DEAL_TYPES),
            FieldDef("forecast", "Forecast category", "enum", Deal.forecast_category, FORECAST),
            FieldDef("workspace", "Pipeline", "enum", Deal.crm_id, "workspace"),
            FieldDef("lost_reason", "Lost reason", "enum", Deal.lost_category, "lost"),
            FieldDef("created_at", "Created", "datetime", Deal.created_at),
            FieldDef("expected_close_at", "Expected close", "date", Deal.expected_close_at),
            FieldDef("won_at", "Won on", "datetime", Deal.won_at),
            FieldDef("lost_at", "Lost on", "datetime", Deal.lost_at),
        ]
    },
    "customers": {
        f.key: f
        for f in [
            FieldDef("name", "Name", "text", Contact.name, group=False),
            FieldDef("company", "Company", "text", Contact.company),
            FieldDef("phone", "Phone", "text", Contact.phone_e164, group=False),
            FieldDef("email", "Email", "text", Contact.email, group=False),
            FieldDef("gstin", "GSTIN", "text", Contact.gstin, group=False),
            FieldDef("place_of_supply", "Place of supply", "text", Contact.place_of_supply),
            FieldDef("payment_terms", "Payment terms", "text", Contact.payment_terms),
            FieldDef(
                "credit_limit",
                "Credit limit",
                "money",
                Contact.credit_limit,
                group=False,
            ),
            FieldDef("whatsapp_opt_in", "WhatsApp opt-in", "bool", Contact.whatsapp_opt_in),
            FieldDef("created_at", "Added", "datetime", Contact.created_at),
        ]
    },
    "activities": {
        f.key: f
        for f in [
            FieldDef("subject", "Subject", "text", Activity.subject, group=False),
            FieldDef("kind", "Type", "enum", Activity.kind, ACTIVITY_KINDS),
            FieldDef("status", "Status", "enum", _task_status(), TASK_STATUS),
            FieldDef("priority", "Priority", "enum", Activity.priority, PRIORITIES),
            FieldDef("assigned_to", "Assigned to", "person", Activity.assigned_to),
            FieldDef("customer", "Customer", "text", _customer_name(), group=True),
            FieldDef("outcome", "Outcome", "text", Activity.outcome),
            FieldDef(
                "duration_minutes",
                "Duration (minutes)",
                "number",
                Activity.duration_seconds / 60.0,
                group=False,
            ),
            FieldDef("due_at", "Due", "datetime", Activity.due_at),
            FieldDef("completed_at", "Done on", "datetime", Activity.completed_at),
            FieldDef("created_at", "Created", "datetime", Activity.created_at),
        ]
    },
    "quotes": {
        f.key: f
        for f in [
            FieldDef("number", "Quote no.", "text", CrmQuote.number, group=False),
            FieldDef("title", "Title", "text", CrmQuote.title, group=False),
            FieldDef("customer", "Customer", "text", _customer_name()),
            FieldDef("status", "Status", "enum", CrmQuote.status, QUOTE_STATUSES),
            FieldDef("owner", "Owner", "person", func.coalesce(CrmQuote.owner_id, Deal.owner_id)),
            FieldDef("taxable", "Before GST", "money", CrmQuote.taxable, group=False),
            FieldDef("total", "Total with GST", "money", CrmQuote.total, group=False),
            FieldDef("issued_on", "Issued", "date", CrmQuote.issued_on),
            FieldDef("valid_until", "Valid until", "date", CrmQuote.valid_until),
            FieldDef("sent_at", "Sent", "datetime", CrmQuote.sent_at),
            FieldDef("accepted_at", "Accepted", "datetime", CrmQuote.accepted_at),
            FieldDef("created_at", "Created", "datetime", CrmQuote.created_at),
        ]
    },
    "calls": {
        f.key: f
        for f in [
            FieldDef("customer", "Customer", "text", _customer_name()),
            FieldDef("agent", "Who called", "person", CustomerCall.agent_id),
            FieldDef("method", "Made by", "enum", CustomerCall.method, CALL_METHODS),
            FieldDef("direction", "Direction", "enum", CustomerCall.direction, CALL_DIRECTIONS),
            FieldDef("status", "Status", "enum", CustomerCall.status, CALL_STATUSES),
            FieldDef("outcome", "Outcome", "enum", CustomerCall.outcome, CALL_OUTCOMES),
            FieldDef(
                "duration_minutes",
                "Duration (minutes)",
                "number",
                CustomerCall.duration_seconds / 60.0,
                group=False,
            ),
            FieldDef("created_at", "When", "datetime", CustomerCall.created_at),
        ]
    },
}
DEFAULT_COLUMNS: dict[str, list[str]] = {
    "leads": ["name", "company", "stage", "source", "owner", "created_at"],
    "deals": ["name", "customer", "amount", "stage", "owner", "expected_close_at"],
    "customers": ["name", "company", "phone", "email", "created_at"],
    "activities": ["subject", "kind", "status", "assigned_to", "due_at"],
    "quotes": ["number", "customer", "status", "total", "owner", "issued_on"],
    "calls": ["customer", "agent", "outcome", "duration_minutes", "created_at"],
}
DEFAULT_DATE: dict[str, str] = {
    "leads": "created_at",
    "deals": "created_at",
    "customers": "created_at",
    "activities": "due_at",
    "quotes": "created_at",
    "calls": "created_at",
}


# ── Who is looking ──
@dataclass(frozen=True)
class Viewer:
    tenant_id: int
    user_id: int
    permissions: tuple[str, ...]
    scope: CrmScope
    # Field-level security: fields hidden from this person's role (crm/field_security.py).
    hidden: frozenset[str] = frozenset()


async def viewer_for(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str] | tuple[str, ...]
) -> Viewer:
    """What this person may see today: the CRM scope every list and Sales Analytics use."""
    scope = await crm_scope(db, tenant_id, user_id, list(permissions))
    hidden = await fs.hidden_for(db, tenant_id, user_id)
    return Viewer(tenant_id, user_id, tuple(permissions), scope, hidden)


def can_see_field(viewer: Viewer, source: str, key: str) -> bool:
    """Whether this viewer may see this field of this source, in any part of a report.

    FIELD-LEVEL SECURITY PLUGS IN HERE. It is the single check the report builder makes on a
    field: the catalog leaves out what it refuses, columns it refuses are dropped with a note, and
    a filter, grouping, sum or sort on it is refused (so a hidden field never leaks through a
    filter). A field the viewer's role hides (Roles → field access) is refused here.
    """
    if key not in FIELDS.get(source, {}):
        return False
    guarded = SECURED_FIELDS.get(source, {}).get(key)
    return guarded is None or guarded not in viewer.hidden


# Report fields covered by a field-level-security key (crm/field_security.FIELDS).
SECURED_FIELDS: dict[str, dict[str, str]] = {
    "leads": {"phone": "phone", "email": "email", "owner": "owner"},
    "deals": {"amount": "amount", "owner": "owner"},
    "customers": {
        "phone": "phone",
        "email": "email",
        "gstin": "gstin",
        "place_of_supply": "address",
    },
    "quotes": {"taxable": "amount", "total": "amount", "owner": "owner"},
}


# ── The report a person builds ──
Key = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,40}(:[a-z]{2,8})?$")]


class FilterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Key
    op: Op
    value: Any = None


class DateRangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Key | None = None
    preset: Preset = "all"
    start: date | None = None
    end: date | None = None


class SummaryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fn: Summary
    field: Key | None = None


class SortIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Key
    desc: bool = False


class Spec(BaseModel):
    """A report as saved: which source, and which whitelisted fields to show, filter and group."""

    model_config = ConfigDict(extra="forbid")
    source: Source
    columns: list[Key] = Field(default_factory=list, max_length=20)
    filters: list[FilterIn] = Field(default_factory=list, max_length=20)
    dateRange: DateRangeIn = Field(default_factory=DateRangeIn)
    groupBy: list[Key] = Field(default_factory=list, max_length=2)
    summaries: list[SummaryIn] = Field(default_factory=list, max_length=6)
    sort: SortIn | None = None
    chart: ChartType = "table"
    limit: int = Field(default=LIST_LIMIT, ge=1, le=LIST_LIMIT)


class RunOut(BaseModel):
    report: Report
    matched: int  # records that met the filters, before grouping
    truncated: bool
    # For downloads and emailed copies: the filters in words, the columns left out because this
    # person's role cannot see them, and the company's time zone (for "generated at").
    filters: list[str] = Field(default_factory=list)
    hidden: list[str] = Field(default_factory=list)
    timezone: str = "Asia/Kolkata"


# ── Where each source's rows come from, and what the viewer may see of them ──
def _from(source: str) -> Any:
    lead_contact = and_(Contact.id == Lead.contact_id, Contact.tenant_id == Lead.tenant_id)
    if source == "leads":
        return Lead.__table__.join(Contact.__table__, lead_contact)
    if source == "deals":
        return Deal.__table__.join(
            Lead.__table__, and_(Lead.id == Deal.lead_id, Lead.tenant_id == Deal.tenant_id)
        ).join(Contact.__table__, lead_contact)
    if source == "customers":
        return Contact.__table__
    if source == "activities":
        return Activity.__table__.outerjoin(
            Contact.__table__,
            and_(Contact.id == Activity.contact_id, Contact.tenant_id == Activity.tenant_id),
        )
    if source == "quotes":
        return (
            CrmQuote.__table__.join(
                Deal.__table__,
                and_(Deal.id == CrmQuote.deal_id, Deal.tenant_id == CrmQuote.tenant_id),
            )
            .join(Lead.__table__, and_(Lead.id == Deal.lead_id, Lead.tenant_id == Deal.tenant_id))
            .join(Contact.__table__, lead_contact)
        )
    return CustomerCall.__table__.join(
        Contact.__table__,
        and_(Contact.id == CustomerCall.contact_id, Contact.tenant_id == CustomerCall.tenant_id),
    )


def _id(source: str) -> Any:
    return {
        "leads": Lead.id,
        "deals": Deal.id,
        "customers": Contact.id,
        "activities": Activity.id,
        "quotes": CrmQuote.id,
        "calls": CustomerCall.id,
    }[source]


def _href_parts(source: str) -> tuple[str, Any]:
    return {
        "leads": ("/leads/", Lead.id),
        "deals": ("/deals/", Deal.id),
        "customers": ("/customers/", Contact.id),
        "activities": ("/activities", None),
        "quotes": ("/quotes/", CrmQuote.id),
        "calls": ("/customers/", CustomerCall.contact_id),
    }[source]


def visible_where(viewer: Viewer, source: str) -> list[Any]:
    """The records of `source` this viewer may see today, with the tenant named explicitly."""
    scope, t = viewer.scope, viewer.tenant_id
    seen_contact = exists(select(Lead.id).where(Lead.contact_id == Contact.id, *scope.leads()))
    if source == "leads":
        return [*scope.leads(), Contact.tenant_id == t]
    if source == "deals":
        return [*scope.deals(), Lead.tenant_id == t]
    if source == "customers":
        return [Contact.tenant_id == t, Contact.archived_at.is_(None), seen_contact]
    if source == "activities":
        return scope.activities()
    if source == "quotes":
        return [
            CrmQuote.tenant_id == t,
            CrmQuote.deal_id.in_(select(Deal.id).where(*scope.deals())),
        ]
    return [CustomerCall.tenant_id == t, Contact.tenant_id == t, seen_contact]


# ── Labels worked out per company ──
@dataclass
class Lookups:
    today: date
    timezone: str
    fy_start: str
    names: dict[int, str]
    stages: dict[str, str]
    stage_order: list[str]
    workspaces: dict[str, str]
    viewer: Viewer
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def fy_month(self) -> int:
        return rp._fy_month(self.fy_start)

    def options(self, f: FieldDef) -> dict[str, str] | None:
        if isinstance(f.options, dict):
            return f.options
        return {
            "stage": self.stages,
            "lead_stage": LEAD_STAGES,
            "source": dict(_SOURCE_LABELS),
            "workspace": self.workspaces,
            "lost": dict(engine.LOST_LABELS),
        }.get(f.options or "")


async def lookups(db: AsyncSession, viewer: Viewer) -> Lookups:
    clock = await company_calendar(db, viewer.tenant_id)
    st = await engine.stages(db, viewer.tenant_id)
    query = select(CrmWorkspace.id, CrmWorkspace.name).where(
        CrmWorkspace.tenant_id == viewer.tenant_id
    )
    if viewer.scope.crm_ids is not None:
        query = query.where(CrmWorkspace.id.in_(viewer.scope.crm_ids))
    spaces = {str(i): str(n) for i, n in (await db.execute(query.order_by(CrmWorkspace.id))).all()}
    return Lookups(
        today=cal.today_in(clock.timezone),
        timezone=clock.timezone,
        fy_start=clock.fiscal_year_start,
        names=await engine.names(db),
        stages=dict(st.labels),
        stage_order=list(st.order[None]),
        workspaces=spaces,
        viewer=viewer,
    )


# ── Periods ──
def period_for(
    preset: str,
    today: date,
    fy_start: str = "04-01",
    start: date | None = None,
    end: date | None = None,
) -> AskedPeriod | None:
    """The days a preset covers, in the company's calendar; None for all time."""
    if preset == "all":
        return None
    if preset == "custom":
        if start is None or end is None:
            raise ApiError("invalid_report", "Choose both dates for the period.", 422)
        if start > end:
            raise ApiError("invalid_report", "The period ends before it starts.", 422)
        return AskedPeriod("custom", f"{rp.day_label(start)} to {rp.day_label(end)}", start, end)
    if preset in ("last_30_days", "last_90_days"):
        days = 30 if preset == "last_30_days" else 90
        return AskedPeriod("custom", f"the last {days} days", today - timedelta(days - 1), today)
    return rp.named(preset, today, fy_start)  # type: ignore[arg-type]


def _within(f: FieldDef, p: AskedPeriod, lk: Lookups) -> list[Any]:
    if f.type == "date":
        return [f.expr >= p.start, f.expr <= p.end]
    tz = cal.tz_for(lk.timezone)
    start = datetime.combine(p.start, datetime.min.time(), tz)
    end = datetime.combine(p.end + timedelta(days=1), datetime.min.time(), tz)
    return [f.expr >= start, f.expr < end]


# ── Checking a spec against the whitelist ──
def _field(viewer: Viewer, source: str, key: str, use: str) -> FieldDef:
    f = FIELDS[source].get(key)
    if f is None:
        raise ApiError("invalid_report", f"{SOURCE_LABELS[source]} have no field “{key}”.", 422)
    if not can_see_field(viewer, source, key):
        raise ApiError(
            "field_hidden", f"Your role cannot {use} by “{f.label}” in this report.", 403
        )
    return f


def _split(key: str) -> tuple[str, str | None]:
    name, _, bucket = key.partition(":")
    return name, bucket or None


def _bucket(f: FieldDef, bucket: str, lk: Lookups) -> Any:
    """A date field cut to the day, week, month, quarter or financial year it falls in. Quarters
    and years start in the company's first financial month (April in India)."""
    local = func.timezone(lk.timezone, f.expr) if f.type == "datetime" else f.expr
    if bucket in ("day", "week", "month"):
        return cast(func.date_trunc(bucket, local), Date)
    unit = "quarter" if bucket == "quarter" else "year"
    shift = func.make_interval(0, lk.fy_month - 1)
    return cast(func.date_trunc(unit, local - shift) + shift, Date)


def _bucket_label(d: date | None, bucket: str, lk: Lookups) -> str:
    if d is None:
        return "No date"
    if bucket == "day":
        return rp.day_label(d)
    if bucket == "week":
        return f"Week of {d.day} {rp.MONTHS[d.month - 1]} {d.year}"
    if bucket == "month":
        return f"{rp.MONTHS[d.month - 1]} {d.year}"
    fy = cal.fy_start_date(d, lk.fy_month)
    fy_label = f"FY {fy.year}-{str(fy.year + 1)[2:]}"
    if bucket == "fy":
        return fy_label
    return f"Q{cal.quarter_of(d, lk.fy_month)} {fy_label}"


def _number(raw: Any, label: str) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (ArithmeticError, ValueError) as error:
        raise ApiError("invalid_report", f"“{label}” needs a number.", 422) from error
    if not value.is_finite() or abs(value) > Decimal("1e15"):
        raise ApiError("invalid_report", f"“{label}” needs a number.", 422)
    return value


def _day(raw: Any, label: str) -> date:
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError as error:
        raise ApiError("invalid_report", f"“{label}” needs a date.", 422) from error


def _values(raw: Any, label: str) -> list[str]:
    items = raw if isinstance(raw, list) else [raw]
    out = [str(v)[:200] for v in items if v not in (None, "")]
    if not out or len(out) > 50:
        raise ApiError("invalid_report", f"Pick between 1 and 50 values for “{label}”.", 422)
    return out


def _condition(f: FieldDef, flt: FilterIn, lk: Lookups) -> Any:
    """One filter as SQL: the operator must suit the field, and the value is bound, never text."""
    if flt.op not in OPS_BY_TYPE[f.type]:
        raise ApiError(
            "invalid_report", f"“{f.label}” cannot be filtered with “{OP_LABELS[flt.op]}”.", 422
        )
    col, v = f.expr, flt.value
    if flt.op == "empty":
        return or_(col.is_(None), col == "") if f.type == "text" else col.is_(None)
    if flt.op == "not_empty":
        return and_(col.is_not(None), col != "") if f.type == "text" else col.is_not(None)
    if f.type == "bool":
        return col.is_(True) if v in (True, "true", "yes", 1) else not_(col.is_(True))
    if f.type == "text":
        text = str(v or "")[:200]
        if not text:
            raise ApiError("invalid_report", f"Type something for “{f.label}”.", 422)
        if flt.op in ("contains", "not_contains"):
            like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            hit = col.ilike(like, escape="\\")
            return hit if flt.op == "contains" else or_(col.is_(None), not_(hit))
        same = func.lower(col) == text.lower()
        return same if flt.op == "is" else or_(col.is_(None), not_(same))
    if f.type in ("enum", "person"):
        values = _values(v, f.label)
        if f.type == "person":
            ids: list[int] = []
            for item in values:
                if item == "me":
                    ids.append(lk.viewer.user_id)
                elif item.isdigit():
                    ids.append(int(item))
                else:
                    raise ApiError("invalid_report", f"Pick people for “{f.label}”.", 422)
            hit = col.in_(ids)
        elif f.options == "workspace":
            hit = col.in_([int(x) for x in values if x.isdigit()])
        else:
            hit = col.in_(values)
        return hit if flt.op == "is" else or_(col.is_(None), not_(hit))
    if f.type in ("number", "money"):
        if flt.op == "between":
            pair = v if isinstance(v, list) and len(v) == 2 else None
            if pair is None:
                raise ApiError("invalid_report", f"Give two numbers for “{f.label}”.", 422)
            low, high = _number(pair[0], f.label), _number(pair[1], f.label)
            return and_(col >= min(low, high), col <= max(low, high))
        n = _number(v, f.label)
        return {
            "is": col == n,
            "is_not": or_(col.is_(None), col != n),
            "gt": col > n,
            "gte": col >= n,
            "lt": col < n,
            "lte": col <= n,
        }[flt.op]
    # Dates
    if flt.op == "in_period":
        raw = v if isinstance(v, dict) else {"preset": v}
        p = (
            period_for(
                str(raw.get("preset") or ""),
                lk.today,
                lk.fy_start,
                _day(raw["start"], f.label) if raw.get("start") else None,
                _day(raw["end"], f.label) if raw.get("end") else None,
            )
            if str(raw.get("preset") or "") in PRESET_LABELS
            else None
        )
        if p is None:
            raise ApiError("invalid_report", f"Pick a period for “{f.label}”.", 422)
        return and_(*_within(f, p, lk))
    if flt.op == "between":
        pair = v if isinstance(v, list) and len(v) == 2 else None
        if pair is None:
            raise ApiError("invalid_report", f"Give two dates for “{f.label}”.", 422)
        a, b = sorted((_day(pair[0], f.label), _day(pair[1], f.label)))
        return and_(*_within(f, AskedPeriod("custom", "", a, b), lk))
    d = _day(v, f.label)
    day = AskedPeriod("custom", "", d, d)
    lower, upper = _within(f, day, lk)
    if flt.op == "is":
        return and_(lower, upper)
    if flt.op == "before":
        return not_(lower)
    return not_(upper)  # after


def _agg(fn: str, f: FieldDef | None, source: str) -> Any:
    if fn == "count":
        return func.count(func.distinct(_id(source)))
    assert f is not None
    aggregates: dict[str, Callable[[Any], ColumnElement[Any]]] = {
        "sum": func.sum,
        "avg": func.avg,
        "min": func.min,
        "max": func.max,
    }
    return aggregates[fn](f.expr)


def summary_key(s: SummaryIn) -> str:
    return "count" if s.fn == "count" else f"{s.fn}_{s.field}"


def _summary_label(s: SummaryIn, f: FieldDef | None) -> str:
    if s.fn == "count":
        return "Count"
    word = {"sum": "Total", "avg": "Average", "min": "Lowest", "max": "Highest"}[s.fn]
    return f"{word} {f.label.lower() if f else ''}".strip()


def _out_value(value: Any, f: FieldDef | None, lk: Lookups, *, money: bool = False) -> Any:
    """A figure or label as a report row holds it."""
    if value is None:
        return None
    if f is None or f.type in ("number", "money") or money:
        if isinstance(value, int):
            return value
        return rp.num(Decimal(str(value)))
    if f.type == "person":
        return lk.names.get(int(value), "A former member")
    if f.type == "enum":
        options = lk.options(f) or {}
        return options.get(str(value), str(value).replace("_", " ").capitalize())
    if f.type == "bool":
        return "Yes" if value else "No"
    if f.type == "datetime" and isinstance(value, datetime):
        return value.astimezone(cal.tz_for(lk.timezone)).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _column_type(f: FieldDef | None, fn: str | None = None) -> Any:
    if fn == "count" or f is None:
        return "number"
    if f.type == "money":
        return "money"
    if f.type == "number":
        return "number"
    if f.type in ("date", "datetime") and fn in (None, "min", "max"):
        return "date"
    return "text"


def _empty_label(f: FieldDef) -> str:
    return {"person": "Nobody", "date": "No date", "datetime": "No date"}.get(f.type, "None")


# ── Running a report ──
@dataclass
class Plan:
    """A checked spec: every key resolved to a whitelisted field the viewer may see."""

    spec: Spec
    columns: list[FieldDef]
    dropped: list[str]
    groups: list[tuple[str, FieldDef, str | None]]
    summaries: list[tuple[SummaryIn, FieldDef | None]]
    where: list[Any]
    period: AskedPeriod | None
    date_field: FieldDef


def plan(viewer: Viewer, spec: Spec, lk: Lookups) -> Plan:
    source = spec.source
    columns: list[FieldDef] = []
    dropped: list[str] = []
    for key in spec.columns or DEFAULT_COLUMNS[source]:
        f = FIELDS[source].get(key)
        if f is None:
            raise ApiError("invalid_report", f"{SOURCE_LABELS[source]} have no field “{key}”.", 422)
        if can_see_field(viewer, source, key):
            if f not in columns:
                columns.append(f)
        else:
            dropped.append(f.label)
    where = list(visible_where(viewer, source))
    date_key = spec.dateRange.field or DEFAULT_DATE[source]
    date_field = _field(viewer, source, date_key, "filter")
    if date_field.type not in ("date", "datetime"):
        raise ApiError("invalid_report", f"“{date_field.label}” is not a date.", 422)
    period = period_for(
        spec.dateRange.preset, lk.today, lk.fy_start, spec.dateRange.start, spec.dateRange.end
    )
    if period is not None:
        where += _within(date_field, period, lk)
    for flt in spec.filters:
        where.append(_condition(_field(viewer, source, flt.field, "filter"), flt, lk))
    groups: list[tuple[str, FieldDef, str | None]] = []
    for key in spec.groupBy:
        name, bucket = _split(key)
        f = _field(viewer, source, name, "group")
        if not f.group and f.type not in ("date", "datetime"):
            raise ApiError("invalid_report", f"Reports cannot be grouped by “{f.label}”.", 422)
        if f.type in ("date", "datetime"):
            bucket = bucket or "month"
            if bucket not in BUCKET_LABELS:
                raise ApiError(
                    "invalid_report",
                    "Group dates by day, week, month, quarter or financial year.",
                    422,
                )
        elif bucket:
            raise ApiError("invalid_report", f"“{f.label}” is not a date.", 422)
        if any(g[0] == key for g in groups):
            raise ApiError("invalid_report", "Group by two different fields.", 422)
        groups.append((f"{name}:{bucket}" if bucket else name, f, bucket))
    summaries: list[tuple[SummaryIn, FieldDef | None]] = []
    for s in spec.summaries or ([SummaryIn(fn="count")] if groups else []):
        f = None
        if s.fn != "count":
            if not s.field:
                raise ApiError("invalid_report", "Choose a field to add up.", 422)
            f = _field(viewer, source, s.field, "add up")
            if f.type not in ("number", "money"):
                raise ApiError("invalid_report", f"“{f.label}” is not a figure to add up.", 422)
        if any(summary_key(x[0]) == summary_key(s) for x in summaries):
            continue
        summaries.append((s, f))
    if spec.sort is not None:
        name, _ = _split(spec.sort.key)
        known = {g[0] for g in groups} | {summary_key(s) for s, _ in summaries}
        if spec.sort.key not in known:
            _field(viewer, source, name, "sort")
    chart = spec.chart
    if chart in ("bar", "line", "pie") and not groups:
        raise ApiError("invalid_report", "Group the report by a field to draw a chart.", 422)
    if chart == "pie" and len(groups) != 1:
        raise ApiError("invalid_report", "A pie shows one grouping only.", 422)
    if chart == "funnel" and not (
        len(groups) == 1 and groups[0][0] == "stage" and source in ("deals", "leads")
    ):
        raise ApiError(
            "invalid_report", "A funnel shows deals or leads grouped by stage only.", 422
        )
    return Plan(spec, columns, dropped, groups, summaries, where, period, date_field)


def _title(p: Plan) -> str:
    title = SOURCE_LABELS[p.spec.source]
    if p.groups:
        words = []
        for _, f, bucket in p.groups:
            words.append(f"{BUCKET_LABELS[bucket]} ({f.label.lower()})" if bucket else f.label)
        title += " by " + " and ".join(w.lower() for w in words)
    if p.period is not None:
        title += f", {p.period.label}"
    return title


async def run(db: AsyncSession, viewer: Viewer, spec: Spec, *, title: str | None = None) -> RunOut:
    """The report as this viewer may see it today."""
    lk = await lookups(db, viewer)
    p = plan(viewer, spec, lk)
    source = spec.source
    matched = int(
        await db.scalar(
            select(func.count(func.distinct(_id(source))))
            .select_from(_from(source))
            .where(*p.where)
        )
        or 0
    )
    if p.groups:
        rows, columns, totals, chart, truncated = await _grouped(db, p, lk)
    else:
        rows, columns, totals, chart, truncated = await _listed(db, p, lk)
    notes = []
    if truncated:
        limit = GROUP_LIMIT if p.groups else spec.limit
        notes.append(f"Showing the first {limit} rows of {matched if not p.groups else 'more'}.")
    if p.dropped:
        notes.append("Left out, as your role cannot see them: " + ", ".join(p.dropped) + ".")
    if viewer.scope.owners is not None:
        notes.append("Only records your role lets you see are counted.")
    if any(f.type == "money" for f in [*p.columns, *(f for _, f in p.summaries if f)]):
        notes.append("Amounts in rupees" + (", before GST." if source == "deals" else "."))
    report = Report(
        kind=f"builder_{source}",
        title=title or _title(p),
        period=p.period.out() if p.period else None,
        columns=columns,
        rows=rows,
        totals=totals,
        chart=chart,
        asOf=rp.now(),
        note=" ".join(notes) or None,
    )
    return RunOut(
        report=report,
        matched=matched,
        truncated=truncated,
        filters=filters_in_words(p, lk),
        hidden=list(p.dropped),
        timezone=lk.timezone,
    )


def _value_words(f: FieldDef, raw: Any, lk: Lookups) -> str:
    """One filter value as a person would say it."""
    if f.type == "person":
        return "me" if raw == "me" else lk.names.get(int(raw), "a former member")
    if f.type == "enum":
        return (lk.options(f) or {}).get(str(raw), str(raw).replace("_", " ").capitalize())
    if f.type in ("date", "datetime"):
        try:
            return rp.day_label(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            return str(raw)
    if f.type == "money":
        return f"Rs {raw}"
    return str(raw)


def filters_in_words(p: Plan, lk: Lookups) -> list[str]:
    """Each filter as a plain sentence: "Stage is Won or Lost", "Amount at least Rs 50000"."""
    out: list[str] = []
    for flt in p.spec.filters:
        f = FIELDS[p.spec.source][flt.field]
        op, v = OP_LABELS[flt.op], flt.value
        if flt.op in ("empty", "not_empty"):
            out.append(f"{f.label} {op}")
        elif f.type == "bool":
            yes = v in (True, "true", "yes", 1)
            out.append(f"{f.label} is {'yes' if yes else 'no'}")
        elif flt.op == "in_period":
            raw = v if isinstance(v, dict) else {"preset": v}
            label = PRESET_LABELS.get(str(raw.get("preset") or ""), "a period").lower()
            if raw.get("preset") == "custom":
                label = f"{_value_words(f, raw.get('start'), lk)} to"
                label += f" {_value_words(f, raw.get('end'), lk)}"
            out.append(f"{f.label} in {label}")
        elif flt.op == "between" and isinstance(v, list) and len(v) == 2:
            a, b = (_value_words(f, x, lk) for x in v)
            out.append(f"{f.label} between {a} and {b}")
        elif f.type in ("enum", "person"):
            values = v if isinstance(v, list) else [v]
            out.append(f"{f.label} {op} " + " or ".join(_value_words(f, x, lk) for x in values))
        else:
            out.append(f"{f.label} {op} {_value_words(f, v, lk)}")
    return out


async def _listed(db: AsyncSession, p: Plan, lk: Lookups) -> tuple[Any, ...]:
    source, spec = p.spec.source, p.spec
    prefix, href_col = _href_parts(source)
    exprs = [f.expr.label(f"c_{i}") for i, f in enumerate(p.columns)]
    query = select(_id(source).label("rid"), *exprs).select_from(_from(source)).where(*p.where)
    if href_col is not None:
        query = query.add_columns(href_col.label("rhref"))
    if spec.sort is not None:
        f = FIELDS[source][_split(spec.sort.key)[0]]
        order = _sort_expr(f)
        query = query.order_by(
            order.desc().nulls_last() if spec.sort.desc else order.asc().nulls_last(),
            _id(source).desc(),
        )
    else:
        query = query.order_by(p.date_field.expr.desc().nulls_last(), _id(source).desc())
    found = (await db.execute(query.limit(spec.limit + 1))).all()
    truncated = len(found) > spec.limit
    rows = []
    for record in found[: spec.limit]:
        row: dict[str, Any] = {"_key": str(record.rid)}
        if href_col is not None:
            row["_href"] = f"{prefix}{record.rhref}"
        else:
            row["_href"] = prefix
        for i, f in enumerate(p.columns):
            row[f.key] = _out_value(record[i + 1], f, lk)
        rows.append(row)
    columns = [ReportColumn(key=f.key, label=f.label, type=_column_type(f)) for f in p.columns]
    figures = [f for f in p.columns if f.type in ("money", "number")]
    totals = None
    if figures and rows:
        sums = (
            await db.execute(
                select(*[func.sum(f.expr) for f in figures])
                .select_from(_from(source))
                .where(*p.where)
            )
        ).one()
        totals = {f.key: _out_value(v, f, lk) for f, v in zip(figures, sums, strict=True)}
        first = p.columns[0]
        if first not in figures:
            totals[first.key] = "Total, all matching"
    return rows, columns, totals, None, truncated


def _sort_expr(f: FieldDef) -> Any:
    if f.type == "person":
        member = func.app_member_names().table_valued("id", "name").alias("sort_member")
        return select(member.c.name).where(member.c.id == f.expr).scalar_subquery()
    return f.expr


async def _grouped(db: AsyncSession, p: Plan, lk: Lookups) -> tuple[Any, ...]:
    source, spec = p.spec.source, p.spec
    gexprs = [
        (_bucket(f, bucket, lk) if bucket else f.expr).label(f"g_{i}")
        for i, (_, f, bucket) in enumerate(p.groups)
    ]
    aggs = [_agg(s.fn, f, source).label(f"s_{i}") for i, (s, f) in enumerate(p.summaries)]
    query = (
        select(*gexprs, *aggs)
        .select_from(_from(source))
        .where(*p.where)
        .group_by(*[g.element for g in gexprs])
        .limit(GROUP_LIMIT + 1)
    )
    found = (await db.execute(query)).all()
    truncated = len(found) > GROUP_LIMIT
    found = found[:GROUP_LIMIT]
    n = len(p.groups)
    skeys = [summary_key(s) for s, _ in p.summaries]

    def label(i: int, raw: Any) -> str:
        key, f, bucket = p.groups[i]
        if bucket:
            return _bucket_label(raw, bucket, lk)
        if raw is None or raw == "":
            return _empty_label(f)
        return str(_out_value(raw, f, lk))

    def figure(i: int, raw: Any) -> Any:
        s, f = p.summaries[i]
        if raw is None:
            return 0 if s.fn in ("count", "sum") else None
        if s.fn == "count":
            return int(raw)
        return _out_value(raw, f, lk, money=True)

    records = []
    for r in found:
        raw_groups = list(r[:n])
        records.append(
            {
                "raw": raw_groups,
                "labels": [label(i, g) for i, g in enumerate(raw_groups)],
                "figures": [figure(i, v) for i, v in enumerate(r[n:])],
            }
        )
    totals_raw = (
        await db.execute(
            select(*[a.element for a in aggs]).select_from(_from(source)).where(*p.where)
        )
    ).one()
    totals_figures = [figure(i, v) for i, v in enumerate(totals_raw)]
    _order(records, p, lk, skeys)

    gcols = [
        ReportColumn(
            key=f"g{i}",
            label=(f"{f.label} ({BUCKET_LABELS[bucket]})" if bucket else f.label),
        )
        for i, (_, f, bucket) in enumerate(p.groups)
    ]
    scols = [
        ReportColumn(key=skeys[i], label=_summary_label(s, f), type=_column_type(f, s.fn))
        for i, (s, f) in enumerate(p.summaries)
    ]
    if spec.chart in ("bar", "line") and n == 2:
        return _pivot(records, p, gcols, scols, totals_figures, truncated)
    rows = []
    for rec in records:
        row: dict[str, Any] = {"_key": "|".join(str(x) for x in rec["raw"])}
        for i, text in enumerate(rec["labels"]):
            row[f"g{i}"] = text
        for i, k in enumerate(skeys):
            row[k] = rec["figures"][i]
        rows.append(row)
    columns = [*gcols, *scols]
    totals: dict[str, Any] = {"g0": "Total"}
    for i, k in enumerate(skeys):
        totals[k] = totals_figures[i]
    chart = None
    if spec.chart == "funnel":
        _funnel(rows, skeys[0])
        columns.append(ReportColumn(key="reached", label="At this stage or later", type="number"))
        chart = ReportChart(type="funnel", x="g0", y=skeys[0])
    elif spec.chart in ("bar", "line", "pie"):
        chart = ReportChart(
            type=spec.chart,
            x="g0",
            y=skeys[0],
            series=skeys if spec.chart == "bar" and len(skeys) > 1 else None,
        )
    return rows, columns, totals if rows else None, chart, truncated


def _order(records: list[dict[str, Any]], p: Plan, lk: Lookups, skeys: list[str]) -> None:
    """Rows in the order asked; otherwise dates oldest first, stages in pipeline order, and
    anything else by the first figure, largest first."""
    spec = p.spec
    first_key, first_field, first_bucket = p.groups[0]

    def natural(rec: dict[str, Any]) -> tuple[Any, ...]:
        out: list[Any] = []
        for i, (_, f, bucket) in enumerate(p.groups):
            raw = rec["raw"][i]
            if bucket or f.type in ("date", "datetime"):
                out.append((raw is None, raw or date.min))
            elif f.options in ("stage", "lead_stage"):
                order = lk.stage_order if f.options == "stage" else list(LEAD_STAGES)
                out.append((order.index(raw) if raw in order else 99, str(raw)))
            else:
                out.append((0, rec["labels"][i].casefold()))
        return tuple(out)

    if spec.sort is not None:
        key = spec.sort.key
        if key in skeys:
            i = skeys.index(key)
            records.sort(key=natural)
            filled = [r for r in records if r["figures"][i] is not None]
            empty = [r for r in records if r["figures"][i] is None]
            filled.sort(key=lambda r: r["figures"][i], reverse=spec.sort.desc)
            records[:] = filled + empty
            return
        names = [g[0] for g in p.groups]
        if key in names:
            i = names.index(key)
            records.sort(key=lambda r: natural(r)[i], reverse=spec.sort.desc)
            return
    if (
        first_bucket
        or first_field.type in ("date", "datetime")
        or first_field.options
        in (
            "stage",
            "lead_stage",
        )
        or spec.chart == "funnel"
    ):
        records.sort(key=natural)
        return
    if skeys:
        records.sort(key=natural)
        records.sort(key=lambda r: -(r["figures"][0] or 0))


def _funnel(rows: list[dict[str, Any]], measure: str) -> None:
    """Each stage's figure, and the figure at it or any later stage (lost is apart)."""
    running = 0
    for row in reversed(rows):
        value = row.get(measure) or 0
        if str(row["_key"]) == "lost":
            row["reached"] = value
            continue
        running += value
        row["reached"] = running
    lost = [r for r in rows if str(r["_key"]) == "lost"]
    rows[:] = [r for r in rows if str(r["_key"]) != "lost"] + lost


def _pivot(
    records: list[dict[str, Any]],
    p: Plan,
    gcols: list[ReportColumn],
    scols: list[ReportColumn],
    totals_figures: list[Any],
    truncated: bool,
) -> tuple[Any, ...]:
    """Two groupings drawn as a chart: a row per first value, a column per second value (the
    largest few, the rest as Other), each holding the first figure."""
    measure = scols[0]
    weight: dict[str, float] = {}
    for rec in records:
        weight[rec["labels"][1]] = weight.get(rec["labels"][1], 0) + float(rec["figures"][0] or 0)
    keep = sorted(weight, key=lambda k: -weight[k])[:PIVOT_SERIES]
    rest = len(weight) > len(keep)
    series = [*keep, *(["Other"] if rest else [])]
    keys = {name: f"v{i}" for i, name in enumerate(series)}
    rows: dict[str, dict[str, Any]] = {}
    for rec in records:
        first = rec["labels"][0]
        row = rows.setdefault(first, {"_key": str(rec["raw"][0]), "g0": first})
        name = rec["labels"][1] if rec["labels"][1] in keep else "Other"
        k = keys[name]
        value = rec["figures"][0]
        if p.summaries[0][0].fn in ("count", "sum"):
            row[k] = (row.get(k) or 0) + (value or 0)
            row[k] = round(row[k], 2) if isinstance(row[k], float) else row[k]
        elif p.summaries[0][0].fn == "min":
            row[k] = value if row.get(k) is None else min(row[k], value)
        elif p.summaries[0][0].fn == "max":
            row[k] = value if row.get(k) is None else max(row[k], value)
        else:  # an average of a mix of values is not meaningful: keep only the kept series
            row[k] = value if name != "Other" else None
    out = list(rows.values())
    for row in out:
        for k in keys.values():
            row.setdefault(k, 0 if p.summaries[0][0].fn in ("count", "sum") else None)
    columns = [gcols[0]] + [
        ReportColumn(key=keys[name], label=name, type=measure.type) for name in series
    ]
    totals: dict[str, Any] | None = None
    if p.summaries[0][0].fn in ("count", "sum") and out:
        totals = {"g0": "Total"}
        for k in keys.values():
            total = sum((r.get(k) or 0) for r in out)
            totals[k] = round(total, 2) if isinstance(total, float) else total
    chart = ReportChart(
        type=p.spec.chart,
        x="g0",
        y=keys[series[0]] if series else "v0",
        series=list(keys.values()),
    )
    return out, columns, totals, chart, truncated


# ── The catalog the page builds from ──
class OptionOut(BaseModel):
    value: str
    label: str


class FieldOut(BaseModel):
    key: str
    label: str
    type: FieldType
    ops: list[str]
    groupable: bool
    summable: bool
    options: list[OptionOut] | None = None


class CatalogOut(BaseModel):
    sources: dict[str, str]
    fields: dict[str, list[FieldOut]]
    defaults: dict[str, list[str]]
    dateFields: dict[str, str]
    presets: dict[str, str]
    ops: dict[str, str]
    buckets: dict[str, str]
    fiscalYearStart: str
    # People whose records the viewer may filter by (themselves, or their team, or everyone).
    people: list[OptionOut]
    # Everyone in the company, to send a scheduled report to (each sees only their own slice).
    members: list[OptionOut]


async def catalog(db: AsyncSession, viewer: Viewer) -> CatalogOut:
    lk = await lookups(db, viewer)
    fields: dict[str, list[FieldOut]] = {}
    for source, defs in FIELDS.items():
        out = []
        for f in defs.values():
            if not can_see_field(viewer, source, f.key):
                continue
            options = lk.options(f) if f.type == "enum" else None
            out.append(
                FieldOut(
                    key=f.key,
                    label=f.label,
                    type=f.type,
                    ops=list(OPS_BY_TYPE[f.type]),
                    groupable=f.group or f.type in ("date", "datetime"),
                    summable=f.type in ("number", "money"),
                    options=[OptionOut(value=k, label=v) for k, v in options.items()]
                    if options
                    else None,
                )
            )
        fields[source] = out
    people = [
        OptionOut(value=str(i), label=n)
        for i, n in sorted(lk.names.items(), key=lambda x: x[1].casefold())
        if viewer.scope.owners is None or i in viewer.scope.owners
    ]
    return CatalogOut(
        sources=SOURCE_LABELS,
        fields=fields,
        defaults=DEFAULT_COLUMNS,
        dateFields=DEFAULT_DATE,
        presets=PRESET_LABELS,
        ops=OP_LABELS,
        buckets=BUCKET_LABELS,
        fiscalYearStart=lk.fy_start,
        people=people,
        members=[
            OptionOut(value=str(i), label=n)
            for i, n in sorted(lk.names.items(), key=lambda x: x[1].casefold())
        ],
    )


# ── Chat reports opened here ──


def spec_from_chat(kind: str, period: str | None) -> Spec | None:
    """The builder report for a Janus Intelligence chat report, where one says the same thing;
    None where the chat's report is worked out in a way the builder cannot repeat."""
    preset: Preset = "all"
    if period in PRESET_LABELS:
        preset = period  # type: ignore[assignment]
    when = DateRangeIn(preset=preset)
    count = SummaryIn(fn="count")
    specs: dict[str, Spec] = {
        "pipeline_by_stage": Spec(
            source="deals",
            groupBy=["stage"],
            summaries=[count, SummaryIn(fn="sum", field="amount")],
            filters=[FilterIn(field="stage", op="is_not", value=["won", "lost"])],
            chart="funnel",
        ),
        "sales_by_rep": Spec(
            source="deals",
            groupBy=["owner"],
            summaries=[SummaryIn(fn="sum", field="amount"), count],
            filters=[FilterIn(field="stage", op="is", value=["won"])],
            dateRange=DateRangeIn(field="won_at", preset=preset),
            chart="bar",
        ),
        "leads_by_source": Spec(
            source="leads", groupBy=["source"], summaries=[count], dateRange=when, chart="bar"
        ),
        "losses_by_reason": Spec(
            source="deals",
            groupBy=["lost_reason"],
            summaries=[count, SummaryIn(fn="sum", field="amount")],
            filters=[FilterIn(field="stage", op="is", value=["lost"])],
            dateRange=DateRangeIn(field="lost_at", preset=preset),
            chart="pie",
        ),
        "deals_list": Spec(source="deals", dateRange=when),
        "leads_list": Spec(source="leads", dateRange=when),
    }
    return specs.get(kind)
