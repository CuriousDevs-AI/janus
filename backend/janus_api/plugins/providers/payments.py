"""Razorpay and Cashfree: a customer's payment is recorded on the invoice it names.

The company's own gateway account posts to the connection's webhook address and signs it:

  Razorpay  X-Razorpay-Signature, hex HMAC-SHA256 of the raw body with the webhook's secret (typed
            into Razorpay; Janus makes it). Event payment.captured, amounts in paise.
            https://razorpay.com/docs/webhooks/validate-test/
  Cashfree  x-webhook-signature, base64 HMAC-SHA256 of x-webhook-timestamp + raw body with the
            account's client secret (pasted into Janus). PAYMENT_SUCCESS_WEBHOOK, in rupees.
            https://www.cashfree.com/docs/api-reference/payments/latest/payments/webhooks

Matching is exact, never a guess by amount or name: the invoice number must be in the payment's
notes, description, order id or order tags ("/" may be written "-", as order ids cannot carry
it), and name one invoice. A payment that names none is kept in the sync log and touches no
books. One that names an invoice but cannot go on it (more than is due, a locked period, another
currency) shows as failed with the reason, and can be retried after that is put right.

Each payment is recorded once, whatever the gateway sends again. Refunds and the gateway's fees
are not recorded. (Paying for a Janus plan is billing/service.py; nothing is shared with it.)
"""

import base64
import hashlib
import hmac
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.finance.models import FinanceInvoice, FinancePayment
from janus_api.org.models import Tenant
from janus_api.plugins.models import PluginConnection
from janus_api.sources.models import RawEvent, SourceConnection

if TYPE_CHECKING:
    from janus_api.sources.schemas import ReceiptOut

GATEWAYS = {"razorpay": "Razorpay", "cashfree": "Cashfree"}
PAYMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,60}")


def signed(preset: str, secret: str, body: bytes, request: Request) -> bool:
    if not secret:
        return False
    if preset == "razorpay":
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        supplied = request.headers.get("X-Razorpay-Signature", "")
    else:
        stamp = request.headers.get("x-webhook-timestamp", "")
        digest = hmac.new(secret.encode(), stamp.encode() + body, hashlib.sha256).digest()
        expected = base64.b64encode(digest).decode()
        supplied = request.headers.get("x-webhook-signature", "")
    return hmac.compare_digest(expected.encode(), supplied.strip().encode())


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _words(*values: object) -> list[str]:
    """The words a payment carries that could be an invoice number: with a digit, no longer than
    one, and not a phone number or email address. Nothing else the payer typed is kept."""
    out: list[str] = []
    for value in values:
        if isinstance(value, dict):
            out.extend(_words(*value.values()))
        elif isinstance(value, (str, int)) and not isinstance(value, bool):
            for word in re.split(r"[\s,;#|]+", str(value)[:500]):
                word = _plain(word)
                if (
                    len(word) <= 20
                    and any(ch.isdigit() for ch in word)
                    and "@" not in word
                    and not re.fullmatch(r"\+?[0-9-]{10,}", word)
                ):
                    out.append(word)
    return list(dict.fromkeys(out))[:40]


def read(preset: str, body: dict[str, Any], tz: ZoneInfo) -> dict[str, object] | None:
    """The payment in a webhook as Janus keeps it (no card, contact or bank details), or None
    when the event is not a completed payment."""
    if preset == "razorpay":
        if body.get("event") != "payment.captured":
            return None
        pay = _dict(_dict(_dict(body.get("payload")).get("payment")).get("entity"))
        payment_id, method, currency = pay.get("id"), pay.get("method"), pay.get("currency")
        amount = pay.get("amount")
        paise = amount if isinstance(amount, int) and not isinstance(amount, bool) else 0
        at = pay.get("created_at")
        when = datetime.fromtimestamp(at, UTC) if isinstance(at, int) else now()
        names = _words(pay.get("notes"), pay.get("description"))
    else:
        if body.get("type") != "PAYMENT_SUCCESS_WEBHOOK":
            return None
        data = _dict(body.get("data"))
        pay, order = _dict(data.get("payment")), _dict(data.get("order"))
        payment_id, method = str(pay.get("cf_payment_id") or ""), pay.get("payment_group")
        currency = pay.get("payment_currency") or order.get("order_currency")
        try:
            paise = int((Decimal(str(pay.get("payment_amount"))) * 100).to_integral_value())
        except (InvalidOperation, ValueError, OverflowError):
            paise = 0
        try:
            when = datetime.fromisoformat(str(pay.get("payment_time")))
        except ValueError:
            when = now()
        names = _words(order.get("order_id"), order.get("order_tags"), order.get("order_note"))
    if not isinstance(payment_id, str) or not PAYMENT_ID.fullmatch(payment_id) or paise <= 0:
        raise ApiError("invalid_payload", "The payment has no id or amount.", 422)
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    return {
        "payment_id": payment_id,
        "amount_paise": paise,
        "currency": str(currency or "INR").upper()[:3],
        "method": str(method or "")[:30],
        "paid_on": when.astimezone(tz).date().isoformat(),
        "names": names,
    }


def _plain(value: str) -> str:
    return value.strip().strip(".,;:()[]\"'").upper().replace("/", "-")


async def _invoices(db: AsyncSession, tenant_id: int, names: list[str]) -> list[FinanceInvoice]:
    """The company's invoices whose number is one of the words, whole."""
    if not names:
        return []
    return list(
        (
            await db.scalars(
                select(FinanceInvoice)
                .where(
                    FinanceInvoice.tenant_id == tenant_id,
                    func.replace(func.upper(FinanceInvoice.number), "/", "-").in_(names),
                )
                .order_by(FinanceInvoice.id)
                .limit(5)
                .with_for_update()
            )
        ).all()
    )


async def apply(db: AsyncSession, event: RawEvent, user_id: int | None = None) -> None:
    """Puts the payment on its invoice, or says on the event why not."""
    from janus_api.finance.records import _due
    from janus_api.rules.service import ensure_open

    payment = dict(event.payload)
    gateway = GATEWAYS[event.preset]
    tenant_id = event.tenant_id
    key = f"{event.preset}:{payment['payment_id']}"
    paise = int(str(payment["amount_paise"]))
    paid_on = date.fromisoformat(str(payment["paid_on"]))
    reference = str(payment["payment_id"])
    names = payment.get("names")
    found = await _invoices(db, tenant_id, [str(n) for n in names] if names else [])  # type: ignore[attr-defined]
    event.processed_at, event.error_code, event.result = now(), None, None

    def fail(code: str) -> None:
        event.status, event.error_code = "failed", code

    if not found:
        event.status, event.result = "processed", "payment_unmatched"
        return
    if len(found) > 1:
        return fail("payment_names_several")
    invoice = found[0]
    payment["invoice"] = invoice.number
    event.payload = payment
    already = await db.scalar(
        select(FinancePayment.id).where(
            FinancePayment.tenant_id == tenant_id,
            (FinancePayment.idempotency_key == key)
            | ((FinancePayment.invoice_id == invoice.id) & (FinancePayment.reference == reference)),
        )
    )
    if already is not None:
        event.status, event.result = "processed", "payment_recorded"
        return
    if payment["currency"] != "INR":
        return fail("payment_currency")
    try:
        await ensure_open(db, tenant_id, paid_on)
    except ApiError:
        return fail("payment_period_locked")
    if paise > await _due(db, invoice):
        return fail("payment_over_due")
    db.add(
        FinancePayment(
            tenant_id=tenant_id,
            invoice_id=invoice.id,
            amount_paise=paise,
            # The books know UPI, bank transfer, cash and cheque: cards and net banking reach the
            # company as the gateway's bank transfer.
            method="UPI" if str(payment["method"]).lower() == "upi" else "Bank transfer",
            reference=reference,
            paid_on=paid_on,
            recorded_by_name=gateway,
            idempotency_key=key,
        )
    )
    await db.flush()
    record(
        db,
        "finance.payment_recorded",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"invoice": invoice.number, "amount_paise": paise, "method": gateway},
    )
    event.status, event.result = "processed", "payment_recorded"


def detail(event: RawEvent) -> str | None:
    """The payment in a line, for the sync log."""
    if event.preset not in GATEWAYS:
        return None
    payment = event.payload
    paise = int(str(payment.get("amount_paise") or 0))
    currency = str(payment.get("currency") or "INR")
    amount = f"{Decimal(paise) / 100:,.2f}"
    parts = [
        f"₹{amount}" if currency == "INR" else f"{currency} {amount}",
        str(payment.get("payment_id") or ""),
        str(payment.get("invoice") or ""),
    ]
    return " · ".join(p for p in parts if p)


async def receive(
    db: AsyncSession, connection: SourceConnection, secret: str, request: Request, body: bytes
) -> "tuple[ReceiptOut | None, int]":
    from janus_api.sources.ingest import _receipt, parse_json
    from janus_api.sources.schemas import ReceiptOut

    preset = connection.preset
    if request.method != "POST":
        raise ApiError("method_not_allowed", "This provider requires POST.", 405)
    if not signed(preset, secret, body, request):
        raise ApiError("invalid_signature", "Invalid webhook authentication.", 401)
    tenant = await db.get(Tenant, connection.tenant_id)
    payment = read(
        preset, parse_json(body), ZoneInfo((tenant and tenant.timezone) or "Asia/Kolkata")
    )
    if payment is None:
        return None, 200
    received_at = now()
    kept = json.dumps(payment, ensure_ascii=False).encode()
    receipt_id = await _receipt(
        db, connection, f"{preset}:{payment['payment_id']}", kept, received_at, None, None
    )
    if receipt_id is None:
        return None, 200  # The gateway sent it again.
    await db.execute(text("SELECT public.ensure_raw_event_partitions()"))
    event = RawEvent(
        tenant_id=connection.tenant_id,
        receipt_id=receipt_id,
        received_day=received_at.date(),
        received_at=received_at,
        payload=payment,
        field_mapping=[],
        preset=preset,
        source="webhook",
        plugin_connection_id=connection.plugin_connection_id,
        status="pending",
    )
    db.add(event)
    await db.flush()
    await settle(db, event)
    connection.last_event_at = received_at
    plugin = await db.get(PluginConnection, connection.plugin_connection_id)
    if plugin is not None:
        plugin.last_event_at = received_at
    return ReceiptOut(id=str(receipt_id), duplicate=False), 200


async def settle(db: AsyncSession, event: RawEvent, user_id: int | None = None) -> None:
    """`apply`, with a refusal shown on the account until a payment goes through again. `user_id`
    is who pressed Retry; the gateway's own call has nobody."""
    from janus_api.plugins import words

    await apply(db, event, user_id)
    plugin = await db.get(PluginConnection, event.plugin_connection_id)
    if plugin is not None:
        if event.status == "failed":
            plugin.last_error, plugin.last_error_at = words.reason(event.error_code), now()
        elif event.result == "payment_recorded":
            plugin.last_error = plugin.last_error_at = None
    await db.flush()
