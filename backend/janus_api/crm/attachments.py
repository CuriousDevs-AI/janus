"""Documents on leads, deals and contacts: uploaded files, and links to documents kept elsewhere.

Both are crm_attachments rows and follow their record's access (record_access.ensure_visible in
the router): a rep sees and adds documents on her own records only.
"""

import json
import logging
import os
import uuid
from collections import defaultdict

from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.crm import schemas
from janus_api.crm.models import CrmAttachment, StoredFileRemoval

UPLOAD_DIR = os.environ.get("JANUS_UPLOAD_DIR", "/tmp/janus-uploads")
_GONE = "janus.attachment_files_gone"
# Files whose removal the worker retries per pass (claim_file_removals, migration 0569).
REMOVALS_BATCH = 100
log = logging.getLogger("janus")


def remove_files_after_commit(db: AsyncSession, tenant_id: int, storage_keys: list[str]) -> None:
    """Stored files go once the delete of their rows is committed: a delete that is rolled back
    keeps its files, and a committed one leaves none behind. Each key is queued with the
    savepoint (or transaction) it was deleted in, so rolling a savepoint back keeps only the
    files deleted inside it, and a savepoint's release removes nothing yet. A removal row is
    written with the delete, so a file storage refuses to remove is retried by the worker."""
    keys = [key for key in storage_keys if key]
    session = db.sync_session
    within = session.get_nested_transaction() or session.get_transaction()
    queued = session.info.setdefault(_GONE, [])
    queued.extend((within, key) for key in keys)
    retry_removals(db, tenant_id, keys)


def retry_removals(db: AsyncSession, tenant_id: int, storage_keys: list[str]) -> None:
    """The worker removes these files until they are gone (removals_once), unless this
    transaction is rolled back."""
    db.add_all(StoredFileRemoval(tenant_id=tenant_id, storage_key=key) for key in storage_keys)


def not_removed(key: str, error: OSError) -> None:
    """Logs a file storage refused to remove, by its folder rather than its name."""
    log.warning(
        json.dumps(
            {
                "event": "stored_file_not_removed",
                "folder": os.path.dirname(key),
                "exception_type": type(error).__name__,
            }
        )
    )


def remove_stored(key: str) -> bool:
    """Removes a stored file now; True when it is gone (a file already missing is). Any other
    failure is logged and the file stays, for a retry."""
    try:
        os.remove(os.path.join(UPLOAD_DIR, key))
    except FileNotFoundError:
        pass
    except OSError as error:
        not_removed(key, error)
        return False
    return True


def _inside(transaction: SessionTransaction | None, boundary: SessionTransaction) -> bool:
    while transaction is not None:
        if transaction is boundary:
            return True
        transaction = transaction.parent
    return False


def _remove_files(session: Session) -> None:
    if session.in_nested_transaction():
        return  # A savepoint released: its files go with the outermost commit.
    for _, key in session.info.pop(_GONE, []):
        remove_stored(key)  # One storage refused stays queued for the worker (removals_once).


def _keep_files(session: Session, rolled_back: SessionTransaction) -> None:
    queued = session.info.get(_GONE)
    if queued:
        session.info[_GONE] = [(t, key) for t, key in queued if not _inside(t, rolled_back)]


def _forget_files(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        session.info.pop(_GONE, None)  # Ended without a commit: its deletes never happened.


event.listen(Session, "after_commit", _remove_files)
event.listen(Session, "after_soft_rollback", _keep_files)
event.listen(Session, "after_transaction_end", _forget_files)


async def removals_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """The worker's pass over stored files still to remove: each due one is tried again (its next
    try moved ten minutes on as it is claimed), and its row goes once the file is gone. Returns
    True when there were due ones."""
    async with factory() as db, db.begin():
        due = (
            await db.execute(
                text("SELECT * FROM public.claim_file_removals(:batch)"),
                {"batch": REMOVALS_BATCH},
            )
        ).all()
    gone: dict[int, list[int]] = defaultdict(list)
    for row in due:
        if remove_stored(str(row.storage_key)):
            gone[int(row.tenant_id)].append(int(row.id))
    for tenant_id, ids in gone.items():
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            await db.execute(
                delete(StoredFileRemoval).where(
                    StoredFileRemoval.tenant_id == tenant_id, StoredFileRemoval.id.in_(ids)
                )
            )
    return bool(due)


async def delete_on_records(
    db: AsyncSession, tenant_id: int, entity_type: str, entity_ids: list[int]
) -> None:
    """The documents filed on records being deleted (leads, or a customer), with their files."""
    types = ["contact", "customer"] if entity_type in ("contact", "customer") else [entity_type]
    gone = await db.execute(
        delete(CrmAttachment)
        .where(
            CrmAttachment.tenant_id == tenant_id,
            CrmAttachment.entity_type.in_(types),
            CrmAttachment.entity_id.in_(entity_ids),
        )
        .returning(CrmAttachment.kind, CrmAttachment.storage_key)
        .execution_options(synchronize_session=False)
    )
    remove_files_after_commit(db, tenant_id, [key for kind, key in gone.all() if kind != "link"])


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
    if a.kind != "link":
        remove_files_after_commit(db, tenant_id, [a.storage_key])
    await db.delete(a)
    await db.flush()
    record(
        db,
        "crm.attachment.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"attachment_id": str(attachment_id), "filename": a.filename},
    )
