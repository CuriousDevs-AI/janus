"""Builds a company's backup: one ZIP of JSON (a file per table) and the company's stored files.

    manifest.json            what is in it: format and version, the company, row counts per
                             table, what was left out and why
    tables/<table>.jsonl     first line the column names, then one JSON list per row
    reference/members.json   [membership id, user id] pairs, so a restore can match people
    reference/roles.json     the company's own roles (name and permissions)
    files/<n>                each stored file once (attachments, chat media, quote PDFs and
                             signed copies, signatures, call recordings)

Secrets (plan.SECRET) are never written. The ZIP is encrypted afterwards (crypto.py) before it is
stored; a sandbox copy uses it straight from a temporary file and never stores it.
"""

import asyncio
import base64
import json
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, BinaryIO

from sqlalchemy import Table, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.backup import plan
from janus_api.core import blobstore
from janus_api.core.security import now
from janus_api.org.models import Membership, Role, Tenant

CHUNK_ROWS = 2000
# Company profile fields carried in the manifest (a restored or sandbox company starts with them).
PROFILE = (
    "display_name",
    "legal_name",
    "logo_url",
    "website",
    "timezone",
    "industry",
    "company_size",
    "business_model",
    "country",
    "address",
    "default_language",
    "date_format",
    "currency",
    "fiscal_year_start",
    "contact_email",
    "contact_phone",
    "business_hours",
    "default_channel",
    "require_two_step",
)
README = """Janus company backup
====================

Made {when} for {company}. Open it only in Janus (Business -> Backups & sandbox -> Restore).

manifest.json lists every table in it with its row count, and what was left out on purpose.
tables/ holds one file per table: the first line is the column names, then one row per line.
files/ holds the stored files (attachments, chat media, quote PDFs, signatures, signed quotes and
call recordings), each once.

Not included: passwords, sign-in and API keys, channel and plugin tokens, bank account numbers,
members and invitations, logs, each person's own AI chats and views, and Team Chat.
"""

# (tables done, tables in all, rows so far)
Progress = Callable[[int, int, int], Awaitable[None]]


async def _ignore(done: int, total: int, rows: int) -> None:
    return None


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes | memoryview):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, set | frozenset):
        return list(value)
    return str(value)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default, separators=(",", ":"))


async def readable(db: AsyncSession, names: list[str], privilege: str) -> set[str]:
    """Which of these tables the current database role may use this way."""
    if not names:
        return set()
    rows = await db.execute(
        text(
            "SELECT name FROM unnest(CAST(:names AS text[])) AS name "
            "WHERE to_regclass('public.' || name) IS NOT NULL "
            "AND has_table_privilege(current_user, 'public.' || name, :privilege)"
        ),
        {"names": names, "privilege": privilege},
    )
    return {row.name for row in rows}


async def _sample_ids(db: AsyncSession, tables: list[Table], tenant_id: int) -> dict[str, set[int]]:
    """For a sample: the newest rows of each sampled table plus every row they point at."""
    chosen: dict[str, set[int]] = {}
    wanted: dict[str, set[int]] = {name: set() for name in plan.SAMPLE}
    for table in reversed(tables):
        if table.name not in plan.SAMPLE or "id" not in table.columns:
            continue
        limit = plan.SAMPLE[table.name]
        ids = set(wanted[table.name])
        if limit:
            ids |= set(
                await db.scalars(
                    select(table.c.id)
                    .where(table.c.tenant_id == tenant_id)
                    .order_by(table.c.id.desc())
                    .limit(limit)
                )
            )
        chosen[table.name] = ids
        pointing = {
            column: reference.table
            for column, reference in plan.references(table).items()
            if reference.kind == "table" and reference.table in wanted
        }
        if pointing and ids:
            rows = await db.execute(
                select(*[table.c[column] for column in pointing]).where(
                    table.c.tenant_id == tenant_id, table.c.id.in_(ids)
                )
            )
            for row in rows:
                for column, target in pointing.items():
                    value = row._mapping[column]
                    if isinstance(value, int):
                        wanted[target].add(value)
    return chosen


def _sample_filter(table: Table, chosen: dict[str, set[int]]) -> list[Any]:
    conditions: list[Any] = []
    if table.name in chosen:
        conditions.append(table.c.id.in_(chosen[table.name] or {0}))
    for column, reference in plan.references(table).items():
        if reference.kind == "table" and reference.table in chosen:
            ids = chosen[reference.table] or {0}
            conditions.append(or_(table.c[column].is_(None), table.c[column].in_(ids)))
    return conditions


async def build(
    db: AsyncSession,
    tenant_id: int,
    user_id: int | None,
    target: BinaryIO,
    progress: Progress = _ignore,
    *,
    sample: bool = False,
) -> dict[str, Any]:
    """Writes the company's ZIP into `target` and returns its manifest. Run it in one read-only
    REPEATABLE READ transaction under the company's context, so every table shows one moment."""
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise LookupError("company not found")
    every = plan.tables()
    allowed = await readable(db, [table.name for table in every], "SELECT")
    tables = [table for table in every if table.name in allowed]
    chosen = await _sample_ids(db, tables, tenant_id) if sample else {}
    counts: dict[str, int] = {}
    file_keys: list[str] = []
    rows_total = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        total = len(tables) + 2
        for done, table in enumerate(tables):
            columns = [column for column in table.columns]
            secret = {column.name for column in columns if plan.SECRET.search(column.name)}
            file_columns = plan.FILE_COLUMNS.get(table.name, ())
            query = select(*columns).where(table.c.tenant_id == tenant_id)
            conditions = _sample_filter(table, chosen) if sample else []
            if conditions:
                query = query.where(*conditions)
            if "id" in table.columns:
                query = query.order_by(table.c.id)
            count = 0
            entry = archive.open(f"tables/{table.name}.jsonl", "w", force_zip64=True)
            try:
                header = [column.name for column in columns]
                await asyncio.to_thread(entry.write, (dumps(header) + "\n").encode())
                result = await db.stream(query.execution_options(yield_per=CHUNK_ROWS))
                async for part in result.partitions(CHUNK_ROWS):
                    lines = []
                    for row in part:
                        values = [None if name in secret else row._mapping[name] for name in header]
                        for file_column in file_columns:
                            key = row._mapping[file_column]
                            if key:
                                file_keys.append(str(key))
                        lines.append(dumps(values))
                    await asyncio.to_thread(entry.write, ("\n".join(lines) + "\n").encode())
                    count += len(part)
                    rows_total += len(part)
                    await progress(done, total, rows_total)
            finally:
                await asyncio.to_thread(entry.close)
            counts[table.name] = count

        members = await db.execute(
            select(Membership.id, Membership.user_id).where(Membership.tenant_id == tenant_id)
        )
        await asyncio.to_thread(
            archive.writestr,
            "reference/members.json",
            dumps([[row.id, row.user_id] for row in members]),
        )
        roles = await db.execute(
            select(Role.id, Role.name, Role.permissions).where(Role.tenant_id == tenant_id)
        )
        await asyncio.to_thread(
            archive.writestr,
            "reference/roles.json",
            dumps(
                [{"id": r.id, "name": r.name, "permissions": list(r.permissions)} for r in roles]
            ),
        )
        await progress(len(tables), total, rows_total)

        stored: dict[str, str] = {}
        missing = 0
        for number, key in enumerate(dict.fromkeys(file_keys), start=1):
            name = f"files/{number}"
            try:
                entry = archive.open(name, "w", force_zip64=True)
                try:
                    async for piece in blobstore.chunks(key):
                        await asyncio.to_thread(entry.write, piece)
                finally:
                    await asyncio.to_thread(entry.close)
                stored[key] = name
            except (FileNotFoundError, ValueError):
                missing += 1
        stamp = now()
        manifest: dict[str, Any] = {
            "format": plan.FORMAT,
            "version": plan.VERSION,
            "company": {
                "id": tenant_id,
                "name": tenant.name,
                "profile": {field: getattr(tenant, field) for field in PROFILE},
            },
            "created_at": stamp.isoformat(),
            "created_by": user_id,
            "sample": sample,
            "tables": counts,
            "rows": rows_total,
            "files": len(stored),
            "missing_files": missing,
            "not_readable": sorted(table.name for table in every if table.name not in allowed),
            "left_out": plan.left_out(),
        }
        await asyncio.to_thread(archive.writestr, "files.json", dumps(stored))
        await asyncio.to_thread(
            archive.writestr, "manifest.json", json.dumps(manifest, default=_json_default)
        )
        await asyncio.to_thread(
            archive.writestr,
            "README.txt",
            README.format(when=stamp.strftime("%d %b %Y, %H:%M UTC"), company=tenant.name),
        )
        await progress(total, total, rows_total)
    return manifest
