"""TradeIndia "My Inquiry API" (beta: confirm with TradeIndia).

TradeIndia publishes no developer documentation. The seller finds a User ID, Profile ID and Key in
TradeIndia → My profile → Inquiries & Contacts → My Inquiry API (as Kylas's guide shows:
https://support.kylas.io/portal/en/kb/articles/how-to-integrate-kylas-crm-with-your-trade-india-account-to-capture-leads).
What follows is the best public evidence, from the text TradeIndia's dashboard shows and several
independent integrations that agree:

GET https://www.tradeindia.com/utils/my_inquiry.html?userid=…&profile_id=…&key=…
    &from_date=YYYY-MM-DD&to_date=YYYY-MM-DD&limit=…&page_no=… (page 1 first)
answers a bare JSON array of inquiries (rfi_id is the unique id; sender_name, sender_mobile,
sender_email, sender_co, sender_city, sender_state, sender_country, subject, message (may be HTML),
product_name, quantity, inquiry_type, generated_date, generated_time …). Anything else (an HTML
page) means the values are wrong. One integration reports 5 calls per 5 minutes per key, a
15-minute block after that ("Rate limit exceed" with HTTP 403), and refusals of ranges longer than
a day; so Janus asks for one IST day at a time, one page per call, a minute apart.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import httpx

from janus_api.plugins.marketplaces.common import Lead, one_line, raw_record, text

IST = ZoneInfo("Asia/Kolkata")
INQUIRY_URL = "https://www.tradeindia.com/utils/my_inquiry.html"
PAGE = 50
MIN_GAP = timedelta(seconds=65)
STEADY_EVERY = timedelta(minutes=15)
BLOCK = timedelta(minutes=16)
_TAG = re.compile(r"<[^>]+>")


def _when(record: dict[str, object]) -> datetime | None:
    day = one_line(record.get("generated_date"), 20)
    clock = one_line(record.get("generated_time"), 20)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(f"{day} {clock}".strip(), fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    epoch = record.get("generated")
    try:
        seconds = int(str(epoch))
    except ValueError:
        return None
    return datetime.fromtimestamp(seconds, IST) if 10**9 < seconds < 10**10 else None


def read(record: dict[str, object]) -> Lead:
    message = unescape(_TAG.sub(" ", text(record.get("message"), 4000)))
    lead = Lead(
        provider="tradeindia",
        provider_id=one_line(record.get("rfi_id"), 64),
        name=one_line(record.get("sender_name") or record.get("sender"), 160),
        phones=[one_line(record.get(k), 64) for k in ("sender_mobile", "sender_phone")],
        emails=[one_line(record.get("sender_email"), 254)],
        company=one_line(record.get("sender_co"), 200),
        city=one_line(record.get("sender_city"), 120),
        state=one_line(record.get("sender_state"), 120),
        # Numbers are read as Indian unless they carry their own country code.
        country="IN",
        subject=one_line(record.get("subject"), 300),
        product=one_line(record.get("product_name"), 200),
        message=text(message, 2500),
        enquiry_type=one_line(record.get("inquiry_type"), 40) or "Inquiry",
        enquiry_at=_when(record),
        raw=raw_record(record),
    )
    country = one_line(record.get("sender_country"), 60)
    if country and country.casefold() not in ("india", "in"):
        lead.details.append(("Country", country))
    for label, key in (
        ("Quantity", "quantity"),
        ("Order value from", "order_value_min"),
        ("Preferred supplier location", "pref_supp_location"),
    ):
        value = one_line(record.get(key), 120)
        if value:
            lead.details.append((label, value))
    return lead


@dataclass
class PullResult:
    outcome: str  # ok | wait | key | error
    records: list[dict[str, object]]
    message: str = ""


async def pull(
    client: httpx.AsyncClient, creds: dict[str, str], day: date, page: int
) -> PullResult:
    try:
        response = await client.get(
            INQUIRY_URL,
            params={
                "userid": creds["user_id"],
                "profile_id": creds["profile_id"],
                "key": creds["key"],
                "from_date": day.isoformat(),
                "to_date": day.isoformat(),
                "limit": str(PAGE),
                "page_no": str(page),
            },
        )
    except httpx.HTTPError:
        return PullResult("error", [], "TradeIndia could not be reached.")
    body_text = response.text[:2000]
    if response.status_code in (403, 429) and re.search(r"rate limit", body_text, re.I):
        return PullResult("wait", [], "TradeIndia asked Janus to slow down.")
    if response.status_code in (401, 403):
        return PullResult("key", [], key_words())
    if response.status_code >= 500:
        return PullResult("error", [], f"TradeIndia had a problem (HTTP {response.status_code}).")
    try:
        body = response.json()
    except ValueError:
        # TradeIndia answers wrong values with a web page, not an error code.
        return PullResult("key", [], key_words())
    if isinstance(body, dict):
        # Tolerated: an envelope around the list, or an error object.
        rows = body.get("data") or body.get("inquiries") or body.get("result")
        if isinstance(rows, list):
            body = rows
        elif body.get("error") or body.get("message"):
            words = one_line(body.get("error") or body.get("message"), 200)
            if re.search(r"rate", words, re.I):
                return PullResult("wait", [], "TradeIndia asked Janus to slow down.")
            return PullResult("key", [], f"TradeIndia said: {words}")
        else:
            body = []
    if not isinstance(body, list):
        return PullResult("error", [], "TradeIndia answered in a shape Janus did not expect.")
    return PullResult("ok", [r for r in body if isinstance(r, dict) and r.get("rfi_id")])


def key_words() -> str:
    return (
        "TradeIndia did not accept the User ID, Profile ID and key. Copy all three again from "
        "TradeIndia → My profile → Inquiries & Contacts → My Inquiry API."
    )
