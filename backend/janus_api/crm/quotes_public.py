"""The customer's side of a quote: a link with no account. They read the latest sent version,
download its PDF, and accept (typing their name) or decline (with a reason).

The link's token is the key; only its sha256 is stored. quote_token_tenant() finds the company,
then every query runs under that company's row-level security. An acceptance records the name,
IP, browser, the version and the sha256 of the document they saw. Responses carry no internal
ids. Each link may be read 30 times and answered 5 times an hour.
"""

import re
from datetime import date, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import as_customer
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.core.security import decode_access, now
from janus_api.core.tenancy import set_context
from janus_api.crm import notifications, quotes, quotes_doc
from janus_api.crm import quote_schemas as qs
from janus_api.crm.notifications import Kind
from janus_api.crm.quote_models import CrmQuote, CrmQuoteEvent, CrmQuoteVersion
from janus_api.crm.quotes_send import token_hash
from janus_api.org import overview as org

GETS_PER_HOUR = 30
POSTS_PER_HOUR = 5
LINK_DAYS_AFTER_VALIDITY = 30
_NOT_FOUND = ("quote_not_found", "This quotation link is not valid or was withdrawn.", 404)


async def _quote(db: AsyncSession, token: str) -> CrmQuote:
    if not 30 <= len(token) <= 80 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise ApiError(*_NOT_FOUND)
    hashed = token_hash(token)
    tenant_id = await db.scalar(text("SELECT quote_token_tenant(:h)"), {"h": hashed})
    if tenant_id is None:
        raise ApiError(*_NOT_FOUND)
    await set_context(db, tenant_id=int(tenant_id))
    quote = await db.scalar(
        select(CrmQuote).where(CrmQuote.public_token_hash == hashed).with_for_update()
    )
    if quote is None:
        raise ApiError(*_NOT_FOUND)
    return quote


def _count(quote: CrmQuote, kind: str) -> None:
    ts = now()
    if quote.link_window_at is None or quote.link_window_at < ts - timedelta(hours=1):
        quote.link_window_at, quote.link_gets, quote.link_posts = ts, 0, 0
    if kind == "get":
        quote.link_gets = (quote.link_gets or 0) + 1
        if quote.link_gets > GETS_PER_HOUR:
            raise ApiError(
                "rate_limited", "Too many requests. Try again in an hour.", 429, commit=True
            )
    else:
        quote.link_posts = (quote.link_posts or 0) + 1
        if quote.link_posts > POSTS_PER_HOUR:
            raise ApiError(
                "rate_limited", "Too many requests. Try again in an hour.", 429, commit=True
            )


async def _version(db: AsyncSession, quote: CrmQuote) -> CrmQuoteVersion:
    row = await quotes_doc.latest_sent(db, quote)
    if row is None or row.document is None:
        raise ApiError(*_NOT_FOUND)
    return row


def _link_dead(quote: CrmQuote) -> bool:
    return quote.valid_until is not None and quotes.today() > quote.valid_until + timedelta(
        days=LINK_DAYS_AFTER_VALIDITY
    )


def _expired(quote: CrmQuote) -> bool:
    return quote.status == "expired" or (
        quote.status == "sent"
        and quote.valid_until is not None
        and quote.valid_until < quotes.today()
    )


async def _out(db: AsyncSession, quote: CrmQuote, row: CrmQuoteVersion) -> qs.PublicQuoteOut:
    from janus_api.org import overview as org

    company = await org.company(db, quote.tenant_id)
    document = dict(row.document or {})
    seller = document.get("seller") or {}
    dead = _link_dead(quote) and quote.status != "accepted"
    responded = quote.accepted_at if quote.status == "accepted" else quote.declined_at
    from janus_api.crm import quote_esign

    signing = await quote_esign.public_state(db, quote, row.version)
    can_respond = quote.status == "sent" and row.version == quote.version and not _expired(quote)
    return qs.PublicQuoteOut(
        company=seller.get("name") or (company.name if company else ""),
        number=quote.number,
        version=row.version,
        status="revising" if quote.status == "draft" else quote.status,
        validUntil=quote.valid_until
        if row.version == quote.version
        else (date.fromisoformat(document["validUntil"]) if document.get("validUntil") else None),
        total=(document.get("totals") or {}).get("total", "0.00"),
        canRespond=quote.status == "sent" and row.version == quote.version and not _expired(quote),
        expired=_expired(quote) or dead,
        respondedAt=responded if quote.status in ("accepted", "rejected") else None,
        respondedBy=quote.accepted_by_name if quote.status == "accepted" else None,
        declineReason=quote.decline_reason if quote.status == "rejected" else None,
        sellerEmail=seller.get("email") or None,
        sellerPhone=seller.get("phone") or None,
        sha256=row.sha256,
        document={} if dead else document,
        canSign=can_respond,
        **signing,
    )


async def _notify(db: AsyncSession, quote: CrmQuote, kind: Kind, detail: str = "") -> None:
    """Tells the quote's owner in their notifications; the worker sends it to their browsers
    afterwards, so the customer's page never waits on a push service."""
    await notifications.quote_answered(db, quote, kind, detail)


async def _own_team(db: AsyncSession, tenant_id: int, access: str | None) -> bool:
    """Whether the link is opened by someone signed in to Janus as a member of the quote's own
    company: a salesperson checking what the customer sees is not the customer."""
    if not access:
        return False
    try:
        user_id, _, _ = decode_access(access)
    except ApiError:
        return False
    return await org.active_role(db, tenant_id, user_id) is not None


async def view(
    db: AsyncSession, token: str, ip: str | None, user_agent: str, access: str | None = None
) -> qs.PublicQuoteOut:
    quote = await _quote(db, token)
    _count(quote, "get")
    row = await _version(db, quote)
    if await _own_team(db, quote.tenant_id, access):
        await db.flush()
        return await _out(db, quote, row)
    since = now() - timedelta(minutes=30)
    seen = await db.scalar(
        select(CrmQuoteEvent.id)
        .where(
            CrmQuoteEvent.tenant_id == quote.tenant_id,
            CrmQuoteEvent.quote_id == quote.id,
            CrmQuoteEvent.kind == "viewed",
            CrmQuoteEvent.ip == ip,
            CrmQuoteEvent.user_agent == (user_agent[:512] or None),
            CrmQuoteEvent.at >= since,
        )
        .limit(1)
    )
    if seen is None:
        first = quote.first_viewed_at is None
        ts = now()
        quote.view_count = (quote.view_count or 0) + 1
        quote.first_viewed_at = quote.first_viewed_at or ts
        quote.last_viewed_at = ts
        quotes.event(
            db,
            quote,
            "viewed",
            label="Customer",
            ip=ip,
            user_agent=user_agent,
            details={"version": row.version},
        )
        await db.flush()
        if first:
            await _notify(db, quote, "quote_viewed", "They opened it for the first time.")
    await db.flush()
    return await _out(db, quote, row)


async def pdf(db: AsyncSession, token: str) -> tuple[bytes, str]:
    quote = await _quote(db, token)
    _count(quote, "get")
    row = await _version(db, quote)
    if _link_dead(quote) and quote.status != "accepted":
        raise ApiError("link_expired", "This quotation has expired.", 410, commit=True)
    data, name = await quotes_doc.pdf_of(db, quote, row.version)
    await db.flush()
    return data, name


def _refuse_closed(quote: CrmQuote, row: CrmQuoteVersion, version: int) -> None:
    if quote.status == "accepted":
        raise ApiError("already_accepted", "This quotation was already accepted.", 409, commit=True)
    if quote.status == "rejected":
        raise ApiError("already_declined", "This quotation was already declined.", 409, commit=True)
    if quote.status == "draft" or version != row.version or row.version != quote.version:
        raise ApiError(
            "quote_revised",
            "This quote was updated; please review the new version.",
            409,
            commit=True,
        )
    if _expired(quote):
        raise ApiError(
            "quote_expired",
            "This quotation has expired. Ask the seller for a new one.",
            409,
            commit=True,
        )


async def accept(
    db: AsyncSession, token: str, data: qs.PublicAcceptIn, ip: str | None, user_agent: str
) -> qs.PublicQuoteOut:
    quote = await _quote(db, token)
    _count(quote, "post")
    row = await _version(db, quote)
    _refuse_closed(quote, row, data.version)
    owner = await db.get(User, quote.owner_id or quote.created_by or 0)
    if owner is None:
        raise ApiError(
            "quote_unavailable",
            "This quotation cannot be accepted online. Contact the seller.",
            409,
        )
    name = " ".join(data.name.split())
    # The deal moves as its owner would move it; the audit rows name the customer.
    as_customer(db, name)
    await quotes.accept(
        db,
        quote,
        quotes.system_actor(owner, quote.tenant_id),
        via="link",
        user_id=None,
        label=f"Customer: {name}"[:160],
        name=name,
        contact=data.contact.strip() or None,
        ip=ip,
        user_agent=user_agent,
        doc_sha=row.sha256,
    )
    await db.flush()
    await _notify(db, quote, "quote_accepted", f"Accepted online by {name}.")
    return await _out(db, quote, row)


async def decline(
    db: AsyncSession, token: str, data: qs.PublicDeclineIn, ip: str | None, user_agent: str
) -> qs.PublicQuoteOut:
    quote = await _quote(db, token)
    _count(quote, "post")
    row = await _version(db, quote)
    _refuse_closed(quote, row, data.version)
    as_customer(db, "")
    await quotes.decline(
        db,
        quote,
        via="link",
        reason=data.reason,
        user_id=None,
        label="Customer",
        ip=ip,
        user_agent=user_agent,
    )
    await db.flush()
    await _notify(db, quote, "quote_declined", data.reason)
    return await _out(db, quote, row)
