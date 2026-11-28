"""GST on quotes, worked out the way Finance works out an invoice, so the two always agree.

Per line: the rate after discount in paise, the taxable value (quantity x rate), and the tax at the
line's slab, each rounded to the paisa. Within one state the tax is split CGST and SGST (an odd
paisa goes to SGST); across states it is IGST. Which applies is decided by the seller's state and
the buyer's place of supply; when either is unknown, a person decides it, never a guess.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

SLABS = (0, 3, 5, 12, 18, 28)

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


def same_state(seller: str | None, buyer: str | None) -> bool | None:
    """True within one state, False across states, None when either side is unknown."""
    if seller is None or buyer is None:
        return None
    return seller == buyer


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rate_paise(unit_price: Decimal, discount_pct: Decimal) -> int:
    """The price of one unit after discount, in paise."""
    return _round(unit_price * 100 * (100 - discount_pct) / 100)


@dataclass(frozen=True)
class Line:
    quantity: Decimal
    unit_price: Decimal
    discount_pct: Decimal
    gst_rate: int


@dataclass(frozen=True)
class Totals:
    taxable: int
    cgst: int
    sgst: int
    igst: int

    @property
    def total(self) -> int:
        return self.taxable + self.cgst + self.sgst + self.igst


def line_taxable(line: Line) -> int:
    return _round(line.quantity * rate_paise(line.unit_price, line.discount_pct))


def totals(lines: list[Line], within_state: bool) -> Totals:
    """Paise. The same rounding as Finance's invoice totals."""
    taxable = tax = 0
    for line in lines:
        value = line_taxable(line)
        taxable += value
        tax += _round(Decimal(value) * line.gst_rate / 100)
    if within_state:
        cgst = _round(Decimal(tax) / 2)
        return Totals(taxable, cgst, tax - cgst, 0)
    return Totals(taxable, 0, 0, tax)


def rupees(paise: int) -> Decimal:
    return (Decimal(paise) / 100).quantize(Decimal("0.01"))
