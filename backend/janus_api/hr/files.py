"""Files people upload in HR (a claim's receipt, a document, a tax proof), kept on the server so
whoever may see the record can open them, from any device.

HR files anything. Anyone else files only for themselves: a receipt or a proof while their claim or
declaration is still theirs to change, and a document of their own. The person, HR and, for a claim
or an ordinary document, their manager and its approvers may open a file; pay, tax, bank and
disciplinary documents and tax proofs are only the person's and HR's.
"""

import re
import secrets
from typing import Literal, get_args

from sqlalchemy import select

from janus_api.auth.service import Actor
from janus_api.core import blobstore
from janus_api.core.deps import Db
from janus_api.core.errors import ApiError
from janus_api.hr import service
from janus_api.hr.models import HrFile, HrRecord
from janus_api.hr.rules import RULES

FileKind = Literal["expense", "document", "tax_declaration"]
MAX_BYTES = 5 * 1024 * 1024
# What the first bytes of each kind of file say it is: the name and type a browser sends do not.
TYPES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF8", "image/gif"),
)
PROTECTED = re.compile(
    r"salary|compensation|\btax|\bbank|\b(pan|uan|esi)\b|payroll|settlement|disciplinary|warning",
    re.I,
)
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _type(data: bytes, name: str) -> str:
    for start, mime in TYPES:
        if data.startswith(start):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
        return "image/heic"
    if data.startswith(b"PK\x03\x04") and name.lower().endswith(".docx"):
        return WORD
    if name.lower().endswith((".txt", ".md")) and b"\x00" not in data:
        return "text/plain"
    raise ApiError(
        "hr_file_type", "Choose a photo (JPG, PNG, WebP, HEIC), a PDF, or a Word or text file.", 422
    )


async def _record(db: Db, tenant_id: int, kind: str, key: str) -> HrRecord | None:
    row: HrRecord | None = await db.scalar(
        select(HrRecord).where(
            HrRecord.tenant_id == tenant_id, HrRecord.kind == kind, HrRecord.key == key
        )
    )
    return row


async def add(
    db: Db, actor: Actor, kind: FileKind, key: str, subject: str, name: str, data: bytes
) -> HrFile:
    """Keeps a file for a record, which may be saved just after it."""
    assert kind in get_args(FileKind)
    tenant_id = actor.session.tenant_id
    if not data:
        raise ApiError("hr_file_empty", "This file is empty.", 422)
    if len(data) > MAX_BYTES:
        raise ApiError("hr_file_large", "Choose a file up to 5 MB.", 413)
    mime = _type(data, name)
    record = await _record(db, tenant_id, kind, key)
    if record is not None:
        subject = record.subject
    if not service.manages(actor):
        if subject != await service.my_key(db, actor):
            raise ApiError("hr_forbidden", "You can only add files of your own.", 403)
        open_while = RULES[kind].asker_while
        if (
            record is not None
            and kind != "document"
            and open_while is not None
            and record.data.get("status") not in open_while
        ):
            raise ApiError("hr_forbidden", "This has been decided; ask HR to change it.", 409)
    elif subject != service.COMPANY and (await _record(db, tenant_id, "employee", subject) is None):
        raise ApiError("hr_subject", "Choose the employee this file is about.", 422)
    file_key = secrets.token_hex(16)
    storage_key = f"hr/{tenant_id}/{file_key}"
    await blobstore.put(storage_key, data)
    row = HrFile(
        tenant_id=tenant_id,
        file_key=file_key,
        kind=kind,
        record_key=key,
        subject=subject,
        name=re.sub(r"[\x00-\x1f/\\]", "_", name).strip()[-255:] or "file",
        mime=mime,
        size_bytes=len(data),
        storage_key=storage_key,
        uploaded_by=actor.user.id,
    )
    db.add(row)
    await db.flush()
    return row


async def open_file(db: Db, actor: Actor, file_key: str) -> tuple[HrFile, bytes]:
    tenant_id = actor.session.tenant_id
    row = await db.scalar(
        select(HrFile).where(HrFile.tenant_id == tenant_id, HrFile.file_key == file_key)
    )
    if row is None or not await _may_open(db, actor, row):
        raise ApiError("not_found", "This file is not here, or is not yours to open.", 404)
    try:
        return row, await blobstore.get(row.storage_key)
    except FileNotFoundError:
        raise ApiError("not_found", "This file is no longer stored.", 404) from None


async def _may_open(db: Db, actor: Actor, row: HrFile) -> bool:
    if service.manages(actor):
        return True
    if row.subject == service.COMPANY:
        return True  # A company policy is for everyone.
    me = await service.my_key(db, actor)
    if me is None:
        return False
    record = await _record(db, actor.session.tenant_id, row.kind, row.record_key)
    if row.subject == me:
        # Their own, unless HR keeps the document to itself.
        return (
            record is None
            or row.kind != "document"
            or (record.data.get("visibility") in ("employee", "employee_manager"))
        )
    if record is None or record.subject != row.subject or row.kind == "tax_declaration":
        return False
    if row.kind == "document" and (
        PROTECTED.search(str(record.data.get("category") or ""))
        or record.data.get("visibility", "employee_manager") != "employee_manager"
    ):
        return False
    return me in record.approvers or row.subject in await service.team_keys(db, actor, me)


async def delete_for(db: Db, tenant_id: int, kind: str, key: str) -> None:
    """The files of a record being deleted go with it."""
    from janus_api.crm import overview as crm

    if kind not in get_args(FileKind):
        return
    rows = (
        await db.scalars(
            select(HrFile).where(
                HrFile.tenant_id == tenant_id, HrFile.kind == kind, HrFile.record_key == key
            )
        )
    ).all()
    for row in rows:
        await db.delete(row)
    crm.remove_files_after_commit(db, tenant_id, [row.storage_key for row in rows])
