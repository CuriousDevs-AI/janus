"""What can be imported: the objects, the Janus fields each column can fill, the column names other
systems (and people typing in Hindi or Hinglish) use for them, and how to export from each system.

Header matching ignores case, spaces, punctuation and the Devanagari nukta, so "Phone No.",
"phone_no", "PHONE NO" and "फ़ोन नं" all compare equal to their plain forms.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

Object = Literal["companies", "customers", "leads", "deals", "activities"]
# The order parts are written in: a deal or a note can then find the customer it belongs to.
OBJECT_ORDER: tuple[Object, ...] = ("companies", "customers", "leads", "deals", "activities")
OBJECT_LABEL: dict[str, str] = {
    "companies": "Companies (accounts)",
    "customers": "Customers (contacts)",
    "leads": "Leads",
    "deals": "Deals",
    "activities": "Activities and notes",
}

LABELS: dict[str, str] = {
    "name": "Full name",
    "first_name": "First name",
    "last_name": "Last name",
    "phone": "Phone / mobile",
    "email": "Email",
    "company": "Company",
    "city": "City",
    "state": "State",
    "address": "Address",
    "requirement": "Requirement / enquiry",
    "product": "Product or course",
    "campaign": "Campaign",
    "source_detail": "Lead source (from the old system)",
    "stage": "Stage / status",
    "lost_reason": "Lost reason",
    "follow_up_on": "Next follow-up date",
    "external_id": "Record id in the old system",
    "owner": "Owner (email or name)",
    "created_at": "Created on",
    "notes": "Notes / remarks",
    "gstin": "GSTIN",
    "company_external_id": "Company's id in the old system",
    "industry": "Industry",
    "website": "Website",
    "contact_person": "Contact person",
    "payment_terms": "Payment terms",
    "credit_limit": "Credit limit (₹)",
    "deal_name": "Deal name",
    "amount": "Amount (₹)",
    "close_date": "Expected close date",
    "contact_external_id": "Customer's id in the old system",
    "contact_name": "Customer name",
    "pipeline": "Pipeline (old system)",
    "activity_type": "Type (call, meeting, task, note)",
    "subject": "Subject / title",
    "body": "Details / note text",
    "date": "Date / due",
    "status": "Status (done or open)",
    "related_external_id": "Related record's id in the old system",
    "duration_minutes": "Duration",
    "email_consent": "Agreed to marketing email (yes / no)",
    "whatsapp_consent": "Agreed to WhatsApp messages (yes / no)",
}

FIELDS: dict[str, tuple[str, ...]] = {
    "leads": (
        "name",
        "first_name",
        "last_name",
        "phone",
        "email",
        "company",
        "city",
        "state",
        "requirement",
        "product",
        "campaign",
        "source_detail",
        "stage",
        "lost_reason",
        "follow_up_on",
        "external_id",
        "owner",
        "created_at",
        "notes",
        "email_consent",
        "whatsapp_consent",
    ),
    "customers": (
        "name",
        "first_name",
        "last_name",
        "phone",
        "email",
        "company",
        "company_external_id",
        "gstin",
        "city",
        "state",
        "address",
        "external_id",
        "owner",
        "created_at",
        "notes",
        "email_consent",
        "whatsapp_consent",
    ),
    "companies": (
        "company",
        "gstin",
        "state",
        "city",
        "address",
        "industry",
        "website",
        "phone",
        "email",
        "contact_person",
        "payment_terms",
        "credit_limit",
        "external_id",
        "owner",
        "notes",
    ),
    "deals": (
        "deal_name",
        "amount",
        "stage",
        "close_date",
        "contact_external_id",
        "company_external_id",
        "contact_name",
        "phone",
        "email",
        "company",
        "lost_reason",
        "pipeline",
        "external_id",
        "owner",
        "created_at",
        "notes",
    ),
    "activities": (
        "activity_type",
        "subject",
        "body",
        "date",
        "status",
        "related_external_id",
        "phone",
        "email",
        "duration_minutes",
        "external_id",
        "owner",
    ),
}
# Several columns may fill these; their texts are joined. Any other field takes the first value.
JOINED = {"notes", "requirement", "body", "address"}
# Fields several columns may map to (Phone and Mobile): the first one filled in a row wins.
MULTI = JOINED | {"phone", "email", "related_external_id"}


def key(header: str) -> str:
    """How headers compare: lower case, no spaces or punctuation, no Devanagari nukta."""
    text = unicodedata.normalize("NFD", header.strip().casefold()).replace("़", "")
    text = unicodedata.normalize("NFC", text)
    return re.sub(r"[\W_]+", "", text)


def _words(*items: str) -> tuple[str, ...]:
    return tuple(key(item) for item in items)


# Common names for each field, English first, then Hindi and Hinglish.
COMMON: dict[str, tuple[str, ...]] = {
    "email_consent": _words(
        "email consent", "email opt in", "email optin", "marketing consent", "email marketing"
    ),
    "whatsapp_consent": _words(
        "whatsapp consent", "whatsapp opt in", "whatsapp optin", "wa opt in", "whatsapp permission"
    ),
    "name": _words(
        "name",
        "full name",
        "contact name",
        "customer name",
        "lead name",
        "person name",
        "person - name",
        "student name",
        "naam",
        "grahak naam",
        "नाम",
        "पूरा नाम",
        "ग्राहक का नाम",
        "ग्राहक",
    ),
    "first_name": _words(
        "first name", "firstname", "fname", "given name", "pehla naam", "पहला नाम"
    ),
    "last_name": _words("last name", "lastname", "surname", "lname", "upnaam", "उपनाम"),
    "phone": _words(
        "phone",
        "mobile",
        "mobile no",
        "mobile number",
        "phone number",
        "phone no",
        "contact no",
        "contact number",
        "whatsapp",
        "whatsapp number",
        "whatsapp no",
        "cell",
        "telephone",
        "mob",
        "mobile phone",
        "mobile phone number",
        "work phone",
        "work",
        "phone numbers",
        "person - phone",
        "mobile no.",
        "phone no.",
        "फोन",
        "फ़ोन नंबर",
        "मोबाइल",
        "मोबाइल नंबर",
        "फोन नं",
        "मोबाइल नं",
        "संपर्क",
        "sampark",
        "number",
        "नंबर",
    ),
    "email": _words(
        "email",
        "e-mail",
        "email address",
        "email id",
        "mail",
        "emails",
        "work email",
        "person - email",
        "ईमेल",
        "ईमेल आईडी",
        "ई-मेल",
    ),
    "company": _words(
        "company",
        "company name",
        "business",
        "business name",
        "firm",
        "firm name",
        "organisation",
        "organization",
        "organization - name",
        "account name",
        "account",
        "kampani",
        "कंपनी",
        "कंपनी का नाम",
        "फर्म",
        "फर्म का नाम",
        "व्यापार",
    ),
    "city": _words(
        "city",
        "town",
        "shahar",
        "sheher",
        "शहर",
        "billing city",
        "mailing city",
        "mx_city",
        "district",
        "जिला",
    ),
    "state": _words(
        "state",
        "state/region",
        "rajya",
        "राज्य",
        "billing state",
        "mailing state",
        "mx_state",
        "state name",
        "place of supply",
    ),
    "address": _words(
        "address",
        "billing address",
        "mailing address",
        "street",
        "billing street",
        "mailing street",
        "pata",
        "पता",
        "address line 1",
    ),
    "requirement": _words(
        "requirement",
        "requirements",
        "enquiry",
        "inquiry",
        "message",
        "need",
        "query",
        "zarurat",
        "zaroorat",
        "ज़रूरत",
        "जरूरत",
        "आवश्यकता",
        "enquiry details",
        "requirement name",
    ),
    "product": _words(
        "product",
        "product name",
        "service",
        "item",
        "course",
        "programme",
        "program",
        "product interest",
        "utpad",
        "उत्पाद",
        "कोर्स",
    ),
    "campaign": _words("campaign", "utm campaign", "campaign name", "source campaign", "abhiyan"),
    "source_detail": _words(
        "source",
        "lead source",
        "lead origin",
        "channel",
        "srot",
        "स्रोत",
        "lead source name",
    ),
    "stage": _words(
        "stage",
        "status",
        "lead status",
        "lead stage",
        "prospect stage",
        "lifecycle stage",
        "pipeline stage",
        "deal stage",
        "deal - stage",
        "sthiti",
        "स्थिति",
        "अवस्था",
    ),
    "lost_reason": _words("lost reason", "reason for loss", "loss reason", "closed lost reason"),
    "follow_up_on": _words(
        "follow up",
        "follow up date",
        "next follow up",
        "next follow up date",
        "callback date",
        "follow-up date",
        "next action date",
    ),
    "external_id": _words("id", "record id", "lead id", "prospect id", "prospectid", "zoho id"),
    "owner": _words(
        "owner",
        "lead owner",
        "contact owner",
        "deal owner",
        "account owner",
        "assigned to",
        "company owner",
        "record owner",
        "salesperson",
        "sales person",
        "sales rep",
        "sales owner",
        "executive",
        "counsellor",
        "counselor",
        "owner name",
        "owner email",
        "assignee",
        "responsible person",
        "deal - owner",
        "ज़िम्मेदार",
        "जिम्मेदार",
        "प्रभारी",
    ),
    "created_at": _words(
        "created time",
        "created on",
        "created at",
        "created date",
        "create date",
        "createdate",
        "date created",
        "registered on",
        "lead date",
        "enquiry date",
    ),
    "notes": _words(
        "notes",
        "note",
        "remarks",
        "remark",
        "comments",
        "comment",
        "description",
        "tippani",
        "टिप्पणी",
        "opening balance",
        "under",
    ),
    "gstin": _words(
        "gstin",
        "gst",
        "gst no",
        "gst number",
        "gstin/uin",
        "gstin uin",
        "gst in",
        "जीएसटी",
        "जीएसटीआईएन",
        "gst registration number",
    ),
    "company_external_id": _words("account id", "company id", "organization id"),
    "industry": _words("industry", "sector", "udyog", "उद्योग"),
    "website": _words("website", "web", "url", "domain", "company domain name"),
    "contact_person": _words("contact person", "contact person name", "संपर्क व्यक्ति"),
    "payment_terms": _words("payment terms", "credit period", "credit days"),
    "credit_limit": _words("credit limit"),
    "deal_name": _words(
        "deal name",
        "opportunity name",
        "deal",
        "opportunity",
        "deal - title",
        "deal title",
    ),
    "amount": _words(
        "amount",
        "value",
        "deal value",
        "deal - value",
        "expected revenue",
        "revenue",
        "deal amount",
        "opportunity amount",
        "rashi",
        "राशि",
        "मूल्य",
    ),
    "close_date": _words(
        "closing date",
        "close date",
        "expected close date",
        "expected close",
        "deal - expected close date",
    ),
    "contact_external_id": _words("contact id", "person id", "customer id"),
    "contact_name": _words("contact name", "customer name", "person - name", "contact"),
    "pipeline": _words("pipeline"),
    "activity_type": _words("activity type", "type", "event name", "activity", "kind"),
    "subject": _words("subject", "title", "note title", "event title"),
    "body": _words(
        "body",
        "note content",
        "description",
        "content",
        "notes",
        "note",
        "details",
        "notable event description",
    ),
    "date": _words(
        "date",
        "due date",
        "start time",
        "call time",
        "call start time",
        "start date time",
        "start datetime",
        "activity date",
        "timestamp",
        "created on",
        "created time",
    ),
    "status": _words("status", "task status", "activity status"),
    "related_external_id": _words(
        "related id",
        "parent id",
        "what id",
        "who id",
        "related prospect id",
        "lead id",
        "contact id",
        "deal id",
    ),
    "duration_minutes": _words("duration", "call duration", "duration in minutes"),
}

# A word that means something else on one object ("name" on a deal is the deal's name).
OVERRIDES: dict[str, dict[str, str]] = {
    "companies": {
        key(w): "company"
        for w in (
            "name",
            "name of ledger",
            "ledger name",
            "ledger",
            "particulars",
            "party name",
            "party",
            "account name",
            "company name",
            "organization - name",
        )
    }
    | {key(w): "phone" for w in ("phone no.", "mobile no.")}
    | {key("contact name"): "contact_person"},
    "customers": {key("account id"): "company_external_id", key("account name"): "company"},
    "deals": {
        key("name"): "deal_name",
        key("status"): "stage",
        key("contact id"): "contact_external_id",
        key("account id"): "company_external_id",
        key("account name"): "company",
        key("description"): "notes",
        key("lead id"): "contact_external_id",
        key("prospect id"): "contact_external_id",
        key("opportunity id"): "external_id",
        key("opportunity name"): "deal_name",
    },
    "activities": {
        key("description"): "body",
        key("notes"): "body",
        key("note"): "body",
        key("status"): "status",
        key("created on"): "date",
        key("created time"): "date",
    },
    "leads": {key("description"): "requirement"},
}


def guess(obj: str, header: str) -> str:
    """The Janus field a column most likely fills on this object, or "" to leave it out."""
    k = key(header)
    if not k:
        return ""
    over = OVERRIDES.get(obj, {}).get(k)
    if over:
        return over
    allowed = FIELDS.get(obj, ())
    for name in allowed:
        if k in COMMON.get(name, ()):
            return name
    return ""


@dataclass(frozen=True)
class System:
    key: str
    name: str
    objects: tuple[Object, ...]
    # How to get the file out of the old system, step by step.
    export_steps: tuple[str, ...] = ()
    # Exact column names (compared with key()) this system's export uses, per object.
    columns: dict[str, dict[str, str]] = field(default_factory=dict)
    default_object: Object = "leads"
    # The plugin in the catalogue this system belongs to.
    plugin: str = ""


def _cols(**pairs: str) -> dict[str, str]:
    return {key(k.replace("__", " ")): v for k, v in pairs.items()}


SYSTEMS: dict[str, System] = {
    s.key: s
    for s in (
        System(
            "generic",
            "Spreadsheet / CSV / Excel",
            OBJECT_ORDER,
            (
                "Save the sheet as CSV (UTF-8) or keep it as Excel (.xlsx). Put the column names "
                "in the first row.",
                "Each row needs a phone number or an email, except companies and deals.",
            ),
            plugin="csv_import",
        ),
        System(
            "zoho_crm",
            "Zoho CRM",
            OBJECT_ORDER,
            (
                "In Zoho CRM open Setup → Data Administration → Export.",
                "Choose the module (Leads, Contacts, Accounts, Deals, Tasks, Calls, Meetings or "
                "Notes) and export all records as CSV.",
                "Import Accounts first, then Contacts, then Deals and activities, so each deal "
                "finds its customer by the Record Id.",
            ),
            columns={
                "customers": _cols(account_name__id="company_external_id"),
                "deals": _cols(
                    contact_name__id="contact_external_id", account_name__id="company_external_id"
                ),
            },
            plugin="zoho_crm",
        ),
        System(
            "hubspot",
            "HubSpot",
            ("companies", "customers", "leads", "deals", "activities"),
            (
                "In HubSpot open Contacts (or Companies, Deals) → Export, choose CSV and "
                "'All properties'.",
                "Contacts whose lifecycle stage is Customer can be imported as Customers; the "
                "rest as Leads.",
            ),
            columns={"deals": _cols(associated_contact_ids="contact_external_id")},
            plugin="hubspot",
        ),
        System(
            "leadsquared",
            "LeadSquared",
            ("leads", "customers", "deals", "activities"),
            (
                "In LeadSquared open Leads → Manage Leads, select all, then Export Leads "
                "(choose the columns, including Owner and Lead Stage).",
                "Opportunities export from Opportunities → Manage Opportunities → Export.",
            ),
            plugin="leadsquared",
        ),
        System(
            "salesforce",
            "Salesforce",
            ("companies", "customers", "leads", "deals", "activities"),
            (
                "Build a report (Leads, Contacts & Accounts, or Opportunities) with the columns "
                "you need, including Owner name, then Export → Details only → CSV.",
                "Setup → Data Export gives owner ids instead of names; a report is easier.",
            ),
            columns={"deals": _cols(opportunity_owner="owner", account_id="company_external_id")},
            plugin="salesforce",
        ),
        System(
            "pipedrive",
            "Pipedrive",
            ("companies", "customers", "leads", "deals", "activities"),
            (
                "In Pipedrive open Deals (or People, Organizations, Leads) in list view → "
                "… → Export filter results → CSV or Excel.",
            ),
            default_object="deals",
            plugin="pipedrive",
        ),
        System(
            "freshsales",
            "Freshsales",
            ("companies", "customers", "leads", "deals"),
            ("In Freshsales open Contacts (or Accounts, Deals) → select all → Export → CSV.",),
            plugin="freshsales",
        ),
        System(
            "bitrix24",
            "Bitrix24",
            ("companies", "customers", "leads", "deals"),
            ("In Bitrix24 CRM open Leads (or Contacts, Deals) → ⚙ → Export to Excel or CSV.",),
            plugin="bitrix24",
        ),
        System(
            "kylas",
            "Kylas",
            ("customers", "leads", "deals"),
            ("In Kylas open Leads (or Contacts, Deals) → select all → Export → CSV.",),
            plugin="kylas",
        ),
        System(
            "telecrm",
            "TeleCRM",
            ("leads",),
            ("In TeleCRM open Leads → filter all → Download / Export as Excel.",),
            plugin="telecrm",
        ),
        System(
            "meritto",
            "Meritto (NoPaperForms)",
            ("leads",),
            (
                "In Meritto open Leads → Manage Leads → select the leads → Export (choose the "
                "Counsellor, Lead Stage and Course columns).",
            ),
            plugin="meritto",
        ),
        System(
            "tally_ledgers",
            "Tally party ledgers (Excel)",
            ("companies",),
            (
                "In Tally open Display More Reports → List of Accounts (or Group Summary of "
                "Sundry Debtors), press Alt+E (Export), choose Excel (.xlsx).",
                "Each party ledger becomes a company with its GSTIN, state, contact person, "
                "phone and email; the opening balance is kept as a note.",
            ),
            default_object="companies",
            plugin="tally_ledgers",
        ),
    )
}


def detect(
    system: str, obj: str, headers: list[str], saved: dict[str, str] | None = None
) -> dict[str, str]:
    """Header → Janus field for each column: the company's saved template first, then this
    system's own column names, then the common names. Each field taken at most once, except
    the joined text fields."""
    spec = SYSTEMS.get(system)
    own = spec.columns.get(obj, {}) if spec else {}
    out: dict[str, str] = {}
    taken: set[str] = set()
    for header in headers:
        k = key(header)
        choice = ""
        if saved and header in saved:
            choice = saved[header]
        elif k in own:
            choice = own[k]
        else:
            choice = guess(obj, header)
        if choice and choice not in FIELDS.get(obj, ()):
            choice = ""
        if choice and choice in taken and choice not in MULTI:
            choice = ""
        if choice:
            taken.add(choice)
        out[header] = choice
    return out


def header_score(cells: list[str]) -> int:
    """How much a row looks like a header row: how many cells are known column names."""
    score = 0
    for cell in cells:
        k = key(cell)
        if not k:
            continue
        if any(k in words for words in COMMON.values()) or any(
            k in over for over in OVERRIDES.values()
        ):
            score += 1
    return score
