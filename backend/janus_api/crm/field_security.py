"""Field-level security for CRM records: per role, per sensitive field, Edit, Read only or Hidden.

One place decides and enforces it, so no screen can forget:

- `policy_for` reads the asker's role's rules (crm_field_rules, migration 0380). No rule means
  Edit, so nothing changes until an admin chooses. The Owner always sees and edits everything.
- `FieldSecureRoute` is the route class of the CRM, quotes and CRM AI routers. Around every
  endpoint it rejects a body that changes a read-only or hidden field (403, `field_read_only`)
  and removes hidden fields from the response by its response model (`strip`), so lists, details,
  360 views, timelines, line items and quotes all follow the same catalogue below.
- While a request runs, the policy is also the context's (`current()`), which the code without a
  response model reads: exports drop hidden columns, the AI tools and record facts drop hidden
  keys (`redact_keys`) before a model sees them, chat answers lose hidden figures from their text
  and reports (`scrub_text`, `redact_report`), and list search does not match on a hidden field.
- Text follows one rule, per text and not per screen: for someone with Deal value, Phone, Email
  or GSTIN hidden, every stored string that can carry such a figure (task subjects and notes,
  names, requirements, timelines, AI and report text) has it read as hidden (`scrub_text`), the
  same on every response, list, 360 page, export, search (`text_like`), webhook and workflow value
  (`redact_all`). Nothing hidden: text reads as typed. Owner hidden: only the text a sequence step
  or a workflow wrote from {{owner.*}} (`task_text`, searched as `task_text_column`); names
  are never searched for. Text sent back as it was shown (`as_shown`) never replaces the stored
  text, and a changed text still carrying a hidden marker is refused (`keep_stored_text`); a new
  record made from shown text holds the stored names it came from, or is refused
  (`kept_in_new`, `refuse_new_markers`).
- Sales Analytics and the forecast lose their money figures with Deal value hidden (counts stay),
  and a sort by a hidden field falls back to the list's usual order (`safe_sort`). Claiming a lead
  needs an Owner field the asker may change (`refuse_claim`).
- Worker jobs (morning summary, Sales Morning Agent, scheduled reports, Portfolio digest) read
  each recipient's own access with `hidden_for` / `member_policy`.
"""

import copy
import functools
import inspect
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import NoneType, UnionType
from typing import TYPE_CHECKING, Annotated, Any, Literal, Union, get_args, get_origin

from fastapi import Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, serialize_response
from pydantic import BaseModel
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ColumnElement,
    DateTime,
    String,
    UniqueConstraint,
    and_,
    event,
    func,
    select,
)
from sqlalchemy import inspect as inspect_row
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, Mapper, Session, mapped_column
from starlette.concurrency import run_in_threadpool

from janus_api.auth.service import Actor
from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.org.models import Membership, Role

if TYPE_CHECKING:
    from janus_api.crm.models import Activity

Access = Literal["edit", "read", "hidden"]
ACCESS: tuple[str, ...] = ("edit", "read", "hidden")


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    description: str
    records: tuple[str, ...]


# The catalogue an admin chooses from. Keys are stored in crm_field_rules; never rename one.
FIELDS: tuple[FieldDef, ...] = (
    FieldDef(
        "amount",
        "Deal value",
        "A deal's value, its line-item prices, quote totals and money figures in CRM answers.",
        ("deals", "quotes", "customers"),
    ),
    FieldDef(
        "discount", "Discount", "Discounts on deal line items and quotes.", ("deals", "quotes")
    ),
    FieldDef(
        "phone",
        "Phone number",
        "The customer's mobile or phone.",
        ("leads", "deals", "customers", "contacts", "quotes"),
    ),
    FieldDef(
        "email",
        "Email address",
        "The customer's email.",
        ("leads", "customers", "contacts", "quotes"),
    ),
    FieldDef("gstin", "GSTIN", "The customer's GST number.", ("customers", "quotes")),
    FieldDef(
        "address",
        "Address",
        "Billing and shipping address and place of supply.",
        ("customers", "quotes"),
    ),
    FieldDef(
        "custom_fields",
        "Custom fields",
        "Every custom field your company added to leads, deals and customers.",
        ("leads", "deals", "customers"),
    ),
    FieldDef("score", "Lead score", "The lead's score, grade and why.", ("leads",)),
    FieldDef(
        "owner",
        "Owner",
        "Who a lead, deal or customer belongs to, and handing it to someone else.",
        ("leads", "deals", "customers", "quotes"),
    ),
)
FIELD_KEYS = frozenset(f.key for f in FIELDS)
LABELS = {f.key: f.label for f in FIELDS}


class FieldRule(Base):
    """One role's access to one field in one company. Only Read only and Hidden are stored."""

    __tablename__ = "crm_field_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "role_id", "field", name="uq_crm_field_rule"),
        CheckConstraint("access IN ('read', 'hidden')", name="ck_crm_field_rule_access"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role_id: Mapped[int] = mapped_column(BigInteger)
    field: Mapped[str] = mapped_column(String(40))
    access: Mapped[str] = mapped_column(String(10))
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ── The policy ──
@dataclass(frozen=True)
class FieldPolicy:
    """What one person may do with each field. Fields not named are Edit."""

    rules: dict[str, str] = field(default_factory=dict)

    @property
    def open(self) -> bool:
        return not self.rules

    @property
    def hidden(self) -> frozenset[str]:
        return frozenset(k for k, v in self.rules.items() if v == "hidden")

    @property
    def locked(self) -> frozenset[str]:
        """Fields this person may not change: read-only and hidden ones."""
        return frozenset(self.rules)

    def access(self, key: str) -> str:
        return self.rules.get(key, "edit")

    def as_map(self) -> dict[str, str]:
        return {f.key: self.access(f.key) for f in FIELDS}


OPEN = FieldPolicy()
# Someone with no active membership here (disabled, removed, or not known): every field their role
# could hide is hidden, so a gap in who they are never shows more.
CLOSED = FieldPolicy(dict.fromkeys(FIELD_KEYS, "hidden"))
_current: ContextVar[FieldPolicy] = ContextVar("crm_field_policy", default=OPEN)


def current() -> FieldPolicy:
    """The policy of the request being served (open outside one, e.g. in the worker)."""
    return _current.get()


@contextmanager
def use(policy: FieldPolicy) -> Iterator[None]:
    token = _current.set(policy)
    try:
        yield
    finally:
        _current.reset(token)


def searchable(key: str) -> bool:
    """Whether list search may match on this field: never on one hidden from the asker."""
    return key not in current().hidden


async def rules_of(db: AsyncSession, tenant_id: int, role_id: int) -> dict[str, str]:
    rows = await db.execute(
        select(FieldRule.field, FieldRule.access).where(
            FieldRule.tenant_id == tenant_id, FieldRule.role_id == role_id
        )
    )
    return {k: v for k, v in rows.all() if k in FIELD_KEYS and v in ("read", "hidden")}


async def policy_for(db: AsyncSession, actor: Actor) -> FieldPolicy:
    """The asker's field access from their role. The Owner always has everything."""
    if actor.role == "owner":
        return OPEN
    tenant_id = actor.session.tenant_id
    role_id = await db.scalar(
        select(Membership.role_id).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == actor.user.id,
            Membership.status == "active",
        )
    )
    if role_id is None:
        return CLOSED
    rules = await rules_of(db, tenant_id, int(role_id))
    return FieldPolicy(rules) if rules else OPEN


async def hidden_for(db: AsyncSession, tenant_id: int, user_id: int) -> frozenset[str]:
    """Fields hidden from this person by their role, outside a request (report builder, worker).
    The Owner has everything; someone not an active member here, nothing."""
    return (await member_policy(db, tenant_id, user_id)).hidden


async def member_policy(db: AsyncSession, tenant_id: int, user_id: int) -> FieldPolicy:
    """This person's field access from their role in this company, without a signed-in Actor.
    The Owner has everything; someone not an active member here may see no hideable field."""
    return await active_policy(db, tenant_id, user_id) or CLOSED


async def active_policy(db: AsyncSession, tenant_id: int, user_id: int) -> FieldPolicy | None:
    """This person's field access here, or None when they are not an active member (disabled or
    removed): for work done on their behalf that should then stop, not only lose fields."""
    row = (
        await db.execute(
            select(Membership.role_id, Role.name)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.user_id == user_id,
                Membership.status == "active",
            )
        )
    ).first()
    if row is None:
        return None
    if row.name == "owner":
        return OPEN
    rules = await rules_of(db, tenant_id, int(row.role_id))
    return FieldPolicy(rules) if rules else OPEN


# ── Removing hidden fields from typed responses ──
_DROP = object()


Rule = str | frozenset[str]
# A discount or list price in rupees goes with the deal value as well as with the discount: with
# the discount % beside it, it gives the price away.
RUPEES = frozenset({"amount", "discount"})


def _registry() -> dict[type, dict[str, Rule]]:
    """Response models and which of their attributes belong to which field (or fields: hidden
    when any of them is)."""
    from janus_api.crm import analytics_router as ar
    from janus_api.crm import price_book_schemas as ps
    from janus_api.crm import quote_schemas as qs
    from janus_api.crm import schemas as s
    from janus_api.crm import sequences_schemas as ss

    owner: dict[str, Rule] = {"ownerId": "owner", "ownerName": "owner"}

    def money(*names: str) -> dict[str, Rule]:
        return dict.fromkeys(names, "amount")

    return {
        # Sales Analytics and the forecast: every money figure goes, counts stay. A share of a
        # target goes with the target, so the won value cannot be worked back from it.
        ar.PeriodFigures: money("wonValue", "avgDeal"),
        ar.NowFigures: money("openValue", "weightedValue"),
        ar.StageOut: money("value", "weighted"),
        ar.SourceOut: money("wonValue", "avgWon", "revenue"),
        ar.RepOut: money("wonValue", "openValue", "target", "attainmentPct"),
        ar.LossOut: money("value"),
        ar.TargetOut: money(
            "won",
            "target",
            "pctOfTarget",
            "onTrack",
            "onTrackPct",
            "neededPerDay",
            "closingValue",
            "closingWeighted",
        ),
        ar.DrillRowOut: money("amount"),
        s.StageBreakdownItem: money("value", "weightedValue"),
        s.ForecastBucket: money("value"),
        s.ForecastOut: money(
            "targetAmount", "weightedPipeline", "wonToDate", "gap", "commit", "bestCase"
        ),
        s.RepAttainmentOut: money("targetAmount", "wonAmount", "attainmentPct", "weightedPipeline"),
        s.LeadOut: {
            "phone": "phone",
            "email": "email",
            "score": "score",
            "grade": "score",
            **owner,
        },
        s.DealOut: {"amount": "amount", "phone": "phone", **owner},
        s.ContactOut: {
            "phone": "phone",
            "email": "email",
            "gstin": "gstin",
            "placeOfSupply": "address",
        },
        s.CustomerListRow: {"phone": "phone", "email": "email", "dealValue": "amount", **owner},
        s.ContactLeadSummary: {"dealAmount": "amount"},
        s.ContactDetailOut: {"totalDealValue": "amount", "openDealValue": "amount"},
        s.CustomerSummaryOut: {"openDealValue": "amount", "unassignedDealValue": "amount"},
        s.DealStageTotal: {"amount": "amount", "unassignedAmount": "amount"},
        s.SplitOut: {"amount": "amount"},
        s.ForecastDeal: {"amount": "amount", "owner": "owner"},
        s.DealItemOut: {
            "unitPrice": "amount",
            "lineTotal": "amount",
            "listPrice": "amount",
            "discountPct": "discount",
            "bookDiscountPct": "discount",
            "needsApproval": "discount",
            "limitPct": "discount",
        },
        s.DealPriceOut: {
            "unitPrice": "amount",
            "listPrice": "amount",
            "catalogPrice": "amount",
            "limitPct": "discount",
        },
        ps.PriceOut: money("unitPrice", "listPrice", "catalogPrice"),
        s.LeadScoreOut: {
            "score": "score",
            "grade": "score",
            "factors": "score",
            "reasons": "score",
            "rulesScore": "score",
            "learnedScore": "score",
        },
        s.AccountRow: {"gstin": "gstin", "openValue": "amount", "wonValue": "amount", **owner},
        s.AccountOut: {"placeOfSupply": "address"},
        s.AccountContact: {"phone": "phone", "email": "email"},
        # Whose task it is: a sequence step's task is the lead owner's, made and done by them.
        s.ActivityOut: {
            "contactPhone": "phone",
            **owner,
            "assignedTo": "owner",
            "assigneeName": "owner",
            "createdBy": "owner",
            "completedBy": "owner",
        },
        s.ActivityHistoryEntry: {"userName": "owner"},
        qs.PartyOut: {
            "phone": "phone",
            "email": "email",
            "gstin": "gstin",
            "address": "address",
            "city": "address",
            "state": "address",
            "stateCode": "address",
            "pin": "address",
        },
        qs.QuoteOut: {
            "gross": "amount",
            "taxable": "amount",
            "cgst": "amount",
            "sgst": "amount",
            "igst": "amount",
            "total": "amount",
            "taxSummary": "amount",
            "quoteDiscount": RUPEES,
            "discount": RUPEES,
            "maxDiscountPct": "discount",
            "blendedDiscountPct": "discount",
            "posStateCode": "address",
            "posLabel": "address",
            **owner,
        },
        qs.QuoteLineOut: {
            "unitPrice": "amount",
            "gross": "amount",
            "taxable": "amount",
            "cgst": "amount",
            "sgst": "amount",
            "igst": "amount",
            "lineTotal": "amount",
            "listPrice": "amount",
            "discountKind": "discount",
            # Rupees when the line's discount is an amount.
            "discountValue": RUPEES,
            "discount": RUPEES,
        },
        qs.QuoteVersionOut: {"total": "amount"},
        ss.QueueItem: {"phone": "phone", "assignedTo": "owner", "assignedName": "owner"},
        ss.EnrollmentOut: owner,
        qs.QuoteSummary: {"openValue": "amount", "acceptedThisMonthValue": "amount"},
    }


def _whole() -> dict[type, str]:
    """Models that are one field as a whole: dropped from a list when it is hidden."""
    from janus_api.crm import schemas as s

    return {s.CustomFieldValueOut: "custom_fields"}


# Timeline entries that are about a hidden field are left out entirely.
EVENT_ACTIONS = {
    "deal.amount_changed": "amount",
    "deal.splits_changed": "amount",
    "deal.owner_changed": "owner",
    "lead.assigned": "owner",
    "lead.claimed": "owner",
    "contact.assigned": "owner",
}


@functools.cache
def _tables() -> tuple[dict[type, dict[str, Rule]], dict[type, str], type]:
    from janus_api.core.reports import Report

    return _registry(), _whole(), Report


def _rules_for(tp: type, registry: dict[type, dict[str, Rule]]) -> dict[str, frozenset[str]]:
    merged: dict[str, frozenset[str]] = {}
    for klass in reversed(tp.__mro__):
        for name, rule in registry.get(klass, {}).items():
            merged[name] = frozenset({rule}) if isinstance(rule, str) else rule
    return merged


def strip(tp: Any, data: Any, hidden: frozenset[str]) -> Any:
    """`data` (JSON-ready, as `tp` serialises) without the hidden fields, and every text in it
    scrubbed (`scrub_text`)."""
    if not hidden or data is None:
        return data
    if isinstance(data, str):
        return scrub_text(data, hidden)
    registry, whole, report_type = _tables()
    origin = get_origin(tp)
    if origin is Annotated:
        return strip(get_args(tp)[0], data, hidden)
    if origin in (Union, UnionType):
        options = [a for a in get_args(tp) if a is not NoneType]
        for option in options:
            base = get_origin(option) or option
            if isinstance(data, dict) and isinstance(base, type) and issubclass(base, BaseModel):
                return strip(option, data, hidden)
            if isinstance(data, list) and base in (list, tuple, set):
                return strip(option, data, hidden)
            if isinstance(data, dict) and base is dict:
                return strip(option, data, hidden)
        return _scrub_all(data, hidden)
    if origin in (list, tuple, set, frozenset) and isinstance(data, list):
        args = [a for a in get_args(tp) if a is not Ellipsis]
        inner = args[0] if args else Any
        kept = [strip(inner, item, hidden) for item in data]
        return [item for item in kept if item is not _DROP]
    if (origin is dict or tp is dict) and isinstance(data, dict):
        return redact_all(data, hidden)
    if isinstance(tp, type) and issubclass(tp, BaseModel) and isinstance(data, dict):
        if whole.get(tp) in hidden:
            return _DROP
        if issubclass(tp, report_type):
            return _scrub_all(redact_report(data, hidden), hidden)
        action = data.get("action") or data.get("kind")
        if isinstance(action, str) and EVENT_ACTIONS.get(action) in hidden:
            return _DROP
        rules = _rules_for(tp, registry)
        for name, info in tp.model_fields.items():
            key = info.serialization_alias or info.alias or name
            if key not in data:
                continue
            if rules.get(name, frozenset()) & hidden:
                del data[key]
                continue
            value = strip(info.annotation, data[key], hidden)
            data[key] = None if value is _DROP else value
        return data
    return _scrub_all(data, hidden)


# ── Untyped data: AI tool results, record facts, timeline details, documents ──
_KEYS: dict[str, frozenset[str]] = {
    "amount": frozenset(
        {
            "amount",
            "amountinr",
            "dealvalue",
            "dealamount",
            "value",
            "wonvalue",
            "openvalue",
            "weighted",
            "weightedvalue",
            "weightedpipeline",
            "revenue",
            "total",
            "subtotal",
            "gross",
            "taxable",
            "cgst",
            "sgst",
            "igst",
            "linetotal",
            "unitprice",
            "price",
            "totaldealvalue",
            "opendealvalue",
            # A scheduled workflow's money figures, summed over deal values.
            "pipelinevalue",
            "closingthisweekvalue",
            "wonthismonthvalue",
            "wonamount",
            "amountwords",
            "totalinr",
            "amountfromquote",
            # Rupee discounts and list prices: with a discount % they give the price.
            "discount",
            "discountamount",
            "discountvalue",
            "quotediscount",
            "listprice",
            "catalogprice",
        }
    ),
    "discount": frozenset(
        {
            "discount",
            "discountpct",
            "discountvalue",
            "discountkind",
            "quotediscount",
            "maxdiscountpct",
            "discountamount",
        }
    ),
    "phone": frozenset({"phone", "phonee164", "mobile", "phonenumber"}),
    "email": frozenset({"email", "emailaddress"}),
    "gstin": frozenset({"gstin"}),
    "address": frozenset({"address", "city", "pin", "pincode", "placeofsupply"}),
    "score": frozenset(
        {
            "score",
            "grade",
            "leadscore",
            "rulesscore",
            "learnedscore",
            "currentscore",
            "currentgrade",
        }
    ),
    "owner": frozenset(
        {"owner", "ownerid", "ownername", "assignedto", "assigneename", "assignedname"}
    ),
    "custom_fields": frozenset({"customfields"}),
}
# Counts share a name with money in a few places ("total": 12 records); a whole number stays.
_COUNT_NAMES = frozenset({"total", "value"})


# A change is written as from_<key> and to_<key> (audit details, timelines): each carries the
# field its key does, whatever the record ("from_phone", "to_owner_id", "old_score").
_CHANGE = re.compile(r"^(?:from|to|old|new|previous|prev)(?=.)")


def _norm(key: str) -> str:
    return key.casefold().replace("_", "").replace("-", "")


def _carries(norm: str, names: frozenset[str] | set[str]) -> bool:
    return norm in names or _CHANGE.sub("", norm) in names


def fields_of(name: str) -> list[str]:
    """The catalogue fields a record key carries (`amount` for a deal's `amount`; a rupee
    `discount` carries both the discount and the deal value)."""
    norm = _norm(name)
    return [key for key, names in _KEYS.items() if _carries(norm, names)]


def redact_keys(data: Any, hidden: frozenset[str]) -> Any:
    """`data` (dicts and lists, any depth) without keys that carry a hidden field."""
    if not hidden:
        return data
    names: set[str] = set()
    for key in hidden:
        names |= _KEYS.get(key, frozenset())
    return _redact(data, frozenset(names))


def name_hidden(data: dict[str, Any]) -> dict[str, Any]:
    """`data` for the model, naming every field hidden from the asker's role. Taken out without a
    word, a hidden deal value read as an empty one."""
    hidden = [f for f in FIELDS if f.key in current().hidden]
    if hidden:
        data["hidden_from_this_role"] = sorted(
            f.key if f.key in f.label.casefold() else f"{f.key} ({f.label.casefold()})"
            for f in hidden
        )
    return data


def reach_of(email: str | None, phone: str | None) -> dict[str, Any]:
    """A customer's email and phone for the model, as the asker may see them, and what else of
    the record is hidden from them."""
    reach = {"email": email or None, "phone": phone or None}
    return name_hidden(redact_keys(reach, current().hidden))


def redact_all(data: Any, hidden: frozenset[str]) -> Any:
    """`data` sent out of Janus for someone (webhooks, a workflow's values): without the keys that
    carry a hidden field, and with hidden figures taken out of every text in it, as their own
    screens show task subjects and other text (`scrub_text`)."""
    if not hidden:
        return data
    return _scrub_all(redact_keys(data, hidden), hidden)


def _redact(data: Any, names: frozenset[str]) -> Any:
    if isinstance(data, dict):
        out: dict[Any, Any] = {}
        for k, v in data.items():
            n = _norm(str(k))
            if _carries(n, names) and not (
                n in _COUNT_NAMES and isinstance(v, int) and not isinstance(v, bool)
            ):
                continue
            out[k] = _redact(v, names)
        return out
    if isinstance(data, (list, tuple)):
        return [_redact(v, names) for v in data]
    return data


# Figures that stand for a field in typed text (`scrub_text`).
# "rs" and "RS" before a number are money only when it is written as an amount: "RS485" is a cable.
_AMOUNT = (
    r"(?:\d{1,3}(?:,\d{2,3})*,\d{3}(?!\d)|\d{5}|\d+(?:\.\d+)?\s?(?:[Ll]akhs?|[Cc]rores?|[Cc]r|L)\b)"
)
MONEY = re.compile(
    r"(?:₹\s?|\b[Ii][Nn][Rr]\s?|\bR[Ss]\.\s?|\bRs\s|\bRs(?=\d)|\brs\s?(?=\d{4})"
    rf"|\b[Rr][Ss]\s?(?={_AMOUNT}))"
    r"-?\d+(?:,\d+)*(?:\.\d+)?"
    r"(?:\s?(?:[Ll]akhs?|[Cc]rores?|[Cc]r|L|K|k)\b)?"
)
# Ten digits from 6-9, unsplit or split by a space or hyphen only where people split a phone
# (5-5, 4-3-3, 3-3-4, 2-3-5, 2-4-4); what follows may be another number ("9811177702 9811177703",
# "98111 77702 12 rolls"), not another digit.
_PHONE = re.compile(
    r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9](?:\d{9}|\d{4}[\s-]\d{5}|\d{3}[\s-]\d{3}[\s-]\d{3}"
    r"|\d{2}[\s-]\d{3}[\s-]\d{4}|\d[\s-]\d{3}[\s-]\d{5}|\d[\s-]\d{4}[\s-]\d{4})(?!\d)"
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
_LINK = r"(?:https?://|www\.)\S*"
_LINKS = re.compile(f"({_LINK})")


# What a hidden value reads as where text stands in for it (sequence previews, audit details).
HIDDEN_WORDS = {
    "amount": "₹ (hidden)",
    "phone": "(phone hidden)",
    "email": "(email hidden)",
    "gstin": "(GSTIN hidden)",
    "owner": "(owner hidden)",
}
# The figures of a field found in any text.
_IN_TEXT = {"amount": MONEY, "phone": _PHONE, "email": _EMAIL, "gstin": _GSTIN}
# Numbers: not looked for inside a link.
_NUMBERS = frozenset({"amount", "phone"})


def scrub_text(text: str, hidden: frozenset[str]) -> str:
    """Words with hidden figures taken out: "₹4,50,000" → "₹ (hidden)".

    An amount needs a currency mark before its number (₹, INR, "Rs.", "Rs", or "rs"/"RS" before
    a number written as an amount), so product codes like "RS-485", "RS485" or "rs 232 adaptor"
    stay; a comma after it is the sentence's.
    A phone is an Indian mobile number: ten digits from 6-9, after +91, 91 or 0 or not, written
    unsplit or split by a space or hyphen in the shapes people write phones in: 5-5 ("98111
    77702"), 4-3-3 ("9811 177 702"), 3-3-4 ("981 117 7702"), 2-3-5 ("98-111-77702") and 2-4-4
    ("98 1117 7702"). Any bare 10-digit number starting 6-9 reads as a phone, an order or PNR
    number too: text cannot tell them apart. The trade-off of the shapes: a list of sizes or
    counts ("dia 65 80 100 125 mm") reads as typed, and so does a phone split in other places
    ("98 11 17 77 02"), which no list of numbers can be told from. Numbers inside a link
    (http(s)://…, www.…) are left alone, so a meeting link keeps working."""
    if not hidden & _IN_TEXT.keys():
        return text
    # Odd parts are links: their numbers stay.
    parts = _LINKS.split(text)
    for key, found in _IN_TEXT.items():
        if key in hidden:
            parts = [
                part if i % 2 and key in _NUMBERS else found.sub(HIDDEN_WORDS[key], part)
                for i, part in enumerate(parts)
            ]
    return "".join(parts)


# Text written outside the CRM (Business, department and Portfolio answers, company knowledge)
# also holds the books' figures (sales, invoices, what customers owe), which Deal value does not
# hide. A rupee figure there is a deal's in a clause about deals ("open deals: 30 worth ₹18.2L",
# "2 won (₹1.2L)", "₹4L open"); a clause ends at a sentence, a line, ";" or " · ".
_CLAUSE = re.compile(r"((?<=[.!?])\s+(?=[^\d\s])|\n|;|\s·\s)")
_ABOUT_DEALS = re.compile(
    rf"\b(?:deals?|pipeline|won(?!['’])|wins?|weighted|forecast)\b|(?:{MONEY.pattern})\s*open\b",
    re.IGNORECASE,
)


def outside_crm(text: str, hidden: frozenset[str]) -> str:
    """Text written outside the CRM as this reader may see it: phones, emails and GSTINs read as
    hidden as everywhere (`scrub_text`), but with Deal value hidden only a deal's rupees do."""
    shown = scrub_text(text, hidden - {"amount"})
    if "amount" not in hidden:
        return shown
    parts = _CLAUSE.split(shown)
    return "".join(
        scrub_text(part, frozenset({"amount"}))
        if i % 2 == 0 and _ABOUT_DEALS.search(part)
        else part
        for i, part in enumerate(parts)
    )


def scrubbed_column(column: Any, hidden: frozenset[str]) -> Any:
    """`column` as `scrub_text` reads it, in Postgres (the same patterns; a word boundary is \\y,
    and a number in a link is skipped by a look-behind instead of splitting)."""
    for key, found in _IN_TEXT.items():
        if key in hidden:
            postgres = found.pattern.replace(r"\b", r"\y")
            if key in _NUMBERS:
                postgres = f"(?<!{_LINK})(?:{postgres})"
            column = func.regexp_replace(column, postgres, HIDDEN_WORDS[key], "g")
    return column


def text_like(column: Any, pattern: str) -> ColumnElement[bool]:
    """`column ILIKE pattern` on the text as the asker reads it (`scrub_text`), so a search never
    finds a figure hidden from them. The plain match comes first, so a trigram index still picks
    the rows and only those are scrubbed."""
    hidden = current().hidden & _IN_TEXT.keys()
    matched: ColumnElement[bool] = column.ilike(pattern)
    if hidden:
        matched = and_(matched, scrubbed_column(column, frozenset(hidden)).ilike(pattern))
    return matched


def as_shown(text: str, hidden: frozenset[str]) -> bool:
    """Whether `text` carries what a field hidden from this person reads as ("₹ (hidden)"): text
    they were shown, sent back. It must not replace the real text (`keep_stored_text`)."""
    return any(key in hidden and HIDDEN_WORDS[key] in text for key in HIDDEN_WORDS)


def task_text(a: "Activity", hidden: frozenset[str] | None = None) -> tuple[str, str]:
    """A task's subject and description as someone reads them (`hidden`; by default the asker's).
    With Owner hidden, as they were written with {{owner.*}} read as hidden (a sequence step's,
    `owner_hidden_text`): names are not looked for in the text, so a customer named like the
    owner keeps their name."""
    hidden = current().hidden if hidden is None else hidden
    masked = (a.owner_hidden_text or {}) if "owner" in hidden else {}
    return masked.get("subject", a.subject), masked.get("description", a.description)


def task_text_column(activity: Any, part: Literal["subject", "description"]) -> Any:
    """A task's subject or description column as the asker reads it (`task_text` in SQL), for
    searches: with Owner hidden, its Owner-hidden copy where it has one."""
    stored = getattr(activity, part)
    if "owner" not in current().hidden:
        return stored
    return func.coalesce(activity.owner_hidden_text[part].astext, stored)


# The asker's policy on their request's session, for `keep_stored_text` (set by `FieldSecureRoute`).
SESSION_POLICY = "crm_field_policy"
# The marker-carrying text the request was sent (`_plain`), for `refuse_new_markers`.
SESSION_TYPED = "crm_typed_markers"


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _typed_markers(sent: Iterable[Any], hidden: frozenset[str]) -> set[str]:
    """Every string in what was sent (bodies, form and query values) that carries what a hidden
    field reads as."""
    found: set[str] = set()
    stack = list(sent)
    while stack:
        value = stack.pop()
        if isinstance(value, BaseModel):
            stack.append(value.model_dump())
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            stack.extend(value)
        elif isinstance(value, str) and as_shown(value, hidden):
            found.add(_plain(value))
    return found


def secure(
    db: AsyncSession, policy: FieldPolicy, sent: Iterable[Any] = ()
) -> AbstractContextManager[None]:
    """`policy` applied to the code run in it as on a `FieldSecureRoute` request: what it reads
    (`current()`) and, until the session ends, the text it saves (`keep_stored_text`, and
    `refuse_new_markers` for the text `sent`: the request's input, the card approved)."""
    if not policy.open:
        db.info[SESSION_POLICY] = policy
        db.info.setdefault(SESSION_TYPED, set()).update(_typed_markers(sent, policy.hidden))
    return use(policy)


def keep_stored_text(target: Any, value: Any, oldvalue: Any, initiator: Any) -> Any:
    """A text column of a saved row set to text carrying what a hidden field reads as (`as_shown`),
    on any form or route: sent back exactly as its writer was shown it, it keeps what it had;
    changed, it is refused (422), since saving it would put the markers in place of the figures
    (`kept_text`). Decided as the value is set, so nothing later in the request (company links,
    history, audit, duplicate checks, webhooks) ever reads the markers. Text with no marker is the
    writer's own and is saved. A new row has no text of its own to keep (`refuse_new_markers`)."""
    if not isinstance(value, str):
        return value
    state = inspect_row(target)
    policy = state.session.info.get(SESSION_POLICY) if state.session is not None else None
    if policy is None or not policy.hidden or state.key is None:
        return value
    # Not loaded (`NO_VALUE`): nothing to compare with, so a marker is refused.
    kept = kept_text(
        initiator.key, value, oldvalue if isinstance(oldvalue, str) else None, policy.hidden
    )
    if as_shown(value, policy.hidden):
        # Sent back as shown: what it keeps was not typed, nor are copies of it.
        state.session.info.get(SESSION_TYPED, set()).discard(_plain(value))
    return kept


def _watch_text(mapper: Mapper[Any], cls: type) -> None:
    for attr in mapper.column_attrs:
        if isinstance(attr.columns[0].type, String):
            column = getattr(cls, attr.key)
            if not event.contains(column, "set", keep_stored_text):
                event.listen(column, "set", keep_stored_text, retval=True)


# Every text column, of the models mapped so far and of those mapped later.
event.listen(Mapper, "after_mapper_constructed", _watch_text)
for _mapper in Base.registry.mappers:
    _watch_text(_mapper, _mapper.class_)


def kept_text(
    name: str,
    sent: Any,
    stored: Any,
    hidden: frozenset[str],
    label: str | None = None,
    read: Callable[[str, frozenset[str]], str] = scrub_text,
) -> Any:
    """What a text (or list of texts) sent in place of `stored` saves as (`keep_stored_text`): the
    stored value when sent back exactly as its writer was shown it (`read`), as sent when it
    carries no hidden marker; changed with a marker, it is refused (`hidden_text_refused`)."""
    items = sent if isinstance(sent, list) else [sent]
    if not any(isinstance(i, str) and as_shown(i, hidden) for i in items):
        return sent
    shown = _scrub_all(stored, hidden, read)
    if isinstance(sent, str) and isinstance(shown, str):
        if sent.strip() == shown.strip():
            return stored
    elif sent == shown:
        return stored
    raise hidden_text_refused(name, label)


def kept_in_new(name: str, sent: str, sources: list[str | None], hidden: frozenset[str]) -> str:
    """Text of a new row made from text shown with hidden values ("Ravi (phone hidden)", a deal
    name or a task subject prefilled from the lead it is for): each of `sources` (the stored names
    of the records it is made for) found in it as shown is put back as stored, so the new row holds
    the real text. A marker left over is refused (`hidden_text_refused`)."""
    if not as_shown(sent, hidden):
        return sent
    for source in sorted({s for s in sources if s}, key=len, reverse=True):
        shown = scrub_text(source, hidden)
        if shown != source:
            sent = sent.replace(shown, source)
    if as_shown(sent, hidden):
        raise hidden_text_refused(name, new=True)
    return sent


@event.listens_for(Session, "before_flush")
def refuse_new_markers(session: Session, _context: Any, _instances: Any) -> None:
    """A new row saved in a field-secured request with text the asker sent carrying what a field
    hidden from them reads as is refused (422): it would save the markers, for everyone, in place
    of the real text. Text made from what they were shown is resolved first where it is made
    (`kept_in_new`); text the server copies from stored rows (a deal's history, a quote's title
    from its deal) is the rows' own and is saved as it is. Checked at flush, since a row's text is
    set before it joins the session."""
    policy = session.info.get(SESSION_POLICY)
    typed = session.info.get(SESSION_TYPED)
    if policy is None or not policy.hidden or not typed:
        return
    for row in session.new:
        state = inspect_row(row)
        for attr in state.mapper.column_attrs:
            value = state.dict.get(attr.key)
            if isinstance(value, str) and as_shown(value, policy.hidden):
                text = _plain(value)
                if any(t in text or text in t for t in typed):
                    raise hidden_text_refused(attr.key, new=True)


def kept_among(name: str, sent: str, stored: list[str], hidden: frozenset[str]) -> str:
    """`kept_text` for text saved as a new row in place of old ones (quote lines): compared with
    the old text it reads the same as, if any."""
    if not as_shown(sent, hidden):
        return sent
    shown = sent.strip()
    match = next((t for t in stored if scrub_text(t, hidden).strip() == shown), None)
    return str(kept_text(name, sent, match, hidden))


def hidden_text_refused(name: str, label: str | None = None, *, new: bool = False) -> ApiError:
    """A changed text that still carries a hidden field's marker (`keep_stored_text`), or the
    text of a `new` row that does (`refuse_new_markers`), named by its `label` or, without one,
    its key ("company_name" reads "Company name")."""
    what = (
        ". Type it without them."
        if new
        else ", so it can't be edited here. Ask someone who can see them."
    )
    return ApiError(
        "text_has_hidden_values",
        f"{label or name.replace('_', ' ').capitalize()}: this text contains hidden values{what}",
        422,
        detail={"field": name},
    )


def contact_label(name: str | None, phone: str | None, email: str | None, fallback: str) -> str:
    """A customer's name for a list, or their phone or email when they have none, unless that is
    hidden from the asker: then `fallback` ("Lead #12")."""
    hidden = current().hidden
    return (
        name
        or (phone if "phone" not in hidden else None)
        or (email if "email" not in hidden else None)
        or fallback
    )


def hide_details(action: str, details: dict[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """An audit event's details with the values of hidden fields read as "Hidden". A change of
    a hidden field (a deal's amount changed, a lead given to someone) hides its from and to
    values as well (the owner's names)."""
    if not hidden or not details:
        return details
    names: set[str] = set()
    for key in hidden:
        names |= _KEYS.get(key, frozenset())
    about_hidden = EVENT_ACTIONS.get(action) in hidden

    def hides(key: str, value: Any) -> bool:
        n = _norm(key)
        if about_hidden and (n in ("from", "to") or _CHANGE.match(n)):
            return True
        return _carries(n, names) and not (
            n in _COUNT_NAMES and isinstance(value, int) and not isinstance(value, bool)
        )

    return {k: "Hidden" if hides(k, v) else v for k, v in details.items()}


def _scrub_all(
    data: Any, hidden: frozenset[str], read: Callable[[str, frozenset[str]], str] = scrub_text
) -> Any:
    if isinstance(data, str):
        return read(data, hidden)
    if isinstance(data, dict):
        return {k: _scrub_all(v, hidden, read) for k, v in data.items()}
    if isinstance(data, list):
        return [_scrub_all(v, hidden, read) for v in data]
    return data


def redact_report(data: dict[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """A report (core/reports.Report, JSON-ready) without its money columns when Deal value is
    hidden; its chart goes too when it draws one of them."""
    if "amount" not in hidden:
        return data
    money = {c["key"] for c in data.get("columns") or [] if c.get("type") == "money"}
    if not money:
        return data

    def rows(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        return [{k: v for k, v in r.items() if k not in money} for r in items or []]

    data["columns"] = [c for c in data.get("columns") or [] if c.get("key") not in money]
    data["rows"] = rows(data.get("rows"))
    if data.get("totals"):
        data["totals"] = {k: v for k, v in data["totals"].items() if k not in money}
    chart = data.get("chart")
    if chart and ({chart.get("y"), *(chart.get("series") or [])} & money):
        data["chart"] = None
    compare = data.get("compare")
    if compare:
        compare["columns"] = [c for c in compare.get("columns") or [] if c.get("type") != "money"]
        dropped = money | {
            c["key"] for c in compare.get("columns") or [] if c.get("type") == "money"
        }
        compare["rows"] = [
            {k: v for k, v in r.items() if k not in dropped} for r in compare.get("rows") or []
        ]
        if compare.get("totals"):
            compare["totals"] = {k: v for k, v in compare["totals"].items() if k not in dropped}
    return data


def chat_turn(turn: dict[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """A saved Janus Intelligence turn (ai/chats) as its answer reads live through
    `FieldSecureRoute`: every text scrubbed, a report without hidden columns. Keys stay, so a
    choice keeps the question it asks again (`value`, with the record's number), a card its id."""
    meta = dict(turn.get("meta") or {})
    if isinstance(meta.get("report"), dict):
        meta["report"] = redact_report(copy.deepcopy(meta["report"]), hidden)
    return dict(_scrub_all({**turn, "meta": meta}, hidden))


# A model's answer is kept with the fields hidden from its asker when it was given (a saved chat
# turn's meta under this key; a Portfolio question's own column). Free text can't be read field by
# field (a deal's value may be a bare number), so once a field the model was given is hidden from
# the reader, the answer is not shown, only this.
HIDDEN_WHEN_ANSWERED = "hiddenWhenAnswered"
ASK_AGAIN = (
    "This answer was given with access you no longer have. Ask again to see it with your current"
    " access."
)


def hidden_since(hidden: frozenset[str], then: Any) -> bool:
    """Whether a field is hidden from this reader now that was not when a model answer was given
    (`then`, the fields recorded with it; none recorded, as before the record was kept, is none)."""
    kept = {f for f in then if isinstance(f, str)} if isinstance(then, list) else set()
    return bool(hidden - kept)


def saved_turn(turn: dict[str, Any], hidden: frozenset[str]) -> tuple[dict[str, Any], bool]:
    """A saved chat turn (ai/chats) without its record of what was hidden when it was answered,
    and whether it is a model's answer read as it was given. Janus rules' answers are marked (the
    CRM chat's `mode` "rules"; a page keeps its rules answer with its `rows`); any other turn may
    be a model's words, and given before a field was hidden from this reader it reads as
    `ASK_AGAIN`. What Janus worked out itself under it (report, links) stays, read as usual."""
    meta = dict(turn.get("meta") or {})
    then = meta.pop(HIDDEN_WHEN_ANSWERED, None)
    if meta.get("mode") == "rules" or "rows" in meta:
        return {**turn, "meta": meta}, False
    if hidden_since(hidden, then):
        return {**turn, "answer": ASK_AGAIN, "meta": meta}, False
    return {**turn, "meta": meta}, True


def chat_as_read(turns: list[dict[str, Any]], hidden: frozenset[str]) -> list[dict[str, Any]]:
    """The CRM assistant's saved turns as this reader may read them now (`saved_turn`), each as
    its answer reads live (`chat_turn`)."""
    kept = [saved_turn(turn, hidden)[0] for turn in turns]
    return [chat_turn(turn, hidden) for turn in kept] if hidden else kept


def read_outside_crm(data: Any, hidden: frozenset[str]) -> Any:
    """`data` (dicts and lists, any depth) written outside the CRM with every text as this reader
    may see it (`outside_crm`). Keys and figures that are not text stay."""
    return _scrub_all(data, hidden, outside_crm)


def export_columns(columns: list[Any], hidden: frozenset[str]) -> list[Any]:
    """An export's columns without those that carry a hidden field, with their text as the
    person reads it in the app (`scrub_text`)."""
    if not hidden:
        return columns

    def read(get: Callable[[Any], Any]) -> Callable[[Any], Any]:
        return lambda row: _scrub_all(get(row), hidden)

    return [(name, read(get)) for name, get in columns if EXPORT_COLUMNS.get(name) not in hidden]


EXPORT_COLUMNS = {
    "Phone": "phone",
    "Email": "email",
    "Owner": "owner",
    "Value (₹)": "amount",
    "Deal value (₹)": "amount",
    "Taxable (₹)": "amount",
    "Total (₹)": "amount",
}


# ── Sorting by a field ──
# A list sorted by a field the asker cannot see still tells its order ("biggest first"), so that
# sort falls back to the list's usual order. Screens say so beside the sort menu.
SORT_FIELDS = {"amount": "amount", "value": "amount", "biggest": "amount", "score": "score"}


def safe_sort(sort: str | None) -> str | None:
    """`sort`, or None (the list's usual order) when it orders by a field hidden from the asker."""
    if sort and SORT_FIELDS.get(sort) in current().hidden:
        return None
    return sort


# ── Rejecting changes to read-only fields ──
def refuse_claim() -> ApiError:
    """Taking a lead makes the asker its owner: not for a role whose Owner field is locked."""
    return ApiError(
        "field_read_only",
        "Your role can't take leads, because who owns a lead is read only for you. Ask your"
        " manager to assign it to you.",
        403,
    )


def refuse(key: str) -> ApiError:
    return ApiError(
        "field_read_only",
        f"Your role can't change {LABELS.get(key, key).lower()} here. An Owner or Admin can change"
        " field access in People & Access → Roles.",
        403,
    )


def _dec(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)).normalize() if value not in (None, "") else None
    except (InvalidOperation, ValueError):
        return None


def _same(key: str, new: Any, old: Any) -> bool:
    if key == "amount" or key == "discount":
        return (_dec(new) or Decimal(0)) == (_dec(old) or Decimal(0))
    a, b = str(new or "").strip(), str(old or "").strip()
    if key == "phone":
        return re.sub(r"\D", "", a)[-10:] == re.sub(r"\D", "", b)[-10:]
    return a.casefold() == b.casefold()


def _changed(locked: frozenset[str], body: BaseModel, current: Any, attrs: dict[str, str]) -> None:
    for attr, key in attrs.items():
        if key in locked and attr in body.model_fields_set:
            if not _same(key, getattr(body, attr), getattr(current, attr, None)):
                raise refuse(key)


def _lines_key(lines: Any, what: str) -> list[tuple[str, ...]]:
    out = []
    for line in lines or []:
        if what == "amount":
            out.append(
                (
                    str(line.description).strip(),
                    str(_dec(line.quantity)),
                    str(_dec(line.unitPrice)),
                )
            )
        else:
            out.append(
                (
                    str(line.description).strip(),
                    str(line.discountKind),
                    str(_dec(line.discountValue) or Decimal(0)),
                )
            )
    return sorted(out)


async def check_write(
    db: AsyncSession, actor: Actor, policy: FieldPolicy, body: BaseModel, path: dict[str, Any]
) -> None:
    """Refuses a body that changes a field this person may not change (403). A field left out
    of the body is unchanged; one sent with the value it already has is allowed too."""
    from janus_api.crm import deals, quotes, service
    from janus_api.crm import quote_schemas as qs
    from janus_api.crm import schemas as s

    locked = policy.locked
    if not locked:
        return
    tid, uid, perms = actor.session.tenant_id, actor.user.id, actor.permissions
    if isinstance(body, s.LeadUpdate) and "lead_id" in path:
        if {"phone", "email"} & locked & body.model_fields_set:
            lead = await service.get_lead(db, tid, uid, perms, path["lead_id"])
            _changed(locked, body, lead, {"phone": "phone", "email": "email"})
    elif isinstance(body, s.ContactUpdate) and "contact_id" in path:
        attrs = {"phone": "phone", "email": "email", "gstin": "gstin", "placeOfSupply": "address"}
        if set(attrs) & body.model_fields_set and set(attrs.values()) & locked:
            contact = await service.get_contact(db, tid, uid, perms, path["contact_id"])
            _changed(locked, body, contact, attrs)
    elif isinstance(body, s.DealUpdate) and "deal_id" in path:
        if "amount" in locked and body.amount is not None:
            deal = deals.output(*await deals.get(db, actor, path["deal_id"]))
            _changed(locked, body, deal, {"amount": "amount"})
    elif isinstance(body, (s.DealOwnerIn, s.AssignIn, s.ContactBulkAssignIn)):
        if "owner" in locked:
            raise refuse("owner")
    elif isinstance(body, s.DealBulkIn):
        if body.action == "owner" and "owner" in locked:
            raise refuse("owner")
    elif isinstance(body, (s.ManualLeadIn, s.CustomerIn)):
        if "owner" in locked and body.ownerId not in (None, "", str(uid)):
            raise refuse("owner")
    elif isinstance(body, s.DealItemIn):
        if "amount" in locked:
            raise refuse("amount")
        if "discount" in locked and _dec(body.discountPct):
            raise refuse("discount")
    elif isinstance(body, s.DealItemUpdate) and "item_id" in path:
        wants = {
            "amount": {"quantity", "unitPrice"} & body.model_fields_set,
            "discount": {"discountPct"} & body.model_fields_set,
        }
        if any(v and k in locked for k, v in wants.items()):
            from janus_api.crm import deal_items

            items = await deal_items.list_items(db, actor, path["deal_id"])
            item = next((i for i in items if i.id == str(path["item_id"])), None)
            if item is not None:
                _changed(
                    locked,
                    body,
                    item,
                    {"quantity": "amount", "unitPrice": "amount", "discountPct": "discount"},
                )
    elif isinstance(body, s.CustomFieldValueIn):
        if "custom_fields" in locked:
            raise refuse("custom_fields")
    elif isinstance(body, qs.QuoteUpdateIn) and "quote_id" in path:
        current = await quotes.get_quote(db, actor, path["quote_id"])
        party = {
            "phone": "phone",
            "email": "email",
            "gstin": "gstin",
            "address": "address",
            "city": "address",
            "state": "address",
            "pin": "address",
        }
        for sent, kept in ((body.billTo, current.billTo), (body.shipTo, current.shipTo)):
            if sent is None or kept is None:
                continue
            _changed(locked, sent, kept, party)
            # The quote is saved whole: a field this person cannot see keeps what it had.
            for attr, key in party.items():
                if key in locked and attr not in sent.model_fields_set:
                    setattr(sent, attr, getattr(kept, attr, "") or "")
        if "discount" in locked:
            if not _same("discount", body.quoteDiscount, current.quoteDiscount):
                raise refuse("discount")
            if _lines_key(body.lines, "discount") != _lines_key(current.items, "discount"):
                raise refuse("discount")
        if "amount" in locked and _lines_key(body.lines, "amount") != _lines_key(
            current.items, "amount"
        ):
            raise refuse("amount")


# ── The route class ──
def _find(kwargs: dict[str, Any], kind: type) -> Any:
    return next((v for v in kwargs.values() if isinstance(v, kind)), None)


def _actor_of(kwargs: dict[str, Any]) -> Actor | None:
    """The person asking, or the person a non-human caller acts as (an API key's maker:
    developers/keys.KeyPrincipal.actor), so a key sees no more than they would."""
    actor = _find(kwargs, Actor)
    if isinstance(actor, Actor):
        return actor
    for value in kwargs.values():
        principal_actor = getattr(value, "actor", None)
        if isinstance(principal_actor, Actor):
            return principal_actor
    return None


def _guard(endpoint: Callable[..., Any], holder: dict[str, APIRoute]) -> Callable[..., Any]:
    is_async = inspect.iscoroutinefunction(endpoint)

    async def call(**kwargs: Any) -> Any:
        if is_async:
            return await endpoint(**kwargs)
        return await run_in_threadpool(endpoint, **kwargs)

    @functools.wraps(endpoint)
    async def guarded(**kwargs: Any) -> Any:
        actor, db = _actor_of(kwargs), _find(kwargs, AsyncSession)
        if db is None:
            return await call(**kwargs)
        if actor is not None:
            policy = await policy_for(db, actor)
        else:
            # Sales Analytics routes take the asker's analytics context, not the Actor.
            from janus_api.crm.analytics import Ctx

            c = _find(kwargs, Ctx)
            if c is None:
                return await call(**kwargs)
            policy = await member_policy(db, c.tenant_id, c.scope.user_id)
        if policy.open:
            return await call(**kwargs)
        with secure(db, policy, kwargs.values()):
            path = {k: v for k, v in kwargs.items() if k.endswith("_id") and isinstance(v, int)}
            for value in kwargs.values():
                if actor is not None and isinstance(value, BaseModel):
                    await check_write(db, actor, policy, value, path)
            result = await call(**kwargs)
            route = holder.get("route")
            if result is None or isinstance(result, Response) or route is None:
                return result
            if route.response_field is None:
                return result
            data = await serialize_response(
                field=route.response_field,
                response_content=result,
                include=route.response_model_include,
                exclude=route.response_model_exclude,
                by_alias=route.response_model_by_alias,
                exclude_unset=route.response_model_exclude_unset,
                exclude_defaults=route.response_model_exclude_defaults,
                exclude_none=route.response_model_exclude_none,
                is_coroutine=True,
            )
            data = strip(route.response_model, data, policy.hidden)
            response = JSONResponse(content=data, status_code=route.status_code or 200)
            sub = _find(kwargs, Response)
            if sub is not None:
                for name, value in sub.raw_headers:
                    if name.lower() not in (b"content-length", b"content-type"):
                        response.raw_headers.append((name, value))
                if sub.status_code:
                    response.status_code = sub.status_code
            return response

    guarded.__field_secure__ = True  # type: ignore[attr-defined]
    return guarded


class FieldSecureRoute(APIRoute):
    """An API route whose endpoint applies the asker's field access (see the module doc)."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        if getattr(endpoint, "__field_secure__", False) or inspect.isasyncgenfunction(endpoint):
            super().__init__(path, endpoint, **kwargs)
            return
        holder: dict[str, APIRoute] = {}
        super().__init__(path, _guard(endpoint, holder), **kwargs)
        holder["route"] = self
