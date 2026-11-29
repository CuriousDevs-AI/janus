from typing import Annotated

from fastapi import APIRouter, Depends, Request

from janus_api.auth.service import Actor
from janus_api.billing import change, schemas, service
from janus_api.core.deps import CurrentActor, Db, request_ip
from janus_api.core.errors import ApiError
from janus_api.org import overview as org

router = APIRouter(prefix="/v1/billing", tags=["Billing"])


async def account_owner(actor: CurrentActor, db: Db) -> Actor:
    """The plan belongs to the login that owns companies: only an Owner changes or pays for it.
    Declared on every route that changes billing; the service checks again."""
    if not await org.owned_tenants(db, actor.user.id):
        raise ApiError("forbidden", "The plan belongs to the Owner of the companies.", 403)
    return actor


AccountOwner = Annotated[Actor, Depends(account_owner)]


@router.get("", response_model=schemas.BillingOut)
async def read_billing(actor: CurrentActor, db: Db) -> schemas.BillingOut:
    """Anyone may read it: for someone who owns no company it says the plan is the Owner's."""
    return await service.view(db, actor.user.id, actor.session.tenant_id)


@router.put("/plan", response_model=schemas.BillingOut)
async def change_plan(
    data: schemas.PlanChange, actor: AccountOwner, db: Db, request: Request
) -> schemas.BillingOut:
    return await service.change_plan(
        db, actor.user.id, actor.session.tenant_id, data.plan, data.keep, request_ip(request)
    )


@router.put("/details", response_model=schemas.BillingOut)
async def set_details(
    data: schemas.BillingDetails, actor: AccountOwner, db: Db, request: Request
) -> schemas.BillingOut:
    return await service.set_details(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.get("/preview", response_model=schemas.ChangePreview)
async def preview(
    actor: AccountOwner, db: Db, plan: schemas.PlanId, keep: str = ""
) -> schemas.ChangePreview:
    return await change.preview(
        db, actor.user.id, actor.session.tenant_id, plan, [item for item in keep.split(",") if item]
    )


@router.post("/sample-invoices", response_model=schemas.BillingOut)
async def sample_invoices(
    data: schemas.SampleInvoices, actor: AccountOwner, db: Db, request: Request
) -> schemas.BillingOut:
    return await service.add_sample_invoices(
        db, actor.user.id, actor.session.tenant_id, data.months, request_ip(request)
    )


@router.post("/checkout", response_model=schemas.CheckoutOut)
async def checkout(
    data: schemas.Checkout, actor: AccountOwner, db: Db, request: Request
) -> schemas.CheckoutOut:
    return await service.checkout(
        db,
        actor.user.id,
        actor.user.name,
        actor.user.email,
        data.plan,
        data.keep,
        request_ip(request),
    )


@router.post("/checkout/verify", response_model=schemas.BillingOut)
async def verify(
    data: schemas.CheckoutVerify, actor: CurrentActor, db: Db, request: Request
) -> schemas.BillingOut:
    """Confirms a payment by its order: an order that is not this person's is simply not found."""
    return await service.verify(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.post("/razorpay/webhook", status_code=204)
async def razorpay_webhook(request: Request, db: Db) -> None:
    await service.webhook(
        db,
        await request.body(),
        request.headers.get("x-razorpay-signature", ""),
        request_ip(request),
    )
