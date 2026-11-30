"""What every marketplace lead becomes before it enters the pipeline.

Each provider's record is turned into one flat payload: Janus's own field names at the top level
(name, phone, email, company, requirement, campaign, city, state, pincode, product, category,
enquiry_type, provider_id, enquiry_at) and the provider's original record, untouched, under
"raw". The default mapping reads the Janus names; an admin can point any target at a raw field
("raw.SENDER_COMPANY") in Lead Sources, and route filters can test either ("city", "product").
"""

import re
from dataclasses import dataclass, field
from datetime import datetime

import phonenumbers

# The CRM keeps a phone number only when it is a real one; a masked or broken number is kept in
# the requirement text instead, so the lead is still created from the email.
_EMAIL = re.compile(r"^[^@\s<>()\[\],;:\"]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
_SPACE = re.compile(r"[ \t\r\f\v]+")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def text(value: object, limit: int = 1000) -> str:
    """A clean single value: strings, numbers; never None. Control characters and NUL go."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    value = _CONTROL.sub(" ", value.replace("\\n", "\n").replace("\\t", " "))
    lines = [_SPACE.sub(" ", line).strip() for line in value.split("\n")]
    return "\n".join(line for line in lines if line).strip()[:limit]


def one_line(value: object, limit: int = 200) -> str:
    return " ".join(text(value, limit * 2).split())[:limit]


def phone_e164(value: object, region: str = "IN") -> str | None:
    raw = one_line(value, 64)
    if not raw or not re.search(r"\d{6,}", raw.replace("-", "").replace(" ", "")):
        return None
    try:
        number = phonenumbers.parse(raw, (region or "IN").upper()[:2])
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number) or number.extension:
        return None
    return str(phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164))


def email_ok(value: object) -> str | None:
    raw = one_line(value, 254).strip("<>").casefold()
    return raw if raw and _EMAIL.match(raw) else None


@dataclass
class Lead:
    """One enquiry in Janus's words, built by each provider's reader."""

    provider: str
    provider_id: str = ""
    name: str = ""
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    company: str = ""
    address: str = ""
    city: str = ""
    state: str = ""
    pincode: str = ""
    country: str = "IN"
    subject: str = ""
    product: str = ""
    category: str = ""
    message: str = ""
    enquiry_type: str = ""
    enquiry_at: datetime | None = None
    # Lines shown with the requirement (call length, budget, course …) as "Label: value".
    details: list[tuple[str, str]] = field(default_factory=list)
    # Set when Janus could not be sure it read the layout (unknown email formats).
    check_mapping: bool = False
    raw: dict[str, object] = field(default_factory=dict)

    def payload(self, source_name: str) -> dict[str, object]:
        region = self.country if re.fullmatch(r"[A-Za-z]{2}", self.country or "") else "IN"
        good_phones: list[str] = []
        bad_phones: list[str] = []
        for candidate in self.phones:
            number = phone_e164(candidate, region)
            if number and number not in good_phones:
                good_phones.append(number)
            elif not number and one_line(candidate, 64):
                bad_phones.append(one_line(candidate, 64))
        good_emails: list[str] = []
        for candidate in self.emails:
            address = email_ok(candidate)
            if address and address not in good_emails:
                good_emails.append(address)
        lines: list[str] = []
        if self.check_mapping:
            lines.append(
                "Check mapping: Janus could not read this enquiry's layout for certain. "
                "The original text is below."
            )
        if self.subject:
            lines.append(f"Subject: {one_line(self.subject, 300)}")
        if self.product:
            lines.append(f"Product: {one_line(self.product, 200)}")
        if self.category and self.category != self.product:
            lines.append(f"Category: {one_line(self.category, 200)}")
        if self.message:
            lines.append(text(self.message, 2500))
        place = ", ".join(p for p in (self.city, self.state) if p)
        if self.pincode:
            place = f"{place} {self.pincode}".strip()
        if place:
            lines.append(f"Location: {place}")
        if self.address and self.address not in place:
            lines.append(f"Address: {one_line(self.address, 300)}")
        for label, value in self.details:
            if value:
                lines.append(f"{label}: {one_line(value, 300)}")
        if good_phones[1:]:
            lines.append("Other phone: " + ", ".join(good_phones[1:]))
        if bad_phones:
            lines.append("Phone as sent: " + ", ".join(bad_phones))
        if good_emails[1:]:
            lines.append("Other email: " + ", ".join(good_emails[1:]))
        stamp = f" on {self.enquiry_at:%d %b %Y %H:%M}" if self.enquiry_at else ""
        ref = f" {self.provider_id}" if self.provider_id else ""
        kind = f" ({self.enquiry_type})" if self.enquiry_type else ""
        lines.append(f"{source_name} enquiry{ref}{kind}{stamp}.")
        requirement = "\n".join(lines)[:4000]
        campaign = " · ".join(
            p for p in (self.enquiry_type, one_line(self.product or self.category, 150)) if p
        )
        payload: dict[str, object] = {
            "name": one_line(self.name, 160),
            "phone": good_phones[0] if good_phones else "",
            "email": good_emails[0] if good_emails else "",
            "company": one_line(self.company, 200),
            "requirement": requirement,
            "campaign": campaign[:200],
            "city": one_line(self.city, 120),
            "state": one_line(self.state, 120),
            "pincode": one_line(self.pincode, 20),
            "product": one_line(self.product, 200),
            "category": one_line(self.category, 200),
            "enquiry_type": self.enquiry_type,
            "provider_id": self.provider_id,
            "enquiry_at": self.enquiry_at.isoformat() if self.enquiry_at else "",
            "check_mapping": "yes" if self.check_mapping else "",
            "raw": self.raw,
        }
        if not good_phones and not good_emails and bad_phones:
            # Nothing else to reach them by: keep the number as sent so the sync log says
            # "The phone number is not a valid number" instead of losing the enquiry quietly.
            payload["phone"] = bad_phones[0]
        return payload


def jsonable(value: object, depth: int = 0) -> object:
    """A provider record made safe for JSONB (strings, numbers, lists, objects; no NUL)."""
    if depth > 8:
        return None
    if isinstance(value, str):
        return value.replace("\x00", "")[:10000]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, dict):
        return {str(k)[:200]: jsonable(v, depth + 1) for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple)):
        return [jsonable(v, depth + 1) for v in list(value)[:200]]
    return str(value)[:1000]


def raw_record(record: dict[str, object]) -> dict[str, object]:
    clean = jsonable(record)
    return clean if isinstance(clean, dict) else {}
