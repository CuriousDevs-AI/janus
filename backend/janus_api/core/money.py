"""Money as people in India write it.

All money on the server is either Decimal (CRM: rupees with 2 decimals) or int (Finance: paise).
Never float. Convert only through this module.
"""

from decimal import ROUND_HALF_UP, Decimal


def inr_exact(paise: int) -> str:
    """An exact amount in Indian grouping: 18500000 paise as ₹1,85,000 and 50 paise as ₹0.50."""
    sign = "−" if paise < 0 else ""
    whole, part = divmod(abs(paise), 100)
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    groups = [head[max(0, end - 2) : end] for end in range(len(head), 0, -2)][::-1]
    grouped = ",".join([*groups, tail]) if head else tail
    return f"{sign}₹{grouped}" + (f".{part:02d}" if part else "")


def rupees_to_paise(rupees: Decimal) -> int:
    return int((rupees * 100).to_integral_value(ROUND_HALF_UP))


def paise_to_rupees(paise: int) -> Decimal:
    return Decimal(paise) / 100


def csv_rupees(value: Decimal | int | float) -> str:
    """Rupees for a CSV cell, exact to the paisa ("10000.00"): a float from a sum would otherwise
    read 1687920.0000000002, and a Decimal 10000.0."""
    return f"{Decimal(str(value)).quantize(Decimal('0.01'))}"


def fmt(d: Decimal | int) -> str:
    """Format a Decimal as a string with two decimal places, for JSON."""
    return format(Decimal(d), ".2f")
