"""IndiaMART Lead Manager: real-time Push API and Pull API v2.

Push (https://help.indiamart.com/knowledge-base/integration-of-indiamarts-lead-manager-crm-push-api-with-third-party-crms-real-time-push-of-leads/):
the seller pastes an https URL in Lead Manager → Import/Export Leads → Push API ("Other"), and
confirms with an OTP. IndiaMART POSTs JSON {"CODE":200,"STATUS":"SUCCESS","RESPONSE":{lead}}
and counts only HTTP 200 as received; anything else is retried "at regular intervals" and the
push is switched off after 48 hours of failures. No signature is sent, so the URL carries an
unguessable token in its path (IndiaMART documents a path identifier for multi-tenant CRMs).

Pull (https://help.indiamart.com/knowledge-base/lms-crm-integration-v2/):
GET https://mapi.indiamart.com/wservce/crm/crmListing/v2/?glusr_crm_key=…&start_time=…&end_time=…
in IST, at most 7 days per call, 365 days of history, at least 5 minutes between calls (429
otherwise), more than 5 calls a minute blocks the key for 15 minutes. A key unused for 7 days
expires, and generating a new key kills the old one. Answers carry CODE in the body: 200 leads,
204 none (or "available 24 hours after key generation"), 400 bad dates, 401 wrong or expired
key, 429 too often / blocked, 500 their side.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from janus_api.plugins.marketplaces.common import Lead, one_line, raw_record, text

IST = ZoneInfo("Asia/Kolkata")
PULL_URL = "https://mapi.indiamart.com/wservce/crm/crmListing/v2/"
# Leave at least 5 minutes between calls (IndiaMART's rule) with a margin for clock drift.
MIN_GAP = timedelta(minutes=5, seconds=20)
STEADY_EVERY = timedelta(minutes=10)  # IndiaMART advises 10–15 minutes.
MAX_WINDOW = timedelta(days=7) - timedelta(minutes=1)
HISTORY = timedelta(days=365)
OVERLAP = timedelta(minutes=5)  # Strategy-2 in the docs: start at the previous end − 5 minutes.
BLOCK = timedelta(minutes=16)
KEY_UNUSED_EXPIRY = timedelta(days=7)

QUERY_TYPES = {
    "W": "Direct enquiry",
    "B": "Buy lead",
    "P": "Phone call",
    "BIZ": "Catalogue view",
    "WA": "WhatsApp enquiry",
}


def _when(value: object) -> datetime | None:
    raw = one_line(value, 40)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def unwrap_push(payload: object) -> list[dict[str, object]]:
    """The lead records in one push: {"RESPONSE": {…}} (the documented shape), tolerating a
    wrapping "body" (the sender's own envelope in the docs), a list, or the bare record."""
    if isinstance(payload, dict) and isinstance(payload.get("body"), (dict, list)):
        payload = payload["body"]
    if isinstance(payload, dict) and "RESPONSE" in payload:
        payload = payload["RESPONSE"]
    if isinstance(payload, dict):
        return [payload] if payload.get("UNIQUE_QUERY_ID") else []
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict) and r.get("UNIQUE_QUERY_ID")]
    return []


def read(record: dict[str, object]) -> Lead:
    kind = one_line(record.get("QUERY_TYPE"), 10).upper()
    lead = Lead(
        provider="indiamart",
        provider_id=one_line(record.get("UNIQUE_QUERY_ID"), 64),
        name=one_line(record.get("SENDER_NAME"), 160),
        phones=[
            one_line(record.get(k), 64)
            for k in ("SENDER_MOBILE", "SENDER_MOBILE_ALT", "SENDER_PHONE", "SENDER_PHONE_ALT")
        ],
        emails=[one_line(record.get(k), 254) for k in ("SENDER_EMAIL", "SENDER_EMAIL_ALT")],
        company=one_line(record.get("SENDER_COMPANY"), 200),
        address=one_line(record.get("SENDER_ADDRESS"), 300),
        city=one_line(record.get("SENDER_CITY"), 120),
        state=one_line(record.get("SENDER_STATE"), 120),
        pincode=one_line(record.get("SENDER_PINCODE"), 20),
        country=one_line(record.get("SENDER_COUNTRY_ISO"), 2) or "IN",
        subject=one_line(record.get("SUBJECT"), 300),
        product=one_line(record.get("QUERY_PRODUCT_NAME"), 200),
        category=one_line(record.get("QUERY_MCAT_NAME"), 200),
        message=text(record.get("QUERY_MESSAGE"), 2500),
        enquiry_type=QUERY_TYPES.get(kind, kind),
        enquiry_at=_when(record.get("QUERY_TIME")),
        raw=raw_record(record),
    )
    if lead.name.casefold() == "indiamart buyer":
        lead.name = ""  # IndiaMART's placeholder when the buyer gave no name.
    if kind == "P":
        seconds = one_line(record.get("CALL_DURATION"), 12)
        receiver = one_line(record.get("RECEIVER_MOBILE"), 30)
        if seconds:
            lead.details.append(("Call length", f"{seconds} seconds"))
        if receiver:
            lead.details.append(("Your number called", receiver))
    return lead


# ── Pull ──────────────────────────────────────────────────────────────────────────────────────


def stamp(moment: datetime) -> str:
    """IndiaMART's timestamp: every example in the docs is 01-Jan-202209:00:00 (IST)."""
    return moment.astimezone(IST).strftime("%d-%b-%Y%H:%M:%S")


@dataclass
class PullResult:
    # ok: leads (maybe none); wait: called too soon / blocked; key: the key is wrong or expired;
    # dates: IndiaMART refused the window; later: older leads not released yet; error: their side
    outcome: str
    records: list[dict[str, object]]
    message: str = ""
    blocked: bool = False


def window(cursor_at: datetime, now: datetime) -> tuple[datetime, datetime]:
    start = max(cursor_at - OVERLAP, now - HISTORY + timedelta(minutes=10))
    end = min(start + MAX_WINDOW, now)
    return start, end


async def pull(client: httpx.AsyncClient, key: str, start: datetime, end: datetime) -> PullResult:
    try:
        response = await client.get(
            PULL_URL,
            params={"glusr_crm_key": key, "start_time": stamp(start), "end_time": stamp(end)},
        )
    except httpx.HTTPError:
        return PullResult("error", [], "IndiaMART could not be reached.")
    try:
        body = response.json()
    except ValueError:
        return PullResult(
            "error", [], f"IndiaMART answered without data (HTTP {response.status_code})."
        )
    if not isinstance(body, dict):
        return PullResult("error", [], "IndiaMART answered in a shape Janus did not expect.")
    try:
        code = int(str(body.get("CODE", response.status_code)))
    except ValueError:
        code = response.status_code
    message = one_line(body.get("MESSAGE"), 280)
    if code == 200:
        rows = body.get("RESPONSE")
        records = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        return PullResult("ok", records)
    if code == 204:
        if re.search(r"available after 24 hours", message, re.I):
            return PullResult("later", [], message)
        return PullResult("ok", [])
    if code == 429:
        blocked = "APP_AUTH_FAILURE_CODE" in body or "too many" in message.casefold()
        return PullResult("wait", [], message, blocked=blocked)
    if code == 401:
        return PullResult("key", [], key_words(message))
    if code == 400:
        return PullResult("dates", [], message or "IndiaMART refused the dates asked for.")
    return PullResult("error", [], message or f"IndiaMART had a problem (code {code}).")


def key_words(message: str) -> str:
    """IndiaMART's 401 messages, said so the admin knows what to do."""
    lowered = message.casefold()
    if "new key which you have generated" in lowered:
        return (
            "A newer pull key was made in IndiaMART, so this one stopped working. Paste the new "
            "key here (Lead Manager → Import/Export Leads → Pull API)."
        )
    if "expired" in lowered:
        return (
            "IndiaMART expired the pull key because it went unused for 7 days. Generate a new "
            "key in Lead Manager → Import/Export Leads → Pull API and paste it here."
        )
    return (
        "IndiaMART says the pull key is not correct. Copy it again from the email IndiaMART "
        "sent, or from Lead Manager → Import/Export Leads → Pull API."
    )
