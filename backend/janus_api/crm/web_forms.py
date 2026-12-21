"""Web forms: embeddable lead capture forms with public submission."""

import hashlib
import json
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now, random_token
from janus_api.crm import schemas
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import WebForm
from janus_api.sources.models import SourceConnection
from janus_api.sources.schemas import ReceiptOut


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


def _in_scope(scope: CrmScope) -> list[Any]:
    """Forms whose switch feeds a workspace in scope, by their plugin account's rule
    (plugins.service.sources_in): a switch moved to another workspace takes its form with it.
    A form without an endpoint follows its own CRM."""
    from janus_api.plugins.service import sources_in

    inside = sources_in(scope)
    if not inside:
        return []
    return [
        or_(
            WebForm.connection_id.in_(select(SourceConnection.id).where(*inside)),
            and_(WebForm.connection_id.is_(None), *scope.workspace(WebForm.crm_id)),
        )
    ]


async def list_forms(db: AsyncSession, scope: CrmScope) -> list[schemas.WebFormOut]:
    """Active forms of the CRM workspaces in `scope` (narrowed to one workspace for its list)."""
    q = select(WebForm).where(
        WebForm.tenant_id == scope.tenant_id, WebForm.active.is_(True), *_in_scope(scope)
    )
    rows = (await db.execute(q.order_by(WebForm.name))).scalars().all()
    return [_out(f) for f in rows]


async def form_in_scope(
    db: AsyncSession,
    scope: CrmScope,
    form_id: int,
    *,
    active_only: bool = False,
    change: bool = False,
) -> WebForm:
    """The form with this id if it feeds a workspace this person may use (the list's rule);
    any other form is "not found", as if it did not exist. With `change`, one that also feeds a
    workspace they are not in is refused, as its plugin account is."""
    q = select(WebForm).where(
        WebForm.tenant_id == scope.tenant_id, WebForm.id == form_id, *_in_scope(scope)
    )
    if active_only:
        q = q.where(WebForm.active.is_(True))
    f = await db.scalar(q)
    if f is None:
        raise ApiError("form_not_found", "Web form not found", 404)
    source = await db.get(SourceConnection, f.connection_id) if change and f.connection_id else None
    if source is not None and source.plugin_connection_id is not None:
        from janus_api.plugins.service import check_changeable

        await check_changeable(db, scope, source.plugin_connection_id)
    return f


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
    f.connection_id = await _endpoint(db, tenant_id, user_id, data.name, crm_id)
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
    db: AsyncSession, f: WebForm, data: schemas.WebFormUpdate
) -> schemas.WebFormOut:
    if data.name is not None:
        f.name = data.name
    if data.fieldsConfig is not None:
        f.fields_config = [fc.model_dump() for fc in data.fieldsConfig]
    if "redirectUrl" in data.model_fields_set:
        f.redirect_url = data.redirectUrl  # blank or null clears the thank-you page
    if data.notifyEmail is not None:
        f.notify_email = data.notifyEmail
    if data.active is not None:
        f.active = data.active
    if f.connection_id is not None:
        source = await db.get(SourceConnection, f.connection_id)
        if source is not None:
            source.name = f"Web form: {f.name}"[:120]
            # A form switched off (or deleted) stops taking submissions; its history stays.
            source.status = "connected" if f.active else "disconnected"
            from janus_api.plugins.service import sync_source

            await sync_source(db, source, None)
    f.updated_at = now()
    await db.flush()
    return _out(f)


async def _endpoint(
    db: AsyncSession, tenant_id: int, user_id: int, name: str, crm_id: int | None
) -> int:
    """The form's place in the lead pipeline: a website-form plugin account and its route."""
    from janus_api.plugins.service import CANONICAL_MAPPING, adopt_source

    source = SourceConnection(
        tenant_id=tenant_id,
        crm_id=None,
        name=f"Web form: {name}"[:120],
        description="Janus web form",
        kind="embed",
        preset="custom",
        field_mapping=CANONICAL_MAPPING,
        allowed_origins=[],
        public_key=random_token(),
        owner_id=user_id,
        status="connected",
    )
    db.add(source)
    await db.flush()
    await adopt_source(db, source, user_id=user_id, crm_id=crm_id, plugin_key="website_form")
    return source.id


async def submit_form(
    db: AsyncSession,
    form_slug: str,
    form_data: dict[str, str],
    *,
    ip: str = "",
    idempotency_key: str | None = None,
) -> tuple[int, ReceiptOut]:
    """A public submission, through the lead pipeline like every other source: a receipt (a
    double click is one lead), the form's route (its CRM, owner rule, round-robin), retries
    and the form's health in Plugins. Returns (tenant_id, receipt)."""
    # The visitor has no company yet: find the form's company first, then read it under RLS.
    owner = await _form_by_slug(db, form_slug)
    if owner is None or not owner.active or owner.connection_id is None:
        raise ApiError("form_not_found", "Form not found or inactive", 404)

    from janus_api.core.tenancy import set_context

    await set_context(db, tenant_id=owner.tenant_id)
    f = await db.scalar(
        select(WebForm).where(
            WebForm.tenant_id == owner.tenant_id,
            WebForm.slug == form_slug,
            WebForm.active.is_(True),
        )
    )
    source = await db.scalar(
        select(SourceConnection).where(SourceConnection.id == owner.connection_id).with_for_update()
    )
    if not f or source is None or source.status != "connected":
        raise ApiError("form_not_found", "Form not found or inactive", 404)
    if ip:
        from janus_api.sources.website import rate_limit

        await rate_limit(db, source, ip)

    mapped: dict[str, object] = {}
    for field_config in f.fields_config or []:
        field_name = str(field_config.get("name", ""))
        map_to = str(field_config.get("mapTo") or field_name)
        value = form_data.get(field_name, "")
        if value:
            mapped[map_to] = str(value)[:4000]
    if "requirement" not in mapped and mapped.get("message"):
        mapped["requirement"] = mapped["message"]
    payload = {k: v for k, v in mapped.items() if k in CANONICAL_FIELDS}
    if not payload.get("phone") and not payload.get("email"):
        raise ApiError("invalid_submission", "Enter a phone number or email.", 422)
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    from janus_api.sources.ingest import event_key, store_event

    # Without the browser's own key, the same answers within a minute are one submission.
    key = (
        event_key(idempotency_key)
        if idempotency_key
        else "wf:" + hashlib.sha256(body + now().strftime("%Y%m%d%H%M").encode()).hexdigest()
    )
    receipt = await store_event(db, source, payload, body, key)
    if not receipt.duplicate:
        f.submission_count = (f.submission_count or 0) + 1
        f.updated_at = now()
    await db.flush()
    return f.tenant_id, receipt


async def thank_you_page(db: AsyncSession, form_slug: str) -> str | None:
    """The form's thank-you page, checked again (it may have been saved before addresses were
    checked), so a submission never redirects anywhere unsafe."""
    owner = await _form_by_slug(db, form_slug)
    if owner is None:
        return None
    value = await db.scalar(
        select(WebForm.redirect_url).where(
            WebForm.tenant_id == owner.tenant_id, WebForm.slug == form_slug
        )
    )
    try:
        return schemas.thank_you_url(value)
    except ValueError:
        return None


CANONICAL_FIELDS = {"name", "email", "phone", "company", "requirement", "campaign"}
INPUT_TYPES = {"text", "email", "tel", "number", "url", "date"}


def embed(f: WebForm) -> dict[str, str]:
    """HTML to paste on the company's website. It is a plain HTML form: it works with
    JavaScript switched off (the browser posts it, Janus answers with the thank-you page or a
    short thank-you note). With JavaScript the small script sends it in the background and shows
    the answer in place. No secrets: the form is public, protected by a per-visitor limit and a
    hidden trap field for bots."""
    import html

    from janus_api.core.config import get_settings

    base = str(get_settings().public_api_url).rstrip("/")
    action = html.escape(f"{base}/v1/web-forms/{f.slug}/submit", quote=True)
    lines = [f'<form action="{action}" method="POST" accept-charset="UTF-8" data-janus-form>']
    for field in f.fields_config or []:
        name = html.escape(str(field.get("name", "")), quote=True)
        label = html.escape(str(field.get("label") or name))
        required = " required" if field.get("required") else ""
        kind = str(field.get("type") or "text")
        if kind == "textarea":
            control = f'<textarea name="{name}" maxlength="4000"{required}></textarea>'
        else:
            kind = kind if kind in INPUT_TYPES else "text"
            control = f'<input name="{name}" type="{kind}" maxlength="320"{required}>'
        lines.append(f"  <p><label>{label}<br>{control}</label></p>")
    lines += [
        '  <p hidden aria-hidden="true"><label>Leave this empty '
        '<input name="_janus_hp" tabindex="-1" autocomplete="off"></label></p>',
        '  <p><button type="submit">Send</button></p>',
        '  <p role="status" aria-live="polite"></p>',
        "</form>",
        "<script>",
        "(() => {",
        "  const form = document.currentScript.previousElementSibling;",
        "  const status = form.querySelector('[role=\"status\"]');",
        "  const button = form.querySelector('button');",
        "  let key;",
        "  form.addEventListener('submit', async (event) => {",
        "    event.preventDefault();",
        "    key = key || (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()));",
        "    button.disabled = true; status.textContent = 'Sending…';",
        "    try {",
        # A simple cross-site request (form encoding, Accept only): no CORS preflight needed.
        "      const body = new URLSearchParams(new FormData(form));",
        "      body.set('_janus_key', key);",
        "      const response = await fetch(form.action, { method: 'POST', credentials: 'omit',",
        "        headers: { Accept: 'application/json' }, body });",
        "      const result = await response.json();",
        "      if (!response.ok) throw new Error(result.error && result.error.message);",
        "      if (result.redirectUrl) { window.location.href = result.redirectUrl; return; }",
        "      status.textContent = 'Thank you. We will be in touch soon.';",
        "      form.reset(); key = undefined;",
        "    } catch (error) {",
        "      status.textContent = error.message || 'Could not send. Please try again.';",
        "    } finally { button.disabled = false; }",
        "  });",
        "})();",
        "</script>",
    ]
    return {"html": "\n".join(lines), "action": f"{base}/v1/web-forms/{f.slug}/submit"}
