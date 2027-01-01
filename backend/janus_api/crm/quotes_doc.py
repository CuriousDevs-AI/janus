"""The quotation document: one model for the screen, the PDF and the customer's link.

A draft's document is built from the live records. When a version is sent it is frozen: the whole
document (seller, buyer, lines, rate-wise tax, totals, terms, bank details as recorded, signatory)
is stored with its sha256 and the PDF, so a later change to the company or the customer never
changes what the customer was sent. Missing seller details are shown as missing, never invented.
"""

import base64
import hashlib
import io
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fpdf import FPDF
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import blobstore, gst, pdf_fonts
from janus_api.core.errors import ApiError
from janus_api.core.phones import phone_shown
from janus_api.core.security import now
from janus_api.crm import quote_schemas as qs
from janus_api.crm import quotes
from janus_api.crm.quote_models import CrmQuote, CrmQuoteItem, CrmQuoteSettings, CrmQuoteVersion

_ONES = [
    "",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
    "Eleven",
    "Twelve",
    "Thirteen",
    "Fourteen",
    "Fifteen",
    "Sixteen",
    "Seventeen",
    "Eighteen",
    "Nineteen",
]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _hundred(n: int) -> str:
    return _ONES[n] if n < 20 else _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")


def _thousand(n: int) -> str:
    parts = [f"{_ONES[n // 100]} Hundred" if n // 100 else "", _hundred(n % 100) if n % 100 else ""]
    return " ".join(p for p in parts if p)


def _words(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, rest = divmod(n, 1000)
    if crore:
        parts.append(f"{_words(crore)} Crore")
    if lakh:
        parts.append(f"{_hundred(lakh)} Lakh")
    if thousand:
        parts.append(f"{_hundred(thousand)} Thousand")
    if rest:
        parts.append(_thousand(rest))
    return " ".join(parts)


def amount_in_words(paise: int) -> str:
    """The Indian way, in lakh and crore: "Rupees Two Thousand ... and Seventy One Paise Only"."""
    rupees, part = divmod(paise, 100)
    return f"Rupees {_words(rupees)}{f' and {_hundred(part)} Paise' if part else ''} Only"


def inr(paise: int) -> str:
    """1,85,000.00: Indian grouping, always two decimals (a priced document)."""
    sign = "-" if paise < 0 else ""
    whole, part = divmod(abs(paise), 100)
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    groups = [head[max(0, end - 2) : end] for end in range(len(head), 0, -2)][::-1]
    return f"{sign}{','.join([*groups, tail]) if head else tail}.{part:02d}"


def _qty(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _rate(value: Decimal) -> str:
    return _qty(value.normalize())


async def _seller(db: AsyncSession, tenant_id: int) -> dict[str, Any]:
    from janus_api.org import overview as org
    from janus_api.portfolio import overview as portfolio
    from janus_api.portfolio.models import CompanyRegistration, PortfolioLogo

    seller = await portfolio.seller(db, tenant_id)
    company = await org.company(db, tenant_id)
    pan = await db.scalar(
        select(CompanyRegistration.pan).where(CompanyRegistration.tenant_id == tenant_id)
    )
    logo = await db.scalar(select(PortfolioLogo).where(PortfolioLogo.tenant_id == tenant_id))
    code = gst.state_code(seller.gstin, seller.state)
    return {
        "name": seller.legal_name or (company.name if company else "") or "",
        "address": seller.address or "",
        "city": seller.city or "",
        "state": gst.STATES.get(code or "") or seller.state or "",
        "stateCode": code,
        "gstin": seller.gstin or "",
        "pan": (pan or "").upper() or (seller.gstin[2:12] if seller.gstin else ""),
        "email": seller.email or "",
        "phone": seller.phone or "",
        "logo": f"data:{logo.content_type};base64,{base64.b64encode(logo.data).decode()}"
        if logo
        else None,
    }


def _bank(settings: CrmQuoteSettings) -> dict[str, str] | None:
    fields = {
        "bankName": settings.bank_name,
        "accountName": settings.bank_account_name,
        "accountNumber": settings.bank_account_number,
        "ifsc": settings.bank_ifsc,
        "branch": settings.bank_branch,
        "upi": settings.upi_id,
    }
    recorded = {k: v for k, v in fields.items() if v}
    if not recorded.get("accountNumber") and not recorded.get("upi"):
        return None
    return {k: v or "" for k, v in fields.items()}


def _discount_label(row: CrmQuoteItem) -> str:
    if row.discount_value <= 0:
        return ""
    if row.discount_kind == "pct":
        return f"{_rate(row.discount_value)}%"
    return inr(gst.to_paise(row.discount_value))


async def build(
    db: AsyncSession, quote: CrmQuote, *, issued_on: date | None = None
) -> dict[str, Any]:
    """The document for the quote's current version, from today's records."""
    rows = await quotes.lines_of(db, quote)
    settings = await quotes.settings_of(db, quote.tenant_id)
    seller = await _seller(db, quote.tenant_id)
    preparer = (
        await db.scalar(select(User.name).where(User.id == quote.owner_id))
        if quote.owner_id
        else None
    )
    how = gst.mode(quote.supply_type, bool(quote.same_state))
    summary = [r.model_dump() for r in quotes.tax_summary(rows)]
    version = quote.version or 1
    issued = issued_on or quote.issued_on
    return {
        "kind": "quotation",
        "number": quote.number,
        "version": version,
        "title": quote.title or "",
        "issuedOn": issued.isoformat() if issued else None,
        "validUntil": quote.valid_until.isoformat() if quote.valid_until else None,
        "supplyType": quote.supply_type,
        "supplyLabel": gst.SUPPLY_TYPES.get(quote.supply_type, quote.supply_type),
        "pos": {"code": quote.pos_state_code, "label": gst.state_label(quote.pos_state_code)},
        "mode": how,
        "gstBasis": gst.basis(quote.supply_type, bool(quote.same_state), seller["state"] or None),
        "legend": gst.LUT_LEGEND.get(quote.supply_type),
        "seller": seller,
        "billTo": dict(quote.bill_to or {}),
        "shipTo": dict(quote.ship_to) if quote.ship_to else None,
        "lines": [
            {
                "n": n,
                "kind": r.kind,
                "description": r.description,
                "details": r.details or "",
                "hsn": r.hsn or "",
                "unit": r.unit or "",
                "quantity": _qty(r.quantity),
                "unitPrice": gst.money(r.unit_price_paise),
                "discount": _discount_label(r),
                "gross": gst.money(r.gross_paise),
                "discountAmount": gst.money(r.discount_paise),
                "taxable": gst.money(r.taxable_paise),
                "rate": _rate(r.tax_pct),
                "cgst": gst.money(r.cgst_paise),
                "sgst": gst.money(r.sgst_paise),
                "igst": gst.money(r.igst_paise),
            }
            for n, r in enumerate(rows, 1)
        ],
        "quoteDiscount": gst.money(quote.quote_discount_paise),
        "summary": summary,
        "totals": {
            "gross": gst.money(quote.gross_paise),
            "discount": gst.money(quote.gross_paise - quote.taxable_paise),
            "taxable": gst.money(quote.taxable_paise),
            "cgst": gst.money(quote.cgst_paise),
            "sgst": gst.money(quote.sgst_paise),
            "igst": gst.money(quote.igst_paise),
            "total": gst.money(quote.total_paise),
        },
        "amountInWords": amount_in_words(quote.total_paise),
        "notes": quote.notes or "",
        "terms": quote.terms or "",
        "paymentTerms": quote.payment_terms or "",
        "deliveryTerms": quote.delivery_terms or "",
        "bank": _bank(settings),
        "signatory": {
            "company": seller["name"],
            "name": settings.signatory_name or "",
            "title": settings.signatory_title or "",
        },
        "preparedBy": preparer or "",
        "supersedes": f"Revision {version} supersedes revision {version - 1}."
        if version > 1
        else None,
    }


def digest(document: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def frozen(
    db: AsyncSession, quote: CrmQuote, version: int | None = None
) -> CrmQuoteVersion | None:
    row: CrmQuoteVersion | None = await db.scalar(
        select(CrmQuoteVersion).where(
            CrmQuoteVersion.tenant_id == quote.tenant_id,
            CrmQuoteVersion.quote_id == quote.id,
            CrmQuoteVersion.version == (version or quote.version or 1),
            CrmQuoteVersion.sha256.is_not(None),
        )
    )
    return row


async def latest_sent(db: AsyncSession, quote: CrmQuote) -> CrmQuoteVersion | None:
    row: CrmQuoteVersion | None = await db.scalar(
        select(CrmQuoteVersion)
        .where(
            CrmQuoteVersion.tenant_id == quote.tenant_id,
            CrmQuoteVersion.quote_id == quote.id,
            CrmQuoteVersion.sha256.is_not(None),
        )
        .order_by(CrmQuoteVersion.version.desc())
        .limit(1)
    )
    return row


async def freeze(db: AsyncSession, quote: CrmQuote, user_id: int | None) -> CrmQuoteVersion:
    """Freezes the current version the first time it is sent: its document, hash and PDF."""
    existing = await frozen(db, quote)
    if existing is not None:
        return existing
    issued = quotes.today()
    document = await build(db, quote, issued_on=issued)
    sha = digest(document)
    pdf = render_pdf(document, sha)
    key = f"quotes/{quote.tenant_id}/{quote.id}/v{quote.version or 1}-{sha[:12]}.pdf"
    try:
        await blobstore.put(key, pdf)
    except OSError as error:
        raise ApiError("pdf_failed", "The PDF could not be made. Try again.", 503) from error
    row = await db.scalar(
        select(CrmQuoteVersion).where(
            CrmQuoteVersion.tenant_id == quote.tenant_id,
            CrmQuoteVersion.quote_id == quote.id,
            CrmQuoteVersion.version == (quote.version or 1),
        )
    )
    if row is None:
        row = CrmQuoteVersion(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            version=quote.version or 1,
            snapshot={},
            created_by=user_id,
        )
        db.add(row)
    row.document, row.sha256, row.pdf_key = document, sha, key
    row.issued_on, row.sent_by, row.sent_at = issued, user_id, now()
    quote.issued_on = issued
    await db.flush()
    return row


async def document_out(
    db: AsyncSession, actor: Actor, quote_id: int, version: int | None
) -> qs.DocumentOut:
    quote = await quotes.visible(db, actor, quote_id)
    wanted = version or quote.version or 1
    row = await frozen(db, quote, wanted)
    if row is not None and row.document is not None:
        return qs.DocumentOut(
            frozen=True, version=row.version, sha256=row.sha256, document=row.document
        )
    if wanted != (quote.version or 1):
        raise ApiError("not_found", "That version was never sent, so it has no document.", 404)
    return qs.DocumentOut(frozen=False, version=wanted, document=await build(db, quote))


async def pdf_of(db: AsyncSession, quote: CrmQuote, version: int | None) -> tuple[bytes, str]:
    wanted = version or quote.version or 1
    name = quotes.filename(quote, wanted)
    row = await frozen(db, quote, wanted)
    if row is None:
        if wanted != (quote.version or 1):
            raise ApiError("not_found", "That version was never sent, so it has no PDF.", 404)
        return render_pdf(await build(db, quote), None), name
    return await _stored(row.pdf_key) or _remade(row), name


async def stored_pdf(quote: CrmQuote, row: CrmQuoteVersion) -> tuple[bytes, str]:
    """A sent version's PDF with a key that holds it, for a copy kept beside it (an email or
    WhatsApp attachment, the original an e-signature signs): a file that is gone is made again and
    stored under a key of its own, so the copy never points at a missing file."""
    data = await _stored(row.pdf_key)
    if data is not None and row.pdf_key:
        return data, row.pdf_key
    data = _remade(row)
    key = (
        f"quotes/{quote.tenant_id}/{quote.id}/v{row.version}"
        f"-{hashlib.sha256(data).hexdigest()[:12]}.pdf"
    )
    try:
        await blobstore.put(key, data)
    except OSError as error:
        raise ApiError("pdf_failed", "The PDF could not be made. Try again.", 503) from error
    return data, key


async def _stored(key: str | None) -> bytes | None:
    if key:
        try:
            return await blobstore.get(key)
        except OSError:
            pass
    return None


def _remade(row: CrmQuoteVersion) -> bytes:
    # Dropped by an erasure or lost from storage: the version's frozen document (anonymised by
    # an erasure) makes the PDF that was sent again, never one from today's details.
    assert row.document is not None and row.sha256 is not None
    return render_pdf(row.document, row.sha256)


# ---------------------------------------------------------------------------------------------
# PDF (fpdf2, A4). Noto Sans with Noto Sans Devanagari (core/pdf_fonts): Hindi and the rupee
# sign print as typed. Without those fonts, the Latin-1 core fonts as before ("Rs.").
# ---------------------------------------------------------------------------------------------


def _t(value: Any) -> str:
    return pdf_fonts.text(value)


class _Pdf(FPDF):
    def __init__(self, number: str, sha: str | None) -> None:
        super().__init__(format="A4", unit="mm")
        self.number, self.sha = number, sha
        self.janus_font = pdf_fonts.setup(self)
        self.set_auto_page_break(auto=True, margin=18)
        self.set_margins(12, 12, 12)
        self.alias_nb_pages()

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font(self.janus_font, "", 7)
        self.set_text_color(110)
        ref = f" | Document {self.sha[:12]}" if self.sha else " | DRAFT - not sent"
        self.cell(
            0,
            4,
            _t(
                f"This is a quotation, not a tax invoice. | {self.number}{ref}"
                f" | Page {self.page_no()} of {{nb}}"
            ),
            align="C",
        )
        self.set_text_color(0)


def _party_lines(party: dict[str, Any] | None) -> list[str]:
    if not party:
        return []
    lines = [party.get("company") or party.get("name") or "Not recorded"]
    if party.get("company") and party.get("name"):
        lines.append(party["name"])
    if party.get("address"):
        lines.append(party["address"])
    place = ", ".join(p for p in (party.get("city"), party.get("state")) if p)
    if party.get("pin"):
        place = f"{place} {party['pin']}".strip()
    if place:
        lines.append(place)
    code = party.get("stateCode")
    if code:
        lines.append(f"State code: {code}")
    # Left out when there is none: "not recorded" is Janus's note to the seller, not the buyer's.
    if party.get("gstin"):
        lines.append(f"GSTIN: {party['gstin']}")
    if party.get("pan"):
        lines.append(f"PAN: {party['pan']}")
    contact = " | ".join(p for p in (phone_shown(party.get("phone")), party.get("email")) if p)
    if contact:
        lines.append(contact)
    return lines


def render_pdf(doc: dict[str, Any], sha: str | None) -> bytes:
    pdf = _Pdf(doc["number"], sha)
    pdf.set_title(_t(f"Quotation {doc['number']}"))
    pdf.set_creator("Janus")
    issued = doc.get("issuedOn")
    if issued:
        pdf.set_creation_date(datetime.fromisoformat(issued + "T00:00:00+05:30"))
    pdf.add_page()
    seller = doc["seller"]
    width = pdf.epw
    top = pdf.get_y()
    if seller.get("logo"):
        try:
            raw = base64.b64decode(seller["logo"].split(",", 1)[1])
            pdf.image(io.BytesIO(raw), x=pdf.l_margin, y=top, h=16)
            pdf.set_y(top + 18)
        except Exception:  # noqa: BLE001 - a bad logo must not stop the quote
            pdf.set_y(top)
    pdf.set_font(pdf.janus_font, "B", 13)
    pdf.cell(width * 0.6, 6, _t(seller.get("name") or "Company name not recorded"))
    pdf.set_font(pdf.janus_font, "B", 16)
    pdf.cell(width * 0.4, 6, "QUOTATION", align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(pdf.janus_font, "", 8.5)
    meta = [
        f"No. {doc['number']}" + (f"  (Revision {doc['version']})" if doc["version"] > 1 else ""),
        f"Date: {_date(issued) if issued else 'Draft, not yet sent'}",
    ]
    if doc.get("validUntil"):
        meta.append(f"Valid until: {_date(doc['validUntil'])}")
    if doc.get("pos", {}).get("label"):
        meta.append(f"Place of supply: {doc['pos']['label']}")
    # Only a supply with its own rules (SEZ, export) is worth saying to the customer.
    if doc.get("supplyLabel") not in (gst.SUPPLY_TYPES["b2b"], gst.SUPPLY_TYPES["b2c"]):
        meta.append(f"Supply: {doc.get('supplyLabel')}")
    y = pdf.get_y() + 1
    pdf.set_xy(pdf.l_margin + width * 0.55, y)
    pdf.multi_cell(width * 0.45, 4.2, _t("\n".join(meta)), align="R")
    pdf.set_y(y + 1)
    if doc.get("title"):
        pdf.set_font(pdf.janus_font, "I", 9)
        pdf.multi_cell(width * 0.55, 4.5, _t(doc["title"]))
    pdf.set_y(max(pdf.get_y(), y + 4.2 * len(meta)) + 3)
    pdf.set_draw_color(160)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
    pdf.ln(2)

    blocks = [("From", _party_lines(seller)), ("Bill to", _party_lines(doc.get("billTo")))]
    if doc.get("shipTo"):
        blocks.append(("Ship to", _party_lines(doc["shipTo"])))
    col = width / len(blocks)
    y = pdf.get_y()
    bottom = y
    for i, (title, lines) in enumerate(blocks):
        pdf.set_xy(pdf.l_margin + i * col, y)
        pdf.set_font(pdf.janus_font, "B", 7.5)
        pdf.set_text_color(90)
        pdf.cell(col - 3, 4, title.upper(), new_x="LEFT", new_y="NEXT")
        pdf.set_text_color(0)
        pdf.set_font(pdf.janus_font, "", 8.5)
        pdf.multi_cell(col - 3, 4, _t("\n".join(lines)), new_x="LEFT", new_y="NEXT")
        bottom = max(bottom, pdf.get_y())
    pdf.set_y(bottom + 3)

    pdf.set_font(pdf.janus_font, "", 8)
    inter = doc["mode"] == "inter"
    headings = ["#", "Description", "HSN/SAC", "Qty", "Rate", "Disc.", "Taxable", "GST %"]
    widths = (6, 64, 18, 16, 22, 16, 26, 18)
    with pdf.table(
        col_widths=widths,
        text_align=("LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"),
        line_height=4.4,
        first_row_as_headings=True,
        borders_layout="HORIZONTAL_LINES",
        headings_style=_heading_style(),
    ) as table:
        table.row([_t(h) for h in headings])
        for line in doc["lines"]:
            desc = line["description"] + (f"\n{line['details']}" if line.get("details") else "")
            table.row(
                [
                    str(line["n"]),
                    _t(desc),
                    _t(line["hsn"] or "-"),
                    _t(f"{line['quantity']} {line['unit']}".strip()),
                    inr(gst.to_paise(Decimal(line["unitPrice"]))),
                    _t(line["discount"] or "-"),
                    inr(gst.to_paise(Decimal(line["taxable"]))),
                    f"{line['rate']}%",
                ]
            )
    pdf.ln(2)

    # Rate-wise tax summary.
    pdf.set_font(pdf.janus_font, "B", 8.5)
    pdf.cell(0, 5, "Tax summary", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(pdf.janus_font, "", 8)
    tax_heads = (
        ["GST rate", "Taxable value", "IGST"]
        if inter
        else ["GST rate", "Taxable value", "CGST", "SGST"]
    )
    with pdf.table(
        width=110,
        align="LEFT",
        text_align="RIGHT",
        line_height=4.4,
        borders_layout="HORIZONTAL_LINES",
        headings_style=_heading_style(),
    ) as table:
        table.row(tax_heads)
        for row in doc["summary"]:
            cells = [f"{row['rate']}%", _money(row["taxable"])]
            if inter:
                cells.append(_money(row["igst"]))
            else:
                half = _rate(Decimal(row["rate"]) / 2)
                cells += [f"{_money(row['cgst'])} ({half}%)", f"{_money(row['sgst'])} ({half}%)"]
            table.row(cells)
    pdf.ln(2)

    totals = doc["totals"]
    rows = [("Gross", totals["gross"])]
    if Decimal(totals["discount"]) > 0:
        rows.append(("Discount", f"-{totals['discount']}"))
    rows.append(("Taxable value", totals["taxable"]))
    if inter:
        rows.append(("IGST", totals["igst"]))
    elif doc["mode"] == "intra":
        rows += [("CGST", totals["cgst"]), ("SGST", totals["sgst"])]
    rows.append(("Total (₹)", totals["total"]))
    x = pdf.l_margin + width - 75
    for label, value in rows:
        last = label.startswith("Total")
        pdf.set_x(x)
        pdf.set_font(pdf.janus_font, "B" if last else "", 9.5 if last else 8.5)
        pdf.cell(40, 5, _t(label))
        pdf.cell(
            35,
            5,
            _money(value.lstrip("-")) if not value.startswith("-") else f"-{_money(value[1:])}",
            align="R",
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.set_font(pdf.janus_font, "I", 8.5)
    pdf.multi_cell(0, 4.5, _t(doc["amountInWords"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(pdf.janus_font, "", 8)
    pdf.multi_cell(0, 4, _t(doc["gstBasis"]), new_x="LMARGIN", new_y="NEXT")
    if doc.get("legend"):
        pdf.set_font(pdf.janus_font, "B", 8)
        pdf.multi_cell(0, 4, _t(doc["legend"]), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    for title, key in (
        ("Payment terms", "paymentTerms"),
        ("Delivery", "deliveryTerms"),
        ("Terms and conditions", "terms"),
        ("Notes", "notes"),
    ):
        if doc.get(key):
            pdf.set_font(pdf.janus_font, "B", 8.5)
            pdf.cell(0, 5, title, new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(pdf.janus_font, "", 8)
            pdf.multi_cell(0, 4, _t(doc[key]), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
    bank = doc.get("bank")
    if bank:
        pdf.set_font(pdf.janus_font, "B", 8.5)
        pdf.cell(0, 5, "Bank details", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(pdf.janus_font, "", 8)
        parts = [
            ("Bank", bank.get("bankName")),
            ("Account name", bank.get("accountName")),
            ("Account no.", bank.get("accountNumber")),
            ("IFSC", bank.get("ifsc")),
            ("Branch", bank.get("branch")),
            ("UPI", bank.get("upi")),
        ]
        pdf.multi_cell(
            0, 4, _t("\n".join(f"{k}: {v}" for k, v in parts if v)), new_x="LMARGIN", new_y="NEXT"
        )
        pdf.ln(1)
    if doc.get("supersedes"):
        pdf.set_font(pdf.janus_font, "I", 8)
        pdf.multi_cell(0, 4, _t(doc["supersedes"]), new_x="LMARGIN", new_y="NEXT")
    sign = doc.get("signatory") or {}
    pdf.ln(6)
    pdf.set_font(pdf.janus_font, "B", 8.5)
    pdf.cell(
        0,
        5,
        _t(f"For {sign.get('company') or 'the company'}"),
        align="R",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(8)
    pdf.set_font(pdf.janus_font, "", 8)
    who = " - ".join(p for p in (sign.get("name"), sign.get("title")) if p)
    pdf.cell(0, 4, _t(who or "Authorised Signatory"), align="R", new_x="LMARGIN", new_y="NEXT")
    if who:
        pdf.cell(0, 4, "Authorised Signatory", align="R", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _heading_style() -> Any:
    from fpdf.fonts import FontFace

    return FontFace(emphasis="BOLD", fill_color=(236, 236, 236))


def _money(text: str) -> str:
    return inr(gst.to_paise(Decimal(text)))


def _date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d %b %Y")


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------


def _mask(number: str | None) -> str:
    if not number:
        return ""
    return "•" * max(0, len(number) - 4) + number[-4:]


async def settings_out(db: AsyncSession, actor: Actor) -> qs.QuoteSettingsOut:
    s = await quotes.settings_of(db, actor.session.tenant_id)
    can_edit = "settings:manage" in actor.permissions
    return qs.QuoteSettingsOut(
        prefix=s.prefix,
        fySeries=s.fy_series,
        defaultValidityDays=s.default_validity_days,
        defaultTerms=s.default_terms,
        defaultPaymentTerms=s.default_payment_terms,
        defaultDeliveryTerms=s.default_delivery_terms,
        approvalAbovePct=format(s.approval_above_pct, ".2f")
        if s.approval_above_pct is not None
        else None,
        bankName=s.bank_name or "",
        bankAccountName=s.bank_account_name or "",
        bankAccountNumber=(s.bank_account_number or "")
        if can_edit
        else _mask(s.bank_account_number),
        bankAccountMasked=_mask(s.bank_account_number),
        bankIfsc=s.bank_ifsc or "",
        bankBranch=s.bank_branch or "",
        upiId=s.upi_id or "",
        signatoryName=s.signatory_name or "",
        signatoryTitle=s.signatory_title or "",
        remindersOn=s.reminders_on,
        remindDaysBefore=s.remind_days_before,
        nextNumber=await quotes.preview_number(db, actor.session.tenant_id, s),
        canEdit=can_edit,
    )


async def save_settings(
    db: AsyncSession, actor: Actor, data: qs.QuoteSettingsIn
) -> qs.QuoteSettingsOut:
    from janus_api.audit.service import record

    tenant_id = actor.session.tenant_id
    row = await db.get(CrmQuoteSettings, tenant_id, with_for_update=True)
    if row is None:
        row = CrmQuoteSettings(tenant_id=tenant_id)
        db.add(row)
    row.prefix = data.prefix.upper()
    row.fy_series = data.fySeries
    row.default_validity_days = data.defaultValidityDays
    row.default_terms = data.defaultTerms
    row.default_payment_terms = data.defaultPaymentTerms
    row.default_delivery_terms = data.defaultDeliveryTerms
    row.approval_above_pct = data.approvalAbovePct
    row.bank_name = data.bankName.strip() or None
    row.bank_account_name = data.bankAccountName.strip() or None
    row.bank_account_number = data.bankAccountNumber.strip() or None
    row.bank_ifsc = data.bankIfsc.strip() or None
    row.bank_branch = data.bankBranch.strip() or None
    row.upi_id = data.upiId.strip() or None
    row.signatory_name = data.signatoryName.strip() or None
    row.signatory_title = data.signatoryTitle.strip() or None
    row.reminders_on = data.remindersOn
    row.remind_days_before = data.remindDaysBefore
    row.updated_by, row.updated_at = actor.user.id, now()
    await db.flush()
    record(db, "quote.settings_changed", user_id=actor.user.id, tenant_id=tenant_id, details={})
    return await settings_out(db, actor)
