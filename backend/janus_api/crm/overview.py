"""What CRM tells other modules about one company: its leads and deals, counted.

Other modules read CRM through these functions, never its tables. Each runs under the company's
own context (the caller sets it), so row-level security applies.
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.crm import analytics as engine
from janus_api.crm.models import Contact, Deal, Lead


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
    clock = await company_calendar(db, tenant_id)
    return engine.context(scope, clock, engine.Filters(start=start, end=end), may_assign=True)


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
    s = await engine.period_summary(db, c)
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
            won_deals=int(won_n.get(day, 0)),
            won_value=won_v.get(day, Decimal(0)),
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


async def quiet_leads(
    db: AsyncSession, tenant_id: int, today: date, limit: int = 5, crm_id: int | None = None
) -> tuple[int, list[QuietLead]]:
    """Open leads nobody has touched for QUIET_DAYS or more: how many, and the longest-waiting."""
    from datetime import datetime, time, timedelta
    from zoneinfo import ZoneInfo

    from janus_api.crm.models import Contact

    # The end of that India day, so "quiet for N days" counts whole India days.
    cutoff = datetime.combine(
        today - timedelta(days=QUIET_DAYS), time.max, ZoneInfo("Asia/Kolkata")
    )
    quiet = [
        Lead.tenant_id == tenant_id,
        Lead.stage.not_in(("converted", "lost")),
        Lead.last_activity_at <= cutoff,
        or_(Lead.next_follow_up_on.is_(None), Lead.next_follow_up_on < today),
    ]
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
    steps = await engine.funnel(db, await _ctx(db, tenant_id, start, end, crm_id))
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


@dataclass
class DueFollowUp:
    id: int
    name: str
    on: date


async def follow_ups(
    db: AsyncSession, tenant_id: int, today: date, limit: int = 5, crm_id: int | None = None
) -> tuple[int, int, list[DueFollowUp]]:
    """Open leads whose follow-up is today, and those whose day has passed: counts, and the
    earliest few."""
    from janus_api.crm.models import Contact

    due = [
        Lead.tenant_id == tenant_id,
        Lead.stage.not_in(("converted", "lost")),
        Lead.next_follow_up_on.is_not(None),
        Lead.next_follow_up_on <= today,
    ]
    if crm_id is not None:
        due.append(Lead.crm_id == crm_id)
    rows = (
        await db.execute(
            select(Lead.next_follow_up_on, func.count(Lead.id))
            .where(*due)
            .group_by(Lead.next_follow_up_on)
        )
    ).all()
    today_count = sum(int(count) for day, count in rows if day == today)
    overdue = sum(int(count) for day, count in rows if day < today)
    earliest = await db.execute(
        select(Lead.id, Contact.name, Lead.next_follow_up_on)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .where(*due)
        .order_by(Lead.next_follow_up_on, Lead.id)
        .limit(limit)
    )
    return (
        today_count,
        overdue,
        [
            DueFollowUp(id=row.id, name=row.name or "Unnamed lead", on=row.next_follow_up_on)
            for row in earliest
        ],
    )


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
    lines = await engine.losses(db, await _ctx(db, tenant_id, start, end, crm_id))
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
    s = await engine.period_summary(db, await _ctx(db, tenant_id, start, end, crm_id))
    return Closed(
        won=s.deals_won, lost=s.deals_lost, won_value=s.won_value, cycle_days=s.cycle_mean
    )


async def deal_customer(db: AsyncSession, tenant_id: int, deal_id: int) -> int | None:
    """The customer (contact id) a deal belongs to, for other modules such as Finance."""
    found = await db.scalar(
        select(Lead.contact_id)
        .join(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
        .where(Deal.tenant_id == tenant_id, Deal.id == deal_id)
    )
    return int(found) if found is not None else None


async def customer_exists(db: AsyncSession, tenant_id: int, contact_id: int) -> bool:
    found = await db.scalar(
        select(Contact.id).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
    )
    return found is not None


@dataclass(frozen=True)
class QuoteLine:
    description: str
    hsn: str | None
    quantity: Decimal
    # The price of one unit after discount, in paise: an invoice line has no discount column.
    rate_paise: int
    gst_rate: int


@dataclass(frozen=True)
class QuoteForInvoice:
    """An accepted quote as Finance needs it to raise the invoice."""

    id: int
    number: str
    deal_id: int
    contact_id: int
    customer: str
    company: str
    same_state: bool
    total_paise: int
    lines: list[QuoteLine]


async def quote_for_invoice(
    db: AsyncSession, tenant_id: int, quote_id: int
) -> QuoteForInvoice | None:
    """The quote, if it exists and was accepted; None otherwise."""
    from janus_api.crm import gst
    from janus_api.crm.models import CrmQuote, CrmQuoteItem

    row = (
        await db.execute(
            select(CrmQuote, Lead.contact_id, Contact.name, Contact.company)
            .join(Deal, (Deal.id == CrmQuote.deal_id) & (Deal.tenant_id == CrmQuote.tenant_id))
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(
                CrmQuote.tenant_id == tenant_id,
                CrmQuote.id == quote_id,
                CrmQuote.status == "accepted",
            )
        )
    ).first()
    if row is None:
        return None
    quote, contact_id, name, company = row
    items = (
        await db.scalars(
            select(CrmQuoteItem).where(CrmQuoteItem.quote_id == quote.id).order_by(CrmQuoteItem.id)
        )
    ).all()
    return QuoteForInvoice(
        id=quote.id,
        number=quote.number,
        deal_id=quote.deal_id,
        contact_id=int(contact_id),
        customer=name or company or "Customer",
        company=company or "",
        same_state=bool(quote.same_state),
        total_paise=int(quote.total * 100),
        lines=[
            QuoteLine(
                description=qi.description,
                hsn=qi.hsn,
                quantity=qi.quantity,
                rate_paise=gst.rate_paise(qi.unit_price, qi.discount_pct),
                gst_rate=int(qi.tax_pct),
            )
            for qi in items
        ],
    )
