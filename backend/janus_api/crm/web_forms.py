"""Web forms: embeddable lead capture forms with public submission."""

from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.models import WebForm


async def _form_by_slug(db: AsyncSession, slug: str) -> Any:
    """The company, creator and active flag of the form with this slug, in any company."""
    return (
        await db.execute(text("SELECT * FROM public.web_form_by_slug(:slug)"), {"slug": slug})
    ).first()


def _out(f: WebForm) -> schemas.WebFormOut:
    return schemas.WebFormOut(
        id=str(f.id),
        name=f.name,
        slug=f.slug,
        fieldsConfig=f.fields_config or [],
        redirectUrl=f.redirect_url,
        notifyEmail=f.notify_email,
        active=f.active,
        submissionCount=f.submission_count,
        createdBy=str(f.created_by),
        createdAt=f.created_at,
        updatedAt=f.updated_at,
    )


async def list_forms(
    db: AsyncSession,
    tenant_id: int,
    crm_id: int | None = None,
) -> list[schemas.WebFormOut]:
    q = select(WebForm).where(WebForm.tenant_id == tenant_id, WebForm.active.is_(True))
    if crm_id is not None:
        q = q.where(WebForm.crm_id == crm_id)
    rows = (await db.execute(q.order_by(WebForm.name))).scalars().all()
    return [_out(f) for f in rows]


async def create_form(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.WebFormIn,
    crm_id: int | None = None,
) -> schemas.WebFormOut:
    # Slugs are unique across every company; RLS hides other companies' forms, so ask the
    # database function that can see them all.
    if await _form_by_slug(db, data.slug) is not None:
        raise ApiError("slug_taken", "A form with this slug already exists", 409)

    fields = [fc.model_dump() for fc in data.fieldsConfig]
    f = WebForm(
        tenant_id=tenant_id,
        name=data.name,
        slug=data.slug,
        fields_config=fields,
        redirect_url=data.redirectUrl,
        notify_email=data.notifyEmail,
        created_by=user_id,
        crm_id=crm_id,
    )
    db.add(f)
    await db.flush()
    record(
        db,
        "crm.web_form.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"form": data.name, "slug": data.slug},
    )
    return _out(f)


async def update_form(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    form_id: int,
    data: schemas.WebFormUpdate,
) -> schemas.WebFormOut:
    f = await db.scalar(
        select(WebForm).where(
            WebForm.tenant_id == tenant_id,
            WebForm.id == form_id,
        )
    )
    if not f:
        raise ApiError("form_not_found", "Web form not found", 404)
    if data.name is not None:
        f.name = data.name
    if data.fieldsConfig is not None:
        f.fields_config = [fc.model_dump() for fc in data.fieldsConfig]
    if data.redirectUrl is not None:
        f.redirect_url = data.redirectUrl
    if data.notifyEmail is not None:
        f.notify_email = data.notifyEmail
    if data.active is not None:
        f.active = data.active
    f.updated_at = now()
    await db.flush()
    return _out(f)


async def submit_form(
    db: AsyncSession,
    form_slug: str,
    form_data: dict[str, str],
) -> tuple[int, int]:
    """Submit to a public form. Returns (tenant_id, lead_id)."""
    # The visitor has no company yet: find the form's company first, then read it under RLS.
    owner = await _form_by_slug(db, form_slug)
    if owner is None or not owner.active:
        raise ApiError("form_not_found", "Form not found or inactive", 404)

    from janus_api.core.tenancy import set_context
    await set_context(db, tenant_id=owner.tenant_id, user_id=owner.created_by)

    f = await db.scalar(
        select(WebForm).where(
            WebForm.tenant_id == owner.tenant_id,
            WebForm.slug == form_slug,
            WebForm.active.is_(True),
        )
    )
    if not f:
        raise ApiError("form_not_found", "Form not found or inactive", 404)

    mapped: dict[str, str] = {}
    for field_config in f.fields_config or []:
        field_name = str(field_config.get("name", ""))
        map_to = str(field_config.get("mapTo", field_name))
        value = form_data.get(field_name, "")
        if value:
            mapped[map_to] = value

    from janus_api.crm.service import create_manual_lead, normalize_phone

    phone = mapped.get("phone", "")
    if phone:
        phone = normalize_phone(phone) or phone

    lead_in = schemas.ManualLeadIn(
        name=mapped.get("name", ""),
        phone=phone or None,
        email=mapped.get("email") or None,
        company=mapped.get("company", ""),
        requirement=mapped.get("requirement", mapped.get("message", "")),
    )
    lead_out, _ = await create_manual_lead(
        db,
        f.tenant_id,
        f.created_by,
        ["*"],
        lead_in,
        f"webform-{f.slug}-{int(now().timestamp())}",
        crm_id=f.crm_id,
        source="website",
    )

    f.submission_count = (f.submission_count or 0) + 1
    f.updated_at = now()
    await db.flush()
    await db.commit()

    return f.tenant_id, int(lead_out.id)
