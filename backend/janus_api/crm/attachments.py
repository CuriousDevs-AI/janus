"""Documents on leads, deals and contacts: uploaded files, and links to documents kept elsewhere.

Both are crm_attachments rows and follow their record's access (record_access.ensure_visible in
the router): a rep sees and adds documents on her own records only.
"""

import os
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.crm import schemas
from janus_api.crm.models import CrmAttachment

UPLOAD_DIR = os.environ.get("JANUS_UPLOAD_DIR", "/tmp/janus-uploads")


def _out(a: CrmAttachment, uploader: str | None = None) -> schemas.AttachmentOut:
    return schemas.AttachmentOut(
        id=str(a.id),
        entityType=a.entity_type,
        entityId=str(a.entity_id),
        filename=a.filename,
        contentType=a.content_type,
        sizeBytes=a.size_bytes,
        uploadedBy=str(a.uploaded_by),
        createdAt=a.created_at,
        kind=a.kind or "file",
        url=a.url,
        note=a.note or "",
        category=a.category,
        uploadedByName=uploader,
    )


async def list_attachments(
    db: AsyncSession,
    tenant_id: int,
    entity_type: str,
    entity_id: int,
) -> list[schemas.AttachmentOut]:
    # A customer's documents are filed as "contact" (and, from older screens, "customer").
    types = ["contact", "customer"] if entity_type in ("contact", "customer") else [entity_type]
    rows = (
        await db.execute(
            select(CrmAttachment, User.name)
            .outerjoin(User, User.id == CrmAttachment.uploaded_by)
            .where(
                CrmAttachment.tenant_id == tenant_id,
                CrmAttachment.entity_type.in_(types),
                CrmAttachment.entity_id == entity_id,
            )
            .order_by(CrmAttachment.created_at.desc(), CrmAttachment.id.desc())
        )
    ).all()
    return [_out(a, name) for a, name in rows]


async def create_link(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    entity_type: str,
    entity_id: int,
    data: schemas.AttachmentLinkIn,
) -> schemas.AttachmentOut:
    """Files a link on a record; the same link twice on one record is refused."""
    if entity_type == "customer":
        entity_type = "contact"
    duplicate = await db.scalar(
        select(CrmAttachment.id).where(
            CrmAttachment.tenant_id == tenant_id,
            CrmAttachment.entity_type == entity_type,
            CrmAttachment.entity_id == entity_id,
            CrmAttachment.kind == "link",
            CrmAttachment.url == data.url,
        )
    )
    if duplicate:
        raise ApiError("duplicate_link", "This link is already on the record.", 409)
    a = CrmAttachment(
        tenant_id=tenant_id,
        entity_type=entity_type,
        entity_id=entity_id,
        filename=data.title,
        content_type="text/uri-list",
        size_bytes=0,
        storage_key="",
        uploaded_by=user_id,
        kind="link",
        url=data.url,
        note=data.note,
        category=(data.category or "").strip() or None,
    )
    db.add(a)
    await db.flush()
    await db.refresh(a)
    record(
        db,
        "crm.attachment.linked",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"entity_type": entity_type, "entity_id": str(entity_id), "title": data.title},
    )
    author = await db.get(User, user_id)
    return _out(a, author.name if author else None)


async def create_attachment(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    entity_type: str,
    entity_id: int,
    filename: str,
    content_type: str,
    content: bytes,
) -> schemas.AttachmentOut:
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    storage_key = f"{tenant_id}/{entity_type}/{entity_id}/{uuid.uuid4().hex}/{filename}"
    full_path = os.path.join(UPLOAD_DIR, storage_key)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "wb") as f:
        f.write(content)

    a = CrmAttachment(
        tenant_id=tenant_id,
        entity_type=entity_type,
        entity_id=entity_id,
        filename=filename,
        content_type=content_type,
        size_bytes=len(content),
        storage_key=storage_key,
        uploaded_by=user_id,
        kind="file",
    )
    db.add(a)
    await db.flush()
    await db.refresh(a)
    record(
        db,
        "crm.attachment.uploaded",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "filename": filename,
        },
    )
    return _out(a)


async def get_attachment(
    db: AsyncSession,
    tenant_id: int,
    attachment_id: int,
) -> CrmAttachment:
    a = await db.scalar(
        select(CrmAttachment).where(
            CrmAttachment.tenant_id == tenant_id,
            CrmAttachment.id == attachment_id,
        )
    )
    if not a:
        raise ApiError("attachment_not_found", "Attachment not found", 404)
    return a


async def delete_attachment(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    attachment_id: int,
) -> None:
    a = await get_attachment(db, tenant_id, attachment_id)
    if a.kind != "link" and a.storage_key:
        full_path = os.path.join(UPLOAD_DIR, a.storage_key)
        if os.path.exists(full_path):
            os.remove(full_path)
    await db.delete(a)
    await db.flush()
    record(
        db,
        "crm.attachment.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"attachment_id": str(attachment_id), "filename": a.filename},
    )
