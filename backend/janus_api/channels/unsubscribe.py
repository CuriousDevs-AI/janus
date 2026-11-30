"""One-click unsubscribe (RFC 8058) and the public unsubscribe page.

Sequence emails carry:
  List-Unsubscribe: <{api}/v1/unsubscribe/{token}>
  List-Unsubscribe-Post: List-Unsubscribe=One-Click
and a footer link to the page at {frontend}/unsubscribe/{token}, which confirms with the same POST.

The token is signed and names the company, the contact and the channel. Unsubscribing puts the
contact's email address (the thing a send is checked against) on the suppression list, records
the email opt-out with its source, and stops the contact's running sequences.
"""

from __future__ import annotations

import hashlib
import hmac

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.channels.models import SuppressionEntry
from janus_api.channels.outbound import add_suppression
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.models import Contact

CHANNELS = ("email", "whatsapp")


def _sign(payload: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value()
    return hmac.new(secret.encode(), f"unsubscribe:{payload}".encode(), hashlib.sha256).hexdigest()[
        :32
    ]


def generate_unsubscribe_token(tenant_id: int, contact_id: int, channel: str = "email") -> str:
    payload = f"{tenant_id}:{contact_id}:{channel}"
    return f"{payload}:{_sign(payload)}"


def parse_unsubscribe_token(token: str) -> tuple[int, int, str]:
    parts = token.split(":")
    if len(parts) != 4 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ApiError("invalid_token", "This unsubscribe link is not valid.", 400)
    tenant_id, contact_id, channel, sig = parts
    if channel not in CHANNELS or not hmac.compare_digest(
        sig, _sign(f"{tenant_id}:{contact_id}:{channel}")
    ):
        raise ApiError("invalid_token", "This unsubscribe link is not valid.", 400)
    return int(tenant_id), int(contact_id), channel


def unsubscribe_links(tenant_id: int, contact_id: int) -> tuple[str, str]:
    """(one-click POST address for the header, page address for the footer)."""
    token = generate_unsubscribe_token(tenant_id, contact_id, "email")
    settings = get_settings()
    api = str(settings.public_api_url).rstrip("/")
    page = settings.frontend_url.rstrip("/")
    return f"{api}/v1/unsubscribe/{token}", f"{page}/unsubscribe/{token}"


async def _contact(db: AsyncSession, token: str) -> tuple[int, str, Contact]:
    tenant_id, contact_id, channel = parse_unsubscribe_token(token)
    # Public: nobody is signed in, so the signed token names the company for row security.
    await set_context(db, tenant_id=tenant_id)
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
    )
    if contact is None:
        raise ApiError("invalid_token", "This unsubscribe link is no longer valid.", 404)
    return tenant_id, channel, contact


def _recipient(channel: str, contact: Contact) -> str:
    value = contact.email if channel == "email" else contact.phone_e164
    return (value or "").strip().lower()


def mask(address: str) -> str:
    name, _, domain = address.partition("@")
    if not domain:
        return address[:3] + "…" if address else ""
    return f"{name[:1]}{'•' * max(len(name) - 1, 1)}@{domain}"


async def unsubscribe_info(db: AsyncSession, token: str) -> dict[str, object]:
    from janus_api.org.models import Tenant

    tenant_id, channel, contact = await _contact(db, token)
    recipient = _recipient(channel, contact)
    done = bool(
        recipient
        and await db.scalar(
            select(SuppressionEntry.id).where(
                SuppressionEntry.tenant_id == tenant_id,
                SuppressionEntry.recipient == recipient,
            )
        )
    )
    company = await db.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
    return {"company": company or "", "email": mask(recipient), "unsubscribed": done}


async def process_unsubscribe(
    db: AsyncSession,
    token: str,
    recipient: str | None = None,
) -> None:
    del recipient  # The token decides who: never an address taken from the request.
    tenant_id, channel, contact = await _contact(db, token)
    address = _recipient(channel, contact)
    if address:
        await add_suppression(
            db,
            tenant_id,
            channel,
            address,
            "unsubscribe",
            contact_id=contact.id,
            source="one_click_rfc8058",
        )
    from janus_api.privacy import consent as consent_log

    await consent_log.record_many(
        db,
        contact,
        ["marketing_email" if channel == "email" else "whatsapp"],
        "withdrawn",
        "email_unsubscribe",
        note="Unsubscribe link",
        stop_sequences=False,
    )
    if channel == "email":
        contact.email_opt_in = False
        contact.consent_source = "email_unsubscribe"
    else:
        contact.whatsapp_opt_in = False
        contact.consent_source = "whatsapp_unsubscribe"
    contact.consent_updated_at = now()
    from janus_api.crm.sequences import stop_for_contact

    stopped = await stop_for_contact(db, tenant_id, contact.id, "unsubscribed")
    record(
        db,
        "channel.unsubscribed",
        tenant_id=tenant_id,
        details={"contact_id": contact.id, "channel": channel, "sequences_stopped": stopped},
    )
    await db.flush()
