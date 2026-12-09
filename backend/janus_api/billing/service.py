"""Reading and changing the account's plan, paying for it through Razorpay, and its invoices.

The plan, payments and invoices are the person's own rows (row-level security on app.user_id).
A paid plan is bought through Razorpay: the server makes the order, Razorpay Checkout takes the
payment in the browser, and the plan changes only once Razorpay's signature checks out, from the
browser's confirmation or from Razorpay's webhook, whichever comes first. Outside production a plan
can also change at once with nothing charged (test mode), and sample invoices can be made.
"""

import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.billing import change, schemas
from janus_api.billing.models import (
    AccountBillingDetails,
    AccountInvoice,
    AccountPayment,
    AccountPlan,
    AccountRefund,
)
from janus_api.billing.plans import (
    BY_ID,
    ENTITLEMENTS,
    GST_RATE,
    PLANS,
    SAC,
    STATES,
    Plan,
    first_plan,
    includes,
)
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.org import overview as org
from janus_api.org import service as org_service

log = logging.getLogger(__name__)


def _today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _rupees(paise: int) -> str:
    return str((Decimal(paise) / 100).quantize(Decimal("0.01")))


def _add_month(day: date) -> date:
    """The same day next month, or that month's last day where it is shorter."""
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    following = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return min(date(year, month, 1) + timedelta(days=day.day - 1), following - timedelta(days=1))


def _plan_out(plan: Plan) -> schemas.PlanOut:
    return schemas.PlanOut(
        id=plan.id,
        name=plan.name,
        tagline=plan.tagline,
        price=None if plan.price_paise is None else _rupees(plan.price_paise),
        companies=plan.companies,
        logins=plan.logins,
        features=list(plan.features),
    )


def _changes_allowed() -> bool:
    return get_settings().environment != "production"


RAZORPAY = "https://api.razorpay.com/v1"


def _razorpay() -> tuple[str, str] | None:
    """The key id and secret, or None while Razorpay is not set up."""
    settings = get_settings()
    secret = settings.razorpay_key_secret.get_secret_value()
    return (settings.razorpay_key_id, secret) if settings.razorpay_key_id and secret else None


def _payments() -> Literal["razorpay", "test", "off"]:
    return "razorpay" if _razorpay() else "test" if _changes_allowed() else "off"


def _signed(message: bytes, secret: str, signature: str) -> bool:
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _order_refused(response: httpx.Response) -> None:
    """Logs why Razorpay refused an order (its status and error, never the keys) and says what
    it means: a 4xx is Janus's payment set-up, which waiting will not fix; a 5xx is Razorpay's."""
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        error = {}
    log.warning(
        '{"event": "razorpay_order_refused", "status": %d, "code": %s, "description": %s}',
        response.status_code,
        json.dumps(str(error.get("code") or "")[:80]),
        json.dumps(str(error.get("description") or "")[:300]),
    )
    if response.status_code < 500:
        raise ApiError(
            "payment_unavailable",
            "Payments are not available right now, and the problem has been noted for Janus"
            " support. Your plan is unchanged; nothing was charged.",
            502,
        )
    raise ApiError(
        "payment_unavailable", "Razorpay could not take the order just now. Try again.", 502
    )


async def _create_order(amount: int, receipt: str, notes: dict[str, str]) -> str:
    """Makes a Razorpay order for the amount, in paise, and returns its id."""
    keys = _razorpay()
    assert keys is not None
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{RAZORPAY}/orders",
                auth=keys,
                json={"amount": amount, "currency": "INR", "receipt": receipt, "notes": notes},
            )
    except httpx.HTTPError as error:
        log.warning('{"event": "razorpay_order_unreachable", "type": "%s"}', type(error).__name__)
        raise ApiError(
            "payment_unavailable", "Razorpay could not be reached. Try again.", 502
        ) from error
    if response.status_code >= 300:
        _order_refused(response)
    order_id: str = response.json()["id"]
    return order_id


async def check_room(db: AsyncSession, tenant_id: int, *, company: bool = False) -> None:
    """Refuses one more company (`company`) or one more seat (a member or an invitation) past the
    plan of the account the company belongs to. The caller is inside that company's context."""
    if not get_settings().plan_limits:
        return
    usage = (
        await db.execute(text("SELECT * FROM plan_usage(:tenant)"), {"tenant": tenant_id})
    ).first()
    if usage is None:
        return
    plan = BY_ID.get(usage.plan, BY_ID["free"])
    used, allowed, one, many = (
        (usage.companies, plan.companies, "company", "companies")
        if company
        else (usage.seats, plan.logins, "person", "people")
    )
    if allowed is not None and used >= allowed:

        def room(item: Plan) -> int | None:
            return item.companies if company else item.logins

        better = next(
            (
                item
                for item in PLANS[PLANS.index(plan) + 1 :]
                if (size := room(item)) is None or size > used
            ),
            None,
        )
        raise ApiError(
            "plan_limit",
            f"The {plan.name} plan includes {allowed} {one if allowed == 1 else many}, and "
            + ("it is in use." if allowed == 1 else "all are in use.")
            + (f" Upgrade to {better.name} in Portfolio, Plan and billing." if better else "")
            + " An Owner chooses the plan.",
            409,
        )


async def plan_of(db: AsyncSession, tenant_id: int) -> str:
    """The plan of the account the company belongs to (its Owner's), "free" when it has none."""
    plan = await db.scalar(text("SELECT plan FROM plan_usage(:tenant)"), {"tenant": tenant_id})
    return plan if plan in BY_ID else "free"


async def locked(db: AsyncSession, tenant_id: int) -> dict[str, str]:
    """What the company's plan does not include: each entitlement's key and the name of the first
    plan that does. Empty when plan limits are off."""
    if not get_settings().plan_limits:
        return {}
    plan = await plan_of(db, tenant_id)
    return {key: first_plan(key).name for key in ENTITLEMENTS if not includes(plan, key)}


async def check_entitled(db: AsyncSession, tenant_id: int, key: str) -> None:
    """Refuses what the company's plan does not include (billing.plans.ENTITLEMENTS), the way
    check_room refuses a seat past the plan. The caller is inside that company's context."""
    if not get_settings().plan_limits or includes(await plan_of(db, tenant_id), key):
        return
    needed = first_plan(key).name
    raise ApiError(
        "plan_limit",
        f"{ENTITLEMENTS[key][0]} is in the {needed} plan. Upgrade to {needed} in Portfolio,"
        " Plan and billing. An Owner chooses the plan.",
        409,
    )


async def person_includes(db: AsyncSession, key: str) -> bool:
    """Whether the plan of any company the person (app.user_id) belongs to includes the
    entitlement: the test for what goes to a person rather than to one company, such as the weekly
    Portfolio email and red alerts, in a request or in the worker."""
    if not get_settings().plan_limits:
        return True
    plans = (await db.scalars(text("SELECT public.my_plans()"))).all()
    return any(includes(plan, key) for plan in plans)


def plans_including(key: str) -> list[str] | None:
    """The plans that include the entitlement, or None (every plan) when plan limits are off."""
    if not get_settings().plan_limits:
        return None
    return [plan.id for plan in PLANS if includes(plan.id, key)]


async def _usage(
    db: AsyncSession, user_id: int, current_tenant: int | None, owned: list[int]
) -> schemas.Usage:
    rows: list[schemas.CompanyUsage] = []
    try:
        for tenant_id in owned:
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            company = await org.company(db, tenant_id)
            members, invites = await org_service.seat_holders(db, tenant_id)
            rows.append(
                schemas.CompanyUsage(
                    id=str(tenant_id),
                    name=company.name if company else str(tenant_id),
                    people=sum(1 for _, _, status, _ in members if status == "active"),
                    invited=len(invites),
                )
            )
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return schemas.Usage(
        companies=len(owned),
        logins=sum(row.people + row.invited for row in rows),
        byCompany=rows,
    )


async def _owns(db: AsyncSession, user_id: int) -> bool:
    return bool(await org.owned_tenants(db, user_id))


async def _row(db: AsyncSession, user_id: int) -> AccountPlan | None:
    row: AccountPlan | None = await db.scalar(
        select(AccountPlan).where(AccountPlan.user_id == user_id)
    )
    return row


def _seller() -> schemas.Seller:
    settings = get_settings()
    return schemas.Seller(
        legalName=settings.janus_legal_name,
        gstin=settings.janus_gstin or None,
        stateCode=settings.janus_state_code or None,
        address=settings.janus_address or None,
        sac=SAC,
    )


def _split(gst_paise: int, seller: str | None, buyer: str | None) -> dict[str, str | None]:
    """CGST and SGST half each within the seller's state, IGST across states; unknown, no split."""
    if not seller or not buyer:
        return {}
    if seller == buyer:
        half = gst_paise // 2
        return {"cgst": _rupees(half), "sgst": _rupees(gst_paise - half)}
    return {"igst": _rupees(gst_paise)}


async def _details(db: AsyncSession, user_id: int) -> AccountBillingDetails | None:
    row: AccountBillingDetails | None = await db.scalar(
        select(AccountBillingDetails).where(AccountBillingDetails.user_id == user_id)
    )
    return row


# Janus is a CuriousDevs product, so its own invoices are numbered CD-<year>-<n>. Numbers issued
# before as JNS- keep theirs; the count runs on across both, so no number repeats.
INVOICE_PREFIX = "CD"


async def _last_number(db: AsyncSession, user_id: int) -> int:
    """The highest invoice number the account has, so a new one never repeats a number, even
    after an invoice was removed (a count would hand out the last number again)."""
    numbers = await db.scalars(
        select(AccountInvoice.number).where(AccountInvoice.user_id == user_id)
    )
    return max((int(number.rsplit("-", 1)[-1]) for number in numbers), default=0)


async def _issued(db: AsyncSession, user_id: int) -> dict[str, dict[str, str | None] | None]:
    """Who an invoice is billed to and who bills, kept on the invoice the day it is issued."""
    details = await _details(db, user_id)
    seller = _seller()
    return {
        "bill_to": {
            "legalName": details.legal_name,
            "gstin": details.gstin,
            "stateCode": details.state_code,
            "address": details.address,
        }
        if details
        else None,
        "seller": seller.model_dump(),
    }


async def set_details(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    data: schemas.BillingDetails,
    ip: str | None,
) -> schemas.BillingOut:
    """Who Janus bills: asked once, changed by the Owner when it changes."""
    if not await _owns(db, user_id):
        raise ApiError("forbidden", "Only an Owner keeps the account's billing details.", 403)
    gstin = data.gstin.upper() if data.gstin else None
    state = gstin[:2] if gstin else data.stateCode
    if state not in STATES:
        raise ApiError("invalid_state", "That is not an Indian GST state code.", 422)
    row = await _details(db, user_id)
    if row is None:
        row = AccountBillingDetails(user_id=user_id, legal_name="", state_code=state)
        db.add(row)
    row.legal_name, row.gstin, row.state_code = data.legalName.strip(), gstin, state
    row.address, row.updated_at = (data.address or "").strip() or None, now()
    record(db, "billing.details_set", user_id=user_id, ip=ip)
    await db.flush()
    return await view(db, user_id, current_tenant)


def _invoice_out(
    item: AccountInvoice, seller: schemas.Seller, bill_to: schemas.BillingDetails | None
) -> schemas.InvoiceOut:
    """An invoice with the details it was issued with; one issued before those were kept shows
    them as they are now, and says so."""
    kept = item.seller is not None
    if kept:
        seller = schemas.Seller.model_validate(item.seller)
        bill_to = schemas.BillingDetails.model_validate(item.bill_to) if item.bill_to else None
    return schemas.InvoiceOut(
        number=item.number,
        plan=BY_ID[item.plan].name if item.plan in BY_ID else item.plan,
        issuedOn=item.issued_on.isoformat(),
        periodStart=item.period_start.isoformat(),
        periodEnd=item.period_end.isoformat(),
        amount=_rupees(item.amount_paise),
        gst=_rupees(item.gst_paise),
        total=_rupees(item.total_paise),
        status=item.status,
        paidOn=item.paid_on.isoformat() if item.paid_on else None,
        sample=item.sample,
        billTo=bill_to,
        seller=seller,
        issuedDetails=kept,
        **_split(item.gst_paise, seller.stateCode, bill_to.stateCode if bill_to else None),
    )


async def view(db: AsyncSession, user_id: int, current_tenant: int | None) -> schemas.BillingOut:
    owned = await org.owned_tenants(db, user_id)
    # The plan's companies: sandboxes are copies for trying things and take no place in it.
    companies = await _owner_companies(db, user_id, current_tenant) if owned else []
    row = await _row(db, user_id)
    details = await _details(db, user_id)
    seller = _seller()
    invoices = (
        await db.scalars(
            select(AccountInvoice)
            .where(AccountInvoice.user_id == user_id)
            .order_by(AccountInvoice.period_start.desc())
        )
    ).all()
    current_bill_to = (
        schemas.BillingDetails(
            legalName=details.legal_name,
            gstin=details.gstin,
            stateCode=details.state_code,
            address=details.address,
        )
        if details
        else None
    )
    return schemas.BillingOut(
        owner=bool(owned),
        plan=row.plan if row else "free",
        startedOn=row.started_on.isoformat() if row else None,
        renewsOn=row.renews_on.isoformat() if row and row.renews_on else None,
        usage=await _usage(
            db, user_id, current_tenant, [cid for cid, _, status in companies if status == "active"]
        ),
        gstRate=GST_RATE,
        plans=[_plan_out(plan) for plan in PLANS],
        invoices=[_invoice_out(item, seller, current_bill_to) for item in invoices],
        canChange=bool(owned) and _changes_allowed(),
        payments=_payments(),
        chosen=row is not None,
        refunds=[
            schemas.RefundOut(
                invoice=item.invoice,
                plan=BY_ID[item.plan].name if item.plan in BY_ID else item.plan,
                daysUnused=item.days_unused,
                daysTotal=item.days_total,
                amount=_rupees(item.amount_paise),
                status=item.status,
                createdOn=item.created_at.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat(),
            )
            for item in (
                await db.scalars(
                    select(AccountRefund)
                    .where(AccountRefund.user_id == user_id)
                    .order_by(AccountRefund.id.desc())
                )
            ).all()
        ],
        archived=[
            schemas.Company(id=str(cid), name=name)
            for cid, name, status in companies
            if status == "archived"
        ],
        billTo=current_bill_to,
        seller=seller,
    )


async def _owner_companies(
    db: AsyncSession, user_id: int, current_tenant: int | None
) -> list[tuple[int, str, str]]:
    try:
        return await org_service.owner_companies(db, user_id)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)


async def change_plan(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    plan_id: str,
    keep: list[str],
    ip: str,
) -> schemas.BillingOut:
    """Moves the account to another plan from today. Enterprise is set up with the Janus team."""
    if not await org.owned_tenants(db, user_id):
        raise ApiError("forbidden", "The plan belongs to the Owner of the companies.", 403)
    if plan_id == "enterprise":
        raise ApiError(
            "contact_sales", "Enterprise is set up with the Janus team, on agreed terms.", 409
        )
    # Free costs nothing, so moving to it never waits on a payment.
    if plan_id != "free" and not _changes_allowed():
        raise ApiError(
            "payments_not_connected",
            "A paid plan is bought through checkout, which is not connected yet.",
            409,
        )
    await change.apply(db, user_id, current_tenant, plan_id, keep, ip)
    plan = BY_ID[plan_id]
    if plan.price_paise:
        # Test mode: the month is recorded as a paid sample invoice, so a later move refunds it
        # the way a paid one would be.
        today = _today()
        taken = await _last_number(db, user_id)
        gst = plan.price_paise * GST_RATE // 100
        db.add(
            AccountInvoice(
                user_id=user_id,
                number=f"{INVOICE_PREFIX}-{today.year}-{taken + 1:04d}",
                plan=plan.id,
                issued_on=today,
                period_start=today,
                period_end=_add_month(today) - timedelta(days=1),
                amount_paise=plan.price_paise,
                gst_paise=gst,
                total_paise=plan.price_paise + gst,
                status="paid",
                paid_on=today,
                sample=True,
                **await _issued(db, user_id),
            )
        )
        await db.flush()
    return await view(db, user_id, current_tenant)


async def _set_plan(db: AsyncSession, user_id: int, plan_id: str, ip: str | None) -> date | None:
    """Puts the account on the plan from today; returns the day it renews, None for Free."""
    row = await _row(db, user_id)
    before = row.plan if row else "free"
    today = _today()
    if row is None:
        row = AccountPlan(user_id=user_id, plan=plan_id, started_on=today)
        db.add(row)
    row.plan, row.started_on, row.updated_at = plan_id, today, now()
    row.renews_on = None if plan_id == "free" else _add_month(today)
    record(
        db,
        "billing.plan_changed",
        user_id=user_id,
        ip=ip,
        details={"from": before, "to": plan_id},
    )
    return row.renews_on


async def checkout(
    db: AsyncSession,
    user_id: int,
    name: str,
    email: str,
    plan_id: str,
    keep: list[str],
    ip: str,
) -> schemas.CheckoutOut:
    """A Razorpay order for one month of the plan, GST included, for Checkout to take payment."""
    keys = _razorpay()
    if keys is None:
        raise ApiError("payments_not_connected", "Razorpay is not set up on this server.", 409)
    if not await org.owned_tenants(db, user_id):
        raise ApiError("forbidden", "The plan belongs to the Owner of the companies.", 403)
    plan = BY_ID[plan_id]
    assert plan.price_paise
    amount = plan.price_paise + plan.price_paise * GST_RATE // 100
    count = await db.scalar(
        select(func.count(AccountPayment.id)).where(AccountPayment.user_id == user_id)
    )
    order_id = await _create_order(
        amount, f"janus-{user_id}-{int(count or 0) + 1}", {"plan": plan.id, "account": str(user_id)}
    )
    db.add(
        AccountPayment(
            user_id=user_id, plan=plan.id, order_id=order_id, amount_paise=amount, keep=keep
        )
    )
    record(db, "billing.checkout", user_id=user_id, ip=ip, details={"plan": plan.id})
    return schemas.CheckoutOut(
        keyId=keys[0],
        orderId=order_id,
        amount=amount,
        currency="INR",
        plan=plan.name,
        description=f"Janus {plan.name} plan, one month",
        name=name,
        email=email,
    )


async def _settle(
    db: AsyncSession,
    payment: AccountPayment,
    payment_id: str,
    current_tenant: int | None,
    ip: str | None,
) -> None:
    """Records a confirmed payment once: the plan from today, and a paid invoice for the month."""
    if payment.status == "paid":
        return
    payment.status, payment.payment_id, payment.paid_at = "paid", payment_id, now()
    # The month left on the old plan is refunded, and what the new plan cannot hold archived, as
    # the buyer saw before paying.
    await change.apply(db, payment.user_id, current_tenant, payment.plan, payment.keep, ip)
    row = await _row(db, payment.user_id)
    renews = row.renews_on if row else None
    today = _today()
    taken = await _last_number(db, payment.user_id)
    amount = BY_ID[payment.plan].price_paise or 0
    db.add(
        AccountInvoice(
            user_id=payment.user_id,
            number=f"{INVOICE_PREFIX}-{today.year}-{taken + 1:04d}",
            plan=payment.plan,
            issued_on=today,
            period_start=today,
            period_end=(renews or _add_month(today)) - timedelta(days=1),
            amount_paise=amount,
            gst_paise=payment.amount_paise - amount,
            total_paise=payment.amount_paise,
            status="paid",
            paid_on=today,
            sample=False,
            payment_id=payment_id,
            **await _issued(db, payment.user_id),
        )
    )
    record(
        db,
        "billing.paid",
        user_id=payment.user_id,
        ip=ip,
        details={"plan": payment.plan, "payment": payment_id},
    )
    await db.flush()


async def verify(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    data: schemas.CheckoutVerify,
    ip: str,
) -> schemas.BillingOut:
    """Checks Razorpay's signature on the payment the browser reports, then records it."""
    keys = _razorpay()
    if keys is None:
        raise ApiError("payments_not_connected", "Razorpay is not set up on this server.", 409)
    payment = await db.scalar(select(AccountPayment).where(AccountPayment.order_id == data.orderId))
    if payment is None:
        raise ApiError("not_found", "That payment is not one of yours.", 404)
    if not _signed(f"{data.orderId}|{data.paymentId}".encode(), keys[1], data.signature):
        raise ApiError("bad_signature", "The payment could not be confirmed with Razorpay.", 400)
    await _settle(db, payment, data.paymentId, current_tenant, ip)
    return await view(db, user_id, current_tenant)


async def webhook(db: AsyncSession, body: bytes, signature: str, ip: str) -> None:
    """Razorpay's notice of a captured payment, in case the browser closed before confirming it.
    Signed with the webhook secret; settled under the account's own context."""
    secret = get_settings().razorpay_webhook_secret.get_secret_value()
    if not secret:
        raise ApiError("not_found", "Not found.", 404)
    if not _signed(body, secret, signature):
        raise ApiError("bad_signature", "Signature does not match.", 400)
    event = json.loads(body)
    if event.get("event") not in ("payment.captured", "order.paid"):
        return
    entity = event["payload"]["payment"]["entity"]
    order_id, payment_id = entity.get("order_id"), entity.get("id")
    owner = await db.scalar(text("SELECT account_payment_owner(:order)"), {"order": order_id})
    if owner is None:
        return
    await set_context(db, user_id=int(owner))
    payment = await db.scalar(select(AccountPayment).where(AccountPayment.order_id == order_id))
    if payment is not None and int(entity.get("amount", 0)) == payment.amount_paise:
        await _settle(db, payment, str(payment_id), None, ip)


async def add_sample_invoices(
    db: AsyncSession, user_id: int, current_tenant: int | None, months: int, ip: str
) -> schemas.BillingOut:
    """Monthly invoices for the current paid plan over the months before, marked as samples, for
    testing the billing page. Refused in production. A month already invoiced is left alone."""
    if not _changes_allowed():
        raise ApiError("not_found", "Not found.", 404)
    row = await _row(db, user_id)
    plan = BY_ID.get(row.plan) if row else None
    if plan is None or not plan.price_paise:
        raise ApiError("no_paid_plan", "Sample invoices need a paid plan first.", 409)
    # A month that overlaps an invoice already there (a real one from a plan change) is left out,
    # so no two invoices bill the same days.
    taken = (
        await db.execute(
            select(AccountInvoice.period_start, AccountInvoice.period_end).where(
                AccountInvoice.user_id == user_id
            )
        )
    ).all()
    count = await _last_number(db, user_id)
    issued = await _issued(db, user_id)
    today = _today()
    start = today.replace(day=1)
    for back in range(months - 1, -1, -1):
        index = start.year * 12 + start.month - 1 - back
        period_start = date(index // 12, index % 12 + 1, 1)
        period_end = _add_month(period_start) - timedelta(days=1)
        if any(begin <= period_end and period_start <= end for begin, end in taken):
            continue
        count += 1
        amount = plan.price_paise
        gst = amount * GST_RATE // 100
        newest = back == 0
        db.add(
            AccountInvoice(
                user_id=user_id,
                number=f"{INVOICE_PREFIX}-{period_start.year}-{count:04d}",
                plan=plan.id,
                issued_on=period_start,
                period_start=period_start,
                period_end=period_end,
                amount_paise=amount,
                gst_paise=gst,
                total_paise=amount + gst,
                status="due" if newest else "paid",
                paid_on=None if newest else period_start + timedelta(days=2),
                sample=True,
                **issued,
            )
        )
    record(db, "billing.sample_invoices", user_id=user_id, ip=ip, details={"months": months})
    await db.flush()
    return await view(db, user_id, current_tenant)
