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
- Sales Analytics and the forecast lose their money figures with Deal value hidden (counts stay),
  and a sort by a hidden field falls back to the list's usual order (`safe_sort`). Claiming a lead
  needs an Owner field the asker may change (`refuse_claim`).
- Worker jobs (morning summary, Sales Morning Agent, scheduled reports, Portfolio digest) read
  each recipient's own access with `hidden_for` / `member_policy`.
"""

import functools
import inspect
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import NoneType, UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from fastapi import Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, serialize_response
from pydantic import BaseModel
from sqlalchemy import BigInteger, CheckConstraint, DateTime, String, UniqueConstraint, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from starlette.concurrency import run_in_threadpool

from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.org.models import Membership, Role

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
    # With Owner hidden, the company's people by id (`with_people`): what their name, email and
    # phone read as in the text of a task that is theirs.
    people: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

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


# A record's own people, by id: its text may name them ({{owner.name}} in a sequence step).
OWNER_REFS = ("ownerId", "assignedTo")


async def with_people(db: AsyncSession, tenant_id: int, policy: FieldPolicy) -> FieldPolicy:
    """`policy` with the company's people when it hides Owner, so text naming the person a task
    belongs to reads as hidden too (`scrub_text`)."""
    if "owner" not in policy.hidden:
        return policy
    rows = await db.execute(
        select(User.id, User.name, User.email, User.phone)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == tenant_id)
    )
    people = {str(r.id): tuple(v for v in (r.name, r.email, r.phone) if v) for r in rows}
    return replace(policy, people=people)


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
        },
        s.AccountRow: {"gstin": "gstin", "openValue": "amount", "wonValue": "amount", **owner},
        s.AccountOut: {"placeOfSupply": "address"},
        s.AccountContact: {"phone": "phone", "email": "email"},
        s.ActivityOut: {"contactPhone": "phone"},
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


def _text_models() -> tuple[type, ...]:
    """Text written for people (AI, rules, timelines, task subjects): hidden figures are taken out
    of their words."""
    from janus_api.crm import ai_record
    from janus_api.crm import schemas as s
    from janus_api.crm import sequences_schemas as ss

    found: list[type] = [
        ai_record.BriefOut,
        ai_record.AskOut,
        ai_record.DraftOut,
        s.JourneyEvent,
        # Task subjects written by automations and AI can carry the deal's value ("… (₹7,50,000)").
        s.ActivityOut,
        # A sequence's call and task steps were written with the customer's details filled in.
        ss.QueueItem,
    ]
    try:
        from janus_api.crm.analytics_router import AssistantOut, DrillRowOut, HighlightOut

        found += [AssistantOut, DrillRowOut, HighlightOut]
    except ImportError:  # pragma: no cover - the router always defines it
        pass
    return tuple(found)


@functools.cache
def _tables() -> tuple[dict[type, dict[str, Rule]], dict[type, str], tuple[type, ...], type]:
    from janus_api.core.reports import Report

    return _registry(), _whole(), _text_models(), Report


def _rules_for(tp: type, registry: dict[type, dict[str, Rule]]) -> dict[str, frozenset[str]]:
    merged: dict[str, frozenset[str]] = {}
    for klass in reversed(tp.__mro__):
        for name, rule in registry.get(klass, {}).items():
            merged[name] = frozenset({rule}) if isinstance(rule, str) else rule
    return merged


def strip(tp: Any, data: Any, hidden: frozenset[str]) -> Any:
    """`data` (JSON-ready, as `tp` serialises) without the hidden fields."""
    if not hidden or data is None:
        return data
    registry, whole, text_models, report_type = _tables()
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
        return data
    if origin in (list, tuple, set, frozenset) and isinstance(data, list):
        args = [a for a in get_args(tp) if a is not Ellipsis]
        inner = args[0] if args else Any
        kept = [strip(inner, item, hidden) for item in data]
        return [item for item in kept if item is not _DROP]
    if (origin is dict or tp is dict) and isinstance(data, dict):
        return redact_keys(data, hidden)
    if isinstance(tp, type) and issubclass(tp, BaseModel) and isinstance(data, dict):
        if whole.get(tp) in hidden:
            return _DROP
        if issubclass(tp, report_type):
            return redact_report(data, hidden)
        action = data.get("action") or data.get("kind")
        if isinstance(action, str) and EVENT_ACTIONS.get(action) in hidden:
            return _DROP
        if issubclass(tp, text_models):
            # Before the owner's id goes: it says whose name the text may carry.
            data = _scrub_all(data, hidden)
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
    return data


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
    "score": frozenset({"score", "grade", "leadscore"}),
    "owner": frozenset({"owner", "ownerid", "ownername"}),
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


def redact_all(
    data: Any, hidden: frozenset[str], people: Mapping[str, tuple[str, ...]] | None = None
) -> Any:
    """`data` sent out of Janus for someone (webhooks, a workflow's values): without the keys that
    carry a hidden field, and with hidden figures taken out of every text in it, as their own
    screens show task subjects and other text (`scrub_text`; `people` from `with_people`)."""
    if not hidden:
        return data
    return redact_keys(_scrub_all(data, hidden, people or {}), hidden)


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


_MONEY = re.compile(
    r"(?:₹|\bRs\.?|\bINR)\s?-?\d[\d,]*(?:\.\d+)?(?:\s?(?:lakhs?|crores?|cr|L|K|k)\b)?",
    re.IGNORECASE,
)
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")


def scrub_text(text: str, hidden: frozenset[str], people: Iterable[str] = ()) -> str:
    """Words with hidden figures taken out: "₹4,50,000" → "₹ (hidden)". `people`: the name,
    email and phone of the record's owner, taken out with Owner hidden."""
    if "owner" in hidden:
        for word in sorted(set(people), key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", HIDDEN_WORDS["owner"], text)
    if "amount" in hidden:
        text = _MONEY.sub("₹ (hidden)", text)
    if "phone" in hidden:
        text = _PHONE.sub("(phone hidden)", text)
    if "email" in hidden:
        text = _EMAIL.sub("(email hidden)", text)
    if "gstin" in hidden:
        text = _GSTIN.sub("(GSTIN hidden)", text)
    return text


# What a hidden value reads as where text stands in for it (sequence previews, audit details).
HIDDEN_WORDS = {
    "amount": "₹ (hidden)",
    "phone": "(phone hidden)",
    "email": "(email hidden)",
    "owner": "(owner hidden)",
}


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
    data: Any,
    hidden: frozenset[str],
    people: Mapping[str, tuple[str, ...]] | None = None,
    words: tuple[str, ...] = (),
) -> Any:
    """Every text in `data` scrubbed; with Owner hidden, also of the people a dict in it refers
    to (`OWNER_REFS`), from `people` or, in a request, the asker's policy."""
    if isinstance(data, str):
        return scrub_text(data, hidden, words)
    if isinstance(data, dict):
        if "owner" in hidden:
            known = current().people if people is None else people
            words = (*words, *(w for k in OWNER_REFS for w in known.get(str(data.get(k)), ())))
        return {k: _scrub_all(v, hidden, people, words) for k, v in data.items()}
    if isinstance(data, list):
        return [_scrub_all(v, hidden, people, words) for v in data]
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


def export_columns(columns: list[Any], hidden: frozenset[str]) -> list[Any]:
    """An export's columns without those that carry a hidden field."""
    if not hidden:
        return columns
    return [c for c in columns if EXPORT_COLUMNS.get(c[0]) not in hidden]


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
            tenant_id = actor.session.tenant_id
            policy = await policy_for(db, actor)
        else:
            # Sales Analytics routes take the asker's analytics context, not the Actor.
            from janus_api.crm.analytics import Ctx

            c = _find(kwargs, Ctx)
            if c is None:
                return await call(**kwargs)
            tenant_id = c.tenant_id
            policy = await member_policy(db, c.tenant_id, c.scope.user_id)
        if policy.open:
            return await call(**kwargs)
        with use(await with_people(db, tenant_id, policy)):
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
