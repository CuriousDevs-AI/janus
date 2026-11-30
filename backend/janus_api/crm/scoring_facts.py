"""Reads what scoring needs about a batch of leads, in a handful of queries for the whole batch."""

from datetime import UTC, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.crm import scoring_signals
from janus_api.crm.models import (
    Contact,
    CrmAccount,
    CustomFieldVal,
    Deal,
    Lead,
)
from janus_api.crm.scoring_rules import LeadFacts


def _text(val: CustomFieldVal) -> str:
    if val.value_text is not None:
        return val.value_text
    if val.value_number is not None:
        return format(val.value_number.normalize(), "f")
    if val.value_date is not None:
        return val.value_date.isoformat()
    return ""


async def gather(
    db: AsyncSession,
    tenant_id: int,
    lead_ids: list[int],
    until: dict[int, datetime] | None = None,
    now: datetime | None = None,
) -> dict[int, LeadFacts]:
    """Facts for each lead that exists in this company. `until` (by lead) limits engagement to
    what had happened by then: a closed lead's outcome, when the learned model is trained."""
    if not lead_ids:
        return {}
    now = now or datetime.now(UTC)
    rows = (
        await db.execute(
            select(Lead, Contact, CrmAccount.place_of_supply)
            .join(Contact, and_(Contact.tenant_id == Lead.tenant_id, Contact.id == Lead.contact_id))
            .outerjoin(
                CrmAccount,
                and_(
                    CrmAccount.tenant_id == Contact.tenant_id,
                    CrmAccount.id == Contact.account_id,
                ),
            )
            .where(Lead.tenant_id == tenant_id, Lead.id.in_(lead_ids))
        )
    ).all()
    out: dict[int, LeadFacts] = {}
    contact_of: dict[int, int] = {}
    for lead, contact, account_place in rows:
        place = " ".join(p for p in (contact.place_of_supply, account_place) if p)
        out[lead.id] = LeadFacts(
            lead_id=lead.id,
            crm_id=lead.crm_id,
            stage=lead.stage,
            source=lead.source,
            source_label=lead.source_label or "",
            has_phone=bool(contact.phone_e164),
            has_email=bool(contact.email),
            has_company=bool((contact.company or "").strip()),
            requirement=lead.requirement or "",
            name=contact.name or "",
            email=contact.email or "",
            place=place,
            created_at=lead.created_at,
            last_activity_at=lead.last_activity_at or lead.created_at,
        )
        contact_of[lead.id] = contact.id
    if not out:
        return out
    ids = list(out)
    cutoff = {i: (until or {}).get(i, now) for i in ids}

    # Custom field values on the lead and on its customer, by field definition.
    contacts = sorted(set(contact_of.values()))
    vals = (
        await db.scalars(
            select(CustomFieldVal).where(
                CustomFieldVal.tenant_id == tenant_id,
                or_(
                    and_(CustomFieldVal.entity_type == "lead", CustomFieldVal.entity_id.in_(ids)),
                    and_(
                        CustomFieldVal.entity_type == "contact",
                        CustomFieldVal.entity_id.in_(contacts),
                    ),
                ),
            )
        )
    ).all()
    by_contact: dict[int, list[CustomFieldVal]] = {}
    for val in vals:
        if val.entity_type == "lead" and val.entity_id in out:
            out[val.entity_id].custom[str(val.field_def_id)] = _text(val)
        elif val.entity_type == "contact":
            by_contact.setdefault(val.entity_id, []).append(val)
    for lead_id, contact_id in contact_of.items():
        for val in by_contact.get(contact_id, []):
            out[lead_id].custom.setdefault(str(val.field_def_id), _text(val))

    # Lost before: another lead of the same customer lost (as a lead or as its deal) before.
    lost_rows = (
        await db.execute(
            select(Lead.id, Lead.contact_id, Lead.lost_at, Deal.lost_at)
            .outerjoin(Deal, and_(Deal.tenant_id == Lead.tenant_id, Deal.lead_id == Lead.id))
            .where(
                Lead.tenant_id == tenant_id,
                Lead.contact_id.in_(contacts),
                or_(Lead.stage == "lost", Deal.stage == "lost"),
            )
        )
    ).all()
    leads_of: dict[int, list[int]] = {}
    for lead_id, contact_id in contact_of.items():
        leads_of.setdefault(contact_id, []).append(lead_id)
    for other_id, contact_id, lead_lost, deal_lost in lost_rows:
        when = lead_lost or deal_lost
        for lead_id in leads_of.get(contact_id, []):
            if other_id != lead_id and when and when <= cutoff[lead_id]:
                out[lead_id].lost_before = True

    refs = [scoring_signals.LeadRef(i, contact_of[i], cutoff[i]) for i in ids]
    counts = await scoring_signals.count_all(db, tenant_id, refs)
    for lead_id, signals in counts.items():
        out[lead_id].signals = signals
    return out
