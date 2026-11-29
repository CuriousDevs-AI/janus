"""Portals without a public API: JustDial's staff-configured push, the same kind of push some
property and education portals switch on for paid packages, and their enquiry emails.

None of these publishes a specification, so everything here is tolerant by design:

* Push (JustDial, and Sulekha, 99acres, MagicBricks, Housing.com, Shiksha, CollegeDekho where
  their staff set one up): GET with a query string, or POST as a form or JSON (one object or a
  list), with the field names seen in public integrations. JustDial's, from receivers that
  several CRMs publish (LeadSquared https://help.leadsquared.com/integrate-justdial-with-leadsquared/
  says JustDial is set up with GET; Kylas
  https://support.kylas.io/portal/en/kb/articles/how-to-integrate-justdial-to-get-leads-in-kylas-crm
  and Brixi describe the account-manager setup): leadid, leadtype, prefix, name, mobile, phone,
  email, date, time, category, city, area, brancharea, dncmobile, dncphone, company, pincode,
  branchpin, parentid. Receivers answer 200 "RECEIVED", duplicates too.
* Email: the portal's enquiry email forwarded to the account's own Janus address. Each portal
  has a reader for the labels its mails tend to use; an unknown layout still becomes a lead when
  a phone number or email can be found in it, flagged "check mapping" with the text kept.
"""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from janus_api.plugins.marketplaces.common import Lead, email_ok, one_line, raw_record, text

IST = ZoneInfo("Asia/Kolkata")

# ── Push ─────────────────────────────────────────────────────────────────────────────────────

ALIASES: dict[str, tuple[str, ...]] = {
    "id": (
        "leadid",
        "lead_id",
        "leadId",
        "enquiry_id",
        "enquiryid",
        "query_id",
        "queryid",
        "inquiry_id",
        "id",
        "TblId",
        "response_id",
    ),
    "name": (
        "name",
        "leadname",
        "lead_name",
        "customer_name",
        "customername",
        "caller_name",
        "full_name",
        "fullname",
        "contact_name",
        "student_name",
        "Name",
    ),
    "prefix": ("prefix", "salutation"),
    "phone": (
        "mobile",
        "mobileno",
        "mobile_no",
        "mobile_number",
        "lead_phone",
        "phone",
        "phoneno",
        "phone_number",
        "contact",
        "contact_no",
        "caller_number",
        "customer_mobile",
        "Mobile",
        "Phone",
    ),
    "email": ("email", "emailid", "email_id", "lead_email", "customer_email", "Email"),
    "company": ("company", "company_name", "companyname"),
    "city": ("city", "lead_city", "customer_city", "City"),
    "area": ("area", "brancharea", "locality", "location", "branch_area"),
    "state": ("state", "State"),
    "pincode": ("pincode", "pin", "zip", "branchpin", "postal_code"),
    "category": ("category", "service", "category_name", "stream"),
    "product": (
        "project_name",
        "property",
        "property_name",
        "course",
        "course_name",
        "product",
        "requirement_type",
    ),
    "message": ("message", "requirement", "remarks", "comments", "query", "enquiry", "details"),
    "date": ("date", "enquiry_date", "lead_date", "created_at", "datetime"),
    "time": ("time", "enquiry_time", "lead_time"),
    "type": ("leadtype", "lead_type", "type", "source"),
}

NAMES = {
    "justdial": "JustDial",
    "exportersindia": "ExportersIndia",
    "sulekha": "Sulekha",
    "99acres": "99acres",
    "magicbricks": "MagicBricks",
    "housing": "Housing.com",
    "shiksha": "Shiksha",
    "collegedekho": "CollegeDekho",
    "email_portal": "Portal",
}


def _pick(record: dict[str, object], field: str) -> str:
    lowered = {str(k).casefold(): v for k, v in record.items()}
    for alias in ALIASES[field]:
        value = record.get(alias, lowered.get(alias.casefold()))
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            found = one_line(value, 500)
            if found:
                return found
    return ""


def _stamp(day: str, clock: str) -> datetime | None:
    raw = f"{day} {clock}".strip()
    if re.fullmatch(r"\d{10}", raw):
        return datetime.fromtimestamp(int(raw), IST)
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(raw[:19], fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def read_push(provider: str, record: dict[str, object]) -> Lead:
    name = _pick(record, "name")
    prefix = _pick(record, "prefix")
    if prefix and name and not name.casefold().startswith(prefix.casefold()):
        name = f"{prefix} {name}"
    day, clock = _pick(record, "date"), _pick(record, "time")
    lead = Lead(
        provider=provider,
        provider_id=_pick(record, "id"),
        name=name,
        phones=[_pick(record, "phone")]
        + [one_line(record.get(k), 64) for k in ("phone", "landline", "alt_mobile")],
        emails=[_pick(record, "email")],
        company=_pick(record, "company"),
        city=_pick(record, "city"),
        state=_pick(record, "state"),
        pincode=_pick(record, "pincode"),
        product=_pick(record, "product"),
        category=_pick(record, "category"),
        message=text(_pick(record, "message"), 2500),
        enquiry_type=_pick(record, "type"),
        enquiry_at=_stamp(day, clock),
        raw=raw_record(record),
    )
    area = _pick(record, "area")
    if area:
        lead.details.append(("Area", area))
    if str(record.get("dncmobile", "")).strip() == "1":
        lead.details.append(("Do not call", "the mobile number is on the DND list"))
    if not lead.city and area:
        lead.city = area
    return lead


def push_key(provider: str, lead: Lead) -> str:
    """The portal's own lead id; without one, the same person at the same moment."""
    if lead.provider_id:
        basis = f"id:{lead.provider_id}"
    else:
        moment = lead.enquiry_at.isoformat() if lead.enquiry_at else ""
        who = (lead.phones[0] if lead.phones else "") or (lead.emails[0] if lead.emails else "")
        basis = f"who:{re.sub(r'[^0-9a-z@.]', '', who.casefold())}:{moment}:{lead.message[:200]}"
    return f"{provider}:" + hashlib.sha256(basis.encode()).hexdigest()


# ── Email ────────────────────────────────────────────────────────────────────────────────────

# Label words (lower case, without punctuation) → Janus field. Shared by every portal reader;
# each portal adds its own words below.
LABELS: dict[str, str] = {
    "name": "name",
    "buyer name": "name",
    "buyer": "name",
    "customer name": "name",
    "contact person": "name",
    "contact name": "name",
    "full name": "name",
    "sender name": "name",
    "student name": "name",
    "candidate name": "name",
    "enquirer name": "name",
    "mobile": "phone",
    "mobile no": "phone",
    "mobile number": "phone",
    "phone": "phone",
    "phone no": "phone",
    "phone number": "phone",
    "contact": "phone",
    "contact no": "phone",
    "contact number": "phone",
    "mob": "phone",
    "email": "email",
    "email id": "email",
    "e-mail": "email",
    "email address": "email",
    "company": "company",
    "company name": "company",
    "organisation": "company",
    "organization": "company",
    "city": "city",
    "location": "city",
    "locality": "area",
    "area": "area",
    "state": "state",
    "country": "country",
    "pincode": "pincode",
    "pin code": "pincode",
    "requirement": "message",
    "message": "message",
    "enquiry": "message",
    "enquiry details": "message",
    "query": "message",
    "comments": "message",
    "description": "message",
    "product": "product",
    "product name": "product",
    "product/service": "product",
    "service": "category",
    "category": "category",
    "subject": "subject",
    "lead id": "id",
    "enquiry id": "id",
    "inquiry id": "id",
    "query id": "id",
    "property": "product",
    "property id": "property_id",
    "property name": "product",
    "project": "product",
    "project name": "product",
    "budget": "budget",
    "course": "product",
    "course interested": "product",
    "interested course": "product",
    "course name": "product",
    "stream": "category",
    "specialization": "category",
    "college": "institute",
    "institute": "institute",
    "quantity": "quantity",
}

# "Name: Asha", "Mobile | 98…", "City - Pune"; a label alone on its line (an HTML table turned
# into text) takes the next line as its value.
_COLON = re.compile(r"^\s*[*•]?\s*([A-Za-z][A-Za-z /\-.()']{0,40}?)\s*[:|]\s*(.*?)\s*$")
_DASH = re.compile(r"^\s*[*•]?\s*([A-Za-z][A-Za-z /.()']{0,40}?)\s+[-–]\s+(.+?)\s*$")
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?([6-9]\d{4}[\s-]?\d{5})(?!\d)")
_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


@dataclass
class Mail:
    sender: str
    subject: str
    text: str
    message_id: str
    sent_at: str = ""


@dataclass
class Portal:
    key: str
    name: str
    # Domains its enquiry emails come from (used to skip the portal's own addresses).
    domains: tuple[str, ...]
    extra_labels: dict[str, str]
    # Subject patterns that carry the requirement ("Enquiry for Steel Pipes").
    subject_product: tuple[re.Pattern[str], ...] = ()


PORTALS: dict[str, Portal] = {
    "exportersindia": Portal(
        "exportersindia",
        "ExportersIndia",
        ("exportersindia.com",),
        {"buyer details": "name", "buyer's name": "name", "buyer country": "country"},
        (re.compile(r"(?:enquiry|inquiry|requirement)\s+(?:for|of)\s+(.+)", re.I),),
    ),
    "sulekha": Portal(
        "sulekha",
        "Sulekha",
        ("sulekha.com", "sulekha.net"),
        {"service required": "category", "need": "message", "preferred time": "when"},
        (re.compile(r"(?:lead|enquiry|requirement)\s+for\s+(.+)", re.I),),
    ),
    "99acres": Portal(
        "99acres",
        "99acres",
        ("99acres.com",),
        {"interested in": "product", "property details": "product", "user type": "type"},
        (re.compile(r"(?:response|enquiry|interest)\s+(?:on|for)\s+(?:your\s+)?(.+)", re.I),),
    ),
    "magicbricks": Portal(
        "magicbricks",
        "MagicBricks",
        ("magicbricks.com",),
        {"interested in": "product", "property for": "type"},
        (re.compile(r"(?:response|enquiry|lead)\s+(?:on|for)\s+(?:your\s+)?(.+)", re.I),),
    ),
    "housing": Portal(
        "housing",
        "Housing.com",
        ("housing.com",),
        {"interested in": "product"},
        (re.compile(r"(?:lead|enquiry|interest)\s+(?:on|for)\s+(.+)", re.I),),
    ),
    "shiksha": Portal(
        "shiksha",
        "Shiksha",
        ("shiksha.com",),
        {"desired course": "product", "preferred location": "city", "exam": "exam"},
        (re.compile(r"(?:enquiry|lead|response)\s+for\s+(.+)", re.I),),
    ),
    "collegedekho": Portal(
        "collegedekho",
        "CollegeDekho",
        ("collegedekho.com",),
        {"preferred course": "product", "level": "level", "exam": "exam"},
        (re.compile(r"(?:enquiry|lead|response)\s+for\s+(.+)", re.I),),
    ),
    "email_portal": Portal("email_portal", "Portal", (), {}),
}

# Fields that go into the requirement as "Label: value".
DETAIL_WORDS = {
    "area": "Area",
    "budget": "Budget",
    "property_id": "Property ID",
    "institute": "Institute",
    "quantity": "Quantity",
    "country": "Country",
    "type": "Looking to",
    "when": "Preferred time",
    "exam": "Exam",
    "level": "Level",
}

Reader = Callable[[Mail], Lead]


def _label(raw: str, labels: dict[str, str]) -> str | None:
    label = re.sub(r"[^a-z/' -]", "", raw.casefold()).strip()
    return labels.get(label) or labels.get(label.rstrip("s"))


def _labelled(lines: list[str], labels: dict[str, str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for index, line in enumerate(lines):
        match = _COLON.match(line) or _DASH.match(line)
        if match:
            field, value = _label(match.group(1), labels), match.group(2).strip()
        else:
            field, value = _label(line, labels), ""
        if field and not value and index + 1 < len(lines):
            following = lines[index + 1].strip()
            if not (_COLON.match(following) and _label(following.split(":")[0], labels)):
                value = following
        if field and value and field not in found and value.casefold() not in ("na", "n/a", "-"):
            found[field] = value[:500]
    return found


def read_email(provider: str, mail: Mail) -> Lead:
    """Any portal's enquiry email, read by its labels; the layout is flagged when uncertain."""
    portal = PORTALS.get(provider, PORTALS["email_portal"])
    body = text(mail.text, 20000)
    lines = body.split("\n")
    labels = {**LABELS, **portal.extra_labels}
    found = _labelled(lines, labels)
    subject = re.sub(r"^\s*((fwd?|fw|re)\s*:\s*)+", "", mail.subject, flags=re.I).strip()
    own = {portal_domain for portal_domain in portal.domains}

    def not_portal(address: str) -> bool:
        domain = address.rsplit("@", 1)[-1].casefold()
        local = address.split("@", 1)[0].casefold()
        return not any(domain.endswith(d) for d in own) and not re.match(
            r"(no-?reply|donotreply|alerts?|notifications?|leads?|info|support)$", local
        )

    phones = [found["phone"]] if found.get("phone") else []
    emails = [found["email"]] if found.get("email") and email_ok(found["email"]) else []
    confident = bool(phones or emails)
    if not phones:
        phones = [m.group(0) for m in _PHONE.finditer(body)][:2]
    if not emails:
        emails = [m for m in _MAIL.findall(body) if not_portal(m) and email_ok(m)][:2]
    product = found.get("product", "")
    if not product:
        for pattern in portal.subject_product:
            hit = pattern.search(subject)
            if hit:
                product = hit.group(1).strip()[:200]
                break
    lead = Lead(
        provider=provider,
        provider_id=found.get("id", ""),
        name=found.get("name", ""),
        phones=phones,
        emails=emails,
        company=found.get("company", ""),
        city=found.get("city", ""),
        state=found.get("state", ""),
        pincode=found.get("pincode", ""),
        subject=subject,
        product=product,
        category=found.get("category", ""),
        message=found.get("message", ""),
        enquiry_type="Email enquiry",
        check_mapping=not confident or not found.get("name"),
        raw={"from": mail.sender, "subject": mail.subject[:500], "text": body[:10000]},
    )
    for field, label in DETAIL_WORDS.items():
        if found.get(field):
            lead.details.append((label, found[field]))
    if lead.check_mapping:
        # Keep the whole mail: the team reads it, and the admin sees which layout to report.
        lead.message = body[:2500]
    return lead


def email_key(provider: str, lead: Lead, mail: Mail) -> str:
    basis = f"id:{lead.provider_id}" if lead.provider_id else f"mail:{mail.message_id}"
    return f"{provider}:" + hashlib.sha256(basis.encode()).hexdigest()
