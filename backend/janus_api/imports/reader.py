"""Reading CSV and Excel files row by row, and keeping rows in small staged chunks.

Files are read once, in the worker, into chunks of CHUNK_ROWS rows ([row number, cells]) kept in
the blob store; every later step (preview, import, error report) reads one chunk at a time, so a
200,000-row file never has to sit in memory or be parsed twice.
"""

import codecs
import csv
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, time
from typing import Any

from janus_api.core import blobstore
from janus_api.imports.fields import header_score

MAX_BYTES = 50 * 1024 * 1024
MAX_ROWS = 200_000
MAX_COLUMNS = 200
MAX_CELL = 4000
CHUNK_ROWS = 1000
HEADER_SEARCH = 20


class Unreadable(ValueError):
    """The file cannot be read; the message says what to do, in plain words."""


def cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat(timespec="minutes")
    if isinstance(value, float):
        # Excel keeps phone numbers as numbers: 9811122334.0 is "9811122334".
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    text = str(value).replace("\x00", "")
    return text[:MAX_CELL].strip()


def _decode(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Older Excel "CSV (Comma delimited)" files are Windows-1252.
        return data.decode("cp1252", errors="replace")


def _csv_rows(data: bytes) -> Iterator[list[str]]:
    text = _decode(data)
    sample = text[:65536]
    try:
        dialect: Any = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    csv.field_size_limit(1024 * 1024)
    reader = csv.reader(io.StringIO(text, newline=""), dialect)
    try:
        for cells in reader:
            yield [cell_text(c) for c in cells]
    except csv.Error as error:
        raise Unreadable(
            f"Row {reader.line_num} of the CSV has broken quoting. Save it again from Excel "
            "as CSV UTF-8 and upload it again."
        ) from error


def _xlsx_rows(data: bytes) -> Iterator[list[str]]:
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as error:
        raise Unreadable(
            "This Excel file could not be opened. Save it as .xlsx (or CSV) and upload again."
        ) from error
    try:
        sheets = [book.active, *book.worksheets] if book.active is not None else book.worksheets
        sheet = next((s for s in sheets if s is not None and (s.max_row or 0) > 0), None)
        if sheet is None:
            return
        for values in sheet.iter_rows(values_only=True):
            yield [cell_text(v) for v in values]
    finally:
        book.close()


def rows_of(data: bytes, file_name: str) -> Iterator[list[str]]:
    name = file_name.lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:4] == b"PK\x03\x04":
        return _xlsx_rows(data)
    if name.endswith(".xls"):
        raise Unreadable("Old .xls files are not supported. Save it as .xlsx or CSV and upload.")
    return _csv_rows(data)


def _trim(cells: list[str]) -> list[str]:
    end = len(cells)
    while end and not cells[end - 1]:
        end -= 1
    return cells[:end]


def pick_header(rows: list[list[str]]) -> int:
    """Which of the first rows is the header: the one with the most known column names (a Tally
    export starts with the company name and the report title), else the first with two or more
    filled cells."""
    best, best_score = -1, 0
    for index, cells in enumerate(rows[:HEADER_SEARCH]):
        score = header_score(cells)
        if score > best_score:
            best, best_score = index, score
    if best >= 0:
        return best
    for index, cells in enumerate(rows[:HEADER_SEARCH]):
        if sum(1 for c in cells if c) >= 2:
            return index
    return 0


def unique_headers(cells: list[str]) -> list[str]:
    headers: list[str] = []
    seen: dict[str, int] = {}
    for index, cell in enumerate(cells):
        name = (cell or f"Column {index + 1}")[:200]
        if name in seen:
            seen[name] += 1
            name = f"{name} ({seen[name]})"
        else:
            seen[name] = 1
        headers.append(name)
    return headers


def chunk_key(tenant_id: int, import_id: int, part: int, chunk: int) -> str:
    return f"imports/{tenant_id}/{import_id}/p{part}/c{chunk:05d}.json"


def source_key(tenant_id: int, import_id: int) -> str:
    return f"imports/{tenant_id}/{import_id}/source"


class ChunkWriter:
    """Collects [row number, cells] and writes a chunk every CHUNK_ROWS rows."""

    def __init__(self, tenant_id: int, import_id: int, part: int, start_chunk: int = 0) -> None:
        self.tenant_id, self.import_id, self.part = tenant_id, import_id, part
        self.chunks = start_chunk
        self.rows = 0
        self.buffer: list[list[Any]] = []

    async def add(self, number: int, cells: list[str]) -> None:
        self.buffer.append([number, cells])
        self.rows += 1
        if len(self.buffer) >= CHUNK_ROWS:
            await self.flush()

    async def flush(self) -> None:
        if not self.buffer:
            return
        data = json.dumps(self.buffer, ensure_ascii=False, separators=(",", ":")).encode()
        await blobstore.put(chunk_key(self.tenant_id, self.import_id, self.part, self.chunks), data)
        self.chunks += 1
        self.buffer = []


async def read_chunk(tenant_id: int, import_id: int, part: int, chunk: int) -> list[list[Any]]:
    try:
        data = await blobstore.get(chunk_key(tenant_id, import_id, part, chunk))
    except FileNotFoundError:
        return []
    return list(json.loads(data))


async def stage_file(tenant_id: int, import_id: int, data: bytes, file_name: str) -> dict[str, Any]:
    """Reads the uploaded file into part 0's chunks. Returns headers, sample, rows and chunks."""
    source = rows_of(data, file_name)
    head: list[list[str]] = []
    for cells in source:
        head.append(_trim(cells))
        if len(head) >= HEADER_SEARCH:
            break
    if not any(any(c for c in r) for r in head):
        raise Unreadable("The file is empty. Put the column names in the first row.")
    at = pick_header(head)
    headers = unique_headers(head[at])
    if len(headers) > MAX_COLUMNS:
        raise Unreadable(f"The file has {len(headers)} columns; Janus reads up to {MAX_COLUMNS}.")
    writer = ChunkWriter(tenant_id, import_id, 0)
    sample: list[list[str]] = []

    async def take(number: int, cells: list[str]) -> None:
        cells = _trim(cells)
        if not any(cells):
            return
        if writer.rows >= MAX_ROWS:
            raise Unreadable(
                f"The file has more than {MAX_ROWS:,} rows. Split it into files of up to "
                f"{MAX_ROWS:,} rows and import them one after another."
            )
        row = (cells + [""] * len(headers))[: len(headers)]
        if len(sample) < 5:
            sample.append(row)
        await writer.add(number, row)

    for offset, cells in enumerate(head[at + 1 :], start=at + 2):
        await take(offset, cells)
    number = len(head)
    for cells in source:
        number += 1
        await take(number, cells)
    await writer.flush()
    if writer.rows == 0:
        raise Unreadable("The file has column names but no rows under them.")
    return {
        "headers": headers,
        "headerRow": at + 1,
        "sample": sample,
        "rows": writer.rows,
        "chunks": writer.chunks,
    }
