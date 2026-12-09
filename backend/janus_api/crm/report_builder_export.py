"""A builder report as a file (CRM & Sales → Reports): CSV for a spreadsheet, PDF to read or send.

Both are made from the report exactly as one person's role sees it (crm/report_builder.run): the
same rows, the same totals, and a line naming any column their role hides. The page's download
buttons and the scheduled emails (crm/report_builder_mail.py) use the same two functions, so a
file never holds more than the person it is made for may see.

The PDF is drawn with fpdf2 like quotations (crm/quotes_doc.py), in Noto Sans with Noto Sans
Devanagari (core/pdf_fonts), so Hindi and the rupee sign print as typed; without those fonts it
falls back to the Latin-1 core fonts ("Rs.", other scripts replaced).
"""

import csv
import io
import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from fpdf import FPDF
from fpdf.fonts import FontFace

from janus_api.core import calendar as cal
from janus_api.core import pdf_fonts
from janus_api.core.reports import Report, ReportColumn
from janus_api.crm import report_builder as rb
from janus_api.crm.quotes_doc import _t

HIDDEN_LINE = "Hidden for your role: "


def indian(value: float) -> str:
    """12345678.5 as 1,23,45,678.50: rupees grouped the Indian way."""
    whole, _, paise = f"{abs(value):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    text_value = ",".join([*groups, tail]) if groups else tail
    text_value = text_value if paise == "00" else f"{text_value}.{paise}"
    return ("-" if value < 0 else "") + text_value


def cell(value: Any, kind: str) -> str:
    """A value as the report page shows it: ₹1,25,000, 12%, 3.5."""
    if value is None or value == "":
        return "-"
    if kind == "money" and isinstance(value, (int, float)):
        # Rs without the Unicode PDF fonts (core/pdf_fonts), as files were before them.
        return ("₹" if pdf_fonts.unicode() else "Rs ") + indian(value)
    if kind == "percent":
        return f"{value}%"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value)


def generated_at(out: rb.RunOut) -> str:
    """When the report was worked out, on the company's clock: 30 Nov 2026, 9:00 AM IST."""
    local = out.report.asOf.astimezone(cal.tz_for(out.timezone))
    hour = local.strftime("%I").lstrip("0") or "12"
    zone = local.strftime("%Z")
    zone = zone if zone and not zone.startswith(("+", "-")) else out.timezone
    return f"{local.day} {local.strftime('%b %Y')}, {hour}:{local.strftime('%M %p')} {zone}"


def period_words(report: Report) -> str:
    p = report.period
    if p is None:
        return "All time"
    return f"{p.label} ({p.start.strftime('%d %b %Y')} to {p.end.strftime('%d %b %Y')})"


def about(out: rb.RunOut) -> list[tuple[str, str]]:
    """The lines above the table: what this report is, for whom, and when."""
    lines = [
        ("Report", out.report.title),
        ("Period", period_words(out.report)),
        ("Filters", "; ".join(out.filters) if out.filters else "None"),
        ("Generated", generated_at(out)),
    ]
    if out.hidden:
        lines.append(("Note", HIDDEN_LINE + ", ".join(out.hidden)))
    return lines


def filename(title: str, ext: str, when: datetime | None = None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "report"
    stamp = (when or datetime.now()).strftime("%Y-%m-%d")
    return f"{slug}-{stamp}.{ext}"


def _total_cells(report: Report) -> list[Any] | None:
    if not report.totals or not report.columns:
        return None
    first, *rest = report.columns
    values = [report.totals.get(c.key) for c in rest]
    if all(v is None for v in values):
        return None
    return ["Total", *values]


# ── CSV ──
def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, str):
        # A spreadsheet must not run text a customer typed as a formula.
        return "'" + value if value[:1] in ("=", "+", "-", "@") else value
    return value


def _csv_cell(value: Any, column: ReportColumn) -> Any:
    """A money cell as exact rupees and paise ("937920.00"): runs carry amounts as floats, and a
    float sum would read 1687920.0000000002."""
    if column.type == "money" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{Decimal(str(value)).quantize(Decimal('0.01'))}"
    return _csv_value(value)


def _csv_label(c: ReportColumn) -> str:
    return f"{c.label} (Rs)" if c.type == "money" else c.label


def to_csv(out: rb.RunOut) -> bytes:
    """The report as a CSV: the lines about it, a blank line, then the table and its total.
    Amounts are plain numbers in rupees so a spreadsheet can add them up."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for label, value in about(out):
        writer.writerow([label, _csv_value(value)])
    if out.report.note:
        writer.writerow(["About the figures", _csv_value(out.report.note)])
    writer.writerow([])
    columns = out.report.columns
    writer.writerow([_csv_label(c) for c in columns])
    for row in out.report.rows:
        writer.writerow([_csv_cell(row.get(c.key), c) for c in columns])
    total = _total_cells(out.report)
    if total is not None:
        writer.writerow([_csv_cell(v, c) for v, c in zip(total, columns, strict=True)])
    # The BOM lets Excel read the rupee sign and Indian scripts correctly.
    return buffer.getvalue().encode("utf-8-sig")


# ── PDF ──
class _Pdf(FPDF):
    def __init__(self, title: str, stamp: str, landscape: bool) -> None:
        super().__init__(orientation="L" if landscape else "P", format="A4", unit="mm")
        self.report_title, self.stamp = title, stamp
        self.janus_font = pdf_fonts.setup(self)
        self.set_auto_page_break(auto=True, margin=16)
        self.set_margins(10, 10, 10)
        self.alias_nb_pages()

    def footer(self) -> None:
        self.set_y(-11)
        self.set_font(self.janus_font, "", 7)
        self.set_text_color(110)
        self.cell(
            0,
            4,
            _t(
                f"{self.report_title} | Generated {self.stamp} by Janus"
                f" | Page {self.page_no()} of {{nb}}"
            ),
            align="C",
        )
        self.set_text_color(0)


def to_pdf(out: rb.RunOut, company: str = "") -> bytes:
    """The report as an A4 table (landscape when it is wide), with the same lines as the CSV."""
    report = out.report
    columns = report.columns
    stamp = generated_at(out)
    pdf = _Pdf(_t(report.title), _t(stamp), landscape=len(columns) > 5)
    pdf.set_title(_t(report.title))
    pdf.set_creator("Janus")
    pdf.add_page()
    width = pdf.epw
    if company:
        pdf.set_font(pdf.janus_font, "", 8.5)
        pdf.set_text_color(90)
        pdf.cell(width, 4.5, _t(company), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0)
    pdf.set_font(pdf.janus_font, "B", 14)
    pdf.multi_cell(width, 7, _t(report.title), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)
    for label, value in about(out)[1:]:
        pdf.set_font(pdf.janus_font, "B", 8.5)
        pdf.cell(22, 4.5, _t(label))
        pdf.set_font(pdf.janus_font, "", 8.5)
        pdf.multi_cell(width - 22, 4.5, _t(value), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    if not columns or not report.rows:
        pdf.set_font(pdf.janus_font, "I", 9)
        pdf.cell(width, 6, "Nothing matches this report.", new_x="LMARGIN", new_y="NEXT")
    else:
        size = 8 if len(columns) <= 8 else 6.5
        pdf.set_font(pdf.janus_font, "", size)
        numeric = [c.type in ("money", "number", "percent") for c in columns]
        align = tuple("RIGHT" if n else "LEFT" for n in numeric)
        # The first column (a name or a group) gets a little more room.
        weights = [2.0 if i == 0 else 1.0 for i in range(len(columns))]
        with pdf.table(
            col_widths=tuple(weights),
            text_align=align,
            line_height=size * 0.55,
            first_row_as_headings=True,
            repeat_headings=1,
            borders_layout="SINGLE_TOP_LINE",
        ) as table:
            head = table.row()
            for c in columns:
                head.cell(_t(c.label))
            for row in report.rows:
                line = table.row()
                for c in columns:
                    line.cell(_t(cell(row.get(c.key), c.type)))
            total = _total_cells(report)
            if total is not None:
                bold = FontFace(emphasis="BOLD")
                line = table.row()
                for i, (c, value) in enumerate(zip(columns, total, strict=True)):
                    line.cell(_t(value if i == 0 else cell(value, c.type)), style=bold)
    if report.note:
        pdf.ln(3)
        pdf.set_font(pdf.janus_font, "I", 7.5)
        pdf.set_text_color(90)
        pdf.multi_cell(width, 4, _t(report.note), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0)
    return bytes(pdf.output())
