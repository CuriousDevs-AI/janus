"""Reading a source's text: PDF, Word, Excel, CSV, plain text and web pages.

Every failure is a `Unreadable` with a reason in plain words for the person who added the file
("This PDF has no text…"), shown on the source. A spreadsheet is read row by row, each row with
its column names ("Item: PVC pipe 2 inch; Price: ₹120; GST: 18%"), so a price is never read
without what it is the price of.
"""

import csv
import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser

from janus_api.knowledge.text import Piece, rupees

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# extension -> (format, content type)
FORMATS: dict[str, tuple[str, str]] = {
    "pdf": ("pdf", "application/pdf"),
    "docx": ("docx", DOCX),
    "xlsx": ("xlsx", XLSX),
    "csv": ("csv", "text/csv"),
    "txt": ("txt", "text/plain"),
    "md": ("txt", "text/plain"),
}
MAX_TEXT = 2_000_000
MAX_PAGES = 500
MAX_ROWS = 20_000
MAX_UNZIPPED = 100 * 1024 * 1024
ROWS_PER_PASSAGE = 25
PASSAGE_CHARS = 900


class Unreadable(Exception):
    """The source cannot be read; the message is for the person who added it."""


def detect(filename: str, data: bytes) -> tuple[str, str]:
    """(format, content type) from the file's name, checked against its first bytes, so a
    renamed file is refused before anything tries to read it."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension in ("xls", "doc", "ppt", "pptx"):
        raise Unreadable(
            f"Janus cannot read .{extension} files. Save it as PDF, Word (.docx), Excel (.xlsx)"
            " or CSV and upload that."
        )
    if extension not in FORMATS:
        raise Unreadable("Upload a PDF, Word (.docx), Excel (.xlsx), CSV or text file.")
    fmt, content_type = FORMATS[extension]
    if fmt == "pdf" and not data.startswith(b"%PDF-"):
        raise Unreadable("This file is named .pdf but is not a PDF.")
    if fmt in ("docx", "xlsx"):
        inside = "word/document.xml" if fmt == "docx" else "xl/workbook.xml"
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if sum(item.file_size for item in archive.infolist()) > MAX_UNZIPPED:
                    raise Unreadable("This file is too large inside to read.")
        except zipfile.BadZipFile:
            names = []
        if inside not in names:
            raise Unreadable(f"This file is named .{extension} but is not a {fmt.upper()} file.")
    if fmt in ("csv", "txt") and b"\x00" in data[:8192]:
        raise Unreadable("This file is not plain text.")
    return fmt, content_type


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ():
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _has_text(pieces: list[Piece]) -> bool:
    return sum(len(re.sub(r"\W", "", p.text)) for p in pieces) >= 20


def read_pdf(data: bytes) -> list[Piece]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("This PDF is password-protected. Remove the password and upload it.")
        pages = reader.pages
        if len(pages) > MAX_PAGES:
            raise Unreadable(f"This PDF has {len(pages)} pages; upload at most {MAX_PAGES}.")
        pieces = []
        for number, page in enumerate(pages, start=1):
            text = _clean(page.extract_text() or "")
            if text:
                pieces.append(Piece(text, f"p. {number}"))
    except Unreadable:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unreadable("This PDF is damaged or not a PDF Janus can read.") from error
    if not _has_text(pieces):
        raise Unreadable(
            "This PDF has no text: it may be scanned images. Export it with text, or paste the"
            " text instead."
        )
    return pieces


def read_docx(data: bytes) -> list[Piece]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        document = Document(io.BytesIO(data))
    except Exception as error:  # python-docx raises many kinds for a bad file
        raise Unreadable("This Word file is damaged or not one Janus can read.") from error
    pieces: list[Piece] = []
    heading: str | None = None
    lines: list[str] = []

    def flush() -> None:
        text = _clean("\n".join(lines))
        if text:
            pieces.append(Piece(text, heading))
        lines.clear()

    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            style = (block.style.name if block.style is not None else "") or ""
            if text and (style.startswith("Heading") or style == "Title"):
                flush()
                heading = text[:120]
                lines.append(text)
            elif text:
                lines.append(text)
            else:
                lines.append("")
        elif isinstance(block, Table):
            rows = []
            for row in block.rows:
                cells: list[str] = []
                for cell in row.cells:
                    value = " ".join(cell.text.split())
                    if value and (not cells or cells[-1] != value):  # merged cells repeat
                        cells.append(value)
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                lines.append("")
                lines.extend(rows)
                lines.append("")
    flush()
    if not _has_text(pieces):
        raise Unreadable("This Word file has no text.")
    return pieces


MONEY = re.compile(r"price|rate|mrp|amount|cost|dealer|rs\b|inr|₹|daam|कीमत|दाम", re.I)
PERCENT = re.compile(r"gst|tax|%|discount|margin", re.I)


def _cell(value: object, header: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y") if not value.time() else value.strftime("%d %b %Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d %b %Y")
    if isinstance(value, int | float | Decimal):
        number = Decimal(str(value))
        if PERCENT.search(header):
            if 0 < number < 1:
                number *= 100
            return f"{number.normalize():f}%"
        if MONEY.search(header):
            return rupees(number)
        return f"{number.normalize():f}" if number == number.to_integral() else str(value)
    return " ".join(str(value).split())


def _table(rows: list[list[object]], label: str) -> list[Piece]:
    """Rows of a sheet or CSV: the first row with two or more names (within the first ten) is the
    header; each row after it reads "Name: value; Name: value". Row numbers are the sheet's own
    (the header is row 1 in most sheets)."""
    header: list[str] = []
    start = 0
    for index, row in enumerate(rows[:10]):
        filled = [v for v in row if v is not None and str(v).strip()]
        if len(filled) >= 2 and not any(isinstance(v, int | float | Decimal) for v in filled):
            header = [" ".join(str(v).split()) if v is not None else "" for v in row]
            start = index + 1
            break
    pieces: list[Piece] = []
    lines: list[str] = []
    first = last = 0
    for index in range(start, min(len(rows), MAX_ROWS)):
        parts = []
        for column, value in enumerate(rows[index]):
            name = header[column] if column < len(header) else ""
            text = _cell(value, name)
            if text:
                parts.append(f"{name}: {text}" if name else text)
        if not parts:
            continue
        if not lines:
            first = index + 1
        last = index + 1
        lines.append("; ".join(parts) if header else " | ".join(parts))
        if len(lines) >= ROWS_PER_PASSAGE or sum(len(x) for x in lines) >= PASSAGE_CHARS:
            pieces.append(_rows(lines, label, first, last))
            lines = []
    if lines:
        pieces.append(_rows(lines, label, first, last))
    return pieces


def _rows(lines: list[str], label: str, first: int, last: int) -> Piece:
    where = f"row {first}" if first == last else f"rows {first}–{last}"
    return Piece("\n".join(lines), f"{label} {where}".strip() if label else where.capitalize())


def read_xlsx(data: bytes) -> list[Piece]:
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:  # openpyxl raises many kinds for a bad file
        raise Unreadable("This Excel file is damaged or not one Janus can read.") from error
    pieces: list[Piece] = []
    try:
        many = len(book.worksheets) > 1
        for sheet in book.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                rows.append(list(row))
                if len(rows) > MAX_ROWS:
                    break
            pieces += _table(rows, sheet.title if many else "")
    finally:
        book.close()
    if not _has_text(pieces):
        raise Unreadable("This spreadsheet has no rows with text.")
    return pieces


def read_csv(data: bytes) -> list[Piece]:
    text = decode(data)
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:4096], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows: list[list[object]] = []
    for row in csv.reader(io.StringIO(text), dialect):
        rows.append([_number(v) for v in row])
        if len(rows) > MAX_ROWS:
            break
    pieces = _table(rows, "")
    if not _has_text(pieces):
        raise Unreadable("This CSV file has no rows with text.")
    return pieces


def _number(value: str) -> object:
    plain = value.strip().replace(",", "").replace("₹", "")
    if re.fullmatch(r"-?\d+(\.\d+)?", plain):
        return Decimal(plain)
    return value.strip() or None


def read_text(data: bytes) -> list[Piece]:
    text = _clean(decode(data))
    if len(re.sub(r"\W", "", text)) < 2:
        raise Unreadable("This file has no text.")
    return [Piece(text)]


SKIP = {
    "script",
    "style",
    "noscript",
    "svg",
    "nav",
    "footer",
    "header",
    "form",
    "iframe",
    "template",
    "button",
    "select",
    "aside",
}
BLOCK = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "li",
    "ul",
    "ol",
    "tr",
    "table",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "dt",
    "dd",
    "blockquote",
    "pre",
    "hr",
}
VOID = {"br", "hr", "img", "input", "meta", "link", "source", "area", "base", "col", "wbr"}


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.in_title = False
        self.title = ""
        self.noindex = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            values = {k.lower(): (v or "").lower() for k, v in attrs}
            if values.get("name") in ("robots", "janus") and "noindex" in values.get("content", ""):
                self.noindex = True
        if tag == "title":
            self.in_title = True
        if tag in SKIP and tag not in VOID:
            self.skip += 1
        if tag in BLOCK:
            self.out.append("\n\n" if tag in ("p", "h1", "h2", "h3", "h4", "table") else "\n")
        if tag in ("td", "th"):
            self.out.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in SKIP and self.skip:
            self.skip -= 1
        if tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def read_html(data: bytes, charset: str | None = None) -> tuple[str, list[Piece]]:
    """(page title, text) of a web page without menus, scripts or styles."""
    try:
        text = data.decode(charset or "utf-8")
    except (LookupError, UnicodeDecodeError):
        text = decode(data)
    parser = _Html()
    parser.feed(text)
    parser.close()
    if parser.noindex:
        raise Unreadable("This page asks not to be indexed (robots noindex), so Janus left it.")
    body = _clean("".join(parser.out))
    body = re.sub(r"\n(\s*\|\s*)+", "\n", body)
    body = re.sub(r"(\s*\|\s*)+\n", "\n", body)
    body = re.sub(r"^\s*\|\s*", "", body, flags=re.M)
    pieces = [Piece(body)] if body else []
    if not _has_text(pieces):
        raise Unreadable("This page has no text Janus can read (it may need JavaScript).")
    return " ".join(parser.title.split())[:300], pieces


def read_file(fmt: str, data: bytes) -> list[Piece]:
    readers = {
        "pdf": read_pdf,
        "docx": read_docx,
        "xlsx": read_xlsx,
        "csv": read_csv,
        "txt": read_text,
    }
    pieces = readers[fmt](data)
    total = 0
    kept = []
    for piece in pieces:
        total += len(piece.text)
        if total > MAX_TEXT:
            break
        kept.append(piece)
    return kept
