"""Engagement signals lead scoring counts, and the small interface other features plug into.

A signal answers one question for a batch of leads: how many times did this happen on each lead
(up to a moment, so the learned model only sees what was known before the outcome)? The built-in
ones read calls, meetings and notes logged on the lead, customer replies on WhatsApp and email,
and quotes viewed or accepted.

Another feature adds its own signal without touching scoring, for example email tracking:

    from janus_api.crm import scoring_signals

    class EmailOpened:
        key = "email_opened"
        label = "Opened an email"

        async def counts(self, db, tenant_id, leads):
            ...  # {lead.lead_id: number of opens before lead.until}

    scoring_signals.register(EmailOpened())

Registered at import of the module that owns the data (the API and the worker both import the
CRM routers). Once registered, the signal shows in CRM Management → Lead scoring, where an admin
gives it points, and the learned model uses it the next time it is trained. A signal that raises
is skipped for that batch (logged), so a broken plug-in never stops scoring.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("janus")


@dataclass(frozen=True)
class LeadRef:
    """A lead a signal is counted for: count what happened up to `until` (now, for open leads)."""

    lead_id: int
    contact_id: int
    until: datetime


class Signal(Protocol):
    @property
    def key(self) -> str: ...  # lowercase_with_underscores, stored in rules

    @property
    def label(self) -> str: ...  # "Replied on WhatsApp"

    async def counts(
        self, db: AsyncSession, tenant_id: int, leads: list[LeadRef]
    ) -> dict[int, int]: ...


_REGISTRY: dict[str, Signal] = {}


def register(signal: Signal) -> None:
    """Adds (or replaces) a signal by its key."""
    _REGISTRY[signal.key] = signal


def registered() -> list[Signal]:
    return list(_REGISTRY.values())


def labels() -> dict[str, str]:
    return {s.key: s.label for s in _REGISTRY.values()}


async def count_all(
    db: AsyncSession, tenant_id: int, leads: list[LeadRef]
) -> dict[int, dict[str, int]]:
    out: dict[int, dict[str, int]] = {ref.lead_id: {} for ref in leads}
    if not leads:
        return out
    for signal in registered():
        try:
            async with db.begin_nested():
                counted = await signal.counts(db, tenant_id, leads)
        except Exception as error:  # A plug-in's failure never stops scoring.
            log.warning(
                json.dumps(
                    {
                        "event": "scoring_signal_failed",
                        "signal": signal.key,
                        "tenant_id": tenant_id,
                        "exception_type": type(error).__name__,
                    }
                )
            )
            continue
        for lead_id, n in counted.items():
            if lead_id in out and n:
                out[lead_id][signal.key] = int(n)
    return out


def _until(leads: list[LeadRef]) -> dict[int, datetime]:
    return {ref.lead_id: ref.until for ref in leads}


async def _count_rows(
    db: AsyncSession, query: Select[tuple[int, datetime]], leads: list[LeadRef]
) -> dict[int, int]:
    """Counts (lead_id, happened_at) rows per lead up to each lead's own `until`."""
    cutoff = _until(leads)
    out: dict[int, int] = {}
    for lead_id, at in (await db.execute(query)).all():
        if lead_id in cutoff and (at is None or at <= cutoff[lead_id]):
            out[lead_id] = out.get(lead_id, 0) + 1
    return out


@dataclass(frozen=True)
class ActivitySignal:
    """Calls, meetings and notes logged on the lead (done; notes are done when written)."""

    key: str
    label: str
    kind: str

    async def counts(
        self, db: AsyncSession, tenant_id: int, leads: list[LeadRef]
    ) -> dict[int, int]:
        from janus_api.crm.models import Activity

        at = func.coalesce(Activity.completed_at, Activity.created_at)
        query = select(Activity.lead_id, at).where(
            Activity.tenant_id == tenant_id,
            Activity.lead_id.in_([r.lead_id for r in leads]),
            Activity.kind == self.kind,
            Activity.deleted_at.is_(None),
            (Activity.completed_at.is_not(None)) | (Activity.kind == "note"),
        )
        return await _count_rows(db, query, leads)  # type: ignore[arg-type]


@dataclass(frozen=True)
class ReplySignal:
    """Messages the customer sent us on a channel, on this lead's conversation or, when the
    conversation is not tied to a lead, on the customer's, since the lead came in."""

    key: str
    label: str
    channel: str

    async def counts(
        self, db: AsyncSession, tenant_id: int, leads: list[LeadRef]
    ) -> dict[int, int]:
        from janus_api.crm.models import Lead
        from janus_api.whatsapp.models import Conversation, Message, WhatsAppConnection

        query = (
            select(Lead.id, Message.created_at)
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == Lead.tenant_id,
                    Conversation.contact_id == Lead.contact_id,
                    (Conversation.lead_id == Lead.id) | Conversation.lead_id.is_(None),
                ),
            )
            .join(
                Message,
                and_(
                    Message.tenant_id == Conversation.tenant_id,
                    Message.conversation_id == Conversation.id,
                ),
            )
            .join(
                WhatsAppConnection,
                and_(
                    WhatsAppConnection.tenant_id == Conversation.tenant_id,
                    WhatsAppConnection.connection_id == Conversation.connection_id,
                ),
            )
            .where(
                Lead.tenant_id == tenant_id,
                Lead.id.in_([r.lead_id for r in leads]),
                Message.direction == "inbound",
                Message.created_at >= Lead.created_at,
                WhatsAppConnection.channel == self.channel,
            )
        )
        return await _count_rows(db, query, leads)


@dataclass(frozen=True)
class QuoteSignal:
    """A quote on the lead's deal was opened by the customer, or accepted."""

    key: str
    label: str
    accepted: bool

    async def counts(
        self, db: AsyncSession, tenant_id: int, leads: list[LeadRef]
    ) -> dict[int, int]:
        from janus_api.crm.models import CrmQuote, Deal

        at = CrmQuote.accepted_at if self.accepted else CrmQuote.first_viewed_at
        query = (
            select(Deal.lead_id, at)
            .join(
                CrmQuote,
                and_(CrmQuote.tenant_id == Deal.tenant_id, CrmQuote.deal_id == Deal.id),
            )
            .where(
                Deal.tenant_id == tenant_id,
                Deal.lead_id.in_([r.lead_id for r in leads]),
                at.is_not(None),
            )
        )
        counted = await _count_rows(db, query, leads)  # type: ignore[arg-type]
        # Yes or no: three views of one quote are one quote viewed.
        return {lead_id: 1 for lead_id, n in counted.items() if n}


for _signal in (
    ActivitySignal("call", "Calls made", "call"),
    ActivitySignal("meeting", "Meetings held", "meeting"),
    ActivitySignal("note", "Notes written", "note"),
    ReplySignal("whatsapp_reply", "Replied on WhatsApp", "whatsapp"),
    ReplySignal("email_reply", "Replied by email", "email"),
    QuoteSignal("quote_viewed", "Opened a quote", accepted=False),
    QuoteSignal("quote_accepted", "Accepted a quote", accepted=True),
):
    register(_signal)

# Signals the learned model never uses: they are the outcome itself, not a sign of it.
NOT_FOR_LEARNING = frozenset({"quote_accepted"})
