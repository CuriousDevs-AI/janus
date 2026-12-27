"""A call from cloud telephony, filed in the CRM (run by the worker).

- A number Janus does not know becomes a customer and a lead, as the account's lead setting says:
  incoming (every incoming call, the default), missed (only calls nobody answered) or all (also
  outgoing calls to a new number).
- A known customer's call is logged on their open lead in this CRM (or on the customer), and
  makes a new lead only if they have no open lead and the setting would make one.
- Every call becomes a call activity with its duration and recording. A missed call is an open
  "call back" to-do for the owner, due now; an answered one is logged as done.
- The agent who took the call is matched to a Janus member by email, else by phone number; a new
  lead from their call is theirs.
"""

import hashlib
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.callintel import intake
from janus_api.core.errors import ProcessingError
from janus_api.core.security import now
from janus_api.crm.models import Activity, Contact, Lead
from janus_api.crm.service import capture, normalize_phone
from janus_api.plugins.routing import owner_plan
from janus_api.sources.models import RawEvent

PROVIDER_NAMES = {
    "exotel": "Exotel",
    "myoperator": "MyOperator",
    "tata_tele": "Tata Smartflo",
    "knowlarity": "Knowlarity",
    "ozonetel": "Ozonetel",
}
OPEN = ("converted", "lost", "won")


def duration_words(value: object) -> str:
    if not isinstance(value, int) or value <= 0:
        return ""
    minutes, secs = divmod(value, 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def wants_lead(call: dict[str, Any]) -> bool:
    mode = call.get("lead_mode") or "incoming"
    if call.get("direction") != "inbound":
        return mode == "all"
    if mode == "missed":
        return call.get("answered") is False
    return True


async def agent_for(db: AsyncSession, call: dict[str, Any]) -> int | None:
    """The active member who took the call: by email, else by the last ten digits of their
    phone (functions that answer only for the current company; the worker reads no users)."""
    email = str(call.get("agent_email") or "").strip()
    if "@" in email:
        found = await db.scalar(text("SELECT app_member_for_email(:a)"), {"a": email})
        if found is not None:
            return int(found)
    phone = str(call.get("agent_phone") or "").strip()
    if sum(ch.isdigit() for ch in phone) >= 10:
        found = await db.scalar(text("SELECT app_member_for_phone(:p)"), {"p": phone})
        if found is not None:
            return int(found)
    return None


def source_key(event: RawEvent, call: dict[str, Any], crm_id: int | None) -> str:
    digest = hashlib.sha256(str(call.get("call_id") or "").encode()).hexdigest()[:40]
    return f"call:{event.preset}:{digest}:{crm_id or 0}"


async def process_call(
    db: AsyncSession,
    event: RawEvent,
    receipt_id: int,
    fields: dict[str, str],
    crm_id: int | None,
    payload: dict[str, Any],
) -> None:
    given = event.payload.get("call")
    call: dict[str, Any] = dict(given) if isinstance(given, dict) else {}
    tenant_id = event.tenant_id
    agent = await agent_for(db, call)
    if call.get("summary_only"):
        await _note_agent(db, event, call, crm_id, agent)
        return
    phone = normalize_phone(fields.get("phone") or str(call.get("customer") or "") or None)
    if not phone:
        raise ProcessingError("missing_contact_identity")
    fields["phone"] = phone
    if call.get("recording_url") and not fields.get("recording_url"):
        fields["recording_url"] = str(call["recording_url"])
    if call.get("recording_ref") and not fields.get("recording_reference"):
        fields["recording_reference"] = str(call["recording_ref"])[:500]
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.phone_e164 == phone)
    )
    open_lead = None
    if contact is not None:
        query = select(Lead).where(
            Lead.tenant_id == tenant_id, Lead.contact_id == contact.id, Lead.stage.not_in(OPEN)
        )
        if crm_id is not None:
            query = query.where(Lead.crm_id == crm_id)
        open_lead = await db.scalar(query.order_by(Lead.id.desc()).limit(1))
    lead_id: int | None
    if open_lead is None and wants_lead(call):
        plan = await owner_plan(db, event, fields, payload, False)
        if agent is not None:
            plan.owner_id, plan.fixed, plan.rotate = agent, True, False
        contact_id, lead_id, result = await capture(
            db,
            tenant_id,
            receipt_id,
            fields,
            plan.owner_id,
            "phone_call",
            crm_id=crm_id,
            owner_fixed=plan.fixed,
            rotate=plan.rotate,
            rotation=plan.rotation,
            stage=event.stage,
            repeat_mode=event.repeat_mode or "new_lead",
            source_label=event.source_label,
        )
        lead = await db.get(Lead, lead_id)
    elif contact is not None:
        contact_id, lead, result = contact.id, open_lead, "call_logged"
        lead_id = open_lead.id if open_lead else None
    else:
        # Not a customer, and this account's setting does not make a lead of this call.
        event.result = "call_skipped"
        return
    owner = (lead.owner_id if lead else None) or agent
    await _log(db, event, call, contact_id, lead_id, lead.crm_id if lead else crm_id, owner, agent)
    event.contact_id, event.lead_id, event.result = contact_id, lead_id, result


async def _log(
    db: AsyncSession,
    event: RawEvent,
    call: dict[str, Any],
    contact_id: int,
    lead_id: int | None,
    crm_id: int | None,
    owner: int | None,
    agent: int | None,
) -> None:
    provider = PROVIDER_NAMES.get(event.preset, "Telephony")
    inbound = call.get("direction") == "inbound"
    missed = inbound and call.get("answered") is False
    took = duration_words(call.get("duration"))
    number = str(call.get("customer") or "")
    if missed:
        subject = f"Call back: missed call from {number}"
    elif inbound:
        subject = f"Incoming call{f' ({took})' if took else ''}"
    else:
        subject = f"Outgoing call{f' ({took})' if took else ''}"
    lines = [
        f"{'Missed' if missed else 'Incoming' if inbound else 'Outgoing'} call via {provider}."
    ]
    if call.get("agent_name") or call.get("agent_phone"):
        lines.append(f"Agent: {call.get('agent_name') or call.get('agent_phone')}")
    if call.get("business_number"):
        lines.append(f"Your number: {call['business_number']}")
    if call.get("recording_url"):
        lines.append(f"Recording: {call['recording_url']}")
    elif call.get("recording_ref"):
        lines.append(f"Recording file at {provider}: {call['recording_ref']}")
    if call.get("started_at"):
        lines.append(f"Started: {call['started_at']}")
    moment = now()
    duration = call.get("duration")
    made = await db.execute(
        insert(Activity)
        .values(
            tenant_id=event.tenant_id,
            kind="call",
            subject=subject[:500],
            description="\n".join(lines)[:4000],
            lead_id=lead_id,
            contact_id=contact_id,
            crm_id=crm_id,
            owner_id=owner,
            assigned_to=owner if missed else (agent or owner),
            due_at=moment if missed else None,
            completed_at=None if missed else moment,
            completed_by=None if missed else agent,
            outcome=None if missed else ("connected" if call.get("answered") else None),
            duration_seconds=duration if isinstance(duration, int) else None,
            priority="high" if missed else "normal",
            source="automation",
            source_key=source_key(event, call, crm_id),
        )
        .on_conflict_do_nothing(
            index_elements=["tenant_id", "source_key"],
            index_where=Activity.source_key.is_not(None),
        )
        .returning(Activity.id)
    )
    activity_id = made.scalar_one_or_none()
    if activity_id is not None:
        # The recording, if any, is fetched and transcribed by the worker (callintel/jobs.py).
        await intake.enqueue(
            db,
            tenant_id=event.tenant_id,
            activity_id=int(activity_id),
            call=call,
            provider=event.preset,
            provider_name=provider,
            contact_id=contact_id,
            lead_id=lead_id,
            agent_id=agent,
            plugin_connection_id=event.plugin_connection_id,
        )


async def _note_agent(
    db: AsyncSession,
    event: RawEvent,
    call: dict[str, Any],
    crm_id: int | None,
    agent: int | None,
) -> None:
    """MyOperator sends the agent only in call.summary, after call.end: the call's activity is
    given to that person if Janus knows them."""
    event.result = "call_agent_noted" if agent else "call_skipped"
    if agent is None:
        return
    activity = await db.scalar(
        select(Activity).where(
            Activity.tenant_id == event.tenant_id,
            Activity.source_key == source_key(event, call, crm_id),
        )
    )
    if activity is None:
        event.result = "call_skipped"
        return
    if activity.completed_at is not None:
        activity.assigned_to = agent
        activity.completed_by = agent
    event.contact_id, event.lead_id = activity.contact_id, activity.lead_id
