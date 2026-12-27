"""Puts a backup's records into a company: a new one, a sandbox, or (when the Owner confirms) the
company itself, replacing its records.

Run under the target company's context, in one transaction: if anything fails nothing changes.

1. Check the archive is a Janus company backup of a version this code reads.
2. Clear the company's records in every table the backup covers (children first). Rows elsewhere
   that point at them are cleared too: a link is emptied where it may be, else the row (a log
   line) is removed. Lead-source connections are kept and matched instead.
3. Copy the company's own roles (matched by name) and match people by their account.
4. Insert each table, parents first. Every id is new, so each link is translated from the old id
   to the new one; a link to something not restored is emptied, or the row is left out when it
   cannot be empty (counted in the result). Links that loop back are filled in at the end.
5. Store each file again under the new company, once however many columns hold its key.
6. Translate ids kept inside JSON (plan.JSON_REFS: a workflow's template and CRM workspace, a page
   layout's custom fields, a scoring rule's field) and custom records' lookups. An id that points
   at nothing restored is removed and counted, never left pointing at another company's record.
"""

import asyncio
import base64
import json
import secrets
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Table, delete, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.backup import archive, plan
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.org.models import Membership, Role

BATCH = 500
# Kept through a restore and matched by their public key, then name (WhatsApp numbers and other
# connections point at them, and those are not in a backup).
KEEP = {"source_connections"}

Progress = Callable[[int, int, int], Awaitable[None]]


async def _ignore(done: int, total: int, rows: int) -> None:
    return None


@dataclass
class Outcome:
    tables: dict[str, dict[str, int]] = field(default_factory=dict)
    skipped_tables: list[str] = field(default_factory=list)
    files: int = 0
    new_file_keys: list[str] = field(default_factory=list)
    old_file_keys: list[str] = field(default_factory=list)
    # Ids inside JSON (a workflow's template, a layout's custom field) that pointed at something not
    # restored and were removed, by "table.column".
    links_cleared: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        restored = sum(item["restored"] for item in self.tables.values())
        left = sum(item["left_out"] for item in self.tables.values())
        return {
            "rows_restored": restored,
            "rows_left_out": left,
            "files": self.files,
            "links_cleared": sum(self.links_cleared.values()),
            "links_cleared_in": self.links_cleared,
            "tables": self.tables,
            "skipped_tables": self.skipped_tables,
        }


def read_manifest(source: zipfile.ZipFile) -> dict[str, Any]:
    try:
        manifest = json.loads(source.read("manifest.json"))
    except (KeyError, ValueError) as error:
        raise ApiError("backup_invalid", "This is not a Janus company backup.", 422) from error
    if not isinstance(manifest, dict) or manifest.get("format") != plan.FORMAT:
        raise ApiError("backup_invalid", "This is not a Janus company backup.", 422)
    version = manifest.get("version")
    if not isinstance(version, int) or version < 1 or version > plan.VERSION:
        raise ApiError(
            "backup_version",
            f"This backup was made by a newer Janus (format {version}); "
            "it cannot be restored here.",
            422,
        )
    return manifest


def _decoder(column: sa.Column[Any]) -> Callable[[Any], Any]:
    kind = column.type
    if isinstance(kind, sa.DateTime):
        return datetime.fromisoformat
    if isinstance(kind, sa.Date):
        return date.fromisoformat
    if isinstance(kind, sa.Time):
        return time.fromisoformat
    if isinstance(kind, sa.Interval):
        return lambda value: timedelta(seconds=float(value))
    if isinstance(kind, sa.LargeBinary):
        return base64.b64decode
    if isinstance(kind, sa.Numeric) and not isinstance(kind, sa.Float):
        return lambda value: Decimal(str(value))
    if isinstance(kind, sa.Uuid):
        return lambda value: uuid.UUID(str(value)) if getattr(kind, "as_uuid", True) else value
    return lambda value: value


def _filler(column: sa.Column[Any]) -> Any:
    """A value for a column that must have one but whose secret was left out: random, unknown."""
    length = getattr(column.type, "length", None) or 64
    return secrets.token_hex(32)[:length]


def _lines(source: zipfile.ZipFile, name: str) -> tuple[list[str], list[list[Any]]]:
    with source.open(name) as handle:
        header = json.loads(handle.readline())
        rows = [json.loads(line) for line in handle if line.strip()]
    return header, rows


class Restorer:
    def __init__(
        self,
        db: AsyncSession,
        source: zipfile.ZipFile | None,
        tenant_id: int,
        *,
        sample: bool,
        progress: Progress,
        outcome: Outcome | None = None,
    ) -> None:
        self.db, self.source, self.tenant_id = db, source, tenant_id
        self.sample, self.progress = sample, progress
        self.ids: dict[str, dict[int, int]] = {}
        self.roles: dict[int, int] = {}
        self.members: dict[int, int] = {}
        self.files: dict[str, str] = {}
        self.stored: dict[str, str | None] = {}  # old file key -> new key, each file stored once
        self.outcome = outcome if outcome is not None else Outcome()
        self.deferred: list[tuple[Table, int, str, str, int]] = []
        self.rows = 0

    def _zip(self) -> zipfile.ZipFile:
        if self.source is None:
            raise RuntimeError("No archive to restore from")
        return self.source

    # --- clearing ---------------------------------------------------------------------------

    async def _dependents(self, table: str) -> list[Any]:
        rows = await self.db.execute(
            text(
                """SELECT c.conrelid::regclass::text AS child,
                          array_agg(a.attname ORDER BY k.ord) AS columns,
                          array_agg(r.attname ORDER BY k.ord) AS refs,
                          bool_or(a.attnotnull AND a.attname <> 'tenant_id') AS required
                     FROM pg_constraint c
                     CROSS JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY
                          AS k(col, ref, ord)
                     JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.col
                     JOIN pg_attribute r ON r.attrelid = c.confrelid AND r.attnum = k.ref
                    WHERE c.contype = 'f' AND c.confrelid = to_regclass(:table)
                      AND c.confdeltype IN ('a', 'r') AND c.conparentid = 0
                    GROUP BY c.oid, c.conrelid"""
            ),
            {"table": f"public.{table}"},
        )
        return list(rows)

    async def _clear_links(self, table: str, wiped: set[str], seen: set[str]) -> None:
        """Rows outside the restore that point at this table's rows for this company."""
        for dep in await self._dependents(table):
            child = str(dep.child).removeprefix("public.")
            if child in wiped or child == table:
                continue
            linked = [c for c in dep.columns if c != "tenant_id"]
            refs = [r for c, r in zip(dep.columns, dep.refs, strict=True) if c != "tenant_id"]
            if not linked:
                continue
            target_cols = ", ".join(f'"{r}"' for r in refs)
            child_cols = ", ".join(f'"{c}"' for c in linked)
            match = (
                f'({child_cols}) IN (SELECT {target_cols} FROM public."{table}" '
                "WHERE tenant_id = :tenant)"
            )
            nullable = not dep.required
            if nullable:
                assignments = ", ".join(f'"{c}" = NULL' for c in linked)
                await self.db.execute(
                    text(f'UPDATE public."{child}" SET {assignments} WHERE {match}'),
                    {"tenant": self.tenant_id},
                )
            else:
                if child not in seen:
                    seen.add(child)
                    await self._clear_links(child, wiped, seen)
                await self.db.execute(
                    text(f'DELETE FROM public."{child}" WHERE {match}'), {"tenant": self.tenant_id}
                )

    async def clear(self, tables: list[Table]) -> None:
        await self.db.execute(text("SELECT set_config('janus.purge', 'on', true)"))
        wiped = {table.name for table in tables if table.name not in KEEP}
        known = set(self.outcome.old_file_keys)
        for table in reversed(tables):
            if table.name not in wiped:
                continue
            for column in plan.FILE_COLUMNS.get(table.name, ()):
                keys = await self.db.scalars(
                    select(table.c[column]).where(table.c.tenant_id == self.tenant_id)
                )
                for key in keys:
                    if key and str(key) not in known:
                        known.add(str(key))
                        self.outcome.old_file_keys.append(str(key))
            await self._clear_links(table.name, wiped, set())
            await self.db.execute(delete(table).where(table.c.tenant_id == self.tenant_id))

    # --- people and roles --------------------------------------------------------------------

    async def match_people(self) -> None:
        try:
            pairs = json.loads(self._zip().read("reference/members.json"))
            roles = json.loads(self._zip().read("reference/roles.json"))
        except KeyError:
            pairs, roles = [], []
        member_rows = (
            await self.db.execute(
                select(Membership.user_id, Membership.id).where(
                    Membership.tenant_id == self.tenant_id
                )
            )
        ).all()
        here = {int(row[0]): int(row[1]) for row in member_rows}
        self.members = {int(old): here[user] for old, user in pairs if user in here}
        role_rows = (
            await self.db.execute(
                select(Role.name, Role.id).where(Role.tenant_id == self.tenant_id)
            )
        ).all()
        existing = {str(row[0]): int(row[1]) for row in role_rows}
        for role in roles:
            name = str(role["name"])
            if name not in existing:
                existing[name] = int(
                    await self.db.scalar(
                        insert(Role)
                        .values(
                            tenant_id=self.tenant_id,
                            name=name,
                            permissions=[str(p) for p in role.get("permissions", [])],
                        )
                        .returning(Role.id)
                    )
                    or 0
                )
            self.roles[int(role["id"])] = existing[name]

    # --- inserting ---------------------------------------------------------------------------

    def _expected(self, table: str) -> bool:
        """Was this table in the archive (so a missing id means the row was left out)?"""
        return table in self.ids

    def _resolve(
        self, table: Table, reference: plan.Reference, old: Any, pending: set[str]
    ) -> tuple[str, Any]:
        """('ok', value), ('defer', None) or ('missing', None)."""
        if old is None:
            return "ok", None
        if reference.kind == "tenant":
            return "ok", self.tenant_id
        if reference.kind == "membership":
            new = self.members.get(int(old))
            return ("ok", new) if new is not None else ("missing", None)
        if reference.kind == "role":
            return "ok", self.roles.get(int(old), old)
        if old == 0:
            return "ok", 0  # a column without a foreign key where 0 means none
        mapped = self.ids.get(reference.table, {}).get(int(old))
        if mapped is not None:
            return "ok", mapped
        if reference.table == table.name or reference.table in pending:
            return "defer", None
        return "missing", None

    async def _store_file(self, key: str) -> str | None:
        """Stores the archive's copy of a file once, however many columns hold its key."""
        if key in self.stored:
            return self.stored[key]
        self.stored[key] = new_key = await self._store_new(key)
        return new_key

    async def _store_new(self, key: str) -> str | None:
        name = self.files.get(key)
        if name is None:
            return None
        data = await asyncio.to_thread(self._zip().read, name)
        filename = PurePosixPath(key).name or "file"
        new_key = f"restored/{self.tenant_id}/{uuid.uuid4().hex}/{filename}"
        await blobstore.put(new_key, data)
        self.outcome.new_file_keys.append(new_key)
        self.outcome.files += 1
        return new_key

    async def _keep_existing(self, table: Table, header: list[str], rows: list[list[Any]]) -> None:
        """Lead-source connections: matched to the company's own by public key, then by name;
        the rest come back switched off, with a new key and no secret."""
        existing = list(
            (
                await self.db.execute(
                    select(table.c.id, table.c.public_key, table.c.name, table.c.kind).where(
                        table.c.tenant_id == self.tenant_id
                    )
                )
            ).all()
        )
        by_key = {row.public_key: row.id for row in existing}
        by_name = {(row.name, row.kind): row.id for row in existing}
        mapping = self.ids.setdefault(table.name, {})
        rest = []
        for values in rows:
            item = dict(zip(header, values, strict=False))
            found = by_key.get(item.get("public_key")) or by_name.get(
                (item.get("name"), item.get("kind"))
            )
            if found is not None:
                mapping[int(item["id"])] = int(found)
            else:
                item["status"] = "disconnected"
                item["public_key"] = secrets.token_hex(16)
                rest.append([item.get(name) for name in header])
        stats = self.outcome.tables[table.name]
        stats["restored"] += len(rows) - len(rest)
        await self._insert_rows(table, header, rest, set())

    async def _insert_rows(
        self, table: Table, header: list[str], rows: list[list[Any]], pending: set[str]
    ) -> None:
        stats = self.outcome.tables[table.name]
        references = plan.references(table)
        columns = {
            name: table.c[name]
            for name in header
            if name in table.columns and name != "id" and table.c[name].computed is None
        }
        decoders = {name: _decoder(column) for name, column in columns.items()}
        has_id = "id" in table.columns and "id" in header
        position = {name: index for index, name in enumerate(header)}
        file_columns = plan.FILE_COLUMNS.get(table.name, ())
        polymorphic = plan.POLYMORPHIC.get(table.name)
        mapping = self.ids.setdefault(table.name, {})
        for start in range(0, len(rows), BATCH):
            batch: list[dict[str, Any]] = []
            olds: list[int | None] = []
            later: list[list[tuple[str, str, int]]] = []
            for values in rows[start : start + BATCH]:
                row: dict[str, Any] = {}
                waits: list[tuple[str, str, int]] = []
                keep = True
                for name, column in columns.items():
                    raw = values[position[name]] if position[name] < len(values) else None
                    value = decoders[name](raw) if raw is not None else None
                    reference = references.get(name)
                    if reference is not None:
                        state, value = self._resolve(table, reference, value, pending)
                        if state == "defer" and raw is not None:
                            if not column.nullable:
                                keep = False
                                break
                            waits.append((name, reference.table, int(raw)))
                        elif state == "missing":
                            expected = reference.kind == "table" and self._expected(reference.table)
                            if (self.sample and expected) or not column.nullable:
                                keep = False
                                break
                            value = None
                    if plan.SECRET.search(name) and value is None and not column.nullable:
                        value = _filler(column)
                    if (table.name, name) in plan.NEW_SLUG and value:
                        length = getattr(column.type, "length", None) or 80
                        value = f"{str(value)[: length - 7]}-{secrets.token_hex(3)}"
                    row[name] = value
                if not keep:
                    stats["left_out"] += 1
                    continue
                if polymorphic:
                    kind_column, id_column, kinds = polymorphic
                    target = kinds.get(str(row.get(kind_column) or "").lower())
                    old_ref = row.get(id_column)
                    if target and old_ref is not None:
                        new_ref = self.ids.get(target, {}).get(int(old_ref))
                        if new_ref is None:
                            stats["left_out"] += 1
                            continue
                        row[id_column] = new_ref
                for file_column in file_columns:
                    if row.get(file_column):
                        stored = await self._store_file(str(row[file_column]))
                        empty = None if table.c[file_column].nullable else ""
                        row[file_column] = stored or empty
                batch.append(row)
                olds.append(int(values[position["id"]]) if has_id else None)
                later.append(waits)
            if not batch:
                continue
            if has_id:
                result = await self.db.execute(
                    insert(table).returning(table.c.id, sort_by_parameter_order=True), batch
                )
                new_ids = list(result.scalars())
                for old, new, waits in zip(olds, new_ids, later, strict=True):
                    if old is not None:
                        mapping[old] = int(new)
                    for name, target, old_ref in waits:
                        self.deferred.append((table, int(new), name, target, old_ref))
            else:
                await self.db.execute(insert(table), batch)
            stats["restored"] += len(batch)
            self.rows += len(batch)

    async def _json_nulls(self, table: Table) -> None:
        """A missing JSON value goes in as JSON null; put SQL NULL back where the column allows."""
        for column in table.columns:
            if isinstance(column.type, sa.JSON) and column.nullable:
                await self.db.execute(
                    update(table)
                    .where(
                        table.c.tenant_id == self.tenant_id,
                        sa.cast(column, sa.Text) == "null",
                    )
                    .values({column.name: None})
                )

    async def run(self, tables: list[Table]) -> Outcome:
        try:
            self.files = json.loads(self._zip().read("files.json"))
        except KeyError:
            self.files = {}
        present = set(self._zip().namelist())
        # Mark every table that is in the archive, so a link to a left-out row is told apart from
        # a link to a table that was never backed up.
        restoring = [t for t in tables if f"tables/{t.name}.jsonl" in present]
        for table in restoring:
            self.ids.setdefault(table.name, {})
            self.outcome.tables[table.name] = {"backed_up": 0, "restored": 0, "left_out": 0}
        pending = {table.name for table in restoring}
        total = len(restoring) + 1
        for done, table in enumerate(restoring):
            header, rows = await asyncio.to_thread(
                _lines, self._zip(), f"tables/{table.name}.jsonl"
            )
            self.outcome.tables[table.name]["backed_up"] = len(rows)
            pending.discard(table.name)
            if table.name in KEEP:
                await self._keep_existing(table, header, rows)
            else:
                await self._insert_rows(table, header, rows, pending)
            await self._json_nulls(table)
            await self.progress(done + 1, total, self.rows)
        for table, new_id, column, target, old_ref in self.deferred:
            mapped = self.ids.get(target, {}).get(old_ref)
            if mapped is not None:
                await self.db.execute(
                    update(table).where(table.c.id == new_id).values({column: mapped})
                )
        by_name = {table.name: table for table in restoring}
        await self._remap_json(by_name)
        await self._remap_lookups(by_name)
        await self.progress(total, total, self.rows)
        return self.outcome

    # --- ids inside JSON ---------------------------------------------------------------------

    def _translate(self, target: str, old: int) -> int | None:
        return self.ids.get(target, {}).get(old)

    def _cleared(self, table: str, column: str, count: int) -> None:
        if count:
            name = f"{table}.{column}"
            self.outcome.links_cleared[name] = self.outcome.links_cleared.get(name, 0) + count

    async def _restored_rows(self, table: Table, columns: list[str]) -> list[Any]:
        """The rows this restore inserted into the table (by their new ids)."""
        new_ids = sorted(self.ids.get(table.name, {}).values())
        found: list[Any] = []
        for start in range(0, len(new_ids), BATCH):
            chunk = new_ids[start : start + BATCH]
            rows = await self.db.execute(
                select(table.c.id, *[table.c[name] for name in columns]).where(
                    table.c.tenant_id == self.tenant_id, table.c.id.in_(chunk)
                )
            )
            found.extend(rows)
        return found

    async def _remap_json(self, tables: dict[str, Table]) -> None:
        """Ids kept inside JSON (plan.JSON_REFS): translated now every id is known; one that
        points at something not restored is removed and counted, never left pointing at another
        company's record."""
        for (name, column), refs in plan.JSON_REFS.items():
            table = tables.get(name)
            if table is None or column not in table.columns or "id" not in table.columns:
                continue
            for row in await self._restored_rows(table, [column]):
                value = row._mapping[column]
                if value is None:
                    continue
                new, removed = plan.remap_json(value, refs, self._translate)
                self._cleared(name, column, removed)
                if new != value:
                    await self.db.execute(
                        update(table).where(table.c.id == row.id).values({column: new})
                    )

    async def _remap_lookups(self, tables: dict[str, Table]) -> None:
        """A custom record's lookup fields keep the linked record's id in `values`."""
        records, objects = tables.get("crm_custom_records"), tables.get("crm_custom_objects")
        if records is None or objects is None:
            return
        lookups: dict[int, dict[str, str]] = {}
        for row in await self._restored_rows(objects, ["fields"]):
            fields = row.fields if isinstance(row.fields, list) else []
            lookups[int(row.id)] = {
                str(item.get("key")): (
                    "record"
                    if (item.get("lookup") or {}).get("target") == "object"
                    else str((item.get("lookup") or {}).get("target") or "lead")
                )
                for item in fields
                if isinstance(item, dict) and item.get("type") == "lookup"
            }
        for row in await self._restored_rows(records, ["object_id", "values"]):
            field_targets = lookups.get(int(row.object_id), {})
            values = row._mapping["values"]
            if not field_targets or not isinstance(values, dict):
                continue
            new = dict(values)
            removed = 0
            for key, kind in field_targets.items():
                raw = new.get(key)
                if raw is None or raw == "" or not str(raw).isdigit():
                    continue
                target = plan.LOOKUP_TABLES.get(kind)
                mapped = self._translate(target, int(str(raw))) if target else None
                if mapped is None:
                    del new[key]
                    removed += 1
                else:
                    new[key] = mapped if isinstance(raw, int) else str(mapped)
            self._cleared("crm_custom_records", "values", removed)
            if new != values:
                await self.db.execute(
                    update(records).where(records.c.id == row.id).values({"values": new})
                )


async def restore(
    db: AsyncSession,
    source: zipfile.ZipFile,
    tenant_id: int,
    *,
    sample: bool = False,
    progress: Progress = _ignore,
    outcome: Outcome | None = None,
) -> Outcome:
    """Replaces the company's records with the archive's. The caller holds the transaction;
    `outcome` (when given) collects the files stored so far, for clean-up if it fails."""
    read_manifest(source)
    tables, skipped = await _writable(db)
    worker = Restorer(db, source, tenant_id, sample=sample, progress=progress, outcome=outcome)
    worker.outcome.skipped_tables = skipped
    await worker.clear(tables)
    await worker.match_people()
    return await worker.run(tables)


async def _writable(db: AsyncSession) -> tuple[list[Table], list[str]]:
    every = plan.tables()
    names = [table.name for table in every]
    writable = (
        await archive.readable(db, names, "INSERT")
        & await archive.readable(db, names, "DELETE")
        & await archive.readable(db, names, "SELECT")
    )
    return [table for table in every if table.name in writable], sorted(set(names) - writable)


async def clear_company(db: AsyncSession, tenant_id: int, outcome: Outcome) -> Outcome:
    """Removes the company's records in every table a backup covers (a sandbox being deleted)."""
    tables, skipped = await _writable(db)
    worker = Restorer(db, None, tenant_id, sample=False, progress=_ignore, outcome=outcome)
    worker.outcome.skipped_tables = skipped
    await worker.clear(tables)
    return worker.outcome


async def remove_files(keys: list[str]) -> None:
    for key in keys:
        if key.startswith("restored/"):
            try:
                await blobstore.delete(key)
            except (OSError, ValueError):
                pass
