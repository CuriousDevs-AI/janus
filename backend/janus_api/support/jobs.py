"""The alert for a support ticket that went past the time it was due, sent once."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import overview as crm
from janus_api.org import overview as org
from janus_api.support.models import SupportTicket, SupportTicketEntry


def link(ticket: SupportTicket) -> str:
    return f"/tickets/{ticket.external_key}?workspace=customer-support"


async def late_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Tells whoever holds the ticket that it is late, or everyone who works tickets when nobody
    holds it. False when none is late."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_late_ticket()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        ticket = await db.get(SupportTicket, claim.id)
        if ticket is None:
            raise RuntimeError("Claimed ticket is missing")
        # Marked in the same transaction, so each ticket is told once.
        ticket.late_alerted_at = now()
        db.add(
            SupportTicketEntry(
                tenant_id=ticket.tenant_id,
                ticket_id=ticket.id,
                kind="event",
                body="Went past the time it was due",
            )
        )
        await db.flush()
        team = await org.holders(db, ticket.tenant_id, "leads:read_team")
        holder = ticket.assignee or ""
        held = holder.isdigit() and int(holder) in team
        told = [int(holder)] if held else list(team)
        for user_id in told:
            await crm.ticket_notice(
                db,
                ticket.tenant_id,
                user_id,
                f"Ticket {ticket.number} is late",
                link(ticket),
                body=ticket.subject + ("" if held else " · nobody is working on it"),
                record_id=ticket.id,
            )
        return True
