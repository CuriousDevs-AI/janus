"""Email tracking endpoints (crm/email_tracking.py).

Signed in (/v1/email-tracking, CRM & Sales):
- GET/PUT settings: the company's switch for sales and transactional emails and how long links
  are tracked. Everyone may read it; the Owner and admins (settings:manage) change it.
- GET records/{lead|deal|customer}/{id}: the tracked emails on a record the person may see, their
  subjects and links read through the person's field access.
- GET/PUT customers/{id}: the customer's own opt-out.
- GET templates/{id}: sent, opened and clicked for an email template.

Public (/v1/public/email, no sign-in; the web app's /e/o and /e/c routes call them):
- GET o/{token}: the 1x1 image. Answers at once; the open is recorded afterwards.
- GET c/{token}: a 302 to the address stored for that link, never to one from the request.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.crm import email_tracking as tracking
from janus_api.crm.field_security import FieldSecureRoute
from janus_api.crm.record_access import ensure_visible

# Subjects and link addresses are typed text: read through the asker's field access (the
# customer's click still goes to the stored address).
router = APIRouter(
    prefix="/v1/email-tracking", tags=["Email tracking"], route_class=FieldSecureRoute
)
public = APIRouter(prefix="/v1/public/email", tags=["Email tracking (public)"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]
Admin = Annotated[Actor, Depends(require("settings:manage"))]
NO_STORE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, private",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex",
    "Referrer-Policy": "no-referrer",
}


class SettingsOut(BaseModel):
    sales: bool
    transactional: bool
    expiresDays: int
    expiryChoices: list[int]


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sales: bool
    transactional: bool
    expiresDays: Literal[30, 60, 90, 180, 365]


class LinkOut(BaseModel):
    label: str
    url: str
    clicks: int
    automaticClicks: int
    lastClickedAt: datetime | None


class TrackedEmailOut(BaseModel):
    id: str
    subject: str
    sentAt: datetime
    source: str
    sourceLabel: str
    category: str
    leadId: str | None
    dealId: str | None
    customerId: str | None
    opens: int
    automaticOpens: int
    firstOpenedAt: datetime | None
    lastOpenedAt: datetime | None
    # True when every open so far may have been a machine (and no click came from a person).
    mayBeAutomatic: bool
    lastOpenBy: str | None
    clicks: int
    automaticClicks: int
    lastClickedAt: datetime | None
    summary: str
    links: list[LinkOut]
    expiresAt: datetime


class OptOutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    optOut: bool


class OptOutOut(BaseModel):
    optOut: bool


class StatsOut(BaseModel):
    tracked: int
    opened: int
    openedLikelyHuman: int
    clicked: int
    clickedLikelyHuman: int
    openRate: float | None
    clickRate: float | None


def _settings_out(values: Mapping[str, object]) -> SettingsOut:
    return SettingsOut(
        sales=bool(values["sales"]),
        transactional=bool(values["transactional"]),
        expiresDays=int(str(values["expiresDays"])),
        expiryChoices=list(tracking.EXPIRY_CHOICES),
    )


@router.get("/settings", response_model=SettingsOut)
async def get_settings_(actor: Reader, db: Db) -> SettingsOut:
    return _settings_out(await tracking.company_settings(db, actor.session.tenant_id))


@router.put("/settings", response_model=SettingsOut)
async def put_settings(data: SettingsIn, actor: Admin, db: Db, request: Request) -> SettingsOut:
    from janus_api.business.models import BusinessSettings

    tenant_id = actor.session.tenant_id
    row = await db.scalar(
        select(BusinessSettings)
        .where(
            BusinessSettings.tenant_id == tenant_id,
            BusinessSettings.category == tracking.SETTINGS_CATEGORY,
        )
        .with_for_update()
    )
    before = tracking.clean_settings(row.settings if row else None)
    after = {
        "sales": data.sales,
        "transactional": data.transactional,
        "expiresDays": data.expiresDays,
    }
    if row is None:
        row = BusinessSettings(tenant_id=tenant_id, category=tracking.SETTINGS_CATEGORY)
        db.add(row)
    row.settings = after
    row.updated_by = actor.user.id
    changed = {k: v for k, v in after.items() if before.get(k) != v}
    if changed:
        record(
            db,
            "email_tracking.settings_updated",
            tenant_id=tenant_id,
            user_id=actor.user.id,
            ip=request_ip(request),
            details=changed,
        )
    await db.flush()
    return _settings_out(after)


def _out(row: tracking.EmailTracking, links: list[tracking.EmailTrackingLink]) -> TrackedEmailOut:
    human_click = row.click_count > row.automatic_click_count
    return TrackedEmailOut(
        id=str(row.id),
        subject=row.subject,
        sentAt=row.sent_at,
        source=row.source,
        sourceLabel=tracking.SOURCE_LABELS.get(row.source, row.source),
        category=row.category,
        leadId=str(row.lead_id) if row.lead_id else None,
        dealId=str(row.deal_id) if row.deal_id else None,
        customerId=str(row.contact_id) if row.contact_id else None,
        opens=row.open_count,
        automaticOpens=row.automatic_open_count,
        firstOpenedAt=row.first_opened_at,
        lastOpenedAt=row.last_opened_at,
        mayBeAutomatic=row.open_count > 0 and row.first_human_open_at is None and not human_click,
        lastOpenBy=tracking.AGENT_LABELS.get(row.last_open_agent or "")
        if row.last_open_agent
        else None,
        clicks=row.click_count,
        automaticClicks=row.automatic_click_count,
        lastClickedAt=row.last_clicked_at,
        summary=tracking.summary(row),
        links=[
            LinkOut(
                label=link.label,
                url=link.url,
                clicks=link.click_count,
                automaticClicks=link.automatic_click_count,
                lastClickedAt=link.last_clicked_at,
            )
            for link in links
        ],
        expiresAt=row.expires_at,
    )


@router.get("/records/{kind}/{record_id}", response_model=list[TrackedEmailOut])
async def for_record(
    kind: Literal["lead", "deal", "customer"], record_id: int, actor: Reader, db: Db
) -> list[TrackedEmailOut]:
    """The tracked emails on a lead (with its deal's), a deal (with its lead's) or a customer."""
    from janus_api.crm.models import Deal

    tenant_id = actor.session.tenant_id
    await ensure_visible(db, actor, kind, record_id)
    lead_id = deal_id = None
    if kind == "lead":
        deal_id = await db.scalar(
            select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id == record_id)
        )
    elif kind == "deal":
        lead_id = await db.scalar(
            select(Deal.lead_id).where(Deal.tenant_id == tenant_id, Deal.id == record_id)
        )
    condition = tracking.record_filter(kind, record_id, lead_id, deal_id)
    return [_out(row, links) for row, links in await tracking.for_record(db, tenant_id, condition)]


@router.get("/customers/{contact_id}", response_model=OptOutOut)
async def get_opt_out(contact_id: int, actor: Reader, db: Db) -> OptOutOut:
    from janus_api.crm.models import Contact

    await ensure_visible(db, actor, "customer", contact_id)
    value = await db.scalar(
        select(Contact.email_tracking_opt_out).where(
            Contact.tenant_id == actor.session.tenant_id, Contact.id == contact_id
        )
    )
    return OptOutOut(optOut=bool(value))


@router.put("/customers/{contact_id}", response_model=OptOutOut)
async def put_opt_out(
    contact_id: int, data: OptOutIn, actor: Writer, db: Db, request: Request
) -> OptOutOut:
    """The customer asked not to be tracked (or agreed again): their next emails follow it."""
    from janus_api.crm.models import Contact

    tenant_id = actor.session.tenant_id
    await ensure_visible(db, actor, "customer", contact_id)
    contact = await db.scalar(
        select(Contact)
        .where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
        .with_for_update()
    )
    if contact is None:
        raise ApiError("not_found", "Customer not found.", 404)
    if contact.email_tracking_opt_out != data.optOut:
        contact.email_tracking_opt_out = data.optOut
        record(
            db,
            "contact.email_tracking_opt_out",
            tenant_id=tenant_id,
            user_id=actor.user.id,
            ip=request_ip(request),
            details={"contact_id": contact_id, "opt_out": data.optOut},
        )
    await db.flush()
    return OptOutOut(optOut=data.optOut)


def stats_out(counts: tracking.Counts) -> StatsOut:
    tracked = counts.tracked
    return StatsOut(
        tracked=tracked,
        opened=counts.opened,
        openedLikelyHuman=counts.opened_likely_human,
        clicked=counts.clicked,
        clickedLikelyHuman=counts.clicked_likely_human,
        openRate=round(counts.opened / tracked, 4) if tracked else None,
        clickRate=round(counts.clicked / tracked, 4) if tracked else None,
    )


@router.get("/templates/{template_id}", response_model=StatsOut)
async def template_stats(template_id: int, actor: Reader, db: Db) -> StatsOut:
    """How a shared email template does: emails sent with tracking, opened and clicked."""
    from janus_api.crm.template_models import MessageTemplate

    tenant_id = actor.session.tenant_id
    exists = await db.scalar(
        select(MessageTemplate.id).where(
            MessageTemplate.tenant_id == tenant_id, MessageTemplate.id == template_id
        )
    )
    if exists is None:
        raise ApiError("not_found", "Template not found.", 404)
    return stats_out(await tracking.template_counts(db, tenant_id, template_id))


# ── Public ──────────────────────────────────────────────────────────────────────────────────


def _agent(request: Request) -> str:
    """The raw browser string (empty stays empty: no browser string is itself a sign of a
    machine)."""
    return request.headers.get("user-agent", "")[:512]


def _pixel() -> Response:
    return Response(tracking.GIF, media_type="image/gif", headers=NO_STORE)


@public.get("/o/{token}")
async def open_pixel(token: str, request: Request, background: BackgroundTasks) -> Response:
    """Always the image, whatever the token: a bad or expired one is simply not recorded. No
    database work happens before the answer."""
    parsed = tracking.read_token(token, "o")
    if (
        parsed is not None
        and tracking.PER_ADDRESS.allow(request_ip(request))
        and tracking.PER_TOKEN.allow(token)
    ):
        tenant_id, tracking_id, _ = parsed
        background.add_task(tracking.record_open, tenant_id, tracking_id, _agent(request))
    return _pixel()


@public.get("/c/{token}")
async def follow_link(
    token: str, request: Request, background: BackgroundTasks, db: Db
) -> Response:
    parsed = tracking.read_token(token, "c")
    if parsed is None:
        raise ApiError("link_not_found", "This link is not valid.", 404)
    tenant_id, tracking_id, position = parsed
    # Public: nobody is signed in, so the signed token names the company for row security.
    await set_context(db, tenant_id=tenant_id)
    url = await db.scalar(
        select(tracking.EmailTrackingLink.url).where(
            tracking.EmailTrackingLink.tenant_id == tenant_id,
            tracking.EmailTrackingLink.tracking_id == tracking_id,
            tracking.EmailTrackingLink.position == position,
        )
    )
    target = tracking.safe_url(url or "")
    if target is None:
        raise ApiError("link_not_found", "This link is not valid.", 404)
    if tracking.PER_ADDRESS.allow(request_ip(request)) and tracking.PER_TOKEN.allow(token):
        background.add_task(
            tracking.record_click, tenant_id, tracking_id, position, _agent(request)
        )
    return RedirectResponse(target, status_code=302, headers=NO_STORE)
