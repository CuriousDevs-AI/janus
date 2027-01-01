"""Who a WhatsApp customer is, with or without a phone number.

A customer with a WhatsApp username may write without showing their number. Meta then leaves out
`from` and `wa_id` and names them by a business-scoped user id (BSUID): a country, a dot and up to
128 letters and digits, the same for every number of one business portfolio, and a new one when
they change their phone number. Janus keeps it on the chat (external_id) from any message that
carries it, so a customer first known by number is still found once the number is hidden.

Docs: https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids
"""

import re
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.crm.models import Contact, DuplicateGroup
from janus_api.crm.service import normalize_phone
from janus_api.whatsapp.models import Conversation, WhatsAppConnection

USER_ID = re.compile(r"[A-Z]{2}\.(?:ENT\.)?[A-Za-z0-9]{1,128}")
# Providers that hand Janus's message to Meta as it is. The others take a phone number only.
BY_ID = frozenset({"meta", "meta_es", "360dialog", "gupshup"})
# The duplicates page: two customers Meta says are one person.
SAME_ACCOUNT = "whatsapp_account"


def user_id(value: object) -> str | None:
    return value if isinstance(value, str) and USER_ID.fullmatch(value) else None


def phone_of(value: object) -> str | None:
    """A WhatsApp number (digits, no plus) as the CRM keeps it; None when it is not one."""
    if not isinstance(value, str):
        return None
    digits = value.strip().removeprefix("+")
    if not digits.isdigit():
        return None
    try:
        return normalize_phone("+" + digits) or None
    except ProcessingError:
        return None


def profile(contacts: object, phone_id: object, ident: str | None) -> tuple[str, str | None]:
    """(name, username) from the webhook's contacts for this sender."""
    for entry in contacts if isinstance(contacts, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("profile"), dict):
            continue
        if (phone_id and entry.get("wa_id") == phone_id) or (
            ident and entry.get("user_id") == ident
        ):
            username = str(entry["profile"].get("username") or "").strip().lstrip("@")[:80]
            return str(entry["profile"].get("name") or "")[:160], username or None
    return "", None


def shared_number(item: dict[str, Any]) -> str | None:
    """The customer's own number, when they tapped "share" on our request. A contact card sent in
    the chat may be anyone's, so only the answer to the request counts."""
    people = item.get("contacts")
    first = people[0] if isinstance(people, list) and people else None
    if item.get("type") != "contacts" or not isinstance(first, dict):
        return None
    if "contact_request" not in (item.get("origin"), first.get("origin")):
        return None
    phones = first.get("phones")
    phone = phones[0] if isinstance(phones, list) and phones else None
    if not isinstance(phone, dict):
        return None
    return phone_of(phone.get("wa_id")) or phone_of(
        re.sub(r"[\s()-]", "", str(phone.get("phone") or ""))
    )


async def by_user_id(db: AsyncSession, tenant_id: int, ident: str) -> Contact | None:
    found: Contact | None = await db.scalar(
        select(Contact)
        .join(Conversation, Conversation.contact_id == Contact.id)
        .where(Conversation.tenant_id == tenant_id, Conversation.external_id == ident)
        .order_by(Conversation.id.desc())
        .limit(1)
    )
    return found


async def find(
    db: AsyncSession, tenant_id: int, phone: str | None, ident: str | None
) -> Contact | None:
    """The customer behind a number, a user id or both. A customer known only by their id gets the
    number when it arrives. When the number already belongs to another customer, the chat stays
    where it is and the two are put on the duplicates page for a person to merge."""
    mine = await by_user_id(db, tenant_id, ident) if ident else None
    other = (
        await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.phone_e164 == phone)
        )
        if phone
        else None
    )
    if mine is None or (other is not None and other.id == mine.id):
        return other if mine is None else mine
    if phone and mine.phone_e164 is None:
        if other is None:
            await save_number(db, mine, phone)
        else:
            await suggest_merge(db, tenant_id, mine.id, other.id)
        return mine
    return other or mine


async def save_number(db: AsyncSession, contact: Contact, phone: str) -> None:
    had = contact.phone_e164 is not None
    contact.phone_e164 = phone
    await db.flush()
    record(
        db,
        "whatsapp.customer_number",
        tenant_id=contact.tenant_id,
        details={"contact_id": contact.id, "changed": had},
    )


async def suggest_merge(db: AsyncSession, tenant_id: int, one: int, two: int) -> None:
    pair = sorted((one, two))
    groups = await db.scalars(
        select(DuplicateGroup).where(
            DuplicateGroup.tenant_id == tenant_id,
            DuplicateGroup.entity_type == "contact",
            DuplicateGroup.status.in_(("pending", "dismissed")),
        )
    )
    if any(sorted(int(i) for i in (g.entity_ids or [])) == pair for g in groups):
        return
    db.add(
        DuplicateGroup(
            tenant_id=tenant_id,
            entity_type="contact",
            match_field=SAME_ACCOUNT,
            match_value="WhatsApp says both are one person",
            entity_ids=pair,
        )
    )
    await db.flush()


async def learn(
    db: AsyncSession,
    thread: Conversation,
    ident: str | None,
    username: str | None = None,
    hidden: bool | None = None,
) -> None:
    """Keeps what a message told us about the customer's WhatsApp account on their chat."""
    if ident and thread.external_id != ident:
        # One chat per id on a number: an earlier chat (before a merge, say) lets go of it.
        await db.execute(
            update(Conversation)
            .where(
                Conversation.connection_id == thread.connection_id,
                Conversation.external_id == ident,
                Conversation.id != thread.id,
            )
            .values(external_id=None)
        )
        thread.external_id = ident
    if username:
        thread.username = username
    if hidden is not None:
        thread.number_hidden = hidden


def recipient(
    account: WhatsAppConnection, thread: Conversation, contact: Contact
) -> dict[str, str]:
    """Who a WhatsApp message goes to: {"to": number}, or {"recipient": id} for a customer whose
    number we do not have or can no longer see (Meta uses the number when both are given)."""
    ident = user_id(thread.external_id)
    phone = (contact.phone_e164 or "").lstrip("+")
    if ident and account.provider in BY_ID and (thread.number_hidden or not phone):
        return {"recipient": ident}
    if phone:
        return {"to": phone}
    if ident:
        raise ApiError(
            "number_not_shared",
            "This customer has not shared their phone number, and this WhatsApp provider can only "
            "send to a phone number. Reply from the provider's own inbox.",
            422,
        )
    raise ApiError("phone_required", "The customer has no phone number.", 422)


def can_ask(account: WhatsAppConnection | None, thread: Conversation, contact: Contact) -> bool:
    """Whether Janus can send the "share your number" button in this chat."""
    return (
        account is not None
        and account.channel == "whatsapp"
        and account.provider in BY_ID
        and contact.phone_e164 is None
        and user_id(thread.external_id) is not None
    )
