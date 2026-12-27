"""Unified template CRUD and lifecycle management."""

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import field_security
from janus_api.crm.template_models import MessageTemplate, TemplateVersion
from janus_api.crm.template_schemas import (
    TemplateCreateIn,
    TemplateOut,
    TemplateSummary,
    TemplateUpdateIn,
    TemplateValidationResult,
    TemplateVersionOut,
    WhatsAppComponents,
)


def _form_parts(parts: dict[str, Any] | None) -> dict[str, Any] | None:
    """A template's parts as its editor edits them. What the server keeps beside them (the
    times of its edits on Meta, channels/template_ops) stays off the form, so the editor can
    send back what it loaded; a save keeps it (update_template)."""
    if parts is None:
        return None
    return {k: v for k, v in parts.items() if k in WhatsAppComponents.model_fields}


def _out(t: MessageTemplate) -> TemplateOut:
    return TemplateOut(
        id=str(t.id),
        name=t.name,
        channel=t.channel,
        category=t.category,
        language=t.language,
        description=t.description,
        status=t.status,
        subject=t.subject,
        preheader=t.preheader,
        senderName=t.sender_name,
        senderEmail=t.sender_email,
        replyTo=t.reply_to,
        bodyHtml=t.body_html,
        bodyText=t.body_text,
        components=_form_parts(t.components),
        variables=t.variables or [],
        tags=t.tags or [],
        folder=t.folder,
        providerTemplateId=t.provider_template_id,
        providerStatus=t.provider_status,
        rejectionReason=t.rejection_reason,
        submittedAt=t.submitted_at,
        approvedAt=t.approved_at,
        qualityRating=t.quality_rating,
        version=t.version,
        usageCount=t.usage_count,
        createdBy=str(t.created_by),
        updatedBy=str(t.updated_by) if t.updated_by else None,
        createdAt=t.created_at,
        updatedAt=t.updated_at,
        archivedAt=t.archived_at,
    )


def _snapshot(t: MessageTemplate) -> dict[str, Any]:
    return {
        "name": t.name,
        "channel": t.channel,
        "category": t.category,
        "language": t.language,
        "status": t.status,
        "subject": t.subject,
        "preheader": t.preheader,
        "bodyHtml": t.body_html,
        "bodyText": t.body_text,
        "components": t.components,
        "variables": t.variables,
    }


def _texts(data: Any, key: str, found: dict[str, list[str]]) -> dict[str, list[str]]:
    """Every text in `data` (dicts and lists, any depth) under the key that holds it."""
    if isinstance(data, dict):
        for k, v in data.items():
            _texts(v, k, found)
    elif isinstance(data, list):
        for v in data:
            _texts(v, key, found)
    elif isinstance(data, str):
        found.setdefault(key, []).append(data)
    return found


def _kept(data: Any, key: str, stored: dict[str, list[str]], hidden: frozenset[str]) -> Any:
    if isinstance(data, dict):
        return {k: _kept(v, k, stored, hidden) for k, v in data.items()}
    if isinstance(data, list):
        return [_kept(v, key, stored, hidden) for v in data]
    if isinstance(data, str):
        return field_security.kept_among(key, data, stored.get(key, []), hidden)
    return data


def _keep_stored_text(data: TemplateUpdateIn, t: MessageTemplate) -> None:
    """A template's parts, tags and variables are JSON, which the column listener
    (`field_security.keep_stored_text`) never sees: text sent back as its editor was shown it
    keeps the stored text (`kept_among`, like sequence steps), and changed text with a hidden
    marker is refused. A phone button's number, left out for an editor with Phone hidden, stays."""
    hidden = field_security.current().hidden
    if not hidden:
        return
    stored = _texts(
        {"components": t.components or {}, "tags": t.tags or [], "variables": t.variables or []},
        "",
        {},
    )
    if data.components is not None:
        # WhatsApp allows one phone button.
        number = next((n for n in stored.get("phone_number", []) if n), "")
        parts = data.components.model_dump()
        for sent, button in zip(data.components.buttons, parts["buttons"], strict=True):
            if sent.type == "phone_number" and "phone_number" not in sent.model_fields_set:
                button["phone_number"] = number
        data.components = WhatsAppComponents.model_validate(_kept(parts, "", stored, hidden))
    if data.tags is not None:
        data.tags = _kept(data.tags, "tags", stored, hidden)
    if data.variables is not None:
        data.variables = _kept(data.variables, "variables", stored, hidden)


async def list_templates(
    db: AsyncSession,
    tenant_id: int,
    *,
    channel: str | None = None,
    status: str | None = None,
    category: str | None = None,
    folder: str | None = None,
    search: str | None = None,
    include_archived: bool = False,
) -> list[TemplateOut]:
    q = select(MessageTemplate).where(MessageTemplate.tenant_id == tenant_id)
    if not include_archived:
        q = q.where(MessageTemplate.status != "archived")
    q = q.where(MessageTemplate.active.is_(True))
    if channel:
        q = q.where(MessageTemplate.channel == channel)
    if status:
        q = q.where(MessageTemplate.status == status)
    if category:
        q = q.where(MessageTemplate.category == category)
    if folder:
        q = q.where(MessageTemplate.folder == folder)
    if search:
        like = f"%{search.lower()}%"
        q = q.where(
            func.lower(MessageTemplate.name).contains(like)
            | func.lower(MessageTemplate.description).contains(like)
            | func.lower(MessageTemplate.subject).contains(like)
        )
    q = q.order_by(MessageTemplate.updated_at.desc())
    rows = (await db.execute(q)).scalars().all()
    return [_out(t) for t in rows]


async def get_summary(db: AsyncSession, tenant_id: int) -> TemplateSummary:
    q = select(MessageTemplate).where(
        MessageTemplate.tenant_id == tenant_id,
        MessageTemplate.active.is_(True),
    )
    rows = (await db.execute(q)).scalars().all()
    total = len(rows)
    active = sum(1 for r in rows if r.status in ("active", "approved"))
    draft = sum(1 for r in rows if r.status == "draft")
    pending = sum(1 for r in rows if r.status in ("ready", "submitted", "pending_review"))
    rejected = sum(1 for r in rows if r.status == "rejected")
    archived = sum(1 for r in rows if r.status == "archived")
    by_channel: dict[str, int] = {}
    for r in rows:
        if r.status != "archived":
            by_channel[r.channel] = by_channel.get(r.channel, 0) + 1
    return TemplateSummary(
        total=total,
        active=active,
        draft=draft,
        pendingApproval=pending,
        rejected=rejected,
        archived=archived,
        byChannel=by_channel,
    )


async def create_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: TemplateCreateIn,
) -> TemplateOut:
    t = MessageTemplate(
        tenant_id=tenant_id,
        name=data.name,
        channel=data.channel,
        category=data.category,
        language=data.language,
        description=data.description,
        status=data.status,
        subject=data.subject,
        preheader=data.preheader,
        sender_name=data.senderName,
        sender_email=data.senderEmail,
        reply_to=data.replyTo,
        body_html=data.bodyHtml,
        body_text=data.bodyText,
        components=data.components.model_dump() if data.components else None,
        variables=data.variables,
        tags=data.tags,
        folder=data.folder,
        created_by=user_id,
    )
    db.add(t)
    await db.flush()
    record(
        db,
        "crm.template.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"template": data.name, "channel": data.channel},
    )
    return _out(t)


async def update_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
    data: TemplateUpdateIn,
) -> TemplateOut:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found", 404)
    _keep_stored_text(data, t)

    # Save version before changing
    ver = TemplateVersion(
        template_id=t.id,
        tenant_id=tenant_id,
        version=t.version,
        snapshot=_snapshot(t),
        changed_by=user_id,
    )
    db.add(ver)

    if data.name is not None:
        t.name = data.name
    if data.category is not None:
        t.category = data.category
    if data.language is not None:
        t.language = data.language
    if data.description is not None:
        t.description = data.description
    if data.tags is not None:
        t.tags = data.tags
    if data.folder is not None:
        t.folder = data.folder
    if data.subject is not None:
        t.subject = data.subject
    if data.preheader is not None:
        t.preheader = data.preheader
    if data.senderName is not None:
        t.sender_name = data.senderName
    if data.senderEmail is not None:
        t.sender_email = data.senderEmail
    if data.replyTo is not None:
        t.reply_to = data.replyTo
    if data.bodyHtml is not None:
        t.body_html = data.bodyHtml
    if data.bodyText is not None:
        t.body_text = data.bodyText
    if data.components is not None:
        # What the server keeps with the parts (`_form_parts`) is never on the form: it stays.
        stored = t.components or {}
        server = {k: v for k, v in stored.items() if k not in WhatsAppComponents.model_fields}
        t.components = {**server, **data.components.model_dump()}
    if data.variables is not None:
        t.variables = data.variables
    if data.status is not None:
        if t.channel == "whatsapp" and data.status in ("approved", "paused", "disabled"):
            raise ApiError(
                "status_from_provider",
                "WhatsApp template status can only be set by Meta. "
                "Submit the template to Meta for approval.",
                422,
            )
        t.status = data.status

    t.version += 1
    t.updated_by = user_id
    t.updated_at = now()
    await db.flush()
    return _out(t)


async def duplicate_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> TemplateOut:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found", 404)

    dup = MessageTemplate(
        tenant_id=tenant_id,
        name=f"{t.name} (Copy)",
        channel=t.channel,
        category=t.category,
        language=t.language,
        description=t.description,
        status="draft",
        subject=t.subject,
        preheader=t.preheader,
        sender_name=t.sender_name,
        sender_email=t.sender_email,
        reply_to=t.reply_to,
        body_html=t.body_html,
        body_text=t.body_text,
        components=_form_parts(t.components),
        variables=t.variables,
        tags=t.tags,
        folder=t.folder,
        created_by=user_id,
    )
    db.add(dup)
    await db.flush()
    record(
        db,
        "crm.template.duplicated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"source": t.name, "channel": t.channel},
    )
    return _out(dup)


async def archive_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> TemplateOut:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found", 404)
    t.status = "archived"
    t.archived_at = now()
    t.updated_by = user_id
    t.updated_at = now()
    await db.flush()
    return _out(t)


async def restore_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> TemplateOut:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.active.is_(True),
            MessageTemplate.status == "archived",
        )
    )
    if not t:
        raise ApiError("template_not_found", "Archived template not found", 404)
    t.status = "draft"
    t.archived_at = None
    t.updated_by = user_id
    t.updated_at = now()
    await db.flush()
    return _out(t)


async def delete_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> None:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found", 404)
    t.active = False
    t.updated_by = user_id
    t.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.template.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"template": t.name, "channel": t.channel},
    )


async def get_versions(
    db: AsyncSession,
    tenant_id: int,
    template_id: int,
) -> list[TemplateVersionOut]:
    q = (
        select(TemplateVersion)
        .where(
            TemplateVersion.tenant_id == tenant_id,
            TemplateVersion.template_id == template_id,
        )
        .order_by(TemplateVersion.version.desc())
    )
    rows = (await db.execute(q)).scalars().all()
    return [
        TemplateVersionOut(
            id=str(v.id),
            version=v.version,
            changedBy=str(v.changed_by),
            createdAt=v.created_at,
            snapshot=v.snapshot,
        )
        for v in rows
    ]


def validate_template(channel: str, data: dict[str, Any]) -> TemplateValidationResult:
    errors: list[str] = []
    warnings: list[str] = []

    name = data.get("name", "")
    if not name or not name.strip():
        errors.append("Template name is required")

    if channel == "whatsapp":
        components = data.get("components") or {}
        body = components.get("body", "")
        if not body or not body.strip():
            errors.append("WhatsApp template body is required")
        elif len(body) > 1024:
            errors.append(f"Body exceeds 1024 characters ({len(body)})")

        header = components.get("header", {})
        if header.get("type") == "text" and len(header.get("text", "")) > 60:
            errors.append("Header text exceeds 60 characters")

        footer = components.get("footer", "")
        if len(footer) > 60:
            errors.append("Footer exceeds 60 characters")

        # Check variable format
        vars_found = re.findall(r"\{\{(\d+)\}\}", body)
        positions = sorted({int(n) for n in vars_found})
        if positions and positions != list(range(1, len(positions) + 1)):
            errors.append("Variables must be sequential: {{1}}, {{2}}, etc.")
        if len(positions) > 20:
            errors.append("Maximum 20 variables allowed")

        buttons = components.get("buttons", [])
        quick_replies = [b for b in buttons if b.get("type") == "quick_reply"]
        url_buttons = [b for b in buttons if b.get("type") == "url"]
        phone_buttons = [b for b in buttons if b.get("type") == "phone_number"]
        if len(quick_replies) > 10:
            errors.append("Maximum 10 quick reply buttons")
        if len(url_buttons) > 2:
            errors.append("Maximum 2 URL buttons")
        if len(phone_buttons) > 1:
            errors.append("Maximum 1 phone number button")
        for b in buttons:
            if len(b.get("text", "")) > 25:
                errors.append(f"Button '{b.get('text', '')[:20]}...' exceeds 25 characters")

        if not data.get("category"):
            errors.append("WhatsApp category is required (marketing, utility, authentication)")
        if not data.get("language"):
            errors.append("Language is required for WhatsApp templates")

        if body and not body[0].isalpha():
            warnings.append("Body should start with text, not a variable")

    elif channel == "email":
        if not data.get("subject", "").strip():
            errors.append("Email subject is required")
        body_html = data.get("bodyHtml", "")
        if not body_html.strip():
            errors.append("Email body is required")
        if len(body_html) > 100_000:
            errors.append("Email body exceeds 100,000 characters")

    elif channel == "instagram":
        body_html = data.get("bodyHtml", "")
        if not body_html.strip():
            errors.append("Message content is required")
        if len(body_html) > 1000:
            errors.append("Instagram message exceeds 1000 characters")

    return TemplateValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
    )
