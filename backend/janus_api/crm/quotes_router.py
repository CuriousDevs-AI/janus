"""Quote endpoints: the team's (signed in, CRM scope) and the customer's public link."""

from typing import Annotated, Literal
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Depends, Query, Request, Response

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.deps import (
    Credentials,
    CurrentActor,
    Db,
    request_device,
    request_ip,
    require,
)
from janus_api.core.errors import ApiError
from janus_api.crm import quote_schemas as qs
from janus_api.crm import quotes, quotes_doc, quotes_public, quotes_send
from janus_api.crm.field_security import FieldSecureRoute, current

router = APIRouter(prefix="/v1", tags=["Quotes"], route_class=FieldSecureRoute)
public = APIRouter(prefix="/v1/public/quotes", tags=["Quotes (customer link)"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]
Approver = Annotated[Actor, Depends(require("quotes:approve"))]
Settings = Annotated[Actor, Depends(require("settings:manage"))]


async def _hsn_fixer(actor: CurrentActor) -> Actor:
    if "billing:manage" not in actor.permissions and "quotes:approve" not in actor.permissions:
        raise ApiError(
            "forbidden", "Finance or a sales manager fixes HSN codes on accepted quotes.", 403
        )
    return actor


HsnFixer = Annotated[Actor, Depends(_hsn_fixer)]


def _pdf(data: bytes, name: str, inline: bool) -> Response:
    disposition = "inline" if inline else "attachment"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f"{disposition}; filename=\"{name}\"; filename*=UTF-8''{urlquote(name)}"
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/gst/rates", response_model=qs.GstRatesOut)
async def gst_rates(actor: Reader) -> qs.GstRatesOut:
    return qs.GstRatesOut(
        rates=[format(r, "f") for r in gst.RATES],
        current=[format(r, "f") for r in gst.CURRENT_RATES],
        check=[format(r, "f") for r in gst.CHECK_RATES],
        supplyTypes=gst.SUPPLY_TYPES,
        states=gst.STATES,
    )


@router.get("/quotes", response_model=qs.QuotePage)
async def list_quotes(
    actor: Reader,
    db: Db,
    deal_id: Identifier | None = None,
    status: qs.QuoteStatus | None = None,
    q: str = Query(default="", max_length=80),
    owner: str | None = Query(default=None, pattern=r"^(me|\d{1,18})$"),
    awaiting: Literal["my_approval"] | None = None,
    viewed: bool = False,
    expiring_days: int | None = Query(default=None, ge=0, le=60),
    limit: int = Query(default=quotes.PAGE, ge=1, le=100),
    cursor: str | None = Query(default=None, pattern=r"^\d{1,7}$"),
) -> qs.QuotePage:
    return await quotes.list_quotes(
        db,
        actor,
        quotes.ListFilters(
            deal_id=deal_id,
            status=status,
            q=q,
            owner=owner,
            awaiting_me=awaiting == "my_approval",
            viewed_unanswered=viewed,
            expiring_days=expiring_days,
            limit=limit,
            cursor=int(cursor or 0),
        ),
    )


@router.get("/quotes/summary", response_model=qs.QuoteSummary)
async def quote_summary(actor: Reader, db: Db) -> qs.QuoteSummary:
    return await quotes.summary(db, actor)


@router.get("/quotes/settings", response_model=qs.QuoteSettingsOut)
async def quote_settings(actor: Reader, db: Db) -> qs.QuoteSettingsOut:
    return await quotes_doc.settings_out(db, actor)


@router.put("/quotes/settings", response_model=qs.QuoteSettingsOut)
async def save_quote_settings(
    data: qs.QuoteSettingsIn, actor: Settings, db: Db
) -> qs.QuoteSettingsOut:
    return await quotes_doc.save_settings(db, actor, data)


@router.get("/deals/{deal_id}/quote-setup", response_model=qs.QuoteSetup)
async def quote_setup(deal_id: Identifier, actor: Reader, db: Db) -> qs.QuoteSetup:
    return await quotes.setup(db, actor, deal_id)


@router.post("/deals/{deal_id}/quote", response_model=qs.QuoteOut, status_code=201)
async def create_quote(
    deal_id: Identifier, data: qs.QuoteCreateIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.create_quote(db, actor, deal_id, data)


@router.get("/quotes/{quote_id}", response_model=qs.QuoteOut)
async def get_quote(quote_id: Identifier, actor: Reader, db: Db) -> qs.QuoteOut:
    return await quotes.get_quote(db, actor, quote_id)


@router.put("/quotes/{quote_id}", response_model=qs.QuoteOut)
async def edit_quote(
    quote_id: Identifier, data: qs.QuoteUpdateIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.update_quote(db, actor, quote_id, data)


@router.patch("/quotes/{quote_id}", response_model=qs.QuoteOut)
async def update_quote_status(
    quote_id: Identifier, data: qs.QuoteStatusUpdate, actor: Writer, db: Db, request: Request
) -> qs.QuoteOut:
    return await quotes.update_quote_status(db, actor, quote_id, data, request_ip(request))


@router.post("/quotes/{quote_id}/revise", response_model=qs.QuoteOut, status_code=201)
async def revise_quote(
    quote_id: Identifier, data: qs.QuoteReviseIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.revise_quote(db, actor, quote_id, data)


@router.post("/quotes/{quote_id}/refresh", response_model=qs.QuoteOut)
async def refresh_quote(quote_id: Identifier, actor: Writer, db: Db) -> qs.QuoteOut:
    return await quotes.refresh_from_deal(db, actor, quote_id)


@router.post("/quotes/{quote_id}/duplicate", response_model=qs.QuoteOut, status_code=201)
async def duplicate_quote(quote_id: Identifier, actor: Writer, db: Db) -> qs.QuoteOut:
    return await quotes.duplicate_quote(db, actor, quote_id)


@router.post("/quotes/{quote_id}/cancel", response_model=qs.QuoteOut)
async def cancel_quote(
    quote_id: Identifier, data: qs.ReasonIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.cancel_quote(db, actor, quote_id, data)


@router.post("/quotes/{quote_id}/request-approval", response_model=qs.QuoteOut)
async def request_approval(
    quote_id: Identifier, data: qs.NoteIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.request_approval(db, actor, quote_id, data)


@router.post("/quotes/{quote_id}/approve", response_model=qs.QuoteOut)
async def approve_quote(
    quote_id: Identifier, data: qs.NoteIn, actor: Approver, db: Db
) -> qs.QuoteOut:
    return await quotes.decide_approval(db, actor, quote_id, True, data.note)


@router.post("/quotes/{quote_id}/reject-approval", response_model=qs.QuoteOut)
async def reject_approval(
    quote_id: Identifier, data: qs.ReasonIn, actor: Approver, db: Db
) -> qs.QuoteOut:
    return await quotes.decide_approval(db, actor, quote_id, False, data.reason)


@router.patch("/quotes/{quote_id}/reminders", response_model=qs.QuoteOut)
async def quote_reminders(
    quote_id: Identifier, data: qs.RemindersIn, actor: Writer, db: Db
) -> qs.QuoteOut:
    return await quotes.set_reminders(db, actor, quote_id, data)


@router.patch("/quotes/{quote_id}/items/{item_id}/hsn", response_model=qs.QuoteOut)
async def fix_quote_hsn(
    quote_id: Identifier,
    item_id: Identifier,
    data: qs.HsnFixIn,
    actor: HsnFixer,
    db: Db,
    request: Request,
) -> qs.QuoteOut:
    return await quotes.fix_hsn(db, actor, quote_id, item_id, data, request_ip(request))


@router.get("/quotes/{quote_id}/send-options", response_model=qs.SendOptions)
async def send_options(quote_id: Identifier, actor: Writer, db: Db) -> qs.SendOptions:
    return await quotes_send.send_options(db, actor, quote_id)


@router.post("/quotes/{quote_id}/send", response_model=qs.SendOut)
async def send_quote(
    quote_id: Identifier, data: qs.SendIn, actor: Writer, db: Db, request: Request
) -> qs.SendOut:
    return await quotes_send.send(db, actor, quote_id, data, request_ip(request))


@router.get("/quotes/{quote_id}/versions", response_model=list[qs.QuoteVersionOut])
async def quote_versions(quote_id: Identifier, actor: Reader, db: Db) -> list[qs.QuoteVersionOut]:
    return await quotes.list_versions(db, actor, quote_id)


@router.get("/quotes/{quote_id}/events", response_model=list[qs.QuoteEventOut])
async def quote_events(quote_id: Identifier, actor: Reader, db: Db) -> list[qs.QuoteEventOut]:
    return await quotes.list_events(db, actor, quote_id)


@router.get("/quotes/{quote_id}/document", response_model=qs.DocumentOut)
async def quote_document(
    quote_id: Identifier,
    actor: Reader,
    db: Db,
    version: int | None = Query(default=None, ge=1, le=1000),
) -> qs.DocumentOut:
    return await quotes_doc.document_out(db, actor, quote_id, version)


@router.get("/quotes/{quote_id}/pdf")
async def quote_pdf(
    quote_id: Identifier,
    actor: Reader,
    db: Db,
    version: int | None = Query(default=None, ge=1, le=1000),
    inline: bool = False,
) -> Response:
    if {"amount", "discount", "phone", "email", "gstin", "address"} & current().hidden:
        raise ApiError(
            "field_hidden",
            "Your role hides some of this quote's details, so it can't download the quote PDF.",
            403,
        )
    quote = await quotes.visible(db, actor, quote_id)
    data, name = await quotes_doc.pdf_of(db, quote, version)
    return _pdf(data, name, inline)


# The customer's side: no account; the link's token is the key.


@public.get("/{token}", response_model=qs.PublicQuoteOut)
async def public_view(
    token: str, db: Db, request: Request, credentials: Credentials
) -> qs.PublicQuoteOut:
    # The web server passes on the viewer's Janus sign-in, if any, so the company's own people
    # opening the link are not counted as the customer.
    access = credentials.credentials if credentials else None
    return await quotes_public.view(db, token, request_ip(request), request_device(request), access)


@public.get("/{token}/pdf")
async def public_pdf(token: str, db: Db, inline: bool = False) -> Response:
    data, name = await quotes_public.pdf(db, token)
    return _pdf(data, name, inline)


@public.post("/{token}/accept", response_model=qs.PublicQuoteOut)
async def public_accept(
    token: str, data: qs.PublicAcceptIn, db: Db, request: Request
) -> qs.PublicQuoteOut:
    return await quotes_public.accept(db, token, data, request_ip(request), request_device(request))


@public.post("/{token}/decline", response_model=qs.PublicQuoteOut)
async def public_decline(
    token: str, data: qs.PublicDeclineIn, db: Db, request: Request
) -> qs.PublicQuoteOut:
    return await quotes_public.decline(
        db, token, data, request_ip(request), request_device(request)
    )
