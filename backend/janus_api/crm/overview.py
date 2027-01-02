"""What CRM tells other modules about one company: its leads and deals, counted.

Other modules read CRM through these functions, never its tables. Each runs under the company's
own context (the caller sets it), so row-level security applies.
"""

import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import gst
from janus_api.core.errors import ProcessingError
from janus_api.core.person import PHONE_TEXT
from janus_api.crm import analytics as engine
from janus_api.crm import field_security
from janus_api.crm.field_security import ASK_AGAIN as ASK_AGAIN
from janus_api.crm.field_security import HIDDEN_WHEN_ANSWERED as HIDDEN_WHEN_ANSWERED
from janus_api.crm.field_security import hidden_since as hidden_since
from janus_api.crm.field_security import saved_turn as saved_turn
from janus_api.crm.field_security import text_like
from janus_api.crm.models import Contact, CrmAccount, Deal, Lead

if TYPE_CHECKING:
    from janus_api.auth.service import Actor
    from janus_api.core.reports import AskedPeriod, Report
    from janus_api.crm.quotes import QuoteForInvoice


async def _ctx(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> engine.Ctx:
    """The whole company (or one workspace) between two days, in the company's clock: the same
    figures the owner sees on Sales Analytics."""
    from janus_api.crm import analytics as engine
    from janus_api.org.overview import company_calendar

    scope = engine.company_scope(tenant_id, crm_id)
    if crm_id is not None:
        scope = replace(scope, include_no_crm=False)
    clock = await _once(db, ("clock", tenant_id), lambda: company_calendar(db, tenant_id))
    return engine.context(scope, clock, engine.Filters(start=start, end=end), may_assign=True)


async def _once[T](db: AsyncSession, key: tuple[str, int], read: Callable[[], Awaitable[T]]) -> T:
    """A company's setting read once per session. The Portfolio asks this module for a dozen
    figures of one company on one short read-only session; reading its clock and pipeline
    stages again for each would be a dozen extra round trips per company."""
    kept = db.info.setdefault("crm.overview", {})
    if key not in kept:
        kept[key] = await read()
    return cast(T, kept[key])


async def _stages(db: AsyncSession, tenant_id: int) -> engine.Stages:
    return await _once(db, ("stages", tenant_id), lambda: engine.stages(db, tenant_id))


@dataclass(frozen=True)
class Pipeline:
    leads: int
    open_deals: int
    won_deals: int
    lost_deals: int
    pipeline_value: Decimal
    won_value: Decimal


@dataclass(frozen=True)
class Activity:
    leads: int
    won_deals: int
    won_value: Decimal


async def pipeline(db: AsyncSession, tenant_id: int, crm_id: int | None = None) -> Pipeline:
    """All leads, and deals by where they stand: open, won or lost."""
    deal_f = [Deal.tenant_id == tenant_id]
    lead_f = [Lead.tenant_id == tenant_id]
    if crm_id is not None:
        deal_f.append(Deal.crm_id == crm_id)
        lead_f.append(Lead.crm_id == crm_id)
    rows = (
        await db.execute(
            select(Deal.stage, func.count(Deal.id), func.coalesce(func.sum(Deal.amount), 0))
            .where(*deal_f)
            .group_by(Deal.stage)
        )
    ).all()
    counts: dict[str, int] = {row[0]: int(row[1]) for row in rows}
    values: dict[str, Decimal] = {row[0]: Decimal(row[2]) for row in rows}
    open_stages = [stage for stage in counts if stage not in ("won", "lost")]
    leads = await db.scalar(select(func.count(Lead.id)).where(*lead_f))
    return Pipeline(
        leads=int(leads or 0),
        open_deals=sum(counts[stage] for stage in open_stages),
        won_deals=counts.get("won", 0),
        lost_deals=counts.get("lost", 0),
        pipeline_value=sum((values[stage] for stage in open_stages), Decimal(0)),
        won_value=values.get("won", Decimal("0.00")),
    )


async def activity(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> Activity:
    """Leads that came in and deals won between two days, both included, in the company's clock."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    s = await engine.period_summary(db, c, await _stages(db, tenant_id))
    return Activity(leads=s.leads_in, won_deals=s.deals_won, won_value=s.won_value)


async def leads_by_source(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> dict[str, int]:
    """Leads that came in between two days, by the channel they came from."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    rows = (
        await db.execute(
            select(Lead.source, func.count(Lead.id))
            .where(Lead.id.in_(engine.leads_in_ids(c)))
            .group_by(Lead.source)
        )
    ).all()
    return {str(source): int(count) for source, count in rows}


@dataclass(frozen=True)
class Day:
    leads: int
    won_deals: int
    won_value: Decimal


async def daily(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> dict[date, Day]:
    """Leads in and deals won on each day between two days, both included, in the company's
    clock. Days with nothing are left out."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    leads = {day: int(n) for day, n in await engine.trend(db, c, "leads", "day") if n}
    won_n = dict(await engine.trend(db, c, "won_deals", "day"))
    won_v = dict(await engine.trend(db, c, "won_value", "day"))
    return {
        day: Day(
            leads=leads.get(day, 0),
            won_deals=int(won_n.get(day) or 0),
            won_value=won_v.get(day) or Decimal(0),
        )
        for day in leads.keys() | {d for d, n in won_n.items() if n}
    }


@dataclass
class QuietLead:
    id: int
    name: str
    company: str | None
    stage: str
    days: int


# A lead still open with no call, message or stage change for this many days has gone quiet.
QUIET_DAYS = 3


def quiet_lead_where(today: date) -> list[Any]:
    """An open lead with no call, message or stage change for QUIET_DAYS or more and no follow-up
    still ahead: the same for the count that needs the owner and the Leads list it opens."""
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo

    # The end of that India day, so "quiet for N days" counts whole India days.
    cutoff = datetime.combine(
        today - timedelta(days=QUIET_DAYS), time.max, ZoneInfo("Asia/Kolkata")
    )
    return [
        Lead.stage.not_in(("converted", "lost")),
        Lead.last_activity_at <= cutoff,
        or_(Lead.next_follow_up_on.is_(None), Lead.next_follow_up_on < today),
    ]


async def quiet_leads(
    db: AsyncSession, tenant_id: int, today: date, limit: int = 5, crm_id: int | None = None
) -> tuple[int, list[QuietLead]]:
    """Open leads nobody has touched for QUIET_DAYS or more: how many, and the longest-waiting."""
    from zoneinfo import ZoneInfo

    from janus_api.crm.models import Contact

    quiet = [Lead.tenant_id == tenant_id, *quiet_lead_where(today)]
    if crm_id is not None:
        quiet.append(Lead.crm_id == crm_id)
    count = await db.scalar(select(func.count(Lead.id)).where(*quiet))
    rows = await db.execute(
        select(Lead.id, Contact.name, Contact.company, Lead.stage, Lead.last_activity_at)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .where(*quiet)
        .order_by(Lead.last_activity_at)
        .limit(limit)
    )
    return int(count or 0), [
        QuietLead(
            id=row.id,
            name=row.name or "Unnamed lead",
            company=row.company,
            stage=row.stage,
            days=(today - row.last_activity_at.astimezone(ZoneInfo("Asia/Kolkata")).date()).days,
        )
        for row in rows
    ]


@dataclass(frozen=True)
class Funnel:
    """Leads that came in between two days, by how far each has gone since."""

    leads: int
    qualified: int
    proposal: int
    won: int
    lost: int


async def funnel(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> Funnel:
    """How far the leads that came in between two days, both included, have got by now: the lead
    stage, then its deal's stages, then won or lost (crm.analytics.funnel)."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    steps = await engine.funnel(db, c, await _stages(db, tenant_id))
    return Funnel(
        leads=steps["leads"],
        qualified=steps["qualified"],
        proposal=steps["proposal"],
        won=steps["won"],
        lost=steps["lost"],
    )


@dataclass(frozen=True)
class Rep:
    """One person's leads: those that came in between two days, and the deals they won then."""

    owner_id: int | None
    name: str
    leads: int
    won: int
    won_value: Decimal
    open_leads: int


async def reps(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> list[Rep]:
    """Each person's new leads and won deals (split-credited) between two days, and open leads
    now. Leads nobody owns are one line with owner_id None, so unassigned work shows too."""
    lines = await engine.reps(db, await _ctx(db, tenant_id, start, end, crm_id))
    out = [
        Rep(
            owner_id=line.owner_id,
            name=line.name if line.owner_id is not None else "Nobody yet",
            leads=line.leads,
            won=line.won,
            won_value=line.won_value,
            open_leads=line.open_leads,
        )
        for line in lines
    ]
    return sorted(out, key=lambda rep: (rep.owner_id is None, -rep.won_value, -rep.leads, rep.name))


# CRM's list of overdue calls, meetings and tasks, for everyone the reader may see: where a count
# of overdue follow-ups (follow_ups) opens on the Business Overview and in the Portfolio.
OVERDUE_FOLLOW_UPS = "/activities?workspace=crm-sales&scope=all&bucket=overdue"
# The Leads list of the quiet leads above (quiet_lead_where), for every line that counts them.
QUIET_LEADS = "/leads?workspace=crm-sales&quiet=1"


@dataclass
class DueFollowUp:
    id: int
    name: str
    on: date


async def follow_ups(
    db: AsyncSession, tenant_id: int, today: date, limit: int = 5, crm_id: int | None = None
) -> tuple[int, int, list[DueFollowUp]]:
    """What is due, as CRM counts it (analytics.follow_ups): open tasks due today; open tasks
    whose day has passed plus leads past their follow-up date with no open task; and the earliest
    few of them. `today` is kept for callers; the company's own clock decides the day."""
    from janus_api.core import calendar as cal
    from janus_api.crm.models import Activity

    c = await _ctx(db, tenant_id, today, today, crm_id)
    due = await engine.follow_ups(db, c)
    tz = cal.tz_for(c.clock.timezone)
    tasks = await db.execute(
        select(Activity.id, Activity.subject, Contact.name, Activity.due_at)
        .outerjoin(
            Contact,
            (Contact.id == Activity.contact_id) & (Contact.tenant_id == Activity.tenant_id),
        )
        .where(Activity.id.in_(engine.due_today_ids(c).union(engine.overdue_activity_ids(c))))
        .order_by(Activity.due_at, Activity.id)
        .limit(limit)
    )
    leads = await db.execute(
        select(Lead.id, Contact.name, Lead.next_follow_up_on)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .where(Lead.id.in_(engine.lapsed_followup_ids(c)))
        .order_by(Lead.next_follow_up_on, Lead.id)
        .limit(limit)
    )
    found = [
        DueFollowUp(
            id=int(row.id),
            name=(row.subject or row.name or "A task").strip(),
            on=row.due_at.astimezone(tz).date(),
        )
        for row in tasks
    ] + [
        DueFollowUp(id=int(row.id), name=row.name or "Unnamed lead", on=row.next_follow_up_on)
        for row in leads
    ]
    found.sort(key=lambda item: item.on)
    return due.today, due.late, found[:limit]


async def won_deals(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> list[tuple[int, str, Decimal]]:
    """Deals won between two days, both included: id, name and value."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    rows = await db.execute(
        select(Deal.id, Deal.name, Deal.amount).where(Deal.id.in_(engine.deals_won_ids(c)))
    )
    return [(int(row.id), str(row.name), Decimal(row.amount)) for row in rows]


@dataclass(frozen=True)
class LostReason:
    """Deals lost, and leads lost that never became a deal, between two days for one reason."""

    category: str
    label: str
    count: int
    value: Decimal


async def lost_reasons(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> list[LostReason]:
    """Why deals and leads were lost between two days, both included, the most common first."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    lines = await engine.losses(db, c, await _stages(db, tenant_id))
    return [
        LostReason(
            category=line.category,
            label=line.label,
            count=line.deals + line.leads,
            value=line.value,
        )
        for line in lines
    ]


@dataclass(frozen=True)
class Closed:
    """Deals closed between two days: won and lost, the value won, and the average days a won
    deal took from the enquiry coming in."""

    won: int
    lost: int
    won_value: Decimal
    cycle_days: float | None


async def closed(
    db: AsyncSession, tenant_id: int, start: date, end: date, crm_id: int | None = None
) -> Closed:
    """Deals won, by the day they were won, and lost, by the day lost, between two days."""
    c = await _ctx(db, tenant_id, start, end, crm_id)
    s = await engine.period_summary(db, c, await _stages(db, tenant_id))
    return Closed(
        won=s.deals_won, lost=s.deals_lost, won_value=s.won_value, cycle_days=s.cycle_mean
    )


async def workspaces(db: AsyncSession, tenant_id: int) -> list[tuple[int, str]]:
    """The company's active CRM workspaces (id, name), the default first."""
    from janus_api.crm.models import CrmWorkspace

    rows = await db.execute(
        select(CrmWorkspace.id, CrmWorkspace.name)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.active.is_(True))
        .order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.name)
    )
    return [(int(i), str(n)) for i, n in rows.all()]


async def chat_as_read(
    db: AsyncSession, actor: "Actor", turns: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Saved Janus Intelligence turns as this reader may see them now, through their CRM field
    access. Read each time, so a field hidden later covers what was saved before; any workspace's
    chat can quote CRM records. The Owner's chat reads as written. A model's answer given before
    a field was hidden from them reads as `ASK_AGAIN`."""
    return field_security.chat_as_read(turns, (await field_security.policy_for(db, actor)).hidden)


async def hidden_for(db: AsyncSession, tenant_id: int, user_id: int) -> frozenset[str]:
    """The CRM fields this person's role here hides from them (Deal value is "amount"), for
    another module's text about CRM records. Under the company's own context."""
    return await field_security.hidden_for(db, tenant_id, user_id)


def record_text(text: str, hidden: frozenset[str]) -> str:
    """A CRM record's text (a lead's name, a task's subject) as the CRM shows it to this reader."""
    return field_security.scrub_text(text, hidden)


def read_outside_crm(data: Any, hidden: frozenset[str]) -> Any:
    """Text written outside the CRM (Business and Portfolio answers, company knowledge), any
    depth, as this reader may see it: hidden phones and emails go, and with Deal value hidden the
    rupees of deals, not the books' figures."""
    return field_security.read_outside_crm(data, hidden)


def kept_outside_crm(
    name: str, sent: str | None, stored: str | None, hidden: frozenset[str]
) -> Any:
    """Text written outside the CRM sent back in place of `stored`: kept as stored when sent as
    this person was shown it (`read_outside_crm`), refused when changed with a hidden value's
    marker in it, else as sent (`field_security.kept_text`)."""
    return field_security.kept_text(name, sent, stored, hidden, read=field_security.outside_crm)


async def deal_customer(db: AsyncSession, tenant_id: int, deal_id: int) -> int | None:
    """The customer (contact id) a deal belongs to, for other modules such as Finance."""
    found = await db.scalar(
        select(Lead.contact_id)
        .join(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
        .where(Deal.tenant_id == tenant_id, Deal.id == deal_id)
    )
    return int(found) if found is not None else None


@dataclass(frozen=True)
class BillableLine:
    description: str
    product: str | None
    quantity: Decimal
    unit_price: Decimal
    taxable: Decimal
    hsn: str | None
    unit: str | None
    gst_rate: Decimal


@dataclass(frozen=True)
class BillableDeal:
    """A won deal as Finance invoices it: who bought, its value and its priced lines."""

    id: int
    name: str
    amount: Decimal
    customer: str
    company: str
    # The GST state of who is billed: their company's, else their own; None when not known.
    state: str | None
    lines: list[BillableLine]


def _state(billed: Contact | CrmAccount) -> str | None:
    return gst.STATES.get(gst.state_code(billed.gstin, billed.place_of_supply) or "")


async def deals_to_invoice(
    db: AsyncSession,
    tenant_id: int,
    *,
    search: str | None,
    after_id: int,
    limit: int,
    also: int | None = None,
) -> list[BillableDeal]:
    """Won deals not invoiced yet, newest first, a page at a time, for whoever raises invoices
    (they need not see the CRM). `also` adds that won deal even if it is invoiced, so Finance can
    bill a further part of it."""
    from janus_api.crm.deal_items import _taxable
    from janus_api.crm.models import CrmProduct, DealItem
    from janus_api.finance.overview import deal_invoiced

    wanted = ~deal_invoiced(tenant_id, Deal.id)
    if also is not None:
        wanted = or_(wanted, Deal.id == also)
    query = (
        select(Deal, Contact, CrmAccount)
        .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .outerjoin(CrmAccount, CrmAccount.id == Contact.account_id)
        .where(Deal.tenant_id == tenant_id, Deal.stage == "won", wanted)
        .order_by(Deal.id.desc())
        .limit(limit)
    )
    if after_id:
        query = query.where(Deal.id < after_id)
    if search:
        like = f"%{search}%"
        query = query.where(
            or_(
                text_like(Deal.name, like),
                text_like(Contact.name, like),
                text_like(Contact.company, like),
            )
        )
    deals = (await db.execute(query)).all()
    lines: dict[int, list[BillableLine]] = {}
    if deals:
        for item, product in await db.execute(
            select(DealItem, CrmProduct.name)
            .outerjoin(CrmProduct, CrmProduct.id == DealItem.product_id)
            .where(
                DealItem.tenant_id == tenant_id,
                DealItem.deal_id.in_([deal.id for deal, *_ in deals]),
            )
            .order_by(DealItem.id)
        ):
            lines.setdefault(item.deal_id, []).append(
                BillableLine(
                    description=item.description,
                    product=product,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    taxable=_taxable(item),
                    hsn=item.hsn,
                    unit=item.unit,
                    gst_rate=item.gst_rate,
                )
            )
    return [
        BillableDeal(
            id=deal.id,
            name=deal.name,
            amount=Decimal(deal.amount),
            customer=contact.name or "",
            company=contact.company or "",
            state=_state(account or contact),
            lines=lines.get(deal.id, []),
        )
        for deal, contact, account in deals
    ]


def remove_files_after_commit(db: AsyncSession, tenant_id: int, storage_keys: list[str]) -> None:
    """Removes stored files once the caller's transaction commits (crm.attachments keeps the queue
    every area's files go through)."""
    from janus_api.crm.attachments import remove_files_after_commit as remove

    remove(db, tenant_id, storage_keys)


async def customer_exists(db: AsyncSession, tenant_id: int, contact_id: int) -> bool:
    found = await db.scalar(
        select(Contact.id).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
    )
    return found is not None


async def customers_open_to(db: AsyncSession, actor: "Actor", contact_ids: set[int]) -> set[int]:
    """Which of these customers this person may open in the CRM."""
    from janus_api.crm.service import contact_seen

    if not contact_ids or "leads:read_own" not in actor.permissions:
        return set()
    tenant_id = actor.session.tenant_id
    seen = await contact_seen(db, tenant_id, actor.user.id, actor.permissions)
    rows = await db.scalars(
        select(Contact.id).where(Contact.tenant_id == tenant_id, Contact.id.in_(contact_ids), seen)
    )
    return set(rows.all())


@dataclass(frozen=True)
class BilledCustomer:
    name: str
    company: str
    state: str | None


async def customer_to_bill(
    db: AsyncSession, tenant_id: int, contact_id: int
) -> BilledCustomer | None:
    """Whom a bill to this customer names and the GST state they are billed in, as
    `deals_to_invoice` gives them, for whoever bills them: they need not see the CRM, and the state
    is given even with Address hidden from them, as the tax on the bill depends on it and shows
    it. None for a customer that is gone, was erased or has no name to put on a bill."""
    row = (
        await db.execute(
            select(Contact, CrmAccount)
            .outerjoin(CrmAccount, CrmAccount.id == Contact.account_id)
            .where(
                Contact.tenant_id == tenant_id,
                Contact.id == contact_id,
                Contact.erased_at.is_(None),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    contact, account = row
    name = (contact.name or contact.company or "").strip()
    if not name:
        return None
    return BilledCustomer(name, (contact.company or "").strip(), _state(account or contact))


async def erased_customers(db: AsyncSession, tenant_id: int, contact_ids: set[int]) -> set[int]:
    """Which of these customers had their details erased on request."""
    if not contact_ids:
        return set()
    rows = await db.scalars(
        select(Contact.id).where(
            Contact.tenant_id == tenant_id,
            Contact.id.in_(contact_ids),
            Contact.erased_at.is_not(None),
        )
    )
    return set(rows.all())


async def customer_named(db: AsyncSession, tenant_id: int, customer: str) -> int | None:
    """The one current customer whose name, email or phone is exactly `customer`, if only one is
    (the rule migration 0573 linked support tickets on file by); the phone typed any way."""
    from janus_api.crm.service import normalize_phone

    said = customer.strip().lower()
    if not said:
        return None
    phone = None
    if re.fullmatch(PHONE_TEXT, said):
        phone = said
        with suppress(ProcessingError):
            phone = normalize_phone(said)
    ids = (
        await db.scalars(
            select(Contact.id)
            .where(
                Contact.tenant_id == tenant_id,
                Contact.erased_at.is_(None),
                Contact.archived_at.is_(None),
                or_(
                    func.lower(func.btrim(Contact.name)) == said,
                    func.lower(Contact.email) == said,
                    Contact.phone_e164 == phone if phone else false(),
                ),
            )
            .limit(2)
        )
    ).all()
    return ids[0] if len(ids) == 1 else None


async def quote_for_invoice(
    db: AsyncSession, tenant_id: int, quote_id: int
) -> "QuoteForInvoice | None":
    """An accepted quote with its lines, as Finance raises an invoice from it; None when there is
    no such quote or it was not accepted."""
    from janus_api.crm import quotes

    return await quotes.quote_for_invoice(db, tenant_id, quote_id)


def question_intent(question: str) -> str | None:
    """Which of the CRM's reports a question asks for ("stages", "reps", "sources", "leads_in",
    "losses", …), as the CRM's own assistant reads it; None for none."""
    from janus_api.crm.assistant import intent_of

    return intent_of(question)


async def company_report(
    db: AsyncSession, tenant_id: int, intent: str, p: "AskedPeriod", question: str
) -> "Report":
    """One of the CRM's reports for the whole company over a period, the same figures Sales
    Analytics shows: pipeline by stage ("stages"), sales by person ("reps"), leads by source
    ("sources", "leads_in"), or losses by reason (anything else). The question says whether it
    is compared with the period before."""
    from janus_api.core import reports as rp
    from janus_api.crm import reports as crm_reports
    from janus_api.org.overview import company_calendar

    clock = await company_calendar(db, tenant_id)
    c = engine.context(
        engine.company_scope(tenant_id),
        clock,
        engine.Filters(start=p.start, end=p.end),
        may_assign=True,
    )
    c = c.at(replace(c.f, start=p.start, end=p.end))
    compare_on = rp.wants_compare(question)
    if intent == "stages":
        lines, slipped, undated = await engine.pipeline(db, c)
        return await crm_reports.pipeline_by_stage(c, lines, slipped, undated)
    if intent == "reps":
        return await crm_reports.sales_by_rep(
            db, c, p, await engine.reps(db, c), compare_on=compare_on
        )
    if intent in ("sources", "leads_in"):
        conversion = bool(
            re.search(
                r"\b(conver\w*|win rate|won)\b",
                " ".join(question.casefold().replace("’", "'").split()),
            )
        )
        return await crm_reports.by_source(
            db, c, p, await engine.sources(db, c), conversion=conversion, compare_on=compare_on
        )
    return await crm_reports.losses(db, c, p, await engine.losses(db, c), compare_on=compare_on)


async def request_decided(
    db: AsyncSession,
    tenant_id: int,
    asker: int | None,
    title: str,
    link: str,
    *,
    body: str,
    actor_id: int,
    record_id: int,
) -> None:
    """Tells whoever asked for something (a purchase requisition) that it was decided."""
    from janus_api.crm.notifications import tell

    await tell(
        db,
        tenant_id,
        asker,
        "request_decided",
        title,
        link,
        body=body,
        actor_id=actor_id,
        record_id=record_id,
    )


async def ticket_notice(
    db: AsyncSession,
    tenant_id: int,
    to: int,
    title: str,
    link: str,
    *,
    body: str,
    record_id: int,
    actor_id: int | None = None,
) -> None:
    """Tells someone a support ticket was given to them, or is late."""
    from janus_api.crm.notifications import tell

    await tell(
        db,
        tenant_id,
        to,
        "support_ticket",
        title,
        link,
        body=body,
        actor_id=actor_id,
        record_id=record_id,
    )


async def email_reply(
    db: AsyncSession,
    tenant_id: int,
    contact_id: int,
    *,
    subject: str,
    text: str,
    sender_id: int,
    client_key: str,
) -> bool:
    """Emails a customer an answer to something they asked, from the company's mailbox and into
    their chat. An answer is not marketing, so an unsubscribe does not stop it; asking not to be
    contacted, or a bounced address, does. Refuses with the reason when it cannot go. False when
    this is not the live system: it is printed in the server log and never delivered."""
    from janus_api.backup import sandbox
    from janus_api.channels.models import SuppressionEntry
    from janus_api.core import email
    from janus_api.core.config import get_settings
    from janus_api.core.errors import ApiError
    from janus_api.core.security import random_token
    from janus_api.crm import sequences_send as send

    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
    )
    if contact is None or contact.erased_at is not None:
        raise ApiError("customer_not_found", "This customer's record is gone.", 409)
    if contact.do_not_contact:
        raise ApiError("do_not_contact", "The customer asked not to be contacted.", 409)
    if not contact.email:
        raise ApiError("no_email", "The customer has no email address.", 409)
    bounced = await db.scalar(
        select(SuppressionEntry.id)
        .where(
            SuppressionEntry.tenant_id == tenant_id,
            SuppressionEntry.recipient == contact.email.lower(),
            SuppressionEntry.reason == "bounce",
        )
        .limit(1)
    )
    if bounced is not None:
        raise ApiError("email_bounced", "Emails to this customer's address bounce.", 409)
    if await sandbox.is_sandbox(db, tenant_id):
        raise ApiError("sandbox", sandbox.NOT_SENT, 409)
    if get_settings().environment != "production":
        sender = (
            email.get_sender()
            if get_settings().email_backend == "console"
            else email.ConsoleEmailSender()
        )
        await sender.send(contact.email, subject, text)
        return False
    account = await send.channel_account(db, "email", None)
    if account is None or not await send.is_connected(db, account):
        raise ApiError(
            "mailbox_not_connected", "Connect a mailbox in Plugins to email customers.", 409
        )
    thread = await send.thread_for(db, account, contact, None)
    domain = (account.provider_config.get("from_address", "").rsplit("@", 1) + ["janus.local"])[1]
    await send._put(
        db,
        thread,
        kind="email",
        body=text,
        payload={
            "type": "email",
            "to": contact.email,
            "subject": subject,
            "text": text,
            "message_id": f"<janus.{random_token()[:24]}@{domain}>",
            "headers": {},
        },
        sender_id=sender_id,
        client_key=client_key,
        label="Support ticket",
    )
    return True


async def open_work(db: AsyncSession, tenant_id: int, user_id: int) -> dict[str, int]:
    """What a person still has open (crm.handover)."""
    from janus_api.crm import handover

    return await handover.open_work(db, tenant_id, user_id)


async def hand_over(
    db: AsyncSession, tenant_id: int, actor_id: int, leaver: int, taker: int
) -> dict[str, int]:
    """Gives what a leaver has open to a colleague (crm.handover)."""
    from janus_api.crm import handover

    return await handover.hand_over(db, tenant_id, actor_id, leaver, taker)


async def left_behind(
    db: AsyncSession, tenant_id: int, leaver: int, told: list[int], actor_id: int | None
) -> None:
    """Tells those in charge what a leaver left with nobody (crm.handover)."""
    from janus_api.crm import handover

    await handover.left_behind(db, tenant_id, leaver, told, actor_id)
