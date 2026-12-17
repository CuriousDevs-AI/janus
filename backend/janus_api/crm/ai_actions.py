"""Changes Janus Intelligence proposes in CRM & Sales, made only when the person approves them.

Janus never changes a record on its own. A request ("add a call task for Sharma tomorrow 11am")
becomes a proposal: a card with what will happen, in plain words, that the person approves, edits
or cancels. Approving runs the change through the SAME service function the CRM screens use, as
that person, at that moment: their permissions, their team, their workspaces. A record that left
their reach since the proposal is refused then, not only when it was proposed. The change is
audited as theirs and marked as made through Janus Intelligence.

A proposal is private to its asker (migration 0280); nobody else can read, approve or cancel it.
Nothing here sends a message to a customer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import AIAction
from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import calendar as cal
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import crm_access, crm_workspace, field_security, schemas
from janus_api.crm.analytics import LOST_LABELS
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import Activity, Contact, CrmTag, Deal, Lead

Kind = Literal[
    "create_task",
    "log_activity",
    "create_lead",
    "move_deal_stage",
    "move_lead_stage",
    "assign_lead",
    "update_lead",
]
KINDS: tuple[str, ...] = Kind.__args__  # type: ignore[attr-defined]
Status = Literal["proposed", "approved", "rejected", "done", "failed", "expired"]
EXPIRES = timedelta(hours=24)
MAX_PROPOSALS = 5
SOURCE_LABEL = "Janus Intelligence"

# ── Payloads: what each kind of change needs, checked again whenever it is edited ──
RecordId = Annotated[int, Field(ge=1, le=2**63 - 1)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
TaskKind = Literal["call", "meeting", "task", "whatsapp", "email"]
LogKind = Literal["call", "meeting", "note", "whatsapp", "email"]
LEAD_STAGES = ("new", "contacted", "qualified", "lost")


TASK_TITLES = {
    "call": "Call",
    "meeting": "Meeting",
    "task": "Follow up",
    "whatsapp": "WhatsApp",
    "email": "Email",
}
# What people call lead sources Janus has no source for yet: kept as the lead's source detail.
SOURCE_NAMES = {"justdial": "JustDial", "tradeindia": "TradeIndia", "sulekha": "Sulekha"}


def source_parts(value: str) -> tuple[str, str | None]:
    """(the lead source, the words to keep as its detail when Janus has no such source)."""
    from janus_api.crm.service import canonical_source

    raw = " ".join(value.split())
    key = raw.casefold().replace(" ", "").replace("-", "").replace("_", "")
    for known, label in schemas._SOURCE_LABELS.items():
        if key in (known.replace("_", ""), label.casefold().replace(" ", "")):
            return canonical_source(known), None
    found = canonical_source(raw.casefold())
    if found != "manual" or key == "manual":
        return found, None
    return "manual", SOURCE_NAMES.get(key, raw[:120])


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _need_reason(stage: str, reason: str) -> None:
    if stage == "lost" and not reason.strip():
        raise ValueError("Say why it was lost.")


class CreateTask(_Payload):
    lead_id: RecordId | None = None
    deal_id: RecordId | None = None
    contact_id: RecordId | None = None
    # Optional: a model often leaves it out; then the kind of task names it.
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    due_at: AwareDatetime
    kind: TaskKind = "call"
    owner_id: RecordId | None = None

    @model_validator(mode="after")
    def personal_is_a_task(self) -> CreateTask:
        if not (self.lead_id or self.deal_id or self.contact_id) and self.kind != "task":
            # A call or meeting is with someone; without a record it is a plain to-do.
            self.kind = "task"
        if not self.title:
            self.title = TASK_TITLES[self.kind]
        return self


class LogActivity(_Payload):
    lead_id: RecordId | None = None
    deal_id: RecordId | None = None
    contact_id: RecordId | None = None
    kind: LogKind = "call"
    outcome: schemas.ActivityOutcome | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    happened_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def about_someone(self) -> LogActivity:
        if not (self.lead_id or self.deal_id or self.contact_id):
            raise ValueError("Say which lead, deal or customer it was with.")
        if self.kind == "note":
            self.outcome = None
        return self


class CreateLead(_Payload):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    email: EmailStr | None = None
    company: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    source: str | None = Field(default=None, max_length=40)
    # A source Janus has no lead source for ("JustDial"): kept as the lead's source label.
    source_detail: str | None = Field(default=None, max_length=120)
    requirement: Text = ""
    crm_id: RecordId | None = None
    owner_id: RecordId | None = None

    @field_validator("phone", "email", mode="before")
    @classmethod
    def blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def reachable(self) -> CreateLead:
        if not self.phone and not self.email:
            raise ValueError("Add a mobile number or an email, so the lead can be reached.")
        if self.source is not None and self.source.strip():
            self.source, detail = source_parts(self.source)
            self.source_detail = self.source_detail or detail
        elif self.source is not None:
            self.source = None
        return self


class MoveDealStage(_Payload):
    deal_id: RecordId
    stage: schemas.DealStage
    lost_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""

    @model_validator(mode="after")
    def reason(self) -> MoveDealStage:
        _need_reason(self.stage, self.lost_reason)
        return self


class MoveLeadStage(_Payload):
    lead_id: RecordId
    stage: Literal["new", "contacted", "qualified", "lost"]
    lost_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""

    @model_validator(mode="after")
    def reason(self) -> MoveLeadStage:
        _need_reason(self.stage, self.lost_reason)
        return self


class AssignLead(_Payload):
    lead_id: RecordId
    owner_id: RecordId


TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class UpdateLead(_Payload):
    lead_id: RecordId
    next_follow_up_on: date | None = None
    requirement: Text | None = None
    company: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    email: EmailStr | None = None
    tags: list[TagName] | None = Field(default=None, max_length=10)

    @field_validator("next_follow_up_on", mode="before")
    @classmethod
    def day_of(cls, value: object) -> object:
        # The card edits it as a date and time; the follow-up is a day.
        if isinstance(value, str) and len(value) > 10:
            try:
                return datetime.fromisoformat(value).date()
            except ValueError:
                return value
        return value

    @model_validator(mode="after")
    def something(self) -> UpdateLead:
        if not any(
            v is not None
            for v in (self.next_follow_up_on, self.requirement, self.company, self.email, self.tags)
        ):
            raise ValueError("Say what to change on the lead.")
        return self


PAYLOADS: dict[str, type[_Payload]] = {
    "create_task": CreateTask,
    "log_activity": LogActivity,
    "create_lead": CreateLead,
    "move_deal_stage": MoveDealStage,
    "move_lead_stage": MoveLeadStage,
    "assign_lead": AssignLead,
    "update_lead": UpdateLead,
}


def validate(kind: str, payload: dict[str, Any], tz: str = "Asia/Kolkata") -> _Payload:
    """The payload checked for its kind; a date and time without a zone is the company's."""
    model = PAYLOADS.get(kind)
    if model is None:
        raise ApiError("invalid_action", "Janus cannot make that kind of change.", 422)
    data = dict(payload)
    for key in ("due_at", "happened_at"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            # What the prompt asks for ("2026-12-02T15:30", in the company's clock), a space for
            # the T, a bare day (10 am), or a full ISO time with an offset or Z.
            text = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                continue
            if len(text) == 10:
                parsed = parsed.replace(hour=10)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=cal.tz_for(tz))
            data[key] = parsed.isoformat()
    try:
        return model.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(p) for p in first.get("loc") or ())
        message = str(first.get("msg", "Check the change.")).removeprefix("Value error, ")
        raise ApiError(
            "invalid_action", f"{message} ({where})" if where else message, 422
        ) from None


# ── Who is asking ──
@dataclass
class Asker:
    tenant_id: int
    user_id: int
    permissions: list[str]
    scope: CrmScope
    tz: str

    @property
    def now(self) -> datetime:
        return cal.now_in(self.tz)


async def asker_for(db: AsyncSession, actor: Actor, scope: CrmScope | None = None) -> Asker:
    from janus_api.org.overview import company_calendar

    tenant_id = actor.session.tenant_id
    if scope is None:
        scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions)
    clock = await company_calendar(db, tenant_id)
    return Asker(tenant_id, actor.user.id, list(actor.permissions), scope, clock.timezone)


def may(asker: Asker, kind: str) -> str | None:
    """Why this person may not make this kind of change by hand, or None when they may."""
    if "leads:write" not in asker.permissions:
        return "You cannot change CRM records, so Janus cannot propose this for you."
    if kind == "assign_lead" and "leads:assign" not in asker.permissions:
        return "Only managers hand leads to someone else."
    return None


async def assignable(db: AsyncSession, asker: Asker) -> list[tuple[int, str]]:
    """People this person may give a lead or task to: themselves, their team, or everyone."""
    from janus_api.crm.service import visible_owners
    from janus_api.org.models import Membership

    owners = await visible_owners(db, asker.tenant_id, asker.user_id, asker.permissions)
    query = (
        select(User.id, User.name)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == asker.tenant_id, Membership.status == "active")
        .order_by(User.name, User.id)
    )
    if owners is not None:
        query = query.where(User.id.in_(owners))
    return [(int(i), str(n or f"Person {i}")) for i, n in (await db.execute(query)).all()]


# ── Records, in the asker's reach ──
@dataclass
class Rec:
    kind: Literal["lead", "deal"]
    id: int
    name: str
    lead_id: int
    contact_id: int
    crm_id: int | None
    stage: str
    owner_id: int | None
    amount: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} ({self.kind} #{self.id})"

    @property
    def href(self) -> str:
        return f"/{self.kind}s/{self.id}"


async def lead_rec(db: AsyncSession, scope: CrmScope, lead_id: int) -> Rec | None:
    row = (
        await db.execute(
            select(Lead, Contact)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(*scope.leads(), Lead.id == lead_id)
        )
    ).first()
    if row is None:
        return None
    lead, contact = row
    return Rec(
        "lead",
        lead.id,
        contact.name or contact.company or f"Lead #{lead.id}",
        lead.id,
        lead.contact_id,
        lead.crm_id,
        lead.stage,
        lead.owner_id,
    )


async def deal_rec(db: AsyncSession, scope: CrmScope, deal_id: int) -> Rec | None:
    row = (
        await db.execute(
            select(Deal, Lead, Contact)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(*scope.deals(), Deal.id == deal_id)
        )
    ).first()
    if row is None:
        return None
    deal, lead, contact = row
    who = contact.name or contact.company
    return Rec(
        "deal",
        deal.id,
        deal.name if not who or who in deal.name else f"{deal.name} ({who})"[:200],
        lead.id,
        lead.contact_id,
        deal.crm_id,
        deal.stage,
        deal.owner_id or lead.owner_id,
        format(deal.amount, ".2f"),
    )


async def contact_name(db: AsyncSession, scope: CrmScope, contact_id: int) -> str | None:
    name: str | None = await db.scalar(
        select(Contact.name).where(
            Contact.tenant_id == scope.tenant_id,
            Contact.id == contact_id,
            Contact.id.in_(select(Lead.contact_id).where(*scope.leads())),
        )
    )
    return name


async def deal_stages(
    db: AsyncSession, tenant_id: int, crm_id: int | None
) -> list[tuple[str, str]]:
    return [
        (str(s["key"]), str(s.get("label") or s["key"]))
        for s in await crm_workspace.stages_for(db, tenant_id, crm_id)
    ]


def lost_category(reason: str) -> schemas.LostCategory | None:
    """The loss reason's category when the words are one of the list (else "other")."""
    words = reason.casefold().strip()
    for key, label in LOST_LABELS.items():
        if words in (key.replace("_", " "), label.casefold()):
            return key  # type: ignore[return-value]
    return None


# ── Plain words for the card ──
def when_words(value: datetime, tz: str) -> str:
    local = value.astimezone(cal.tz_for(tz))
    today = cal.today_in(tz)
    day = local.date()
    if day == today:
        d = "Today"
    elif day == today + timedelta(days=1):
        d = "Tomorrow"
    elif day == today - timedelta(days=1):
        d = "Yesterday"
    else:
        d = local.strftime("%a %-d %b")
    return f"{d}, {local.strftime('%-I:%M %p').lower()}"


KIND_WORDS = {
    "call": "Call",
    "meeting": "Meeting",
    "task": "Task",
    "whatsapp": "WhatsApp",
    "email": "Email",
    "note": "Note",
}
OUTCOME_WORDS = {
    "connected": "Connected",
    "no_answer": "No answer",
    "busy": "Busy",
    "switched_off": "Switched off",
    "wrong_number": "Wrong number",
    "call_back_later": "Call back later",
    "left_voicemail": "Left a voicemail",
    "interested": "Interested",
    "not_interested": "Not interested",
    "follow_up": "Follow up",
    "completed": "Completed",
    "cancelled": "Cancelled",
}


async def _person(db: AsyncSession, asker: Asker, user_id: int | None) -> str:
    if user_id is None or user_id == asker.user_id:
        return "You"
    name = await db.scalar(select(User.name).where(User.id == user_id))
    return str(name or f"Person #{user_id}")


async def _about(db: AsyncSession, asker: Asker, p: Any) -> str | None:
    if getattr(p, "deal_id", None):
        rec = await deal_rec(db, asker.scope, p.deal_id)
        return rec.label if rec else f"deal #{p.deal_id}"
    if getattr(p, "lead_id", None):
        rec = await lead_rec(db, asker.scope, p.lead_id)
        return rec.label if rec else f"lead #{p.lead_id}"
    if getattr(p, "contact_id", None):
        name = await contact_name(db, asker.scope, p.contact_id)
        return f"{name or 'Customer'} (customer #{p.contact_id})"
    return None


def source_words(source: str | None, detail: str | None) -> str:
    """The card's source line. A source Janus has no lead source for says so plainly."""
    if detail:
        return f"{detail} (saved as Manual; Janus has no {detail} lead source yet)"
    return schemas._SOURCE_LABELS.get(source or "", "") if source else ""


async def describe(
    db: AsyncSession, asker: Asker, kind: str, p: Any
) -> tuple[str, list[dict[str, str]]]:
    """One plain sentence and the card's lines for a payload."""
    if isinstance(p, CreateTask):
        about = await _about(db, asker, p)
        when = when_words(p.due_at, asker.tz)
        word = KIND_WORDS[p.kind]
        head = "Task" if p.kind == "task" else f"{word} task"
        summary = head + (f" for {about.split(' (')[0]}" if about else "") + f", {when}"
        fields = [{"label": "Task", "value": p.title}]
        fields += [{"label": "For", "value": about}] if about else []
        fields += [
            {"label": "When", "value": when},
            {"label": "Type", "value": word},
            {"label": "Owner", "value": await _person(db, asker, p.owner_id)},
        ]
        return summary, fields
    if isinstance(p, LogActivity):
        about = await _about(db, asker, p) or ""
        word = KIND_WORDS[p.kind]
        name = about.split(" (")[0]
        summary = (
            f"Log a {word.lower()} with {name}"
            + (f": {OUTCOME_WORDS[p.outcome].lower()}" if p.outcome else "")
            if p.kind != "note"
            else f"Add a note on {name}"
        )
        fields = [{"label": "With", "value": about}, {"label": "Type", "value": word}]
        if p.outcome:
            fields.append({"label": "Outcome", "value": OUTCOME_WORDS[p.outcome]})
        fields.append({"label": "Note", "value": p.text})
        if p.happened_at:
            fields.append({"label": "When", "value": when_words(p.happened_at, asker.tz)})
        return summary, fields
    if isinstance(p, CreateLead):
        summary = f"New lead: {p.name}" + (f" ({p.company})" if p.company else "")
        fields = [{"label": "Name", "value": p.name}]
        for label, value in (
            ("Mobile", p.phone),
            ("Email", str(p.email) if p.email else None),
            ("Company", p.company),
            ("Requirement", p.requirement),
            ("Source", source_words(p.source, p.source_detail)),
        ):
            if value:
                fields.append({"label": label, "value": value})
        fields.append({"label": "Owner", "value": await _person(db, asker, p.owner_id)})
        return summary, fields
    if isinstance(p, MoveDealStage):
        rec = await deal_rec(db, asker.scope, p.deal_id)
        labels = dict(await deal_stages(db, asker.tenant_id, rec.crm_id if rec else None))
        to, frm = labels.get(p.stage, p.stage), labels.get(rec.stage, rec.stage) if rec else ""
        name = rec.label if rec else f"deal #{p.deal_id}"
        fields = [{"label": "Deal", "value": name}]
        fields += [{"label": "From", "value": frm}] if frm else []
        fields.append({"label": "To", "value": to})
        if p.lost_reason:
            fields.append({"label": "Why lost", "value": p.lost_reason})
        return f"Move {name.split(' (')[0]} to {to}", fields
    if isinstance(p, MoveLeadStage):
        rec = await lead_rec(db, asker.scope, p.lead_id)
        name = rec.label if rec else f"lead #{p.lead_id}"
        to = p.stage.title()
        fields = [{"label": "Lead", "value": name}]
        fields += [{"label": "From", "value": rec.stage.title()}] if rec else []
        fields.append({"label": "To", "value": to})
        if p.lost_reason:
            fields.append({"label": "Why lost", "value": p.lost_reason})
        return f"Move {name.split(' (')[0]} to {to}", fields
    if isinstance(p, AssignLead):
        rec = await lead_rec(db, asker.scope, p.lead_id)
        name = rec.label if rec else f"lead #{p.lead_id}"
        to = await _person(db, asker, p.owner_id)
        fields = [{"label": "Lead", "value": name}]
        if rec:
            fields.append(
                {
                    "label": "Now with",
                    "value": await _person(db, asker, rec.owner_id) if rec.owner_id else "Nobody",
                }
            )
        fields.append({"label": "Give to", "value": to})
        return f"Give {name.split(' (')[0]} to {'yourself' if to == 'You' else to}", fields
    assert isinstance(p, UpdateLead)
    rec = await lead_rec(db, asker.scope, p.lead_id)
    name = rec.label if rec else f"lead #{p.lead_id}"
    fields = [{"label": "Lead", "value": name}]
    changed = []
    if p.next_follow_up_on is not None:
        day = p.next_follow_up_on.strftime("%a %-d %b")
        fields.append({"label": "Next follow-up", "value": day})
        changed.append("next follow-up")
    for label, value in (
        ("Requirement", p.requirement),
        ("Company", p.company),
        ("Email", str(p.email) if p.email else None),
        ("Tags", ", ".join(p.tags) if p.tags else None),
    ):
        if value is not None:
            fields.append({"label": label, "value": value})
            changed.append(label.lower())
    return f"Update {name.split(' (')[0]}: {', '.join(changed)}", fields


# ── What the card can edit ──
async def editable(
    db: AsyncSession, asker: Asker, kind: str, p: Any, people: list[tuple[int, str]] | None
) -> list[dict[str, Any]]:
    def text(name: str, label: str, value: Any) -> dict[str, Any]:
        return {"name": name, "label": label, "type": "text", "value": value or ""}

    async def person(name: str, label: str, value: int | None) -> dict[str, Any]:
        nonlocal people
        if people is None:
            people = await assignable(db, asker)
        return {
            "name": name,
            "label": label,
            "type": "person",
            "value": value or asker.user_id,
            "options": [
                {"value": i, "label": "You" if i == asker.user_id else n} for i, n in people
            ],
        }

    def iso(value: datetime) -> str:
        return value.astimezone(cal.tz_for(asker.tz)).isoformat()

    if isinstance(p, CreateTask):
        out = [
            text("title", "Task", p.title),
            {"name": "due_at", "label": "When", "type": "datetime", "value": iso(p.due_at)},
            {
                "name": "kind",
                "label": "Type",
                "type": "select",
                "value": p.kind,
                "options": [
                    {"value": k, "label": KIND_WORDS[k]}
                    for k in (
                        ("task",)
                        if not (p.lead_id or p.deal_id or p.contact_id)
                        else ("call", "meeting", "task", "whatsapp", "email")
                    )
                ],
            },
        ]
        if {"leads:read_team", "leads:read_all"} & set(asker.permissions):
            out.append(await person("owner_id", "Owner", p.owner_id))
        return out
    if isinstance(p, LogActivity):
        return [
            {
                "name": "kind",
                "label": "Type",
                "type": "select",
                "value": p.kind,
                "options": [
                    {"value": k, "label": KIND_WORDS[k]}
                    for k in ("call", "meeting", "note", "whatsapp", "email")
                ],
            },
            {
                "name": "outcome",
                "label": "Outcome",
                "type": "select",
                "value": p.outcome or "",
                "options": [{"value": "", "label": "None"}]
                + [{"value": k, "label": v} for k, v in OUTCOME_WORDS.items()],
            },
            text("text", "Note", p.text),
        ]
    if isinstance(p, CreateLead):
        out = [
            text("name", "Name", p.name),
            text("phone", "Mobile", p.phone),
            text("email", "Email", str(p.email) if p.email else ""),
            text("company", "Company", p.company),
            text("requirement", "Requirement", p.requirement),
        ]
        if "leads:assign" in asker.permissions:
            out.append(await person("owner_id", "Owner", p.owner_id))
        return out
    if isinstance(p, MoveDealStage):
        rec = await deal_rec(db, asker.scope, p.deal_id)
        stages = await deal_stages(db, asker.tenant_id, rec.crm_id if rec else None)
        return [
            {
                "name": "stage",
                "label": "Stage",
                "type": "stage",
                "value": p.stage,
                "options": [{"value": k, "label": v} for k, v in stages],
            },
            text("lost_reason", "Why lost (for Lost)", p.lost_reason),
        ]
    if isinstance(p, MoveLeadStage):
        return [
            {
                "name": "stage",
                "label": "Stage",
                "type": "stage",
                "value": p.stage,
                "options": [{"value": k, "label": k.title()} for k in LEAD_STAGES],
            },
            text("lost_reason", "Why lost (for Lost)", p.lost_reason),
        ]
    if isinstance(p, AssignLead):
        return [await person("owner_id", "Give to", p.owner_id)]
    assert isinstance(p, UpdateLead)
    out = []
    if p.next_follow_up_on is not None:
        at = datetime.combine(p.next_follow_up_on, time(10), cal.tz_for(asker.tz))
        out.append(
            {
                "name": "next_follow_up_on",
                "label": "Next follow-up",
                "type": "datetime",
                "value": at.isoformat(),
            }
        )
    if p.requirement is not None:
        out.append(text("requirement", "Requirement", p.requirement))
    if p.company is not None:
        out.append(text("company", "Company", p.company))
    if p.email is not None:
        out.append(text("email", "Email", str(p.email)))
    return out


# ── The card as JSON ──
class FieldOut(BaseModel):
    label: str
    value: str


class OptionOut(BaseModel):
    value: str | int
    label: str


class EditableOut(BaseModel):
    name: str
    label: str
    type: Literal["text", "datetime", "select", "person", "stage"]
    value: str | int | None
    options: list[OptionOut] | None = None


class ResultOut(BaseModel):
    recordKind: Literal["activity", "task", "note", "lead", "deal", "contact", "customer"]
    recordId: str
    href: str
    label: str


class ActionOut(BaseModel):
    id: str
    kind: str
    summary: str
    fields: list[FieldOut]
    status: Status
    source: Literal["rules", "ai"]
    result: ResultOut | None = None
    error: str | None = None
    createdAt: datetime
    expiresAt: datetime
    editable: list[EditableOut] = []


def ready_to_approve(proposals: list[ActionOut]) -> str:
    """The answer for a model's proposals, written from the proposals themselves: nothing has
    changed until the person approves a card, and the model's own words may say otherwise."""
    if len(proposals) == 1:
        return f"Ready for you to approve: {proposals[0].summary}"
    return "Ready for you to approve:\n" + "\n".join(f"- {p.summary}" for p in proposals)


# A sentence that tells of the drafted change as made ("has been set", "1 lead updated", "is now",
# "I've updated", "ready for your approval"): a change word about the person's records, the
# model itself or a value on the card. "Her budget changed in March" is not about the change.
_CHANGE_WORD = re.compile(
    r"\b(?:(?:updat|chang|creat|add|logg|schedul|assign|mov|mark|sav|delet|remov|convert|book|edit"
    r"|draft|propos)ed|set (?:to|as|for)|(?:is|are|now) set|(?:is|are) now|ha(?:s|ve) been"
    r"|ready for|(?:your|for) approval|to approve|gone ahead)\b",
    re.IGNORECASE,
)
_ABOUT_RECORDS = re.compile(
    r"\b(?:i|i'?ve|i'?ll|we|we'?ve|lead|deal|contact|customer|task|activity|note|record|stage"
    r"|owner|e-?mail|phone|mobile|follow-?up|card|change|update)s?\b",
    re.IGNORECASE,
)
_ONLY_DONE = re.compile(r"^\W*(?:done|all set|ok(?:ay)?|sure|got it)\W*$", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def with_proposals(text: str, proposals: list[ActionOut]) -> str:
    """The model's answer to the rest of the question, then what is ready to approve. A sentence
    about the drafted change is left out: the card says it, and the model may call it made."""
    values = [f.value.casefold() for p in proposals for f in p.fields if len(f.value) >= 3]

    def about_change(sentence: str) -> bool:
        said = sentence.replace("\u2019", "'").casefold()
        return bool(_ONLY_DONE.match(said)) or bool(
            _CHANGE_WORD.search(said)
            and (_ABOUT_RECORDS.search(said) or any(v in said for v in values))
        )

    lines = []
    for line in text.splitlines():
        kept = [s for s in _SENTENCE_END.split(line) if not about_change(s)]
        lines.append(" ".join(kept).rstrip())
    kept_text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    # A heading whose lines were all about the change ("**Summary:**") goes with them.
    while kept_text.rstrip("*_ ").endswith(":"):
        kept_text = kept_text.rpartition("\n")[0].strip()
    ready = ready_to_approve(proposals)
    return f"{kept_text}\n\n{ready}" if kept_text else ready


def _lapsed(row: AIAction) -> bool:
    return row.status in ("proposed", "failed") and row.expires_at <= now()


async def out(
    db: AsyncSession, asker: Asker, row: AIAction, people: list[tuple[int, str]] | None = None
) -> ActionOut:
    if _lapsed(row):
        row.status = "expired"
    edits: list[dict[str, Any]] = []
    if row.status in ("proposed", "failed"):
        try:
            edits = await editable(
                db, asker, row.kind, validate(row.kind, row.payload, asker.tz), people
            )
        except ApiError:
            edits = []
    result = row.result or None
    return ActionOut(
        id=str(row.id),
        kind=row.kind,
        summary=row.summary,
        fields=[FieldOut(**f) for f in row.fields or []],
        status=row.status,
        source=row.source,
        result=ResultOut(
            recordKind=result["record_kind"],
            recordId=str(result["record_id"]),
            href=result["href"],
            label=result["label"],
        )
        if result
        else None,
        error=row.error,
        createdAt=row.created_at,
        expiresAt=row.expires_at,
        editable=[EditableOut(**e) for e in edits],
    )


# ── Checking a proposal against what this person may do ──
async def fields_allow(db: AsyncSession, asker: Asker, p: Any) -> None:
    """Refuses (403) a change to a field this person's role may only read or not see, as the
    same change by hand would be."""
    locked = (await field_security.member_policy(db, asker.tenant_id, asker.user_id)).locked
    if isinstance(p, UpdateLead) and p.email is not None and "email" in locked:
        raise field_security.refuse("email")
    if isinstance(p, AssignLead) and "owner" in locked:
        raise field_security.refuse("owner")
    if isinstance(p, CreateLead) and p.owner_id not in (None, asker.user_id) and "owner" in locked:
        raise field_security.refuse("owner")


async def check(db: AsyncSession, asker: Asker, kind: str, p: Any) -> None:
    """Refuses (422/403/404) a change this person could not make by hand right now. The same
    services check again when it runs; this keeps a card from offering what will fail."""
    why = may(asker, kind)
    if why:
        raise ApiError("forbidden", why, 403)
    await fields_allow(db, asker, p)
    scope = asker.scope
    lead_id = getattr(p, "lead_id", None)
    deal_id = getattr(p, "deal_id", None)
    contact_id = getattr(p, "contact_id", None)
    lead = await lead_rec(db, scope, lead_id) if lead_id else None
    if lead_id and lead is None:
        raise ApiError("not_found", f"Lead #{lead_id} is not in your CRM.", 404)
    deal = await deal_rec(db, scope, deal_id) if deal_id else None
    if deal_id and deal is None:
        raise ApiError("not_found", f"Deal #{deal_id} is not in your CRM.", 404)
    if contact_id and await contact_name(db, scope, contact_id) is None:
        raise ApiError("not_found", f"Customer #{contact_id} is not in your CRM.", 404)
    owner = getattr(p, "owner_id", None)
    if owner is not None and owner != asker.user_id:
        if owner not in {i for i, _ in await assignable(db, asker)}:
            raise ApiError("forbidden", "That person is not in your team.", 403)
        if kind == "create_lead" and "leads:assign" not in asker.permissions:
            raise ApiError("forbidden", "Only managers add leads for someone else.", 403)
        if kind == "create_task" and not {"leads:read_team", "leads:read_all"} & set(
            asker.permissions
        ):
            raise ApiError("forbidden", "Only managers can give tasks to others.", 403)
    if isinstance(p, MoveDealStage) and deal is not None:
        keys = [k for k, _ in await deal_stages(db, asker.tenant_id, deal.crm_id)]
        if p.stage not in keys:
            raise ApiError("invalid_stage", "That stage is not in this deal's pipeline.", 422)
    if isinstance(p, (MoveLeadStage, UpdateLead, AssignLead)) and lead is not None:
        if lead.stage == "converted" and not isinstance(p, AssignLead):
            raise ApiError(
                "lead_converted",
                "This lead was converted to a deal. Change the deal instead.",
                409,
            )


# ── Proposing ──
@dataclass
class Draft:
    kind: str
    payload: dict[str, Any]


async def propose(
    db: AsyncSession,
    asker: Asker,
    drafts: list[Draft],
    *,
    source: Literal["rules", "ai"],
    conversation_id: int | None = None,
) -> list[ActionOut]:
    """Keeps each draft as a proposal for this person, after the same checks it will face."""
    made: list[ActionOut] = []
    people: list[tuple[int, str]] | None = None
    for draft in drafts[:MAX_PROPOSALS]:
        p = validate(draft.kind, draft.payload, asker.tz)
        await check(db, asker, draft.kind, p)
        summary, fields = await describe(db, asker, draft.kind, p)
        row = AIAction(
            tenant_id=asker.tenant_id,
            user_id=asker.user_id,
            workspace="crm-sales",
            kind=draft.kind,
            payload=p.model_dump(mode="json", exclude_none=False),
            summary=summary[:500],
            fields=fields,
            status="proposed",
            source=source,
            conversation_id=conversation_id,
            expires_at=now() + EXPIRES,
        )
        db.add(row)
        await db.flush()
        await db.refresh(row)
        if people is None:
            people = await assignable(db, asker)
        made.append(await out(db, asker, row, people))
    return made


# ── Approving, rejecting, listing ──
async def _own(db: AsyncSession, asker: Asker, action_id: int, *, lock: bool) -> AIAction:
    query = select(AIAction).where(
        AIAction.tenant_id == asker.tenant_id,
        AIAction.user_id == asker.user_id,
        AIAction.id == action_id,
    )
    row = await db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ApiError("not_found", "That proposal was not found.", 404)
    return row


def _closed(row: AIAction) -> None:
    if row.status == "rejected":
        raise ApiError("action_rejected", "This proposal was cancelled. Ask again.", 409)
    if row.status == "expired" or _lapsed(row):
        if row.status != "expired":
            row.status = "expired"
            # The lapse is kept even though the request is refused.
            raise ApiError("action_expired", "This proposal expired. Ask again.", 409, commit=True)
        raise ApiError("action_expired", "This proposal expired. Ask again.", 409)


# The card's own words for a text refused for its hidden values (`editable` labels).
_CARD_TEXT = {"create_task": {"subject": "Task"}, "log_activity": {"description": "Note"}}


def _as_on_card(kind: str, error: ApiError) -> str:
    field = (error.detail or {}).get("field", "")
    label = _CARD_TEXT.get(kind, {}).get(field)
    if error.code != "text_has_hidden_values" or label is None:
        return error.message
    return field_security.hidden_text_refused(field, label, new=True).message


async def approve(
    db: AsyncSession, actor: Actor, action_id: int, edits: dict[str, Any] | None
) -> ActionOut:
    asker = await asker_for(db, actor)
    row = await _own(db, asker, action_id, lock=True)
    if row.status == "done":
        return await out(db, asker, row)  # Approving twice changes nothing more.
    _closed(row)
    payload = dict(row.payload)
    if edits:
        allowed = set(PAYLOADS[row.kind].model_fields)
        unknown = set(edits) - allowed
        if unknown:
            raise ApiError(
                "invalid_action", f"That change cannot edit {', '.join(sorted(unknown))}.", 422
            )
        payload |= {k: (None if v == "" and k in ("outcome",) else v) for k, v in edits.items()}
    p = validate(row.kind, payload, asker.tz)
    if edits:
        await check(db, asker, row.kind, p)
        row.summary, row.fields = await describe(db, asker, row.kind, p)
        row.summary = row.summary[:500]
    row.payload = p.model_dump(mode="json")
    why = may(asker, row.kind)
    row.decided_at = now()
    try:
        if why:
            raise ApiError("forbidden", why, 403)
        # The role's field access may have changed since the card was made.
        await fields_allow(db, asker, p)
        # Made as by hand, with the same field access: text this person was shown with hidden
        # values is resolved or refused as on their forms (`field_security.kept_in_new`).
        policy = await field_security.member_policy(db, asker.tenant_id, asker.user_id)
        async with db.begin_nested():
            with field_security.secure(db, policy, [p]):
                result = await execute(db, actor, row, p)
    except ApiError as error:
        row.status, row.error = "failed", _as_on_card(row.kind, error)
        await db.flush()
        return await out(db, asker, row)
    row.status, row.result, row.error = "done", result, None
    record(
        db,
        "ai.action_approved",
        user_id=asker.user_id,
        tenant_id=asker.tenant_id,
        details={
            "action_id": row.id,
            "kind": row.kind,
            "record_kind": result["record_kind"],
            "record_id": int(result["record_id"]),
            "source": row.source,
        },
    )
    await db.flush()
    return await out(db, asker, row)


async def reject(db: AsyncSession, actor: Actor, action_id: int) -> ActionOut:
    asker = await asker_for(db, actor)
    row = await _own(db, asker, action_id, lock=True)
    if row.status == "rejected":
        return await out(db, asker, row)
    if row.status == "done":
        raise ApiError("action_done", "This change was already saved.", 409)
    _closed(row)
    row.status, row.decided_at = "rejected", now()
    record(
        db,
        "ai.action_rejected",
        user_id=asker.user_id,
        tenant_id=asker.tenant_id,
        details={"action_id": row.id, "kind": row.kind},
    )
    await db.flush()
    return await out(db, asker, row)


async def list_actions(
    db: AsyncSession,
    actor: Actor,
    *,
    status: str | None,
    ids: list[int] | None,
    limit: int,
) -> list[ActionOut]:
    asker = await asker_for(db, actor)
    query = select(AIAction).where(
        AIAction.tenant_id == asker.tenant_id, AIAction.user_id == asker.user_id
    )
    if ids is not None:
        query = query.where(AIAction.id.in_(ids))
    if status == "expired":
        query = query.where(
            (AIAction.status == "expired")
            | (AIAction.status.in_(("proposed", "failed")) & (AIAction.expires_at <= func.now()))
        )
    elif status in ("proposed", "failed"):
        query = query.where(AIAction.status == status, AIAction.expires_at > func.now())
    elif status is not None:
        query = query.where(AIAction.status == status)
    rows = (await db.scalars(query.order_by(AIAction.id.desc()).limit(limit))).all()
    people = await assignable(db, asker) if rows else []
    return [await out(db, asker, row, people) for row in rows]


# ── Making the change, through the CRM's own services, as the asker ──
async def execute(db: AsyncSession, actor: Actor, row: AIAction, p: Any) -> dict[str, Any]:
    from janus_api.crm import activities, deals, service, tags

    tenant_id, user_id, perms = actor.session.tenant_id, actor.user.id, actor.permissions
    scope = await crm_access.crm_scope(db, tenant_id, user_id, perms)
    # "ai" only when the model drafted it; a card the rules planner filled in and the person
    # approved is their own (manual) work.
    made_by: Literal["ai", "manual"] = "ai" if row.source == "ai" else "manual"

    async def contact_of(lead_id: int | None, deal_id: int | None) -> int | None:
        if deal_id:
            rec = await deal_rec(db, scope, deal_id)
            if rec is None:
                raise ApiError("not_found", "Deal not found.", 404)
            return rec.contact_id
        if lead_id:
            rec = await lead_rec(db, scope, lead_id)
            if rec is None:
                raise ApiError("not_found", "Lead not found.", 404)
            return rec.contact_id
        return None

    if isinstance(p, CreateTask):
        contact_id = p.contact_id or await contact_of(p.lead_id, p.deal_id)
        task_kind = "task" if p.kind == "whatsapp" else p.kind
        # Pressing "Create this task" again (or the AI proposing it twice) finds the open task
        # already made for the same record, title and time instead of adding a second one.
        # A personal to-do (no record) is only this person's.
        personal = not (p.lead_id or p.deal_id or contact_id)
        same = await db.scalar(
            select(Activity)
            .where(
                Activity.tenant_id == tenant_id,
                Activity.completed_at.is_(None),
                Activity.kind == task_kind,
                Activity.subject == p.title,
                Activity.due_at == p.due_at,
                Activity.lead_id.is_not_distinct_from(p.lead_id),
                Activity.deal_id.is_not_distinct_from(p.deal_id),
                Activity.contact_id.is_not_distinct_from(contact_id),
                Activity.created_by == user_id if personal else true(),
            )
            .limit(1)
        )
        if same is not None:
            return {
                "record_kind": "task",
                "record_id": same.id,
                "href": "/activities",
                "label": f"{same.subject} (already on the list)",
            }
        made = await activities.create_activity(
            db,
            tenant_id,
            user_id,
            perms,
            schemas.ActivityIn(
                kind=task_kind,
                subject=p.title,
                description=f"Added with {SOURCE_LABEL}"
                + (" (prepared by its rules, without AI)." if row.source == "rules" else "."),
                leadId=str(p.lead_id) if p.lead_id else None,
                dealId=str(p.deal_id) if p.deal_id else None,
                contactId=str(contact_id) if contact_id else None,
                dueAt=p.due_at,
                assignedTo=str(p.owner_id) if p.owner_id else None,
            ),
            source=made_by,
        )
        return {
            "record_kind": "task",
            "record_id": made.id,
            "href": "/activities",
            "label": made.subject,
        }
    if isinstance(p, LogActivity):
        contact_id = p.contact_id or await contact_of(p.lead_id, p.deal_id)
        log_kind = "note" if p.kind == "whatsapp" else p.kind
        about = await _about(db, await asker_for(db, actor, scope), p) or ""
        name = about.split(" (")[0]
        subject = (
            f"WhatsApp chat with {name}"
            if p.kind == "whatsapp"
            else f"{KIND_WORDS[p.kind]} with {name}"
            if p.kind != "note"
            else "Note"
        )
        made = await activities.create_activity(
            db,
            tenant_id,
            user_id,
            perms,
            schemas.ActivityIn(
                kind=log_kind,
                subject=subject[:500],
                description=p.text,
                leadId=str(p.lead_id) if p.lead_id else None,
                dealId=str(p.deal_id) if p.deal_id else None,
                contactId=str(contact_id) if contact_id else None,
                dueAt=p.happened_at,
                outcome=p.outcome if log_kind != "note" else None,
                done=True,
            ),
            source=made_by,
        )
        href = (
            f"/deals/{p.deal_id}"
            if p.deal_id
            else f"/leads/{p.lead_id}"
            if p.lead_id
            else "/activities"
        )
        return {
            "record_kind": "note" if log_kind == "note" else "activity",
            "record_id": made.id,
            "href": href,
            "label": subject,
        }
    if isinstance(p, CreateLead):
        lead, _ = await service.create_manual_lead(
            db,
            tenant_id,
            user_id,
            perms,
            schemas.ManualLeadIn(
                name=p.name,
                phone=p.phone,
                email=p.email,
                company=p.company,
                requirement=p.requirement,
                ownerId=str(p.owner_id) if p.owner_id else None,
            ),
            f"ai-action-{row.id}",
            crm_id=p.crm_id,
            source=p.source or "manual",
            source_label=p.source_detail or SOURCE_LABEL,
        )
        return {
            "record_kind": "lead",
            "record_id": lead.id,
            "href": f"/leads/{lead.id}",
            "label": lead.contactName or p.name,
        }
    if isinstance(p, MoveDealStage):
        deal, _lead, _contact, _owner = await deals.get(db, actor, p.deal_id)
        out_deal = await deals.update(
            db,
            actor,
            deal.id,
            schemas.DealUpdate(
                version=deal.version,
                name=deal.name,
                amount=deal.amount,
                stage=p.stage,
                expectedCloseAt=deal.expected_close_at,
                lostCategory=lost_category(p.lost_reason) if p.stage == "lost" else None,
                lostReason=p.lost_reason if p.stage == "lost" else "",
            ),
        )
        return {
            "record_kind": "deal",
            "record_id": out_deal.id,
            "href": f"/deals/{deal.id}",
            "label": deal.name,
        }
    if isinstance(p, MoveLeadStage):
        lost = p.stage == "lost"
        lead_out = await service.update_lead(
            db,
            tenant_id,
            user_id,
            perms,
            p.lead_id,
            schemas.LeadUpdate(
                stage=p.stage,
                lostCategory=lost_category(p.lost_reason) if lost else None,
                lostReason=p.lost_reason if lost else "",
            ),
        )
        return {
            "record_kind": "lead",
            "record_id": lead_out.id,
            "href": f"/leads/{p.lead_id}",
            "label": lead_out.contactName or f"Lead #{p.lead_id}",
        }
    if isinstance(p, AssignLead):
        if "leads:assign" not in perms:
            raise ApiError("forbidden", "Only managers hand leads to someone else.", 403)
        await service.assign_leads(
            db,
            tenant_id,
            user_id,
            perms,
            schemas.AssignIn(leadIds=[str(p.lead_id)], ownerId=str(p.owner_id)),
        )
        rec = await lead_rec(db, scope, p.lead_id)
        return {
            "record_kind": "lead",
            "record_id": p.lead_id,
            "href": f"/leads/{p.lead_id}",
            "label": rec.name if rec else f"Lead #{p.lead_id}",
        }
    assert isinstance(p, UpdateLead)
    fields: dict[str, Any] = {}
    if p.requirement is not None:
        fields["requirement"] = p.requirement
    if p.company is not None:
        fields["company"] = p.company
    if p.email is not None:
        fields["email"] = p.email
    label = f"Lead #{p.lead_id}"
    if fields:
        lead_out = await service.update_lead(
            db, tenant_id, user_id, perms, p.lead_id, schemas.LeadUpdate(**fields)
        )
        label = lead_out.contactName or label
    if p.next_follow_up_on is not None:
        # The same path as writing a follow-up on the lead: its date and its follow-up task.
        await service.add_note(
            db,
            tenant_id,
            user_id,
            perms,
            p.lead_id,
            schemas.NoteIn(
                body=f"Next follow-up set for {p.next_follow_up_on.strftime('%-d %b %Y')}"
                f" with {SOURCE_LABEL}.",
                nextFollowUpOn=p.next_follow_up_on,
            ),
        )
    if p.tags:
        await service._visible_lead(db, tenant_id, user_id, perms, p.lead_id)
        for name in p.tags:
            tag_id = await db.scalar(
                select(CrmTag.id).where(
                    CrmTag.tenant_id == tenant_id, func.lower(CrmTag.name) == name.casefold()
                )
            )
            if tag_id is None:
                raise ApiError("not_found", f"There is no tag called “{name}”.", 404)
            await tags.tag_lead(db, tenant_id, user_id, p.lead_id, int(tag_id))
    rec = await lead_rec(db, scope, p.lead_id)
    return {
        "record_kind": "lead",
        "record_id": p.lead_id,
        "href": f"/leads/{p.lead_id}",
        "label": rec.name if rec else label,
    }
