"""Finding a phone number the way people type or read it."""

import re

# What a typed phone number is made of: digits and the marks people write between them.
_PHONE_TEXT = re.compile(r"\+?[\d\s().\-]+")


def phone_like(query: str) -> str:
    """The LIKE pattern for a phone stored as E.164 (+919876541201), from a search as typed or
    as Janus shows it: "98765 41201", "+91 98765-41201", "098765 41201", "(98765) 412". Text that
    is not a phone number is matched as typed."""
    text = query.strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) < 3 or not _PHONE_TEXT.fullmatch(text):
        return f"%{text}%"
    # The country code (+91, or 91 before a full 10-digit number) and a trunk 0 are not part of
    # the number as stored after "+91".
    if text.startswith("+91") or (len(digits) > 10 and digits.startswith("91")):
        digits = digits[2:]
    elif text.startswith("+"):
        return f"%{digits}%"
    elif digits.startswith("0"):
        digits = digits.lstrip("0")
    return f"%{digits}%"


def typed_forms(phone: str) -> list[str]:
    """The digits of a phone stored as E.164, each way people type it: an Indian number also
    without its country code or with a trunk 0; any number with 00 for the plus."""
    digits = re.sub(r"\D", "", phone)
    if not digits:
        return []
    forms = [digits, f"00{digits}"]
    if len(digits) == 12 and digits.startswith("91"):
        forms += [digits[2:], f"0{digits[2:]}"]
    return forms


def phone_shown(phone: str | None) -> str:
    """A stored number as Janus shows it everywhere ("+91 98765 41234"), the same way as
    formatPhone in lib/phone.ts; a number in another shape is shown as stored."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 10:
        return f"+91 {digits[:5]} {digits[5:]}"
    if phone.strip().startswith("+") and len(digits) > 10:
        return f"+{digits[:-10]} {digits[-10:-5]} {digits[-5:]}"
    return phone.strip()
