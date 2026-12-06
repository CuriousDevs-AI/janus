"""Turning mapped rows into Janus records: the same code runs the dry-run preview (nothing is
written but the row report) and the real import (records, plus a link for each so the import can
be undone and later rows can find what earlier rows made).

What each object becomes:
- companies: an account (GSTIN, state, terms) and one person in it (the contact person, or the
  company itself) with a lead filed as a customer, so the company shows in Customers.
- customers: a person (contact) in their company's account, with a lead filed as a customer
  ("converted" by default) in the chosen CRM.
- leads: a person and an open lead at the mapped stage.
- deals: a deal on its own lead for the customer it names (by the old system's id, phone, email
  or company).
- activities: calls, meetings, tasks and emails become activities; notes become notes on the
  lead (or the customer when there is no lead).

Duplicates are found by phone and email (and the old system's id): "merge" fills in what Janus
does not have yet and never overwrites; "skip" leaves the existing record alone.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import User
from janus_api.core import gst
from janus_api.core.errors import ProcessingError
from janus_api.core.security import now
from janus_api.crm.accounts import name_key
from janus_api.crm.crm_workspace import DEFAULT_STAGES
from janus_api.crm.deals import FORECAST_CATEGORY_FROM_STAGE
from janus_api.crm.models import (
    Activity,
    Contact,
    CrmAccount,
    CrmWorkspace,
    Deal,
    Lead,
)
from janus_api.crm.service import normalize_phone
from janus_api.imports.fields import FIELDS, JOINED, SYSTEMS
from janus_api.imports.models import DataImport, DataImportIssue, DataImportLink
from janus_api.org.models import Membership
from janus_api.sources.models import IngestReceipt

IST = ZoneInfo("Asia/Kolkata")
MAX_ISSUES = 20_000
EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]{2,}$")
GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$")

LEAD_STAGES = ("new", "contacted", "qualified", "converted", "lost")
LEAD_WORDS: dict[str, tuple[str, ...]] = {
    "lost": (
        "lost",
        "junk",
        "not qualified",
        "unqualified",
        "disqualified",
        "not interested",
        "dead",
        "closed lost",
        "invalid",
        "spam",
        "duplicate",
        "wrong number",
        "closedlost",
        "do not contact",
        "dnc",
    ),
    "converted": (
        "converted",
        "won",
        "customer",
        "closed won",
        "closedwon",
        "enrolled",
        "admission",
        "admitted",
        "evangelist",
        "paid",
    ),
    "qualified": (
        "qualified",
        "pre-qualified",
        "prequalified",
        "hot",
        "warm",
        "interested",
        "sql",
        "mql",
        "salesqualifiedlead",
        "marketingqualifiedlead",
        "opportunity",
        "application",
        "applied",
        "demo",
        "proposal",
        "negotiation",
    ),
    "contacted": (
        "contacted",
        "attempted",
        "attempted to contact",
        "contact in future",
        "follow up",
        "followup",
        "follow-up",
        "in progress",
        "working",
        "callback",
        "call back",
        "connected",
        "open_deal",
        "in_progress",
        "attempted_to_contact",
        "connected",
    ),
    "new": ("new", "open", "not contacted", "fresh", "untouched", "naya", "subscriber", "lead"),
}
ACTIVITY_WORDS: dict[str, tuple[str, ...]] = {
    "note": ("note", "notes", "comment", "remark"),
    "call": ("call", "phone", "calls", "outbound call", "inbound call"),
    "meeting": ("meeting", "event", "events", "appointment", "visit", "demo", "meetings"),
    "email": ("email", "e-mail", "mail"),
    "task": ("task", "tasks", "to-do", "todo", "follow up", "follow-up"),
}
DONE_WORDS = ("completed", "complete", "done", "closed", "finished", "held", "yes", "true")


class RowError(Exception):
    """This row cannot be imported; the message says why, in plain words."""


class RowSkip(Exception):
    """This row was left out on purpose (a duplicate, with "skip" chosen)."""


# ── Reading values ────────────────────────────────────────────────────────────────────────────


def values_of(
    headers: list[str], mapping: dict[str, str], cells: list[str], obj: str
) -> dict[str, str]:
    allowed = FIELDS.get(obj, ())
    out: dict[str, str] = {}
    for index, header in enumerate(headers):
        target = mapping.get(header) or ""
        if not target or target not in allowed or index >= len(cells):
            continue
        value = (cells[index] or "").strip()
        if not value:
            continue
        if target in JOINED:
            label = header if target in ("notes", "body") and target in out else ""
            piece = f"{label}: {value}" if label else value
            out[target] = f"{out[target]}\n{piece}" if target in out else piece
        elif target not in out:
            out[target] = value
    return out


def clean(text: str | None, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def parse_phone(raw: str | None) -> tuple[str | None, str | None]:
    """(E.164, warning). Several numbers in one cell: the first that is valid."""
    if not raw:
        return None, None
    for piece in re.split(r"[,/;|]|\s{2,}", raw):
        piece = piece.strip()
        if not piece:
            continue
        digits = re.sub(r"[^\d+]", "", piece)
        if digits.startswith("0") and not digits.startswith("00") and len(digits) == 11:
            digits = digits[1:]
        try:
            phone = normalize_phone(digits or piece)
        except ProcessingError:
            continue
        if phone:
            return phone, None
    return None, f"Phone {raw[:40]!r} is not a valid number, so it was left out."


def parse_email(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    for piece in re.split(r"[,;\s]+", raw):
        piece = piece.strip().strip("<>").casefold()
        if piece and len(piece) <= 320 and EMAIL.match(piece):
            return piece, None
    return None, f"Email {raw[:60]!r} is not a valid address, so it was left out."


_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d-%b-%y",
    "%Y/%m/%d",
    "%m/%d/%Y",
)
_TIME_FORMATS = ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p", "%I:%M%p")


def parse_datetime(raw: str | None) -> datetime | None:
    """A date or date-time from the usual export formats; day first (Indian style) when it is
    ambiguous. A time without a zone is read as India time."""
    if not raw:
        return None
    text = raw.strip()
    if re.fullmatch(r"\d{5}(\.\d+)?", text):
        serial = float(text)
        if 20000 < serial < 80000:  # an Excel date number
            return datetime(1899, 12, 30, tzinfo=IST) + timedelta(days=serial)
    iso = text.replace("Z", "+00:00")
    try:
        value = datetime.fromisoformat(iso)
        return value if value.tzinfo else value.replace(tzinfo=IST)
    except ValueError:
        pass
    text = re.sub(r"\s+", " ", text)
    for date_format in _DATE_FORMATS:
        for time_format in ("", *_TIME_FORMATS):
            pattern = f"{date_format} {time_format}" if time_format else date_format
            try:
                return datetime.strptime(text, pattern).replace(tzinfo=IST)
            except ValueError:
                continue
    return None


def parse_date(raw: str | None) -> date | None:
    value = parse_datetime(raw)
    return value.astimezone(IST).date() if value else None


def parse_amount(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    text = raw.strip().casefold().replace(",", "")
    text = re.sub(r"(₹|rs\.?|inr|/-)", "", text).strip()
    factor = Decimal(1)
    for suffix, times in (
        ("crore", 10**7),
        ("cr", 10**7),
        ("lakhs", 10**5),
        ("lakh", 10**5),
        ("lacs", 10**5),
        ("lac", 10**5),
        ("l", 10**5),
        ("k", 10**3),
    ):
        if text.endswith(suffix):
            text, factor = text[: -len(suffix)].strip(), Decimal(times)
            break
    try:
        value = Decimal(text) * factor
    except InvalidOperation:
        return None
    if value < 0 or value >= Decimal("1e12"):
        return None
    return value.quantize(Decimal("0.01"))


def parse_gstin(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    value = re.sub(r"\s+", "", raw).upper()
    if GSTIN.match(value):
        return value, None
    return None, f"GSTIN {raw[:20]!r} is not a valid GSTIN, so it was left out."


def place_of_supply(gstin: str | None, state: str | None) -> str | None:
    code = gst.state_code(gstin, state)
    if code:
        return gst.state_label(code)
    return clean(state, 60) or None


def person_name(values: dict[str, str]) -> str:
    name = values.get("name") or " ".join(
        p for p in (values.get("first_name"), values.get("last_name")) if p
    )
    return clean(name, 160)


def lead_stage(value: str | None, overrides: dict[str, str]) -> str:
    if not value:
        return "new"
    k = value.strip().casefold()
    chosen = overrides.get(k)
    if chosen in LEAD_STAGES:
        return chosen
    plain = k.replace("_", " ")
    for stage, words in LEAD_WORDS.items():
        if k in words or plain in words:
            return stage
    for stage, words in LEAD_WORDS.items():
        if any(w in plain for w in words if len(w) > 3):
            return stage
    return "new"


def deal_stage(
    value: str | None, overrides: dict[str, str], stages: list[dict[str, Any]], win: str
) -> str:
    keys = [str(s["key"]) for s in stages]
    first = keys[0] if keys else "new"
    if not value:
        return first
    k = value.strip().casefold()
    chosen = overrides.get(k)
    if chosen in keys:
        return str(chosen)
    plain = re.sub(r"[_\-]+", " ", k)
    for stage in stages:
        if plain in (str(stage["key"]).casefold(), str(stage["label"]).casefold()):
            return str(stage["key"])
    compact = plain.replace(" ", "")
    if compact in ("closedwon", "won", "dealwon", "win") and win in keys:
        return win
    if compact in ("closedlost", "lost", "deallost", "dead") and "lost" in keys:
        return "lost"
    for stage in stages:
        label = str(stage["label"]).casefold()
        if len(label) > 3 and (label in plain or plain in label):
            return str(stage["key"])
    return first


def activity_kind(value: str | None, default: str = "note") -> str:
    if not value:
        return default
    k = value.strip().casefold()
    for kind, words in ACTIVITY_WORDS.items():
        if k in words:
            return kind
    for kind, words in ACTIVITY_WORDS.items():
        if any(w in k for w in words):
            return kind
    return default


# ── Context ───────────────────────────────────────────────────────────────────────────────────


@dataclass
class Member:
    user_id: int
    name: str
    email: str


@dataclass
class PartStats:
    created: int = 0
    merged: int = 0
    skipped: int = 0
    errors: int = 0
    warnings: int = 0
    owners: Counter[str] = field(default_factory=Counter)
    stages: Counter[str] = field(default_factory=Counter)

    def as_dict(self) -> dict[str, Any]:
        return {
            "created": self.created,
            "merged": self.merged,
            "skipped": self.skipped,
            "errors": self.errors,
            "warnings": self.warnings,
        }


@dataclass
class Ctx:
    db: AsyncSession
    imp: DataImport
    apply: bool
    members: list[Member]
    stages: list[dict[str, Any]]
    win_stage: str
    phase: str
    stats: dict[int, PartStats] = field(default_factory=dict)
    issues: int = 0
    # Dry run only: what earlier rows of this import would have made.
    seen_people: set[str] = field(default_factory=set)
    seen_ext: set[str] = field(default_factory=set)
    seen_accounts: set[str] = field(default_factory=set)
    made: Counter[str] = field(default_factory=Counter)

    @property
    def tenant_id(self) -> int:
        return self.imp.tenant_id

    @property
    def options(self) -> dict[str, Any]:
        return self.imp.options or {}

    @property
    def merge(self) -> bool:
        return bool(self.options.get("dedupe", "merge") != "skip")

    @property
    def system_name(self) -> str:
        spec = SYSTEMS.get(self.imp.system)
        return spec.name if spec else self.imp.system

    def stat(self, part: int) -> PartStats:
        return self.stats.setdefault(part, PartStats())


async def load_context(db: AsyncSession, imp: DataImport, *, apply: bool) -> Ctx:
    rows = (
        await db.execute(
            select(User.id, User.name, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.tenant_id == imp.tenant_id, Membership.status == "active")
        )
    ).all()
    members = [Member(int(r[0]), str(r[1] or ""), str(r[2] or "")) for r in rows]
    crm = await db.scalar(
        select(CrmWorkspace).where(
            CrmWorkspace.tenant_id == imp.tenant_id, CrmWorkspace.id == imp.crm_id
        )
    )
    stages = list(crm.pipeline_stages) if crm and crm.pipeline_stages else list(DEFAULT_STAGES)
    return Ctx(
        db=db,
        imp=imp,
        apply=apply,
        members=members,
        stages=stages,
        win_stage=crm.win_stage if crm else "won",
        phase="import" if apply else "preview",
    )


def owner_auto(ctx: Ctx, value: str) -> int | None:
    k = value.strip().casefold()
    if not k:
        return None
    for m in ctx.members:
        if m.email and m.email.casefold() == k:
            return m.user_id
    for m in ctx.members:
        if m.name and m.name.strip().casefold() == k:
            return m.user_id
    return None


def default_owner(ctx: Ctx) -> int | None:
    chosen = ctx.options.get("defaultOwnerId")
    if chosen == "none":
        return None
    if chosen not in (None, "", "me"):
        try:
            uid = int(str(chosen))
        except (TypeError, ValueError):
            uid = 0
        if any(m.user_id == uid for m in ctx.members):
            return uid
    return ctx.imp.created_by


def resolve_owner(ctx: Ctx, part: int, value: str | None, warnings: list[str]) -> int | None:
    if not value:
        return default_owner(ctx)
    ctx.stat(part).owners[value.strip()[:120]] += 1
    mapped = (ctx.options.get("ownerMap") or {}).get(value.strip().casefold())
    if mapped not in (None, ""):
        if mapped == "none":
            return None
        try:
            uid = int(str(mapped))
        except (TypeError, ValueError):
            uid = 0
        if any(m.user_id == uid for m in ctx.members):
            return uid
    auto = owner_auto(ctx, value)
    if auto is not None:
        return auto
    warnings.append(
        f"Owner {value[:60]!r} is not a member of this company; the record went to the default "
        "owner."
    )
    return default_owner(ctx)


def stage_overrides(ctx: Ctx, obj: str) -> dict[str, str]:
    raw = (ctx.options.get("stageMap") or {}).get(obj) or {}
    return {str(k).strip().casefold(): str(v) for k, v in raw.items()}


# ── Lookups ───────────────────────────────────────────────────────────────────────────────────


def _people_keys(phone: str | None, email: str | None) -> list[str]:
    return [*([f"p:{phone}"] if phone else []), *([f"e:{email}"] if email else [])]


async def find_contact(ctx: Ctx, phone: str | None, email: str | None) -> Contact | bool | None:
    """The existing person with this phone or email (a Contact; True in a dry run for one an
    earlier row would make), or None. Two different people: a RowError."""
    if not phone and not email:
        return None
    clauses = [
        *([Contact.phone_e164 == phone] if phone else []),
        *([Contact.email == email] if email else []),
    ]
    found = list(
        (
            await ctx.db.scalars(
                select(Contact).where(Contact.tenant_id == ctx.tenant_id, or_(*clauses)).limit(2)
            )
        ).all()
    )
    if len(found) > 1:
        raise RowError(
            "Its phone and email belong to two different customers in Janus; merge them in "
            "Customers, then import this row again."
        )
    if found:
        contact = found[0]
        if (phone and contact.phone_e164 and contact.phone_e164 != phone) or (
            email and contact.email and contact.email != email
        ):
            raise RowError(
                "Its phone or email matches a customer whose other detail is different; check "
                "the row against Customers."
            )
        return contact
    if not ctx.apply and any(k in ctx.seen_people for k in _people_keys(phone, email)):
        return True
    return None


async def find_external(ctx: Ctx, external_id: str | None) -> dict[str, int]:
    """Records earlier imports from this system made or matched for this id: {table: id}."""
    if not external_id:
        return {}
    rows = (
        await ctx.db.execute(
            select(DataImportLink.record_table, DataImportLink.record_id).where(
                DataImportLink.tenant_id == ctx.tenant_id,
                DataImportLink.system == ctx.imp.system,
                DataImportLink.external_id == external_id[:120],
            )
        )
    ).all()
    out = {str(t): int(i) for t, i in rows}
    if not out and not ctx.apply and external_id in ctx.seen_ext:
        return {"seen": 0}
    return out


def link(
    ctx: Ctx,
    obj: str,
    table: str,
    record_id: int,
    external_id: str | None = None,
    *,
    created: bool = True,
    filled: dict[str, list[Any]] | None = None,
) -> None:
    ctx.made[table] += 1 if created else 0
    ctx.db.add(
        DataImportLink(
            tenant_id=ctx.tenant_id,
            import_id=ctx.imp.id,
            system=ctx.imp.system,
            object=obj,
            external_id=external_id[:120] if external_id else None,
            record_table=table,
            record_id=record_id,
            created=created,
            filled=filled,
        )
    )


def joins_another_name(
    ctx: Ctx,
    existing: Contact | bool | None,
    by_id: bool,
    phone: str | None,
    name: str,
    company: str | None,
    warnings: list[str],
    kept_on: str,
) -> str:
    """A row that joins a customer under another name may be a different person sharing a
    number: warn whom it joins and by what, and return the row's differing name and company
    for the note ("" when they agree; an empty field on the customer is filled, no difference)."""
    if not isinstance(existing, Contact):
        return ""
    imported_as = ", ".join(
        mine
        for mine, theirs in ((name, existing.name), (company, existing.company))
        if mine and theirs and mine.casefold() != theirs.casefold()
    )
    if imported_as:
        key = (
            f"its ID in {ctx.system_name}"
            if by_id
            else ("phone" if phone and existing.phone_e164 == phone else "email")
        )
        warnings.append(
            f"Joins {existing.name}{f' ({existing.company})' if existing.company else ''} by "
            f"{key}, but the row says {imported_as}; kept on the {kept_on}'s note."
        )
    return imported_as


def fill(record: Any, changes: dict[str, Any]) -> dict[str, list[Any]]:
    """Fills only empty fields; returns {field: [old, new]} for what changed (for undo)."""
    filled: dict[str, list[Any]] = {}
    for name, value in changes.items():
        if value in (None, ""):
            continue
        old = getattr(record, name)
        if old in (None, ""):
            setattr(record, name, value)
            filled[name] = [old, value if not isinstance(value, Decimal) else str(value)]
    return filled


async def account_for(
    ctx: Ctx,
    obj: str,
    name: str,
    gstin: str | None,
    extra: dict[str, Any] | None = None,
    external_id: str | None = None,
) -> tuple[CrmAccount | None, bool]:
    """The account for this company (by its old id, GSTIN, then name), made when new.
    Returns (account, created). In a dry run, (None, created)."""
    name = clean(name, 200)
    if not name:
        return None, False
    k = name_key(name)
    account = None
    by_ext = await find_external(ctx, external_id) if external_id else {}
    if by_ext.get("crm_accounts"):
        account = await ctx.db.get(CrmAccount, by_ext["crm_accounts"])
    if account is None and gstin:
        account = await ctx.db.scalar(
            select(CrmAccount)
            .where(CrmAccount.tenant_id == ctx.tenant_id, CrmAccount.gstin == gstin)
            .limit(1)
        )
    if account is None:
        account = await ctx.db.scalar(
            select(CrmAccount).where(
                CrmAccount.tenant_id == ctx.tenant_id, CrmAccount.name_key == k
            )
        )
    if not ctx.apply:
        if account is not None or k in ctx.seen_accounts or (gstin and gstin in ctx.seen_accounts):
            return None, False
        ctx.seen_accounts.update({k, *([gstin] if gstin else [])})
        return None, True
    if account is not None:
        return account, False
    account = CrmAccount(
        tenant_id=ctx.tenant_id,
        name=name,
        name_key=k,
        gstin=gstin,
        created_by=ctx.imp.created_by,
        **(extra or {}),
    )
    ctx.db.add(account)
    await ctx.db.flush()
    link(ctx, obj, "crm_accounts", account.id, external_id)
    return account, True


async def new_lead(
    ctx: Ctx,
    obj: str,
    part: int,
    number: int,
    contact: Contact,
    *,
    stage: str,
    owner_id: int | None,
    requirement: str = "",
    campaign: str | None = None,
    created_at: datetime | None = None,
    follow_up: date | None = None,
    lost_reason: str = "",
    external_id: str | None = None,
    tag: str = "",
) -> Lead:
    receipt_key = f"import:{ctx.imp.id}:{part}:{number}{tag}"
    receipt = IngestReceipt(
        tenant_id=ctx.tenant_id,
        connection_id=ctx.imp.receipt_connection_id,
        idempotency_key=receipt_key,
        payload_hash=hashlib.sha256(receipt_key.encode()).hexdigest(),
        received_day=now().date(),
    )
    ctx.db.add(receipt)
    await ctx.db.flush()
    link(ctx, obj, "ingest_receipts", receipt.id)
    when = created_at if created_at and created_at <= now() else None
    lead = Lead(
        tenant_id=ctx.tenant_id,
        crm_id=ctx.imp.crm_id,
        contact_id=contact.id,
        receipt_id=receipt.id,
        owner_id=owner_id,
        source="csv_import",
        stage=stage,
        source_label=f"Imported from {ctx.system_name}"[:120],
        requirement=requirement[:4000],
        campaign=clean(campaign, 200) or None,
        next_follow_up_on=follow_up,
    )
    if when:
        lead.created_at = when
        lead.last_activity_at = when
    if stage == "lost":
        lead.lost_category, lead.lost_reason = "other", (lost_reason or "Imported as lost")[:1000]
        lead.lost_at = when or now()
    ctx.db.add(lead)
    await ctx.db.flush()
    link(ctx, obj, "leads", lead.id, external_id)
    return lead


def _note(
    ctx: Ctx,
    *,
    body: str,
    contact_id: int,
    lead_id: int | None,
    when: datetime | None,
    author: int | None,
) -> Activity:
    """A note in the one notes store (crm/notes.py): a crm_activities row of kind 'note'."""
    by = author if author is not None else ctx.imp.created_by
    note = Activity(
        tenant_id=ctx.tenant_id,
        kind="note",
        subject="Imported note",
        description=body,
        lead_id=lead_id,
        contact_id=contact_id,
        owner_id=by,
        assigned_to=by,
        created_by=by,
        completed_by=by,
        completed_at=when if when and when <= now() else now(),
        source="import",
        crm_id=ctx.imp.crm_id,
    )
    if when and when <= now():
        note.created_at = when
    return note


async def lead_note(
    ctx: Ctx,
    obj: str,
    lead_id: int,
    body: str,
    when: datetime | None = None,
    author: int | None = None,
    external_id: str | None = None,
) -> None:
    lead = await ctx.db.get(Lead, lead_id)
    assert lead is not None and lead.tenant_id == ctx.tenant_id
    note = _note(
        ctx, body=body[:2000], contact_id=lead.contact_id, lead_id=lead_id, when=when, author=author
    )
    ctx.db.add(note)
    await ctx.db.flush()
    link(ctx, obj, "crm_activities", note.id, external_id)


async def customer_note(
    ctx: Ctx,
    obj: str,
    contact_id: int,
    body: str,
    when: datetime | None = None,
    author: int | None = None,
    external_id: str | None = None,
) -> None:
    note = _note(
        ctx, body=body[:4000], contact_id=contact_id, lead_id=None, when=when, author=author
    )
    ctx.db.add(note)
    await ctx.db.flush()
    link(ctx, obj, "crm_activities", note.id, external_id)


async def lead_in_crm(ctx: Ctx, contact_id: int, *, open_only: bool) -> Lead | None:
    query = select(Lead).where(
        Lead.tenant_id == ctx.tenant_id,
        Lead.contact_id == contact_id,
        Lead.crm_id == ctx.imp.crm_id,
    )
    if open_only:
        query = query.where(Lead.stage.not_in(("converted", "lost")))
    lead: Lead | None = await ctx.db.scalar(query.order_by(Lead.id.desc()).limit(1))
    return lead


def identity(values: dict[str, str], warnings: list[str]) -> tuple[str | None, str | None]:
    phone, warn = parse_phone(values.get("phone"))
    if warn:
        warnings.append(warn)
    email, warn = parse_email(values.get("email"))
    if warn:
        warnings.append(warn)
    return phone, email


def remember(ctx: Ctx, phone: str | None, email: str | None, external_id: str | None) -> None:
    if not ctx.apply:
        ctx.seen_people.update(_people_keys(phone, email))
        if external_id:
            ctx.seen_ext.add(external_id)


# ── Objects ───────────────────────────────────────────────────────────────────────────────────


async def do_lead(
    ctx: Ctx, part: int, number: int, values: dict[str, str], warnings: list[str]
) -> str:
    phone, email = identity(values, warnings)
    ext = values.get("external_id")
    if not phone and not email:
        raise RowError("No valid phone number or email, so Janus cannot reach this lead.")
    linked = await find_external(ctx, ext)
    existing: Contact | bool | None = None
    if linked.get("contacts"):
        existing = await ctx.db.get(Contact, linked["contacts"])
    elif "seen" in linked:
        existing = True
    if existing is None:
        existing = await find_contact(ctx, phone, email)
    if existing is not None and not ctx.merge:
        raise RowSkip(f"Already in Janus ({phone or email}); skipped as you chose.")
    name = person_name(values)
    company = clean(values.get("company"), 200)
    imported_as = joins_another_name(
        ctx, existing, bool(linked.get("contacts")), phone, name, company, warnings, "lead"
    )
    stage_value = values.get("stage")
    if stage_value:
        ctx.stat(part).stages[stage_value.strip()[:80]] += 1
    stage = lead_stage(stage_value, stage_overrides(ctx, "leads"))
    owner_id = resolve_owner(ctx, part, values.get("owner"), warnings)
    requirement = "\n".join(
        p
        for p in (
            values.get("requirement"),
            f"Product: {values['product']}" if values.get("product") else "",
            f"Source in {ctx.system_name}: {values['source_detail']}"
            if values.get("source_detail")
            else "",
            f"City: {values['city']}" if values.get("city") else "",
        )
        if p
    )
    remember(ctx, phone, email, ext)
    if not ctx.apply:
        return "merged" if existing is not None else "created"
    created = existing is None
    if isinstance(existing, Contact):
        contact = existing
        filled = fill(
            contact, {"name": name, "company": company, "phone_e164": phone, "email": email}
        )
        if filled:
            link(ctx, "leads", "contacts", contact.id, None, created=False, filled=filled)
        if ext:
            link(ctx, "leads", "contacts", contact.id, ext, created=False)
        open_lead = await lead_in_crm(ctx, contact.id, open_only=True)
        if open_lead is not None:
            body = (
                f"Imported again from {ctx.system_name}."
                + (f" Imported as {imported_as}." if imported_as else "")
                + (f" {requirement}" if requirement else "")
            )
            await lead_note(ctx, "leads", open_lead.id, body)
            if ext:
                link(ctx, "leads", "leads", open_lead.id, ext, created=False)
            return "merged"
    else:
        contact = Contact(
            tenant_id=ctx.tenant_id, name=name, phone_e164=phone, email=email, company=company
        )
        ctx.db.add(contact)
        await ctx.db.flush()
        link(ctx, "leads", "contacts", contact.id, ext)
        if company:
            account, _ = await account_for(ctx, "leads", company, None)
            contact.account_id = account.id if account else None
    lead = await new_lead(
        ctx,
        "leads",
        part,
        number,
        contact,
        stage=stage,
        owner_id=owner_id,
        requirement=requirement,
        campaign=values.get("campaign"),
        created_at=parse_datetime(values.get("created_at")),
        follow_up=parse_date(values.get("follow_up_on")),
        lost_reason=values.get("lost_reason", ""),
        external_id=ext,
    )
    await import_consent(ctx, contact, values)
    if imported_as:
        await lead_note(ctx, "leads", lead.id, f"Imported from {ctx.system_name} as {imported_as}.")
    if values.get("notes"):
        await lead_note(ctx, "leads", lead.id, values["notes"])
    return "created" if created else "merged"


async def import_consent(ctx: Ctx, contact: Contact, values: dict[str, str]) -> None:
    """A row's consent columns (yes / no) go into the consent log (DPDP). An empty cell says
    nothing; "no" is recorded as a withdrawal, so sends that need consent skip the person."""
    from janus_api.privacy import consent as consent_log

    pairs = (("email_consent", "marketing_email"), ("whatsapp_consent", "whatsapp"))
    for field_name, purpose in pairs:
        raw = (values.get(field_name) or "").strip()
        if not raw:
            continue
        if consent_log.is_yes(raw):
            action = "granted"
        elif raw.casefold() in {"no", "n", "false", "0", "nahi", "off"}:
            action = "withdrawn"
        else:
            continue
        await consent_log.record_many(
            ctx.db,
            contact,
            [purpose],
            action,
            "import",
            note=f"Imported from {ctx.system_name}"[:300],
            stop_sequences=False,
        )


async def do_customer(
    ctx: Ctx, part: int, number: int, values: dict[str, str], warnings: list[str]
) -> str:
    phone, email = identity(values, warnings)
    ext = values.get("external_id")
    name = person_name(values)
    if not phone and not email and not name:
        raise RowError("No name, phone number or email.")
    if not phone and not email:
        warnings.append("No phone or email: imported, but Janus cannot check it for duplicates.")
    linked = await find_external(ctx, ext)
    existing: Contact | bool | None = None
    if linked.get("contacts"):
        existing = await ctx.db.get(Contact, linked["contacts"])
    elif "seen" in linked:
        existing = True
    if existing is None:
        existing = await find_contact(ctx, phone, email)
    if existing is not None and not ctx.merge:
        raise RowSkip(f"Already in Janus ({phone or email or name}); skipped as you chose.")
    gstin, warn = parse_gstin(values.get("gstin"))
    if warn:
        warnings.append(warn)
    owner_id = resolve_owner(ctx, part, values.get("owner"), warnings)
    company = clean(values.get("company"), 200)
    company_ext = values.get("company_external_id")
    imported_as = joins_another_name(
        ctx, existing, bool(linked.get("contacts")), phone, name, company, warnings, "customer"
    )
    remember(ctx, phone, email, ext)
    if not ctx.apply:
        if company_ext and not await find_external(ctx, company_ext):
            warnings.append(
                f"No company with id {company_ext[:40]!r} was imported from "
                f"{ctx.system_name}; the customer came in without it."
            )
        return "merged" if existing is not None else "created"
    account: CrmAccount | None = None
    if company_ext:
        found = await find_external(ctx, company_ext)
        if found.get("crm_accounts"):
            account = await ctx.db.get(CrmAccount, found["crm_accounts"])
            company = company or (account.name if account else "")
    if account is None and company:
        account, _ = await account_for(ctx, "customers", company, None)
    pos = place_of_supply(gstin, values.get("state"))
    created = not isinstance(existing, Contact)
    if isinstance(existing, Contact):
        contact = existing
        filled = fill(
            contact,
            {
                "name": name,
                "company": company,
                "phone_e164": phone,
                "email": email,
                "gstin": gstin,
                "place_of_supply": pos,
                "account_id": account.id if account else None,
            },
        )
        if filled:
            link(ctx, "customers", "contacts", contact.id, None, created=False, filled=filled)
        if ext:
            link(ctx, "customers", "contacts", contact.id, ext, created=False)
    else:
        contact = Contact(
            tenant_id=ctx.tenant_id,
            name=name,
            phone_e164=phone,
            email=email,
            company=company,
            gstin=gstin,
            place_of_supply=pos,
            account_id=account.id if account else None,
        )
        ctx.db.add(contact)
        await ctx.db.flush()
        link(ctx, "customers", "contacts", contact.id, ext)
    if account is not None and gstin and not account.gstin:
        filled = fill(account, {"gstin": gstin, "place_of_supply": pos})
        if filled:
            link(ctx, "customers", "crm_accounts", account.id, None, created=False, filled=filled)
    if created or await lead_in_crm(ctx, contact.id, open_only=False) is None:
        stage = ctx.options.get("customerStage") or "converted"
        await new_lead(
            ctx,
            "customers",
            part,
            number,
            contact,
            stage=stage if stage in LEAD_STAGES else "converted",
            owner_id=owner_id,
            requirement=f"Customer imported from {ctx.system_name}.",
            created_at=parse_datetime(values.get("created_at")),
        )
    extra = "\n".join(
        p
        for p in (
            f"Imported from {ctx.system_name} as {imported_as}." if imported_as else "",
            f"Address: {values['address']}" if values.get("address") else "",
            f"City: {values['city']}" if values.get("city") else "",
            values.get("notes", ""),
        )
        if p
    )
    await import_consent(ctx, contact, values)
    if extra:
        await customer_note(ctx, "customers", contact.id, extra)
    return "created" if created else "merged"


async def do_company(
    ctx: Ctx, part: int, number: int, values: dict[str, str], warnings: list[str]
) -> str:
    name = clean(values.get("company"), 200)
    if not name:
        raise RowError("No company name.")
    ext = values.get("external_id")
    gstin, warn = parse_gstin(values.get("gstin"))
    if warn:
        warnings.append(warn)
    phone, email = identity(values, warnings)
    owner_id = resolve_owner(ctx, part, values.get("owner"), warnings)
    pos = place_of_supply(gstin, values.get("state"))
    credit = parse_amount(values.get("credit_limit"))
    extra = {
        "place_of_supply": pos,
        "industry": clean(values.get("industry"), 80),
        "website": clean(values.get("website"), 200),
        "payment_terms": clean(values.get("payment_terms"), 30) or None,
        "credit_limit": int(credit) if credit is not None else None,
        "owner_id": owner_id,
    }
    linked = await find_external(ctx, ext)
    if not ctx.apply:
        _, made = await account_for(ctx, "companies", name, gstin)
        existing = bool(linked) or not made
        if existing and not ctx.merge:
            raise RowSkip(f"{name} is already in Janus; skipped as you chose.")
        remember(ctx, phone, email, ext)
        return "merged" if existing else "created"
    account: CrmAccount | None = None
    if linked.get("crm_accounts"):
        account = await ctx.db.get(CrmAccount, linked["crm_accounts"])
    created = False
    if account is None:
        account, created = await account_for(ctx, "companies", name, gstin, extra, ext)
    elif not ctx.merge:
        raise RowSkip(f"{name} was already imported; skipped as you chose.")
    assert account is not None
    if not created:
        if not ctx.merge:
            raise RowSkip(f"{name} is already in Janus; skipped as you chose.")
        filled = fill(account, {"gstin": gstin, **extra})
        if filled:
            link(ctx, "companies", "crm_accounts", account.id, None, created=False, filled=filled)
        if ext and not linked:
            link(ctx, "companies", "crm_accounts", account.id, ext, created=False)
    person = clean(values.get("contact_person"), 160)
    contact = await find_contact(ctx, phone, email)
    if isinstance(contact, Contact):
        filled = fill(
            contact,
            {
                "account_id": account.id,
                "company": account.name,
                "gstin": gstin,
                "place_of_supply": pos,
                "name": person,
            },
        )
        if filled:
            link(ctx, "companies", "contacts", contact.id, None, created=False, filled=filled)
    else:
        has_people = await ctx.db.scalar(
            select(Contact.id)
            .where(Contact.tenant_id == ctx.tenant_id, Contact.account_id == account.id)
            .limit(1)
        )
        if has_people is not None and not (phone or email or person):
            return "created" if created else "merged"
        contact = Contact(
            tenant_id=ctx.tenant_id,
            name=person or account.name,
            phone_e164=phone,
            email=email,
            company=account.name,
            account_id=account.id,
            gstin=gstin,
            place_of_supply=pos,
        )
        ctx.db.add(contact)
        await ctx.db.flush()
        link(ctx, "companies", "contacts", contact.id)
    if await lead_in_crm(ctx, contact.id, open_only=False) is None:
        await new_lead(
            ctx,
            "companies",
            part,
            number,
            contact,
            stage="converted",
            owner_id=owner_id,
            requirement=f"Company imported from {ctx.system_name}.",
        )
    note = "\n".join(
        p
        for p in (
            f"Address: {values['address']}" if values.get("address") else "",
            f"City: {values['city']}" if values.get("city") else "",
            values.get("notes", ""),
        )
        if p
    )
    if note:
        await customer_note(ctx, "companies", contact.id, note)
    return "created" if created else "merged"


async def _deal_contact(
    ctx: Ctx, values: dict[str, str], warnings: list[str]
) -> Contact | bool | None:
    contact_ext = values.get("contact_external_id")
    if contact_ext:
        found = await find_external(ctx, contact_ext)
        if found.get("contacts"):
            return await ctx.db.get(Contact, found["contacts"])
        if "seen" in found:
            return True
    phone, email = identity(values, warnings)
    contact = await find_contact(ctx, phone, email)
    if contact is not None:
        return contact
    company_ext = values.get("company_external_id")
    account_id = None
    if company_ext:
        found = await find_external(ctx, company_ext)
        if "seen" in found:
            return True
        account_id = found.get("crm_accounts")
    company = clean(values.get("company"), 200)
    if account_id is None and company:
        account_id = await ctx.db.scalar(
            select(CrmAccount.id).where(
                CrmAccount.tenant_id == ctx.tenant_id, CrmAccount.name_key == name_key(company)
            )
        )
        if account_id is None and not ctx.apply and name_key(company) in ctx.seen_accounts:
            return True
    if account_id is not None:
        person = await ctx.db.scalar(
            select(Contact)
            .where(Contact.tenant_id == ctx.tenant_id, Contact.account_id == account_id)
            .order_by(Contact.id)
            .limit(1)
        )
        if person is not None:
            return person
    name = clean(values.get("contact_name"), 160) or company
    if not name and not phone and not email:
        return None
    if not ctx.apply:
        remember(ctx, phone, email, None)
        return False
    contact = Contact(
        tenant_id=ctx.tenant_id,
        name=name,
        phone_e164=phone,
        email=email,
        company=company,
        account_id=account_id,
    )
    ctx.db.add(contact)
    await ctx.db.flush()
    link(ctx, "deals", "contacts", contact.id)
    if company and account_id is None:
        account, _ = await account_for(ctx, "deals", company, None)
        contact.account_id = account.id if account else None
    return contact


async def do_deal(
    ctx: Ctx, part: int, number: int, values: dict[str, str], warnings: list[str]
) -> str:
    ext = values.get("external_id")
    linked = await find_external(ctx, ext)
    if linked.get("deals") or "seen" in linked:
        raise RowSkip(f"This deal was already imported from {ctx.system_name}.")
    amount = parse_amount(values.get("amount"))
    if values.get("amount") and amount is None:
        warnings.append(f"Amount {values['amount'][:30]!r} is not a number; set to ₹0.")
    stage_value = values.get("stage")
    if stage_value:
        ctx.stat(part).stages[stage_value.strip()[:80]] += 1
    stage = deal_stage(stage_value, stage_overrides(ctx, "deals"), ctx.stages, ctx.win_stage)
    owner_id = resolve_owner(ctx, part, values.get("owner"), warnings)
    contact = await _deal_contact(ctx, values, warnings)
    if contact is None:
        raise RowError(
            "The deal names no customer: map the customer's id, phone, email, name or company."
        )
    name = clean(values.get("deal_name"), 200) or (
        f"Deal for {contact.name}" if isinstance(contact, Contact) else "Imported deal"
    )
    if not ctx.apply:
        if ext:
            ctx.seen_ext.add(ext)
        return "created"
    assert isinstance(contact, Contact)
    created_at = parse_datetime(values.get("created_at"))
    lead = await new_lead(
        ctx,
        "deals",
        part,
        number,
        contact,
        stage="converted",
        owner_id=owner_id,
        requirement=name,
        created_at=created_at,
        tag="d",
    )
    close = parse_date(values.get("close_date"))
    pipeline = clean(values.get("pipeline"), 200)
    ts = now()
    deal = Deal(
        tenant_id=ctx.tenant_id,
        crm_id=ctx.imp.crm_id,
        lead_id=lead.id,
        name=name,
        amount=amount or Decimal("0"),
        stage=stage,
        expected_close_at=close,
        owner_id=owner_id,
        forecast_category=FORECAST_CATEGORY_FROM_STAGE.get(stage, "pipeline"),
        next_step=f"Pipeline in {ctx.system_name}: {pipeline}"[:500] if pipeline else None,
        version=1,
    )
    closed_on = datetime.combine(close, datetime.min.time(), tzinfo=IST) if close else None
    if stage == ctx.win_stage:
        deal.won_at = deal.closed_at = closed_on if closed_on and closed_on <= ts else ts
    elif stage == "lost":
        deal.closed_at = deal.lost_at = closed_on if closed_on and closed_on <= ts else ts
        deal.lost_category = "other"
        deal.lost_reason = (values.get("lost_reason") or "Imported as lost")[:1000]
    if created_at and created_at <= ts:
        deal.created_at = created_at
    ctx.db.add(deal)
    await ctx.db.flush()
    link(ctx, "deals", "deals", deal.id, ext)
    if values.get("notes"):
        await lead_note(ctx, "deals", lead.id, values["notes"])
    return "created"


async def _activity_target(
    ctx: Ctx, values: dict[str, str], warnings: list[str]
) -> tuple[int | None, int | None, int | None, bool]:
    """(lead id, deal id, contact id, found) for what the activity is about."""
    related = values.get("related_external_id")
    if related:
        found = await find_external(ctx, related)
        if "seen" in found:
            return None, None, None, True
        if found.get("deals"):
            deal = await ctx.db.get(Deal, found["deals"])
            if deal is not None:
                lead = await ctx.db.get(Lead, deal.lead_id)
                return deal.lead_id, deal.id, lead.contact_id if lead else None, True
        if found.get("leads"):
            lead = await ctx.db.get(Lead, found["leads"])
            if lead is not None:
                return lead.id, None, lead.contact_id, True
        if found.get("contacts"):
            lead = await lead_in_crm(ctx, found["contacts"], open_only=False)
            return (lead.id if lead else None), None, found["contacts"], True
        if found.get("crm_accounts"):
            person = await ctx.db.scalar(
                select(Contact.id)
                .where(
                    Contact.tenant_id == ctx.tenant_id,
                    Contact.account_id == found["crm_accounts"],
                )
                .order_by(Contact.id)
                .limit(1)
            )
            if person is not None:
                lead = await lead_in_crm(ctx, person, open_only=False)
                return (lead.id if lead else None), None, person, True
    phone, email = identity(values, warnings)
    contact = await find_contact(ctx, phone, email)
    if contact is True:
        return None, None, None, True
    if isinstance(contact, Contact):
        lead = await lead_in_crm(ctx, contact.id, open_only=False)
        return (lead.id if lead else None), None, contact.id, True
    return None, None, None, False


async def do_activity(
    ctx: Ctx, part: int, number: int, values: dict[str, str], warnings: list[str]
) -> str:
    ext = values.get("external_id")
    known = await find_external(ctx, ext)
    if known.keys() & {"crm_activities", "lead_notes", "customer_notes", "seen"}:
        raise RowSkip(f"This activity was already imported from {ctx.system_name}.")
    kind = activity_kind(values.get("activity_type") or ctx.options.get("activityKind"))
    subject = clean(values.get("subject"), 500)
    body = (values.get("body") or "").strip()
    if not subject and not body:
        raise RowError("No subject or text.")
    lead_id, deal_id, contact_id, found = await _activity_target(ctx, values, warnings)
    if not found:
        raise RowError(
            "Could not find the customer, lead or deal it belongs to. Import those first, or "
            "map the related record's id, phone or email."
        )
    owner_id = resolve_owner(ctx, part, values.get("owner"), warnings)
    when = parse_datetime(values.get("date"))
    if not ctx.apply:
        if ext:
            ctx.seen_ext.add(ext)
        return "created"
    if kind == "note":
        text = "\n".join(p for p in (subject, body) if p)
        if lead_id is not None:
            await lead_note(ctx, "activities", lead_id, text, when, owner_id, ext)
        elif contact_id is not None:
            await customer_note(ctx, "activities", contact_id, text, when, owner_id, ext)
        return "created"
    status = (values.get("status") or "").strip().casefold()
    past = when is not None and when <= now()
    done = status in DONE_WORDS or (not status and past and kind in ("call", "meeting", "email"))
    duration = None
    if values.get("duration_minutes"):
        match = re.match(r"(\d+)(?::(\d{1,2}))?", values["duration_minutes"])
        if match:
            minutes, seconds = int(match.group(1)), int(match.group(2) or 0)
            duration = minutes * 60 + seconds if match.group(2) else minutes * 60
    activity = Activity(
        tenant_id=ctx.tenant_id,
        kind=kind,
        subject=subject or body[:120],
        description=body,
        lead_id=lead_id,
        deal_id=deal_id,
        contact_id=contact_id,
        owner_id=owner_id,
        assigned_to=owner_id,
        created_by=ctx.imp.created_by,
        due_at=when,
        completed_at=(when if past else now()) if done else None,
        completed_by=owner_id if done else None,
        duration_seconds=duration,
        source="import",
        source_key=f"import:{ctx.imp.id}:{part}:{number}"[:120],
        crm_id=ctx.imp.crm_id,
    )
    if past and when:
        activity.created_at = when
    ctx.db.add(activity)
    await ctx.db.flush()
    link(ctx, "activities", "crm_activities", activity.id, ext)
    return "created"


HANDLERS = {
    "leads": do_lead,
    "customers": do_customer,
    "companies": do_company,
    "deals": do_deal,
    "activities": do_activity,
}


def issue(ctx: Ctx, part: int, number: int, severity: str, message: str, cells: list[str]) -> None:
    ctx.issues += 1
    if ctx.issues > MAX_ISSUES:
        return
    ctx.db.add(
        DataImportIssue(
            tenant_id=ctx.tenant_id,
            import_id=ctx.imp.id,
            phase=ctx.phase,
            part=part,
            row_number=number,
            severity=severity,
            message=message[:300],
            row=[str(c)[:500] for c in cells[:60]],
        )
    )


async def run_row(ctx: Ctx, part: int, spec: dict[str, Any], number: int, cells: list[str]) -> None:
    obj = str(spec["object"])
    values = values_of(list(spec["headers"]), dict(spec.get("mapping") or {}), cells, obj)
    stats = ctx.stat(part)
    warnings: list[str] = []
    try:
        outcome = await HANDLERS[obj](ctx, part, number, values, warnings)
    except RowSkip as skip:
        stats.skipped += 1
        issue(ctx, part, number, "skipped", str(skip), cells)
        return
    except RowError as error:
        stats.errors += 1
        issue(ctx, part, number, "error", str(error), cells)
        return
    if outcome == "merged":
        stats.merged += 1
    else:
        stats.created += 1
    if warnings:
        stats.warnings += 1
        issue(ctx, part, number, "warning", " ".join(warnings), cells)


def stage_choices(ctx: Ctx, part: int, obj: str) -> list[dict[str, Any]]:
    """Stage values seen in a part, with the Janus stage each goes to now."""
    out = []
    for value, count in ctx.stat(part).stages.most_common(200):
        if obj == "deals":
            target = deal_stage(value, stage_overrides(ctx, "deals"), ctx.stages, ctx.win_stage)
        else:
            target = lead_stage(value, stage_overrides(ctx, "leads"))
        out.append({"value": value, "count": count, "stage": target})
    return out


def owner_choices(ctx: Ctx, part: int) -> list[dict[str, Any]]:
    out = []
    overrides = ctx.options.get("ownerMap") or {}
    for value, count in ctx.stat(part).owners.most_common(200):
        chosen = overrides.get(value.casefold())
        auto = owner_auto(ctx, value)
        out.append(
            {
                "value": value,
                "count": count,
                "userId": str(chosen)
                if chosen not in (None, "")
                else (str(auto) if auto else None),
                "matched": auto is not None,
            }
        )
    return out
