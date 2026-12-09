"""Price book, discount limit and quote e-signature endpoints (signed in), and the customer's
signing steps on the quote link (public)."""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import CurrentActor, Db, request_device, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.crm import price_book_schemas as ps
from janus_api.crm import price_books, quote_esign
from janus_api.crm import quote_schemas as qs
from janus_api.crm.field_security import FieldSecureRoute
from janus_api.crm.quotes_router import _pdf

router = APIRouter(prefix="/v1", tags=["Price books and signatures"], route_class=FieldSecureRoute)
public = APIRouter(prefix="/v1/public/quotes", tags=["Quotes (customer link)"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Settings = Annotated[Actor, Depends(require("settings:manage"))]
ONE = Decimal(1)
Approver = Annotated[Actor, Depends(require("quotes:approve"))]


async def _assigner(actor: CurrentActor) -> Actor:
    if not price_books.can_assign(actor):
        raise ApiError(
            "forbidden", "A sales manager or admin chooses a customer's price book.", 403
        )
    return actor


Assigner = Annotated[Actor, Depends(_assigner)]


@router.get("/price-books", response_model=list[ps.PriceBookOut])
async def list_price_books(actor: Reader, db: Db) -> list[ps.PriceBookOut]:
    return await price_books.list_books(db, actor)


@router.post("/price-books", response_model=ps.PriceBookDetail, status_code=201)
async def create_price_book(data: ps.PriceBookIn, actor: Settings, db: Db) -> ps.PriceBookDetail:
    return await price_books.save_book(db, actor, None, data)


@router.put("/price-books/assign", response_model=ps.LinkOut | None)
async def assign_price_book(data: ps.LinkIn, actor: Assigner, db: Db) -> ps.LinkOut | None:
    return await price_books.set_link(db, actor, data)


@router.get("/price-books/{book_id}", response_model=ps.PriceBookDetail)
async def get_price_book(book_id: Identifier, actor: Reader, db: Db) -> ps.PriceBookDetail:
    return await price_books.get_book(db, actor, book_id)


@router.put("/price-books/{book_id}", response_model=ps.PriceBookDetail)
async def save_price_book(
    book_id: Identifier, data: ps.PriceBookIn, actor: Settings, db: Db
) -> ps.PriceBookDetail:
    return await price_books.save_book(db, actor, book_id, data)


@router.delete("/price-books/{book_id}", status_code=204)
async def delete_price_book(book_id: Identifier, actor: Settings, db: Db) -> Response:
    await price_books.delete_book(db, actor, book_id)
    return Response(status_code=204)


@router.get("/deals/{deal_id}/price-book", response_model=ps.AppliesOut)
async def deal_price_book(deal_id: Identifier, actor: Reader, db: Db) -> ps.AppliesOut:
    return await price_books.applies_to_deal(db, actor, deal_id)


@router.get("/contacts/{contact_id}/price-book", response_model=ps.CustomerBookOut)
async def customer_price_book(contact_id: Identifier, actor: Reader, db: Db) -> ps.CustomerBookOut:
    return await price_books.applies_to_contact(db, actor, contact_id)


@router.get("/quotes/{quote_id}/price", response_model=ps.PriceOut)
async def quote_line_price(
    quote_id: Identifier,
    actor: Reader,
    db: Db,
    product_id: Annotated[int, Query(alias="productId", gt=0, le=2**63 - 1)],
    quantity: Annotated[Decimal, Query(gt=0, le=Decimal("1000000"))] = ONE,
) -> ps.PriceOut:
    return await price_books.price_for_quote(db, actor, quote_id, product_id, quantity)


@router.get("/quotes/discount-limits", response_model=ps.LimitsOut)
async def discount_limits(actor: Reader, db: Db) -> ps.LimitsOut:
    return await price_books.limits_out(db, actor)


@router.put("/quotes/discount-limits", response_model=ps.LimitsOut)
async def save_discount_limits(data: ps.LimitsIn, actor: Settings, db: Db) -> ps.LimitsOut:
    return await price_books.save_limits(db, actor, data)


@router.get("/quotes/{quote_id}/signature", response_model=ps.EsignSummary)
async def quote_signature(quote_id: Identifier, actor: Reader, db: Db) -> ps.EsignSummary:
    return await quote_esign.summary(db, actor, quote_id)


@router.get("/quotes/{quote_id}/signed-pdf")
async def quote_signed_pdf(
    quote_id: Identifier, actor: Reader, db: Db, inline: bool = False
) -> Response:
    data, name = await quote_esign.signed_pdf(db, actor, quote_id)
    return _pdf(data, name, inline)


@router.post("/quotes/{quote_id}/countersign", response_model=ps.EsignSummary)
async def countersign_quote(
    quote_id: Identifier, data: ps.CountersignIn, actor: Approver, db: Db, request: Request
) -> ps.EsignSummary:
    return await quote_esign.countersign(
        db, actor, quote_id, data, request_ip(request), request_device(request)
    )


@public.post("/{token}/sign/start", response_model=ps.SignStartOut)
async def public_sign_start(
    token: str, data: ps.SignStartIn, db: Db, request: Request
) -> ps.SignStartOut:
    return await quote_esign.start(db, token, data, request_ip(request), request_device(request))


@public.post("/{token}/sign", response_model=qs.PublicQuoteOut)
async def public_sign(token: str, data: ps.SignIn, db: Db, request: Request) -> qs.PublicQuoteOut:
    return await quote_esign.sign(db, token, data, request_ip(request), request_device(request))


@public.get("/{token}/signed-pdf")
async def public_signed_pdf(token: str, db: Db, inline: bool = False) -> Response:
    data, name = await quote_esign.public_signed_pdf(db, token)
    return _pdf(data, name, inline)
