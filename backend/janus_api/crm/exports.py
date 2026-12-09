"""Exports of the CRM lists — leads, deals, customers, activities, quotes — as CSV or Excel.

An export is the list on screen: the same filters, the same person's reach (a rep exports only
what they may see), every page of it. Rows are read page by page through the list functions
themselves, so an export can never show a record the list would not, and written to a temporary
file that is then streamed to the browser.
"""

import csv
import io
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.money import csv_rupees

IST = ZoneInfo("Asia/Kolkata")
# Past this many rows the file stops and says so; narrow the filters for the rest.
MAX_ROWS = 100_000
BATCH = 500

Column = tuple[str, Callable[[Any], Any]]


def _cell(value: Any, *, for_csv: bool = False) -> Any:
    """A value as a spreadsheet cell: money stays a number in XLSX, and is exact rupees in CSV."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(IST).strftime("%d-%m-%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, Decimal):
        return csv_rupees(value) if for_csv else float(value)
    if isinstance(value, str):
        # A spreadsheet must not run text a customer typed as a formula.
        return "'" + value if value[:1] in ("=", "+", "-", "@") else value
    return value


def _amount(text: str | None) -> Any:
    try:
        return Decimal(text) if text else ""
    except (ArithmeticError, ValueError):
        return text or ""


LEAD_COLUMNS: list[Column] = [
    ("Customer", lambda r: r.contactName),
    ("Phone", lambda r: r.phone),
    ("Email", lambda r: r.email),
    ("Company", lambda r: r.company),
    ("Stage", lambda r: r.stage),
    ("Source", lambda r: r.source),
    ("Owner", lambda r: r.ownerName or "Unassigned"),
    ("Requirement", lambda r: r.requirement),
    ("Next follow-up", lambda r: r.nextFollowUpOn),
    ("Last activity", lambda r: r.lastActivityAt),
    ("Created", lambda r: r.createdAt),
    ("Lost reason", lambda r: r.lostReason),
    ("Lead ID", lambda r: r.id),
]
DEAL_COLUMNS: list[Column] = [
    ("Deal", lambda r: r.name),
    ("Customer", lambda r: r.customerName),
    ("Company", lambda r: r.company),
    ("Phone", lambda r: r.phone),
    ("Stage", lambda r: r.stage),
    ("Value (₹)", lambda r: _amount(r.amount)),
    ("Owner", lambda r: r.ownerName or "Unassigned"),
    ("Expected close", lambda r: r.expectedCloseAt),
    ("Next step", lambda r: r.nextStep),
    ("Lost reason", lambda r: r.lostReason),
    ("Created", lambda r: r.createdAt),
    ("Updated", lambda r: r.updatedAt),
    ("Deal ID", lambda r: r.id),
]
CUSTOMER_COLUMNS: list[Column] = [
    ("Customer", lambda r: r.name),
    ("Phone", lambda r: r.phone),
    ("Email", lambda r: r.email),
    ("Company", lambda r: r.company),
    ("Stage", lambda r: r.stage),
    ("Leads", lambda r: r.leadCount),
    ("Deals", lambda r: r.dealCount),
    ("Deal value (₹)", lambda r: _amount(r.dealValue)),
    ("Owner", lambda r: r.ownerName or "Unassigned"),
    ("Tags", lambda r: ", ".join(t.name for t in (r.tags or []))),
    ("Next follow-up", lambda r: r.nextFollowUpOn),
    ("Last activity", lambda r: r.lastActivityAt),
    ("Customer ID", lambda r: r.contactId),
]
ACTIVITY_COLUMNS: list[Column] = [
    ("Type", lambda r: r.kind),
    ("Subject", lambda r: r.subject),
    ("Customer", lambda r: r.contactName),
    ("Lead", lambda r: r.leadName),
    ("Deal", lambda r: r.dealName),
    ("Assigned to", lambda r: r.assigneeName),
    ("Due", lambda r: r.dueAt),
    ("Done", lambda r: r.completedAt),
    ("Outcome", lambda r: r.outcome),
    ("Priority", lambda r: r.priority),
    ("Notes", lambda r: r.description),
    ("Activity ID", lambda r: r.id),
]
QUOTE_COLUMNS: list[Column] = [
    ("Quote", lambda r: r.number),
    ("Title", lambda r: r.title),
    ("Customer", lambda r: r.customerName),
    ("Company", lambda r: r.customerCompany),
    ("Deal", lambda r: r.dealName),
    ("Status", lambda r: r.status),
    ("Taxable (₹)", lambda r: _amount(r.taxable)),
    ("Total (₹)", lambda r: _amount(r.total)),
    ("Owner", lambda r: r.ownerName),
    ("Issued", lambda r: r.issuedOn),
    ("Valid until", lambda r: r.validUntil),
    ("Sent", lambda r: r.sentAt),
    ("Viewed", lambda r: r.viewCount),
    ("Accepted", lambda r: r.acceptedAt),
    ("Quote ID", lambda r: r.id),
]

TITLES = {
    "leads": "Leads",
    "deals": "Deals",
    "customers": "Customers",
    "activities": "Activities",
    "quotes": "Quotes",
}

# One page of rows after `cursor` (None for the first): the rows and the next cursor (None: done).
Pager = Callable[[str | None, int], Awaitable[tuple[Sequence[Any], str | None]]]


async def _rows(pager: Pager) -> tuple[list[Any], bool]:
    rows: list[Any] = []
    cursor: str | None = None
    while True:
        # One row past the limit tells a list of exactly MAX_ROWS from a longer one.
        batch, cursor = await pager(cursor, min(BATCH, MAX_ROWS + 1 - len(rows)))
        rows.extend(batch)
        if len(rows) > MAX_ROWS:
            return rows[:MAX_ROWS], True
        if cursor is None or not batch:
            return rows, False


def _csv(columns: list[Column], rows: list[Any]) -> tempfile.SpooledTemporaryFile[bytes]:
    out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    text = io.TextIOWrapper(out, encoding="utf-8-sig", newline="")  # BOM: Excel reads ₹ right
    writer = csv.writer(text)
    writer.writerow([name for name, _ in columns])
    for row in rows:
        writer.writerow([_cell(get(row), for_csv=True) for _, get in columns])
    text.flush()
    text.detach()
    out.seek(0)
    return out


def _xlsx(
    columns: list[Column], rows: list[Any], title: str
) -> tempfile.SpooledTemporaryFile[bytes]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook(write_only=True)
    sheet = book.create_sheet(title)
    header = []
    for name, _ in columns:
        from openpyxl.cell import WriteOnlyCell

        cell = WriteOnlyCell(sheet, value=name)
        cell.font = Font(bold=True)
        header.append(cell)
    sheet.append(header)
    for row in rows:
        sheet.append([_cell(get(row)) for _, get in columns])
    out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    book.save(out)
    out.seek(0)
    return out


def _chunks(file: Any) -> Iterator[bytes]:
    try:
        while chunk := file.read(64 * 1024):
            yield chunk
    finally:
        file.close()


async def respond(
    db: AsyncSession,
    actor: Actor,
    kind: str,
    fmt: str,
    columns: list[Column],
    pager: Pager,
    filters: dict[str, Any],
) -> StreamingResponse:
    from janus_api.crm import field_security

    # A column the person's role hides is left out of the file (crm/field_security).
    columns = field_security.export_columns(columns, field_security.current().hidden)
    rows, truncated = await _rows(pager)
    title = TITLES[kind]
    record(
        db,
        "crm.exported",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={
            "list": kind,
            "format": fmt,
            "rows": len(rows),
            "filters": {k: str(v) for k, v in filters.items() if v not in (None, "", False)},
        },
    )
    stamp = datetime.now(IST).strftime("%Y-%m-%d")
    if fmt == "xlsx":
        file = _xlsx(columns, rows, title)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        file = _csv(columns, rows)
        media = "text/csv; charset=utf-8"
    name = f"janus-{kind}-{stamp}.{fmt}"
    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "X-Export-Rows": str(len(rows)),
    }
    if truncated:
        headers["X-Export-Truncated"] = str(MAX_ROWS)

    async def body() -> AsyncIterator[bytes]:
        for chunk in _chunks(file):
            yield chunk

    return StreamingResponse(body(), media_type=media, headers=headers)
