"""Quote jobs the worker runs (lane "quotes"), as the restricted janus_worker role:

- expiry: a sent quote past its valid-until date (IST) becomes expired, with an event, the
  quote_expired workflow trigger and a note to its owner;
- reminders: a sent quote close to its valid-until date gets a reminder by the channel it went
  out on (at most two per version, one a day; paused per quote or switched off for the company).

Each claims one quote at a time (locked, skipped by other workers), so it is safe to run many.
"""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import quotes, quotes_send
from janus_api.crm.quote_models import CrmQuote, CrmQuoteEvent


async def expire_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Expires one due quote; False when none is due."""
    from janus_api.push import service as push

    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_quote_expiry()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        quote = await db.get(CrmQuote, claim.id)
        if quote is None or quote.status != "sent":
            return True
        quote.status, quote.expired_at = "expired", now()
        quotes.event(
            db, quote, "expired", label="Janus", details={"validUntil": str(quote.valid_until)}
        )
        record(
            db,
            "quote.status_changed",
            tenant_id=quote.tenant_id,
            details={
                "quote_id": quote.id,
                "deal_id": quote.deal_id,
                "number": quote.number,
                "status": "expired",
            },
        )
        await db.flush()
        await quotes.enqueue(db, quote, "quote_expired")
        if quote.owner_id is not None:
            await push.send_to_user(
                db,
                quote.owner_id,
                [quote.tenant_id],
                {
                    "title": f"Quote {quote.number} expired",
                    "body": "Its validity date passed without an answer. Revise it to send again.",
                    "url": f"/quotes/{quote.id}",
                    "tag": f"quote-{quote.id}",
                },
            )
        return True


async def _last_reminder(db: AsyncSession, quote: CrmQuote) -> tuple[str, str] | None:
    """The quote version's last reminder event: its kind and, for a skip, why."""
    row = (
        await db.execute(
            select(CrmQuoteEvent.kind, CrmQuoteEvent.details["reason"].astext)
            .where(
                CrmQuoteEvent.tenant_id == quote.tenant_id,
                CrmQuoteEvent.quote_id == quote.id,
                CrmQuoteEvent.version == (quote.version or 1),
                CrmQuoteEvent.kind.in_(("reminder_sent", "reminder_skipped")),
            )
            .order_by(CrmQuoteEvent.id.desc())
            .limit(1)
        )
    ).first()
    return (row[0], row[1] or "") if row else None


async def remind_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends one due reminder; False when none is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_quote_reminder()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        quote = await db.get(CrmQuote, claim.id)
        if quote is None or quote.status != "sent":
            return True
        # Marked first: a channel that keeps failing must not make the worker repeat it all day.
        quote.last_reminder_at = now()
        await db.flush()
        outcome = await quotes_send.remind(db, quote)
        if outcome == "sent":
            quote.reminders_sent = (quote.reminders_sent or 0) + 1
            quotes.event(db, quote, "reminder_sent", label="Janus", channel=quote.sent_channel)
        elif await _last_reminder(db, quote) != ("reminder_skipped", outcome):
            # Tried again each day (a closed WhatsApp window may open), said once per reason.
            quotes.event(db, quote, "reminder_skipped", label="Janus", details={"reason": outcome})
        await db.flush()
        return True
