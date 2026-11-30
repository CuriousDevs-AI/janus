"""LeadSquared: the company's own Access Key and Secret Key, on its region's API host.

Official docs this follows (https://apidocs.leadsquared.com):
- Authentication: https://apidocs.leadsquared.com/authentication/ — keys as the x-LSQ-AccessKey and
  x-LSQ-SecretKey headers (LeadSquared recommends headers over the query string, so the keys never
  sit in a URL); the keys act as the user they belong to (an admin's keys see everything).
- Host: the account's region host, e.g. https://api-in21.leadsquared.com for India (Mumbai); a
  wrong host answers with an error naming the right one.
- Users: GET /v2/UserManagement.svc/Users.Get (https://apidocs.leadsquared.com/get-users/).
- Leads: POST /v2/LeadManagement.svc/Leads.RecentlyModified with FromDate/ToDate (UTC,
  "YYYY-MM-DD HH:MM:SS") and Paging PageIndex/PageSize, up to 5,000 a call
  (https://apidocs.leadsquared.com/get-leads-by-date-range/).
- Activities: POST /v2/ProspectActivity.svc/RetrieveRecentlyModified, same date range and paging
  (https://apidocs.leadsquared.com/retrieve-prospect-activities/).
- Opportunities: POST /v2/OpportunityManagement.svc/Retrieve/BySearchParameter with the
  opportunity type's event code; page size up to 1,000; admin keys only
  (https://apidocs.leadsquared.com/opportunity-advanced-search/). Its mx_Custom_* fields depend
  on the account's opportunity type, so the importer shows them for the admin to map.
- Limits: https://apidocs.leadsquared.com/rate-limits/ — 10 calls every 5 seconds on Pro (20 on
  Super), a daily cap by plan; 429 above 25 calls in 5 seconds. Janus keeps to 2 calls a second.
"""

import json
import re
from typing import Any

from janus_api.core.security import now
from janus_api.imports.providers import http
from janus_api.imports.providers.base import Pull, iso_utc

HOST = re.compile(r"^api(?:-[a-z]{2}[0-9]{0,3})?\.leadsquared\.com$")
HOSTS = {
    "api-in21.leadsquared.com": "India (Mumbai)",
    "api.leadsquared.com": "Singapore",
    "api-us11.leadsquared.com": "United States",
}
BUDGET = http.Budget(limit=10, window=5)
LEAD_PAGE = 1000
CALLS_PER_STEP = 20
FROM = "2000-01-01 00:00:00"

LEAD_FIELDS = (
    "ProspectID",
    "FirstName",
    "LastName",
    "EmailAddress",
    "Phone",
    "Mobile",
    "Company",
    "mx_City",
    "mx_State",
    "ProspectStage",
    "Source",
    "SourceCampaign",
    "OwnerId",
    "CreatedOn",
    "Notes",
)
LEAD_HEADERS = [
    "Prospect Id",
    "First Name",
    "Last Name",
    "Email",
    "Phone",
    "Mobile",
    "Company",
    "City",
    "State",
    "Lead Stage",
    "Lead Source",
    "Campaign",
    "Owner",
    "Created On",
    "Notes",
]
OPPORTUNITY_HEADERS = [
    "Opportunity Id",
    "Opportunity Name",
    "Stage",
    "Status",
    "Owner",
    "Lead Id",
    "Created On",
    *[f"mx_Custom_{i}" for i in range(3, 21)],
]
ACTIVITY_HEADERS = ["Id", "Activity Type", "Note", "Related Id", "Owner", "Date"]
# Website visits, email opens and form views are not something a salesperson did.
KEEP = re.compile(r"note|call|meeting|visit|task|sms|whatsapp|email sent|follow", re.I)
DROP = re.compile(r"page|website|opened|clicked|bounced|unsubscribed|viewed", re.I)


def check_host(value: str) -> str:
    host = value.strip().lower().removeprefix("https://").split("/")[0]
    if not HOST.match(host):
        raise http.ProviderError(
            "Give your LeadSquared API host, such as api-in21.leadsquared.com (shown in "
            "LeadSquared under Settings → API and Webhooks).",
            attention=True,
        )
    return host


def _headers(secrets: dict[str, Any]) -> dict[str, str]:
    return {
        "x-LSQ-AccessKey": str(secrets.get("access_key") or ""),
        "x-LSQ-SecretKey": str(secrets.get("secret_key") or ""),
        "Content-Type": "application/json",
    }


async def _call(
    c: Any,
    host: str,
    secrets: dict[str, Any],
    account: str,
    method: str,
    path: str,
    body: Any = None,
) -> Any:
    response = await http.send(
        c,
        BUDGET,
        account,
        method,
        f"https://{host}{path}",
        headers=_headers(secrets),
        content=json.dumps(body).encode() if body is not None else None,
    )
    try:
        data = response.json() if response.content else None
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("Status") == "Error":
        message = str(data.get("ExceptionMessage") or data.get("Message") or "")
        if "exceeded" in message.lower():
            raise http.RateLimited("LeadSquared's API limit was reached; Janus will continue.", 30)
        if response.status_code == 401 or "host" in message.lower() or "key" in message.lower():
            raise http.ProviderError(
                f"LeadSquared refused the keys: {message[:200]}", attention=True
            )
        raise http.ProviderError(f"LeadSquared: {message[:200] or 'error'}", retry_in=120)
    if response.status_code == 401:
        raise http.ProviderError(
            "LeadSquared refused the keys. Check the Access Key, Secret Key and the API host "
            "for your region.",
            attention=True,
        )
    if response.status_code != 200:
        raise http.ProviderError(f"LeadSquared answered {response.status_code}.", retry_in=120)
    return data


async def users(c: Any, host: str, secrets: dict[str, Any], account: str) -> dict[str, str]:
    data = await _call(c, host, secrets, account, "GET", "/v2/UserManagement.svc/Users.Get")
    out = {}
    for user in data or []:
        name = " ".join(x for x in (user.get("FirstName"), user.get("LastName")) if x)
        out[str(user.get("ID"))] = str(user.get("EmailAddress") or name)
    return out


async def test(host: str, access_key: str, secret_key: str) -> int:
    """Checks the keys; returns how many users the account has."""
    async with http.client() as c:
        found = await users(
            c,
            check_host(host),
            {"access_key": access_key, "secret_key": secret_key},
            f"test:{host}",
        )
    return len(found)


def _props(lead: dict[str, Any]) -> dict[str, str]:
    return {
        str(p.get("Attribute")): "" if p.get("Value") is None else str(p.get("Value"))
        for p in lead.get("LeadPropertyList") or []
    }


def _pairs(items: Any) -> dict[str, str]:
    return {
        str(i.get("Key")): "" if i.get("Value") is None else str(i.get("Value"))
        for i in items or []
        if isinstance(i, dict)
    }


def plan(objects: list[str], event_code: str | None) -> list[str]:
    steps = []
    if "leads" in objects or "customers" in objects:
        steps.append("leads")
    if "deals" in objects and event_code:
        steps.append("opportunities")
    if "activities" in objects:
        steps.append("activities")
    return steps


async def step(pull: Pull) -> float | None:
    state = pull.state
    secrets = pull.secrets()
    host = check_host(str(pull.config.get("host") or ""))
    account = f"lsq:{pull.conn.id}"
    async with http.client() as c:
        if "users" not in state:
            state["users"] = await users(c, host, secrets, account)
            state.update(
                steps=plan(
                    [p["object"] for p in pull.imp.parts], pull.config.get("opportunity_event")
                ),
                at=0,
                page=1,
                to=now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            for obj, headers in (
                ("leads", LEAD_HEADERS),
                ("customers", LEAD_HEADERS),
                ("deals", OPPORTUNITY_HEADERS),
                ("activities", ACTIVITY_HEADERS),
            ):
                index = pull.part(obj)
                if index is not None:
                    pull.set_headers(index, headers)
            pull.save_state(state)
            return 0
        people: dict[str, str] = state["users"]
        for _ in range(CALLS_PER_STEP):
            if state["at"] >= len(state["steps"]):
                pull.save_state(state)
                return None
            kind = state["steps"][state["at"]]
            page = int(state["page"])
            if kind == "leads":
                data = await _call(
                    c,
                    host,
                    secrets,
                    account,
                    "POST",
                    "/v2/LeadManagement.svc/Leads.RecentlyModified",
                    {
                        "Parameter": {"FromDate": FROM, "ToDate": state["to"]},
                        "Columns": {"Include_CSV": ",".join(LEAD_FIELDS)},
                        "Sorting": {"ColumnName": "CreatedOn", "Direction": "0"},
                        "Paging": {"PageIndex": page, "PageSize": LEAD_PAGE},
                    },
                )
                found = list((data or {}).get("Leads") or [])
                both = pull.wants("leads") and pull.wants("customers")
                for lead in found:
                    p = _props(lead)
                    target = (
                        "customers"
                        if both
                        and p.get("ProspectStage", "").casefold()
                        in ("customer", "won", "converted")
                        else ("leads" if pull.wants("leads") else "customers")
                    )
                    index = pull.part(target)
                    assert index is not None
                    await pull.append(
                        index,
                        [
                            [
                                p.get("ProspectID", ""),
                                p.get("FirstName", ""),
                                p.get("LastName", ""),
                                p.get("EmailAddress", ""),
                                p.get("Phone", ""),
                                p.get("Mobile", ""),
                                p.get("Company", ""),
                                p.get("mx_City", ""),
                                p.get("mx_State", ""),
                                p.get("ProspectStage", ""),
                                p.get("Source", ""),
                                p.get("SourceCampaign", ""),
                                people.get(p.get("OwnerId", ""), p.get("OwnerId", "")),
                                iso_utc(p.get("CreatedOn")),
                                p.get("Notes", ""),
                            ]
                        ],
                    )
                size = LEAD_PAGE
            elif kind == "opportunities":
                code = str(pull.config.get("opportunity_event"))
                search = json.dumps(
                    {
                        "GrpConOp": "And",
                        "Conditions": [
                            {
                                "Type": "Activity",
                                "ConOp": "and",
                                "RowCondition": [
                                    {
                                        "SubConOp": "And",
                                        "LSO": "ActivityEvent",
                                        "LSO_Type": "PAEvent",
                                        "Operator": "eq",
                                        "RSO": code,
                                    }
                                ],
                            }
                        ],
                        "QueryTimeZone": "India Standard Time",
                    }
                )
                data = await _call(
                    c,
                    host,
                    secrets,
                    account,
                    "POST",
                    "/v2/OpportunityManagement.svc/Retrieve/BySearchParameter",
                    {
                        "OpportunityEventCode": int(code),
                        "AdvancedSearch": search,
                        "Paging": {"PageIndex": page, "PageSize": 1000},
                        "Sorting": {"ColumnName": "CreatedOn", "Direction": 0},
                    },
                )
                found = list((data or {}).get("List") or [])
                index = pull.part("deals")
                assert index is not None
                await pull.append(
                    index,
                    [
                        [
                            str(o.get("OpportunityId") or ""),
                            str(o.get("mx_Custom_1") or ""),
                            str(o.get("mx_Custom_2") or o.get("Status") or ""),
                            str(o.get("Status") or ""),
                            people.get(str(o.get("Owner") or ""), str(o.get("Owner") or "")),
                            str(o.get("RelatedProspectId") or ""),
                            iso_utc(str(o.get("CreatedOn") or "")),
                            *[str(o.get(f"mx_Custom_{i}") or "") for i in range(3, 21)],
                        ]
                        for o in found
                    ],
                )
                size = 1000
            else:
                data = await _call(
                    c,
                    host,
                    secrets,
                    account,
                    "POST",
                    "/v2/ProspectActivity.svc/RetrieveRecentlyModified",
                    {
                        "Parameter": {"FromDate": FROM, "ToDate": state["to"]},
                        "Paging": {"PageIndex": page, "PageSize": LEAD_PAGE},
                        "Sorting": {"ColumnName": "CreatedOn", "Direction": "0"},
                    },
                )
                found = list((data or {}).get("ProspectActivities") or [])
                rows = []
                for activity in found:
                    name = str(activity.get("EventName") or "")
                    if DROP.search(name) or not KEEP.search(name):
                        continue
                    extra = _pairs(activity.get("Data"))
                    fields = _pairs(activity.get("Fields"))
                    owner = fields.get("Owner", "")
                    rows.append(
                        [
                            str(activity.get("Id") or ""),
                            name,
                            extra.get("NotableEventDescription", "") or name,
                            str(activity.get("RelatedOpportunityId") or "")
                            or str(activity.get("RelatedProspectId") or ""),
                            people.get(owner, extra.get("CreatedByName", owner)),
                            iso_utc(str(activity.get("CreatedOn") or "")),
                        ]
                    )
                index = pull.part("activities")
                assert index is not None
                await pull.append(index, rows)
                skipped = len(found) - len(rows)
                state["dropped"] = int(state.get("dropped") or 0) + skipped
                size = LEAD_PAGE
            if len(found) < size:
                state["at"] += 1
                state["page"] = 1
            else:
                state["page"] = page + 1
        pull.save_state(state)
        return 0
