"""A customer's quotes under a privacy erasure (privacy/service.erase).

A quote that became an invoice keeps what the invoice needs. Every other quote loses its customer:
the bill-to and ship-to on the quote and on every copy that was sent, the title (the deal's name
when it was made; it becomes "Deal <id>", as the deal does), the notes and every reason or note
someone wrote on it, the public link, the stored PDFs (made again from the anonymised quote when
asked for), the customer's e-signatures and signing codes. Amounts, lines, tax and numbering stay.
On every quote, the customer's views and signing steps keep no address, browser, name or email,
and no event keeps where the quote was sent, who accepted it, or a note or reason someone wrote.
"""

from typing import Any

from sqlalchemy import Select, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.crm.price_book_models import CrmQuoteEsign, CrmQuoteSignature, CrmQuoteSignOtp
from janus_api.crm.quote_models import CrmQuote, CrmQuoteEvent, CrmQuoteVersion


async def erase_customer(
    db: AsyncSession, tenant_id: int, deal_ids: list[int], invoiced: Select[Any]
) -> list[str]:
    """Erases the customer from the quotes of `deal_ids` (`invoiced`: quote ids an invoice keeps).
    Returns the stored files to delete once the change is saved."""
    if not deal_ids:
        return []
    quote_ids = list(
        (
            await db.scalars(
                select(CrmQuote.id).where(
                    CrmQuote.tenant_id == tenant_id, CrmQuote.deal_id.in_(deal_ids)
                )
            )
        ).all()
    )
    if not quote_ids:
        return []
    open_ids = list(
        (
            await db.scalars(
                select(CrmQuote.id).where(
                    CrmQuote.tenant_id == tenant_id,
                    CrmQuote.id.in_(quote_ids),
                    CrmQuote.id.not_in(invoiced),
                )
            )
        ).all()
    )
    # The events are append-only; this transaction may take the customer out of them.
    await db.execute(text("SELECT set_config('janus.erase', 'on', true)"))
    on_quotes = (CrmQuoteEvent.tenant_id == tenant_id, CrmQuoteEvent.quote_id.in_(quote_ids))
    # Whoever recorded it, an event keeps no address the quote went to or name it was accepted by
    # (a sent event's `to`; elsewhere `to` is e.g. a line's new HSN code), and no note or reason
    # someone wrote. A skipped reminder's reason is Janus's own code, which the reminders read.
    await db.execute(
        update(CrmQuoteEvent)
        .where(*on_quotes)
        .values(
            ip=None,
            user_agent=None,
            details=text(
                "details - ARRAY['email', 'name', 'contact', 'note']"
                " - CASE WHEN kind = 'sent' THEN ARRAY['to'] ELSE ARRAY[]::text[] END"
                " - CASE WHEN kind = 'reminder_skipped' THEN ARRAY[]::text[]"
                " ELSE ARRAY['reason'] END"
            ),
        )
    )
    await db.execute(
        update(CrmQuoteEvent)
        .where(*on_quotes, CrmQuoteEvent.actor_user_id.is_(None))
        .values(actor_label="Customer")
    )
    files: list[str] = []
    if not open_ids:
        return files
    on_open = (CrmQuote.tenant_id == tenant_id, CrmQuote.id.in_(open_ids))
    await db.execute(
        update(CrmQuote)
        .where(*on_open)
        .values(
            title=func.concat("Deal ", CrmQuote.deal_id),
            notes="",
            accepted_note=None,
            decline_reason=None,
            cancel_reason=None,
            approval_note=None,
            bill_to={},
            ship_to=None,
            accepted_by_name=None,
            accepted_contact=None,
            acceptance_ip=None,
            acceptance_ua=None,
            public_token_hash=None,
        )
    )
    on_versions = (
        CrmQuoteVersion.tenant_id == tenant_id,
        CrmQuoteVersion.quote_id.in_(open_ids),
    )
    files += [
        key
        for key in (await db.scalars(select(CrmQuoteVersion.pdf_key).where(*on_versions))).all()
        if key
    ]
    await db.execute(
        update(CrmQuoteVersion)
        .where(*on_versions)
        .values(
            document=text(
                "CASE WHEN document IS NULL THEN NULL ELSE document"
                ' || \'{"billTo": {}, "shipTo": null, "notes": ""}\'::jsonb'
                " || jsonb_build_object('title', (SELECT q.title FROM crm_quotes q"
                " WHERE q.tenant_id = crm_quote_versions.tenant_id"
                " AND q.id = crm_quote_versions.quote_id)) END"
            ),
            # The copy a revision keeps of the version before it holds that version's notes.
            snapshot=text(
                "CASE WHEN snapshot ? 'notes' THEN snapshot || '{\"notes\": \"\"}'::jsonb"
                " ELSE snapshot END"
            ),
            pdf_key=None,
        )
    )
    signed = (
        await db.execute(
            delete(CrmQuoteSignature)
            .where(
                CrmQuoteSignature.tenant_id == tenant_id,
                CrmQuoteSignature.quote_id.in_(open_ids),
                CrmQuoteSignature.party == "customer",
            )
            .returning(CrmQuoteSignature.signature_key)
        )
    ).scalars()
    files += list(signed)
    copies = (
        await db.execute(
            delete(CrmQuoteEsign)
            .where(CrmQuoteEsign.tenant_id == tenant_id, CrmQuoteEsign.quote_id.in_(open_ids))
            .returning(CrmQuoteEsign.original_pdf_key, CrmQuoteEsign.signed_pdf_key)
        )
    ).all()
    files += [key for row in copies for key in row if key]
    await db.execute(
        delete(CrmQuoteSignOtp).where(
            CrmQuoteSignOtp.tenant_id == tenant_id, CrmQuoteSignOtp.quote_id.in_(open_ids)
        )
    )
    return files
