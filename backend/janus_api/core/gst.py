"""GST maths shared by quotes and Finance's invoices, so an invoice raised from a quote always
carries the same figures, to the paisa.

All money is in paise (integers). Per line:
- gross = quantity x unit price, rounded to the paisa;
- the line's discount comes off before tax (a percentage of gross, or an amount);
- a quote-level discount is shared across the item lines in proportion to their value (largest
  remainder, so the shares add up exactly), also before tax;
- taxable = gross - discounts;
- within one state, CGST and SGST are each taxable x rate / 2, rounded, so they are always equal;
  across states (and on SEZ or export supplies with tax) IGST is taxable x rate, rounded;
- supplies under LUT (export or SEZ without payment of tax) carry no tax.
Totals are the sums of the line figures, so a rate-wise summary is a sum by rate, not a recompute.

Which state split applies is decided from the seller's state and the place of supply; when
either is unknown a person decides it, never a guess.
"""

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator

# Every rate that can be charged: the 22 Sep 2025 slabs (5, 18, 40), the legacy 12 and 28 kept
# for older and special items, nil, and the special rates for precious stones and metals.
RATES: tuple[Decimal, ...] = tuple(
    Decimal(r) for r in ("0", "0.1", "0.25", "1.5", "3", "5", "6", "12", "18", "28", "40")
)


def _gst_rate(value: Decimal) -> Decimal:
    if value not in RATES:
        raise ValueError("Choose a GST rate: 0, 0.1, 0.25, 1.5, 3, 5, 6, 12, 18, 28 or 40.")
    return value.quantize(Decimal("0.01"))


# A GST rate as a form or API accepts it: one of RATES, to two places.
GstSlab = Annotated[Decimal, AfterValidator(_gst_rate)]
# The rates most goods and services use since 22 Sep 2025, shown first.
CURRENT_RATES: tuple[Decimal, ...] = tuple(Decimal(r) for r in ("0", "5", "18", "40"))
# Still valid for some items, but most moved: worth a second look.
CHECK_RATES: tuple[Decimal, ...] = (Decimal(12), Decimal(28))

SupplyType = Literal[
    "b2b", "b2c", "sez_with_tax", "sez_lut", "export_with_tax", "export_lut", "deemed_export"
]
SUPPLY_TYPES: dict[str, str] = {
    "b2b": "Business (registered buyer)",
    "b2c": "Consumer (unregistered buyer)",
    "sez_with_tax": "SEZ, with payment of IGST",
    "sez_lut": "SEZ, under LUT (no IGST)",
    "export_with_tax": "Export, with payment of IGST",
    "export_lut": "Export, under LUT (no IGST)",
    "deemed_export": "Deemed export",
}
LUT_LEGEND = {
    "sez_lut": "Supply meant for SEZ under LUT without payment of IGST.",
    "export_lut": "Supply meant for export under LUT without payment of IGST.",
}
Mode = Literal["intra", "inter", "zero"]

# GST state codes (the first two digits of a GSTIN) and their names.
STATES: dict[str, str] = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "96": "Foreign Country",
    "97": "Other Territory",
}
_BY_NAME = {name.casefold(): code for code, name in STATES.items()}
_ALIASES = {
    "orissa": "21",
    "pondicherry": "34",
    "j&k": "01",
    "new delhi": "07",
    "nct of delhi": "07",
    "daman and diu": "26",
    "dadra and nagar haveli": "26",
}


def valid_rate(rate: Decimal) -> bool:
    return rate in RATES


def state_code(gstin: str | None = None, state: str | None = None) -> str | None:
    """The two-digit state code from a GSTIN, else from a state's name or code."""
    if gstin and len(gstin.strip()) >= 2 and gstin.strip()[:2] in STATES:
        return gstin.strip()[:2]
    if not state:
        return None
    text = " ".join(state.split()).casefold()
    if text.isdigit() and text.zfill(2) in STATES:
        return text.zfill(2)
    return _BY_NAME.get(text) or _ALIASES.get(text)


_GSTIN_SHAPE = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# "Foreign Country" is a place of supply, never the start of an Indian registration.
_NOT_A_GSTIN_STATE = {"96"}


def gstin_check_character(first14: str) -> str:
    """The 15th character of a GSTIN, from the first 14 (the published mod-36 checksum)."""
    total = 0
    for i, ch in enumerate(first14):
        product = _BASE36.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _BASE36[(36 - total % 36) % 36]


def gstin_problem(gstin: str) -> str | None:
    """What is wrong with a GSTIN (already upper-cased), in words a person can act on; None if
    it is right."""
    if not _GSTIN_SHAPE.fullmatch(gstin):
        return (
            f"GSTIN {gstin} is not in the right format: 15 characters, like 27AAPFU0939F1ZV "
            "(state code, PAN, entity number, Z, check character)."
        )
    if gstin[:2] not in STATES or gstin[:2] in _NOT_A_GSTIN_STATE:
        return f"GSTIN {gstin} starts with {gstin[:2]}, which is not an Indian state code."
    if gstin_check_character(gstin[:14]) != gstin[14]:
        return f"GSTIN {gstin} has a wrong last character — check it against the GST certificate."
    return None


def state_name(value: str | None) -> str | None:
    """The state's name as the list writes it, from a name, an old name or a code; None when it
    is not a state on the list."""
    code = state_code(None, value)
    return STATES[code] if code else None


def state_label(code: str | None) -> str | None:
    """ "Maharashtra (27)", as a place of supply is written."""
    if not code or code not in STATES:
        return None
    return f"{STATES[code]} ({code})"


def same_state(seller: str | None, buyer: str | None) -> bool | None:
    """True within one state, False across states, None when either side is unknown."""
    if seller is None or buyer is None:
        return None
    return seller == buyer


def mode(supply_type: str, within_state: bool) -> Mode:
    """How tax is charged: CGST + SGST, IGST, or none (LUT)."""
    if supply_type in LUT_LEGEND:
        return "zero"
    if supply_type in ("sez_with_tax", "export_with_tax"):
        return "inter"
    return "intra" if within_state else "inter"


def basis(supply_type: str, within_state: bool, seller_state: str | None) -> str:
    """The sentence that says why this tax applies."""
    m = mode(supply_type, within_state)
    if m == "zero":
        return LUT_LEGEND[supply_type]
    if supply_type in ("sez_with_tax", "export_with_tax"):
        return "SEZ or export supply: IGST"
    if m == "intra":
        return (
            f"Within {seller_state}: CGST + SGST"
            if seller_state
            else "Within the state: CGST + SGST"
        )
    return "Across states: IGST"


def round_paise(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def gross(quantity: Decimal, unit_price_paise: int) -> int:
    return round_paise(quantity * unit_price_paise)


def line_discount(gross_paise: int, kind: str, value: Decimal) -> int:
    """A line's own discount in paise: a percentage of its gross, or an amount in rupees. Never
    more than the line is worth."""
    if value <= 0:
        return 0
    off = round_paise(gross_paise * value / 100) if kind == "pct" else round_paise(value * 100)
    return min(off, gross_paise)


def share(total: int, bases: list[int]) -> list[int]:
    """Splits `total` paise across lines in proportion to `bases`, adding up exactly (largest
    remainder; ties go to the earlier line)."""
    whole = sum(bases)
    if total <= 0 or whole <= 0:
        return [0] * len(bases)
    total = min(total, whole)
    exact = [Decimal(total) * b / whole for b in bases]
    floors = [int(e) for e in exact]
    left = total - sum(floors)
    order = sorted(range(len(bases)), key=lambda i: (-(exact[i] - floors[i]), i))
    for i in order[:left]:
        floors[i] += 1
    return floors


@dataclass(frozen=True)
class LineTax:
    taxable: int
    cgst: int
    sgst: int
    igst: int

    @property
    def tax(self) -> int:
        return self.cgst + self.sgst + self.igst


def line_tax(taxable: int, rate: Decimal, how: Mode) -> LineTax:
    if how == "zero" or rate <= 0:
        return LineTax(taxable, 0, 0, 0)
    if how == "intra":
        half = round_paise(Decimal(taxable) * rate / 200)
        return LineTax(taxable, half, half, 0)
    return LineTax(taxable, 0, 0, round_paise(Decimal(taxable) * rate / 100))


@dataclass(frozen=True)
class RateRow:
    rate: Decimal
    taxable: int
    cgst: int
    sgst: int
    igst: int


@dataclass(frozen=True)
class Totals:
    taxable: int
    cgst: int
    sgst: int
    igst: int
    by_rate: list[RateRow] = field(default_factory=list)

    @property
    def tax(self) -> int:
        return self.cgst + self.sgst + self.igst

    @property
    def total(self) -> int:
        return self.taxable + self.tax


def totals(lines: list[tuple[int, Decimal]], how: Mode) -> tuple[list[LineTax], Totals]:
    """Each line's tax and the document's totals, from (taxable paise, rate) per line."""
    taxes = [line_tax(taxable, rate, how) for taxable, rate in lines]
    rows: dict[Decimal, list[int]] = {}
    for (_, rate), t in zip(lines, taxes, strict=True):
        acc = rows.setdefault(rate.normalize(), [0, 0, 0, 0])
        acc[0] += t.taxable
        acc[1] += t.cgst
        acc[2] += t.sgst
        acc[3] += t.igst
    return taxes, Totals(
        taxable=sum(t.taxable for t in taxes),
        cgst=sum(t.cgst for t in taxes),
        sgst=sum(t.sgst for t in taxes),
        igst=sum(t.igst for t in taxes),
        by_rate=[RateRow(r, *v) for r, v in sorted(rows.items())],
    )


@dataclass(frozen=True)
class Priced:
    """One quote line priced: what it is worth before and after its discounts."""

    gross: int
    line_discount: int
    quote_discount: int
    taxable: int


def price_lines(
    lines: list[tuple[str, Decimal, int, str, Decimal]], quote_discount: int
) -> list[Priced]:
    """(kind, quantity, unit price paise, discount kind, discount value) per line, and the
    quote-level discount in paise, shared across item lines (not charges) before tax."""
    grosses = [gross(q, p) for _, q, p, _, _ in lines]
    own = [line_discount(g, dk, dv) for g, (_, _, _, dk, dv) in zip(grosses, lines, strict=True)]
    bases = [
        (g - d) if kind == "item" else 0
        for g, d, (kind, *_) in zip(grosses, own, lines, strict=True)
    ]
    shares = share(quote_discount, bases)
    return [Priced(g, d, s, g - d - s) for g, d, s in zip(grosses, own, shares, strict=True)]


def rupees(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(Decimal("0.01"))


def money(paise: int) -> str:
    return format(rupees(paise), ".2f")


def to_paise(value: Decimal) -> int:
    return round_paise(value * 100)


# Kept for older callers: the price of one unit after a percentage discount, in paise.
def rate_paise(unit_price: Decimal, discount_pct: Decimal) -> int:
    return round_paise(unit_price * 100 * (100 - discount_pct) / 100)


@dataclass(frozen=True)
class Line:
    """A deal pricing line (rupees), priced the way a quote line is."""

    quantity: Decimal
    unit_price: Decimal
    discount_pct: Decimal
    gst_rate: Decimal


def line_taxable(line: Line) -> int:
    g = gross(line.quantity, to_paise(line.unit_price))
    return g - line_discount(g, "pct", line.discount_pct)
