"""Starting a chat from a phone number or an email address, without a lead first.

The person types a number (or an email for an email inbox) and a name. Janus finds the customer,
or creates them, and gives the chat a lead the way the number is set up:

- the CRM workspace is the one chosen, else the number's workspace (Chat routing), else the
  company's default;
- the customer's open lead in that workspace is reused; when all their leads there are won or
  lost, the number's "returning customer" rule decides between a new lead and the last one;
- a new lead belongs to the person who started the chat, like a lead they type in by hand, and
  runs the same "lead created" workflows.

Someone else's customer stays theirs: a rep who cannot see the existing lead is told who has it,
and the chat is not opened for them. Nothing is sent to the customer here; the first message is
written in the chat (a template on WhatsApp, as the 24-hour window is closed).
"""

import hashlib
import json
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import now
from janus_api.crm.crm_access import crm_scope
from janus_api.crm.crm_workspace import ensure_default_crm
from janus_api.crm.models import Contact, Lead
from janus_api.crm.service import capture, manual_connection, normalize_phone
from janus_api.sources.models import IngestReceipt
from janus_api.whatsapp import routing, schemas
from janus_api.whatsapp.models import Conversation
from janus_api.whatsapp.routing import CLOSED_STAGES
from janus_api.whatsapp.service import (
    conversations,
    ensure_ready,
    get_or_create_conversation,
    number,
)

_PROBLEMS = {
    "missing_contact_identity": "Enter the customer's mobile number.",
    "contact_identity_conflict": (
        "Another customer already uses this mobile or email. Open them from Customers instead."
    ),
    "invalid_contact_fields": "Check the name and number.",
    "invalid_phone": "Enter a mobile number with its country code, such as +91 98111 22334.",
    "invalid_email": "Enter a valid email address, such as name@company.com.",
}


def _problem(error: ProcessingError) -> ApiError:
    return ApiError(
        "invalid_customer", _PROBLEMS.get(error.code, "Check the details and try again."), 422
    )


async def start(
    db: AsyncSession, actor: Actor, data: schemas.StartConversation
) -> schemas.StartedConversation:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    chosen = int(data.numberId) if data.numberId else None
    account = await ensure_ready(db, await number(db, chosen))
    is_email = account.channel == "email"
    name = " ".join(data.name.split())
    try:
        if is_email:
            if not data.email:
                raise ApiError("email_required", "Enter the customer's email address.", 422)
            phone, email = None, str(data.email).casefold()
        else:
            phone, email = normalize_phone(data.phone), None
            if not phone:
                raise ApiError("phone_required", "Enter the customer's mobile number.", 422)
    except ProcessingError as error:
        raise _problem(error) from error

    if data.crmId:
        crm_id = int(data.crmId)
    else:
        crm_id = account.crm_id or await ensure_default_crm(db, tenant_id, user_id)
    # Not found unless it exists and this person may use it, the number's own workspace too.
    await crm_scope(db, tenant_id, user_id, actor.permissions, crm_id)

    # The same lock as every other lead capture, so two people starting a chat with one customer
    # at the same moment get one customer and one lead.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"crm:{tenant_id}"}
    )
    contact = await db.scalar(
        select(Contact).where(
            Contact.tenant_id == tenant_id,
            Contact.email == email if is_email else Contact.phone_e164 == phone,
        )
    )
    lead: Lead | None = None
    if contact is not None:
        in_crm = select(Lead).where(
            Lead.tenant_id == tenant_id, Lead.contact_id == contact.id, Lead.crm_id == crm_id
        )
        lead = await db.scalar(
            in_crm.where(Lead.stage.not_in(CLOSED_STAGES)).order_by(Lead.id.desc()).limit(1)
        )
        if lead is None and account.closed_lead_rule == "reopen":
            lead = await db.scalar(in_crm.order_by(Lead.id.desc()).limit(1))
    lead_created = False
    if lead is not None:
        scope = await crm_scope(db, tenant_id, user_id, actor.permissions)
        visible = await db.scalar(select(Lead.id).where(Lead.id == lead.id, *scope.leads()))
        if visible is None:
            owner = await db.scalar(select(User.name).where(User.id == lead.owner_id))
            raise ApiError(
                "customer_taken",
                f"This customer is already with {owner or 'a teammate'}. "
                "Ask them, or a manager, to bring you into the chat.",
                409,
            )
        if contact is not None and name and not contact.name:
            contact.name = name[:160]
    else:
        # A new enquiry: recorded like a lead typed in by hand (one receipt, the person's own).
        connection = await manual_connection(db, tenant_id)
        fields = {
            "name": name,
            "phone": phone or "",
            "email": email or "",
            "requirement": data.requirement.strip(),
        }
        fields = {k: v for k, v in fields.items() if v}
        receipt = IngestReceipt(
            tenant_id=tenant_id,
            connection_id=connection.id,
            idempotency_key=f"chat-start:{uuid.uuid4()}",
            payload_hash=hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest(),
            received_day=now().date(),
        )
        db.add(receipt)
        await db.flush()
        try:
            contact_id, lead_id, _ = await capture(
                db,
                tenant_id,
                receipt.id,
                fields,
                user_id,
                source="email" if is_email else "whatsapp",
                actor_id=user_id,
                crm_id=crm_id,
            )
        except ProcessingError as error:
            raise _problem(error) from error
        lead = await db.get(Lead, lead_id)
        contact = await db.get(Contact, contact_id)
        lead_created = True
    assert lead is not None and contact is not None

    had_chat = await db.scalar(
        select(Conversation.id).where(
            Conversation.connection_id == account.connection_id,
            Conversation.contact_id == contact.id,
        )
    )
    thread = await get_or_create_conversation(db, tenant_id, account.connection_id, contact.id)
    if thread.lead_id != lead.id:
        thread.lead_id, thread.crm_id = lead.id, lead.crm_id
    # Opening a chat that already exists, with its lead, changes nothing worth a line.
    if had_chat is None or lead_created:
        who = await routing.name_of(db, user_id)
        line = f"{who} started this chat" if had_chat is None else f"{who} started a new enquiry"
        routing.system_event(
            db,
            thread,
            line + (" and a new lead" if lead_created and had_chat is None else ""),
            "started",
            user_id,
            lead=lead.id,
        )
    if thread.assigned_user_id is None:
        # "kept": the "started this chat" line above already says whose chat it is.
        await routing.assign(db, thread, user_id, "kept", actor_id=user_id, lead=lead)
    elif lead.owner_id is None:
        lead.owner_id = user_id
    record(
        db,
        "chat.started",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"conversation_id": thread.id, "lead_id": lead.id, "lead_created": lead_created},
    )
    await db.flush()
    chat = (await conversations(db, actor, conversation_id=thread.id))[0]
    return schemas.StartedConversation(chat=chat, leadCreated=lead_created)
