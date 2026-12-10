"""The public privacy request form a company puts on its website (/privacy/{key}).

Anyone may send a request; it counts only once they confirm by the link emailed to them, which
proves they hold the address. Until then it waits as "awaiting verification" and its due date has
not started. Sends are limited per requester email address (5 an hour), per visitor's network
address when it is known (5 an hour; see core.deps.visitor_ip) and per company (100 a day), and a
hidden field catches simple bots.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import false, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core import email as mailer
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now, random_token
from janus_api.core.tenancy import set_context
from janus_api.org.models import Tenant
from janus_api.privacy.models import PrivacyRequest, PrivacySettings
from janus_api.privacy.service import KINDS, match_person, settings_row, today

# What the person asked for, in the confirmation email's own words to them ("You asked X for …"):
# the form's labels speak as the requester ("Access my data").
ASKED_FOR = {
    "access": "a copy of your data",
    "correction": "a correction to your data",
    "erasure": "your data to be erased",
    "grievance": "your grievance to be looked into",
    "nominee": "your nominee to be recorded",
}

KEY = re.compile(r"^[A-Za-z0-9_-]{16,40}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{30,80}$")
PER_EMAIL_HOUR = 5
PER_IP_HOUR = 5
PER_COMPANY_DAY = 100
VERIFY_HOURS = 48
_NOT_FOUND = ("not_found", "This privacy request form is not available.", 404)


class PublicRequestIn(BaseModel):
    kind: str = Field(pattern=r"^(access|correction|erasure|grievance|nominee)$")
    name: str = Field(min_length=1, max_length=160)
    email: EmailStr
    phone: str = Field(default="", max_length=20)
    details: str = Field(default="", max_length=4000)
    # Left empty by people; filled by simple bots that fill every field.
    website: str = Field(default="", max_length=200)


def _ip_hash(ip: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value()
    return hmac.new(secret.encode(), f"privacy-ip:{ip}".encode(), hashlib.sha256).hexdigest()


async def _form(db: AsyncSession, key: str) -> tuple[PrivacySettings, str]:
    if not KEY.fullmatch(key):
        raise ApiError(*_NOT_FOUND)
    tenant_id = await db.scalar(text("SELECT privacy_form_tenant(:k)"), {"k": key})
    if tenant_id is None:
        raise ApiError(*_NOT_FOUND)
    await set_context(db, tenant_id=int(tenant_id))
    row = await db.get(PrivacySettings, int(tenant_id))
    if row is None or not row.public_enabled:
        raise ApiError(*_NOT_FOUND)
    tenant = await db.get(Tenant, int(tenant_id))
    return row, ((tenant.display_name or tenant.name) if tenant else "")


async def form_info(db: AsyncSession, key: str) -> dict[str, Any]:
    row, company = await _form(db, key)
    return {
        "company": company,
        "grievanceName": row.grievance_name,
        "grievanceEmail": row.grievance_email,
        "retentionNote": row.retention_note,
        "dueDays": row.due_days,
        "kinds": [{"key": k, "label": v} for k, v in KINDS.items()],
    }


async def submit(
    db: AsyncSession, key: str, data: PublicRequestIn, ip: str | None
) -> dict[str, Any]:
    row, company = await _form(db, key)
    if data.website.strip():
        # Answer as if it went through, so a bot learns nothing.
        return {"sent": True}
    email = str(data.email).lower()
    hashed = _ip_hash(ip) if ip else None
    # One company's sends are counted and stored one at a time (held until the commit below), so
    # simultaneous sends cannot all pass the same count. Other companies' forms are not held up.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"privacy-form:{row.tenant_id}"},
    )
    hour_ago = now() - timedelta(hours=1)
    to_email, from_ip, total = (
        await db.execute(
            select(
                func.count().filter(
                    PrivacyRequest.requester_email == email, PrivacyRequest.created_at > hour_ago
                ),
                func.count().filter(
                    PrivacyRequest.ip_hash == hashed if hashed else false(),
                    PrivacyRequest.created_at > hour_ago,
                ),
                func.count(),
            ).where(
                PrivacyRequest.tenant_id == row.tenant_id,
                PrivacyRequest.channel == "public_form",
                PrivacyRequest.created_at > now() - timedelta(days=1),
            )
        )
    ).one()
    if to_email >= PER_EMAIL_HOUR or from_ip >= PER_IP_HOUR or total >= PER_COMPANY_DAY:
        raise ApiError("rate_limited", "Too many requests. Please try again in an hour.", 429)
    token = random_token()
    r = PrivacyRequest(
        tenant_id=row.tenant_id,
        kind=data.kind,
        status="awaiting_verification",
        channel="public_form",
        requester_name=data.name.strip(),
        requester_email=email,
        requester_phone=data.phone.strip(),
        details=data.details.strip(),
        verification="unverified",
        verify_hash=digest(token),
        verify_expires_at=now() + timedelta(hours=VERIFY_HOURS),
        ip_hash=hashed,
        notes=[
            {
                "at": now().isoformat(),
                "by": None,
                "byName": "Public form",
                "kind": "event",
                "text": "Sent from the public privacy form; waiting for email confirmation.",
            }
        ],
    )
    db.add(r)
    await db.flush()
    record(
        db,
        "privacy.request_received",
        tenant_id=row.tenant_id,
        details={"request_id": r.id, "kind": r.kind, "channel": "public_form"},
    )
    # Commit first: it releases the lock, and only a request that is stored is ever mailed.
    await db.commit()
    link = f"{get_settings().frontend_url.rstrip('/')}/privacy/verify/{token}"
    await mailer.get_sender().send(
        email,
        f"Confirm your privacy request to {company}",
        f"Hello {data.name.strip()},\n\n"
        f"You asked {company} for {ASKED_FOR[data.kind]} (request DPR-{r.id:05d}).\n"
        f"Confirm it is you by opening this link within {VERIFY_HOURS} hours:\n{link}\n\n"
        "If you did not ask for this, ignore this email and nothing will happen.\n",
    )
    return {"sent": True}


async def verify(db: AsyncSession, token: str) -> dict[str, Any]:
    if not TOKEN.fullmatch(token):
        raise ApiError("invalid_link", "This confirmation link is not valid.", 404)
    hashed = digest(token)
    tenant_id = await db.scalar(text("SELECT privacy_verify_tenant(:h)"), {"h": hashed})
    if tenant_id is None:
        raise ApiError("invalid_link", "This confirmation link is not valid.", 404)
    await set_context(db, tenant_id=int(tenant_id))
    r = await db.scalar(
        select(PrivacyRequest).where(PrivacyRequest.verify_hash == hashed).with_for_update()
    )
    if r is None:
        raise ApiError("invalid_link", "This confirmation link is not valid.", 404)
    tenant = await db.get(Tenant, r.tenant_id)
    company = (tenant.display_name or tenant.name) if tenant else ""
    if r.verification == "unverified":
        if r.verify_expires_at is None or r.verify_expires_at < now():
            raise ApiError(
                "link_expired",
                "This confirmation link has expired. Please send the request again.",
                410,
            )
        settings = await settings_row(db, r.tenant_id)
        r.verification, r.verified_at = "email_verified", now()
        r.status = "open"
        r.due_on = today() + timedelta(days=settings.due_days)
        r.contact_id = r.contact_id or await match_person(db, r.tenant_id, r.requester_email)
        r.notes = [
            *(r.notes or []),
            {
                "at": now().isoformat(),
                "by": None,
                "byName": "Public form",
                "kind": "event",
                "text": "The requester confirmed their email address.",
            },
        ]
        r.updated_at = now()
        record(
            db,
            "privacy.request_verified",
            tenant_id=r.tenant_id,
            details={"request_id": r.id, "kind": r.kind},
        )
        await db.flush()
    return {
        "company": company,
        "reference": f"DPR-{r.id:05d}",
        "kind": KINDS[r.kind],
        "dueOn": r.due_on.isoformat() if r.due_on else None,
    }
