"""HubSpot: sign in (OAuth public app), then page through owners, deal pipelines, companies,
contacts, deals and notes with their associations.

Official docs this follows:
- OAuth: https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/oauth/working-with-oauth
  and https://developers.hubspot.com/docs/api-reference/legacy/authentication/manage-oauth-tokens
  (authorize at app.hubspot.com/oauth/authorize; tokens from POST https://api.hubspot.com/oauth/v3/token,
  form-encoded; the response carries hub_id and expires_in, about 30 minutes).
- Scopes: https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/scopes
- Objects: GET /crm/v3/objects/{contacts|companies|deals|notes}?limit=100&after=…&properties=…
  &associations=… (paging.next.after): https://developers.hubspot.com/docs/api-reference/crm-contacts-v3/guide,
  https://developers.hubspot.com/docs/api-reference/crm-notes-v3/guide
- Pipelines: GET /crm/v3/pipelines/deals; owners: GET /crm/v3/owners.
- Limits: https://developers.hubspot.com/docs/developer-tooling/platform/usage-guidelines — an OAuth
  app may make 110 requests every 10 seconds per HubSpot account; Janus keeps to 100 and backs off
  on 429 (X-HubSpot-RateLimit-Interval-Milliseconds).
"""

import html
import re
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlencode

from janus_api.core.config import get_settings
from janus_api.core.security import now
from janus_api.imports.providers import http
from janus_api.imports.providers.base import Pull

AUTHORIZE = "https://app.hubspot.com/oauth/authorize"
TOKEN = "https://api.hubspot.com/oauth/v3/token"
API = "https://api.hubapi.com"
SCOPES = " ".join(
    (
        "oauth",
        "crm.objects.contacts.read",
        "crm.objects.companies.read",
        "crm.objects.deals.read",
        "crm.objects.owners.read",
    )
)
BUDGET = http.Budget(limit=100, window=10)
PAGES_PER_STEP = 40

COMPANY_HEADERS = [
    "Record ID",
    "Name",
    "Domain",
    "Phone Number",
    "City",
    "State/Region",
    "Industry",
    "Company owner",
    "GSTIN",
    "Create Date",
]
CONTACT_HEADERS = [
    "Record ID",
    "First Name",
    "Last Name",
    "Email",
    "Phone Number",
    "Mobile Phone Number",
    "Company Name",
    "City",
    "State/Region",
    "Contact owner",
    "Stage",
    "Create Date",
    "Account Id",
]
DEAL_HEADERS = [
    "Record ID",
    "Deal Name",
    "Amount",
    "Deal Stage",
    "Pipeline",
    "Close Date",
    "Deal owner",
    "Contact Id",
    "Account Id",
    "Create Date",
]
NOTE_HEADERS = ["Id", "Note", "Related Id", "Owner", "Date", "Activity Type"]
# lifecyclestage values that mean "already a customer".
CUSTOMER_STAGES = {"customer", "evangelist"}

OBJECTS: dict[str, dict[str, Any]] = {
    "companies": {
        "properties": "name,domain,phone,city,state,industry,hubspot_owner_id,gstin,createdate",
        "associations": "",
    },
    "contacts": {
        "properties": "firstname,lastname,email,phone,mobilephone,company,city,state,"
        "hubspot_owner_id,lifecyclestage,hs_lead_status,createdate",
        "associations": "companies",
    },
    "deals": {
        "properties": "dealname,amount,dealstage,pipeline,closedate,hubspot_owner_id,createdate",
        "associations": "contacts,companies",
    },
    "notes": {
        "properties": "hs_note_body,hs_timestamp,hubspot_owner_id",
        "associations": "deals,contacts,companies",
    },
}


def redirect_uri() -> str:
    return f"{str(get_settings().public_api_url).rstrip('/')}/v1/imports/oauth/hubspot/callback"


def configured() -> bool:
    s = get_settings()
    return bool(s.hubspot_client_id and s.hubspot_client_secret.get_secret_value())


def authorize_url(state: str) -> str:
    query = urlencode(
        {
            "client_id": get_settings().hubspot_client_id,
            "redirect_uri": redirect_uri(),
            "scope": SCOPES,
            "state": state,
        },
        quote_via=quote,
    )
    return f"{AUTHORIZE}?{query}"


async def _token(form: dict[str, str]) -> dict[str, Any]:
    s = get_settings()
    async with http.client() as c:
        response = await http.send(
            c,
            BUDGET,
            "oauth",
            "POST",
            TOKEN,
            data={
                **form,
                "client_id": s.hubspot_client_id,
                "client_secret": s.hubspot_client_secret.get_secret_value(),
            },
        )
    data = response.json() if response.content else {}
    if response.status_code != 200 or "access_token" not in data:
        raise http.ProviderError(
            "HubSpot refused the sign-in"
            + (f" ({data.get('message') or data.get('error')})" if data else "")
            + ". Sign in again.",
            attention=True,
        )
    return dict(data)


async def exchange(code: str) -> dict[str, Any]:
    return await _token(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri()}
    )


async def refresh(pull: Pull) -> str:
    secrets = pull.secrets()
    expires = pull.config.get("access_expires_at")
    if (
        secrets.get("access_token")
        and expires
        and expires > (now() + timedelta(minutes=2)).isoformat()
    ):
        return str(secrets["access_token"])
    data = await _token({"grant_type": "refresh_token", "refresh_token": pull.refresh_token()})
    pull.save_secrets({"access_token": data["access_token"]}, data.get("refresh_token"))
    pull.set_config(
        access_expires_at=(
            now() + timedelta(seconds=int(data.get("expires_in") or 1800))
        ).isoformat()
    )
    return str(data["access_token"])


async def revoke(pull: Pull) -> None:
    token = pull.refresh_token()
    if not token:
        return
    async with http.client() as c:
        # The documented way to remove an app's refresh token (OAuth v1 token management).
        await http.send(
            c, BUDGET, "oauth", "DELETE", f"{API}/oauth/v1/refresh-tokens/{quote(token, safe='')}"
        )


async def _get(
    pull: Pull, c: Any, path: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    token = await refresh(pull)
    response = await http.send(
        c,
        BUDGET,
        f"hubspot:{pull.conn.id}",
        "GET",
        f"{API}{path}",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )
    if response.status_code in (401, 403):
        raise http.ProviderError(
            "HubSpot refused Janus's sign-in for this data; sign in again and allow every "
            "permission asked.",
            attention=True,
        )
    if response.status_code != 200:
        raise http.ProviderError(f"HubSpot answered {response.status_code}.", retry_in=120)
    return dict(response.json())


# HubSpot numbers each object type on its own (contact 101 and company 101 both exist), so the
# ids Janus keeps say which type they are.
PREFIX = {"companies": "company", "contacts": "contact", "deals": "deal", "notes": "note"}


def _id(kind: str, value: Any) -> str:
    return f"{PREFIX[kind]}-{value}" if value not in (None, "") else ""


def _first(item: dict[str, Any], kind: str) -> str:
    results = ((item.get("associations") or {}).get(kind) or {}).get("results") or []
    return _id(kind, results[0].get("id")) if results else ""


def _text(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"<br\s*/?>|</p>", "\n", str(value), flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _rows(
    obj: str, results: list[dict[str, Any]], state: dict[str, Any]
) -> dict[str, list[list[str]]]:
    owners: dict[str, str] = state.get("owners") or {}
    stages: dict[str, str] = state.get("stages") or {}
    pipelines: dict[str, str] = state.get("pipelines") or {}
    out: dict[str, list[list[str]]] = {}
    for item in results:
        p = item.get("properties") or {}
        owner = owners.get(
            str(p.get("hubspot_owner_id") or ""), str(p.get("hubspot_owner_id") or "")
        )
        record = _id(obj, item.get("id"))
        if obj == "companies":
            out.setdefault("companies", []).append(
                [
                    record,
                    _text(p.get("name")),
                    _text(p.get("domain")),
                    _text(p.get("phone")),
                    _text(p.get("city")),
                    _text(p.get("state")),
                    _text(p.get("industry")),
                    owner,
                    _text(p.get("gstin")),
                    _text(p.get("createdate")),
                ]
            )
        elif obj == "contacts":
            lifecycle = str(p.get("lifecyclestage") or "").lower()
            target = "customers" if lifecycle in CUSTOMER_STAGES else "leads"
            out.setdefault(target, []).append(
                [
                    record,
                    _text(p.get("firstname")),
                    _text(p.get("lastname")),
                    _text(p.get("email")),
                    _text(p.get("phone")),
                    _text(p.get("mobilephone")),
                    _text(p.get("company")),
                    _text(p.get("city")),
                    _text(p.get("state")),
                    owner,
                    _text(p.get("hs_lead_status") or p.get("lifecyclestage")),
                    _text(p.get("createdate")),
                    _first(item, "companies"),
                ]
            )
        elif obj == "deals":
            stage = str(p.get("dealstage") or "")
            out.setdefault("deals", []).append(
                [
                    record,
                    _text(p.get("dealname")),
                    _text(p.get("amount")),
                    stages.get(stage, stage),
                    pipelines.get(str(p.get("pipeline") or ""), _text(p.get("pipeline"))),
                    _text(p.get("closedate")),
                    owner,
                    _first(item, "contacts"),
                    _first(item, "companies"),
                    _text(p.get("createdate")),
                ]
            )
        elif obj == "notes":
            related = _first(item, "deals") or _first(item, "contacts") or _first(item, "companies")
            out.setdefault("activities", []).append(
                [
                    record,
                    _text(p.get("hs_note_body"))[:20000],
                    related,
                    owner,
                    _text(p.get("hs_timestamp")),
                    "Note",
                ]
            )
    return out


def plan(objects: list[str]) -> list[str]:
    wanted = []
    if "companies" in objects:
        wanted.append("companies")
    if "customers" in objects or "leads" in objects:
        wanted.append("contacts")
    if "deals" in objects:
        wanted.append("deals")
    if "activities" in objects:
        wanted.append("notes")
    return wanted


HEADERS = {
    "companies": COMPANY_HEADERS,
    "customers": CONTACT_HEADERS,
    "leads": CONTACT_HEADERS,
    "deals": DEAL_HEADERS,
    "activities": NOTE_HEADERS,
}


async def step(pull: Pull) -> float | None:
    state = pull.state
    async with http.client() as c:
        if "owners" not in state:
            owners: dict[str, str] = {}
            after = None
            for _ in range(20):
                data = await _get(
                    pull, c, "/crm/v3/owners", {"limit": 100, **({"after": after} if after else {})}
                )
                for owner in data.get("results") or []:
                    name = " ".join(x for x in (owner.get("firstName"), owner.get("lastName")) if x)
                    owners[str(owner.get("id"))] = str(owner.get("email") or name)
                after = ((data.get("paging") or {}).get("next") or {}).get("after")
                if not after:
                    break
            stages: dict[str, str] = {}
            pipelines: dict[str, str] = {}
            data = await _get(pull, c, "/crm/v3/pipelines/deals")
            for pipeline in data.get("results") or []:
                pipelines[str(pipeline.get("id"))] = str(pipeline.get("label") or "")
                for stage in pipeline.get("stages") or []:
                    stages[str(stage.get("id"))] = str(stage.get("label") or "")
            state.update(
                owners=owners,
                stages=stages,
                pipelines=pipelines,
                objects=plan([p["object"] for p in pull.imp.parts]),
                at=0,
                after=None,
            )
            for obj, headers in HEADERS.items():
                index = pull.part(obj)
                if index is not None:
                    pull.set_headers(index, headers)
            pull.save_state(state)
            return 0
        if state["at"] >= len(state["objects"]):
            return None
        obj = state["objects"][state["at"]]
        spec = OBJECTS[obj]
        for _ in range(PAGES_PER_STEP):
            params: dict[str, Any] = {
                "limit": 100,
                "properties": spec["properties"],
                "archived": "false",
            }
            if spec["associations"]:
                params["associations"] = spec["associations"]
            if state.get("after"):
                params["after"] = state["after"]
            data = await _get(pull, c, f"/crm/v3/objects/{obj}", params)
            for target, rows in _rows(obj, list(data.get("results") or []), state).items():
                index = pull.part(target)
                if index is None:  # only leads or only customers chosen: all contacts go there
                    index = pull.part("leads" if target == "customers" else "customers")
                if index is not None:
                    await pull.append(index, rows)
            after = ((data.get("paging") or {}).get("next") or {}).get("after")
            state["after"] = after
            if not after:
                state["at"] += 1
                break
        pull.save_state(state)
        return 0
