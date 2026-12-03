"""Checking a GSTIN: its shape, its state code and its check character.

A GSTIN is 15 characters: the two-digit state code, the holder's PAN, the entity number (1-9 or a
letter), "Z", and a check character computed from the first 14 (mod 36, alternate weights 1 and 2).
"""

import re

from janus_api.core.gst import STATES

CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SHAPE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
# States and union territories a business registers in (not "Foreign Country" or "Other").
REGISTRABLE = {code: name for code, name in STATES.items() if code not in {"96", "97"}}


def check_character(first14: str) -> str:
    total = 0
    for index, char in enumerate(first14):
        product = CHARSET.index(char) * (1 if index % 2 == 0 else 2)
        total += product // 36 + product % 36
    return CHARSET[(36 - total % 36) % 36]


def problem(gstin: str, state_code: str | None = None) -> str | None:
    """Why this GSTIN is not valid, in words, or None when it is."""
    if len(gstin) != 15:
        return "A GSTIN has 15 characters."
    if not SHAPE.match(gstin):
        return "This is not the shape of a GSTIN: state code, PAN, entity number, Z, check."
    if gstin[:2] not in REGISTRABLE:
        return f"{gstin[:2]} is not a GST state code."
    if state_code and gstin[:2] != state_code:
        return (
            f"This GSTIN is registered in {REGISTRABLE[gstin[:2]]} ({gstin[:2]}), "
            f"not {REGISTRABLE.get(state_code, state_code)}."
        )
    if check_character(gstin[:14]) != gstin[14]:
        return "The last character does not match: check the GSTIN for a typing mistake."
    return None
