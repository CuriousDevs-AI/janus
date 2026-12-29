"""Shopify and WooCommerce: an order or a new customer in the store becomes a lead.

The store posts to the connection's own webhook address (/v1/ingest/webhooks/<key>) and signs the
raw body: HMAC-SHA256, base64.

  Shopify      X-Shopify-Hmac-Sha256. Shopify makes the key and shows it under Settings →
               Notifications → Webhooks, so it is pasted into Janus after connecting.
               https://shopify.dev/docs/apps/build/webhooks/verify-deliveries
  WooCommerce  X-WC-Webhook-Signature, with the Secret typed into the webhook (Janus makes it).
               Saving the webhook sends an unsigned ping, "webhook_id=<n>", which must get a 2xx.
               https://github.com/woocommerce/woocommerce/blob/trunk/plugins/woocommerce/includes/class-wc-webhook.php

Only the contact, what was ordered and the total are kept; the rest of the order (addresses, IP,
payment details) is dropped on arrival. An order with no phone and no email (a walk-in sale) is
answered and skipped: there is nobody to follow up. Retries and a second webhook for the same
order or customer never make a second lead.
"""

import base64
import hashlib
import hmac
import json
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.errors import ApiError, ProcessingError
from janus_api.sources.models import SourceConnection

if TYPE_CHECKING:
    from janus_api.sources.schemas import ReceiptOut

STORES = frozenset({"shopify", "woocommerce"})
SIGNATURE = {"shopify": "X-Shopify-Hmac-Sha256", "woocommerce": "X-WC-Webhook-Signature"}
TOPIC = {"shopify": "X-Shopify-Topic", "woocommerce": "X-WC-Webhook-Topic"}
# The store's name for the event → what it is about. Anything else is answered and ignored.
TOPICS = {
    "orders/create": "order",
    "customers/create": "customer",
    "order.created": "order",
    "customer.created": "customer",
}
PING = re.compile(rb"webhook_id=[0-9]{1,20}")


def signed(preset: str, secret: str, body: bytes, supplied: str) -> bool:
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest())
    return bool(secret) and hmac.compare_digest(expected, supplied.strip().encode())


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: object, limit: int = 200) -> str:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()[:limit]
    return ""


def _first(*values: object, limit: int = 200) -> str:
    return next((t for t in (_text(v, limit) for v in values) if t), "")


def _name(person: dict[str, Any]) -> str:
    return _text(person.get("name")) or " ".join(
        p for p in (_text(person.get("first_name")), _text(person.get("last_name"))) if p
    )


def _money(value: object, currency: str) -> str:
    try:
        amount = Decimal(_text(value, 40))
    except InvalidOperation:
        return ""
    if not amount.is_finite():
        return ""
    return f"₹{amount:,.2f}" if currency == "INR" else f"{currency} {amount:,.2f}".strip()


def shape(preset: str, about: str, body: dict[str, Any]) -> dict[str, object] | None:
    """An order or customer as Janus lead fields; None when it names nobody to contact."""
    from janus_api.crm.service import normalize_phone

    customer = _dict(body.get("customer")) if about == "order" else body
    billing = _dict(body.get("billing_address") or body.get("billing"))
    shipping = _dict(body.get("shipping_address") or body.get("shipping"))
    home = _dict(customer.get("default_address"))
    email = _first(body.get("email"), billing.get("email"), customer.get("email")).lower()
    typed = _first(
        body.get("phone"),
        billing.get("phone"),
        shipping.get("phone"),
        customer.get("phone"),
        home.get("phone"),
        limit=40,
    )
    notes: list[str] = []
    phone = ""
    if typed:
        try:
            phone = normalize_phone(typed) or ""
        except ProcessingError:
            notes.append(f"Phone (as typed): {typed}")
    if not phone and not email:
        return None
    name = _name(billing) or _name(customer) or _name(shipping) or _name(home)
    out: dict[str, object] = {
        "name": name[:160] or email or phone,
        "phone": phone or None,
        "email": email or None,
        "company": _first(billing.get("company"), home.get("company")),
        "city": _first(shipping.get("city"), billing.get("city"), home.get("city"), limit=120),
        "store_event": about,
    }
    if about == "order":
        number = _first(body.get("name"), body.get("number"), body.get("id"), limit=60)
        currency = _text(body.get("currency"), 3).upper()
        total = _money(body.get("total_price") or body.get("total"), currency)
        items = body.get("line_items")
        bought = [
            f"{_text(i.get('quantity'), 10) or 1} × {_first(i.get('name'), i.get('title'))}"
            for i in (items if isinstance(items, list) else [])[:20]
            if isinstance(i, dict) and _first(i.get("name"), i.get("title"))
        ]
        label = number if number.startswith("#") else f"#{number}"
        notes.insert(0, " · ".join(p for p in (f"Order {label}", total) if p))
        if bought:
            notes.insert(1, ", ".join(bought))
        out.update(order_number=number, order_total=total)
    else:
        notes.insert(0, "New customer in the online store")
    out["requirement"] = "\n".join(notes)[:4000]
    return {k: v for k, v in out.items() if v not in (None, "")}


async def receive(
    db: AsyncSession, connection: SourceConnection, secret: str, request: Request, body: bytes
) -> "tuple[ReceiptOut | None, int]":
    from janus_api.sources.ingest import parse_json, store_event

    preset = connection.preset
    if request.method != "POST":
        raise ApiError("method_not_allowed", "This provider requires POST.", 405)
    if preset == "woocommerce" and PING.fullmatch(body):
        return None, 200  # Proves only that the address answers; nothing is read from it.
    if not signed(preset, secret, body, request.headers.get(SIGNATURE[preset], "")):
        raise ApiError("invalid_signature", "Invalid webhook authentication.", 401)
    topic = request.headers.get(TOPIC[preset], "").lower()
    about = TOPICS.get(topic)
    if about is None:
        return None, 200
    payload = parse_json(body)
    identity = _text(payload.get("id"), 60)
    if not identity:
        raise ApiError("invalid_event_id", "The store sent no order or customer id.", 422)
    shaped = shape(preset, about, payload)
    if shaped is None:
        return None, 200
    shaped["event_id"] = f"{about}:{identity}"
    return (
        await store_event(
            db,
            connection,
            shaped,
            json.dumps(shaped, ensure_ascii=False).encode(),
            f"{preset}:" + hashlib.sha256(f"{about}:{identity}".encode()).hexdigest(),
            strict_payload=False,
        ),
        200,
    )
