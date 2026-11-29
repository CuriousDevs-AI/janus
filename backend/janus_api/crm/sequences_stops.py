"""Why a running enrolment must stop, read from the tables at the moment it matters.

The same rules run in two places: just before a step goes out (so nothing is sent after a reply)
and in a periodic check over every live enrolment (so a reply, STOP, unsubscribe, bounce, won or
lost deal, stage change or booked meeting shows as stopped within a minute, even while the next
step is days away). Nothing in the chat intake is changed for this; it only reads what the intake
already stores.
"""

from typing import Any

from sqlalchemy import Boolean, String, and_, case, cast, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from janus_api.channels.models import SuppressionEntry
from janus_api.crm.models import Activity, Contact, Deal, Lead
from janus_api.crm.sequences_models import Sequence, SequenceEnrollment, SequenceStepExecution
from janus_api.whatsapp.ingest import STOP_WORDS
from janus_api.whatsapp.models import Conversation, Message

LABELS = {
    "replied": "Replied",
    "opted_out": "Sent STOP",
    "unsubscribed": "Unsubscribed",
    "bounced": "Email bounced",
    "dnd": "Do not contact",
    "deal_won": "Deal won",
    "deal_lost": "Deal lost",
    "stage": "Stage changed",
    "meeting": "Meeting booked",
    "manual": "Stopped by a person",
    "not_interested": "Not interested (call outcome)",
    "sequence_archived": "Sequence archived",
    "lead_removed": "Lead removed",
    "failed": "Could not continue",
}

BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@", "mail-daemon@")
BOUNCE_SUBJECT = (
    r"(?i)(undeliver|delivery (status )?notification|delivery has failed|mail delivery "
    r"(failed|subsystem)|returned mail|failure notice|could not be delivered)"
)


def _rule(name: str) -> ColumnElement[bool]:
    """A stop rule from the sequence's settings, on unless switched off."""
    value = Sequence.settings["stopOn"][name].astext
    return or_(value.is_(None), value != "false")


def _inbound_since() -> list[ColumnElement[bool]]:
    """A customer message in any of the contact's chats, newer than the last one at enrolment.
    Used inside EXISTS: messages joined to their chat, tied to the outer enrolment's contact."""
    return [
        Message.conversation_id == Conversation.id,
        Conversation.tenant_id == SequenceEnrollment.tenant_id,
        Conversation.contact_id == SequenceEnrollment.contact_id,
        Message.direction == "inbound",
        Message.id > SequenceEnrollment.last_inbound_id,
        Message.payload["attachment_of"].astext.is_(None),
    ]


def _automatic() -> ColumnElement[bool]:
    return cast(func.coalesce(Message.payload["automatic"].astext, "false"), Boolean).is_(True)


def _bounce_mail() -> ColumnElement[bool]:
    sender = func.lower(func.coalesce(Message.payload["from"].astext, ""))
    return and_(
        Message.kind == "email",
        or_(
            *[sender.startswith(prefix) for prefix in BOUNCE_SENDERS],
            func.coalesce(Message.subject, "").op("~")(BOUNCE_SUBJECT),
        ),
    )


def _stop_word() -> ColumnElement[bool]:
    word = func.lower(func.btrim(Message.body, " .!"))
    return and_(Message.kind == "text", word.in_(sorted(STOP_WORDS)))


def _suppressed(reasons: tuple[str, ...]) -> ColumnElement[bool]:
    return exists().where(
        SuppressionEntry.tenant_id == SequenceEnrollment.tenant_id,
        SuppressionEntry.reason.in_(reasons),
        or_(
            SuppressionEntry.contact_id == SequenceEnrollment.contact_id,
            SuppressionEntry.recipient == func.lower(func.coalesce(Contact.email, "")),
        ),
    )


def _deal_stage(stage: str) -> ColumnElement[bool]:
    return or_(
        Lead.stage == stage,
        exists().where(
            Deal.tenant_id == SequenceEnrollment.tenant_id,
            Deal.lead_id == SequenceEnrollment.lead_id,
            Deal.stage == stage,
        ),
    )


def _inbound(*conds: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists().where(*_inbound_since(), *conds).correlate(SequenceEnrollment)


def reason_case() -> ColumnElement[str | None]:
    """The first rule that applies, in order of how definite it is; NULL when none does."""
    sent_bounced = exists().where(
        SequenceStepExecution.enrollment_id == SequenceEnrollment.id,
        SequenceStepExecution.message_id == Message.id,
        Message.status == "failed",
        Message.error_code == "email_recipient_refused",
    )
    opted_out = exists().where(
        Conversation.tenant_id == SequenceEnrollment.tenant_id,
        Conversation.contact_id == SequenceEnrollment.contact_id,
        Conversation.opted_out_at.is_not(None),
        Conversation.opted_out_at >= SequenceEnrollment.enrolled_at,
    )
    stop_message = _inbound(_stop_word())
    bounce_in = _inbound(_automatic(), _bounce_mail())
    reply = _inbound(~_automatic(), ~_stop_word())
    meeting = exists().where(
        Activity.tenant_id == SequenceEnrollment.tenant_id,
        Activity.kind == "meeting",
        Activity.deleted_at.is_(None),
        Activity.source != "sequence",
        Activity.created_at > SequenceEnrollment.enrolled_at,
        or_(
            Activity.lead_id == SequenceEnrollment.lead_id,
            Activity.contact_id == SequenceEnrollment.contact_id,
        ),
    )
    stages = Sequence.settings["stopOn"]["stages"]
    stage_listed = and_(
        func.jsonb_typeof(stages) == "array",
        stages.contains(func.to_jsonb(cast(Lead.stage, String))),
    )
    stage_changed = and_(
        Sequence.settings["stopOn"]["stageChange"].astext == "true",
        SequenceEnrollment.lead_stage.is_not(None),
        Lead.stage != SequenceEnrollment.lead_stage,
    )
    return case(
        (Contact.do_not_contact.is_(True), literal("dnd")),
        (_suppressed(("unsubscribe", "complaint")), literal("unsubscribed")),
        (or_(_suppressed(("bounce",)), sent_bounced, bounce_in), literal("bounced")),
        (or_(opted_out, stop_message), literal("opted_out")),
        (and_(_rule("reply"), reply), literal("replied")),
        (and_(_rule("dealWon"), _deal_stage("won")), literal("deal_won")),
        (and_(_rule("dealLost"), _deal_stage("lost")), literal("deal_lost")),
        (and_(_rule("meeting"), meeting), literal("meeting")),
        (or_(stage_listed, stage_changed), literal("stage")),
        else_=literal(None, String),
    )


def _joined(*columns: Any) -> Any:
    return (
        select(*columns)
        .select_from(SequenceEnrollment)
        .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
        .join(Contact, Contact.id == SequenceEnrollment.contact_id)
        .join(Lead, Lead.id == SequenceEnrollment.lead_id)
    )


async def reason_for(db: AsyncSession, enrollment_id: int) -> str | None:
    found = await db.scalar(_joined(reason_case()).where(SequenceEnrollment.id == enrollment_id))
    return str(found) if found else None


async def live_reasons(
    db: AsyncSession, tenant_id: int, limit: int = 2000
) -> list[tuple[int, str]]:
    """Every live enrolment in this company that a rule now stops, with the reason."""
    reason = reason_case().label("reason")
    inner = (
        _joined(SequenceEnrollment.id.label("id"), reason)
        .where(
            SequenceEnrollment.tenant_id == tenant_id,
            SequenceEnrollment.status.in_(("active", "paused")),
        )
        .order_by(SequenceEnrollment.id)
        .limit(limit)
        .subquery()
    )
    rows = (
        await db.execute(select(inner.c.id, inner.c.reason).where(inner.c.reason.is_not(None)))
    ).all()
    return [(int(r.id), str(r.reason)) for r in rows]


async def first_reply_at(db: AsyncSession, enrollment: SequenceEnrollment) -> Any:
    """When and on which channel the customer first wrote back (for the report and the note)."""
    row = (
        await db.execute(
            select(Message.id, Message.created_at, Message.kind)
            .where(
                Message.conversation_id.in_(
                    select(Conversation.id).where(
                        Conversation.tenant_id == enrollment.tenant_id,
                        Conversation.contact_id == enrollment.contact_id,
                    )
                ),
                Message.direction == "inbound",
                Message.id > enrollment.last_inbound_id,
            )
            .order_by(Message.id)
            .limit(1)
        )
    ).first()
    return row
