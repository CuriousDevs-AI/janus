"""Zoho CRM: sign in (OAuth, any Zoho data centre), then Bulk Read every chosen module.

Official docs this follows:
- Data centres and their accounts / API hosts:
  https://www.zoho.com/crm/developer/docs/api/v8/multi-dc.html
  The redirect after sign-in carries `location` and `accounts-server`; tokens must be made on that
  accounts server, and the token response's `api_domain` (e.g. https://www.zohoapis.in) is where
  every API call goes. The client must have "Multi DC" switched on in Zoho's API console.
- Tokens: https://www.zoho.com/crm/developer/docs/api/v8/access-refresh.html (refresh tokens do not
  expire; access tokens last an hour).
- Bulk Read: https://www.zoho.com/crm/developer/docs/api/v8/bulk-read/overview.html,
  create-job.html, job-details.html, download-result.html. POST /crm/bulk/v8/read creates a job
  (50 API credits; up to 200,000 records a page; next pages by `page` or `next_page_token`);
  GET /crm/bulk/v8/read/{id} until COMPLETED; GET …/result is a ZIP with one CSV (at most 10
  downloads a minute). Notes are not a Bulk Read module, so they come from GET /crm/v8/Notes
  (200 a page; `page_token` past 2,000):
  https://www.zoho.com/crm/developer/docs/api/v8/get-records.html
- Limits: https://www.zoho.com/crm/developer/docs/api/v8/api-limits.html (credits per day by
  edition; a Bulk Read job costs 50).
"""

import csv
import io
import zipfile
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from janus_api.core.config import get_settings
from janus_api.core.security import now
from janus_api.imports.providers import http
from janus_api.imports.providers.base import Pull

ACCOUNTS: dict[str, str] = {
    "in": "https://accounts.zoho.in",
    "us": "https://accounts.zoho.com",
    "eu": "https://accounts.zoho.eu",
    "au": "https://accounts.zoho.com.au",
    "jp": "https://accounts.zoho.jp",
    "cn": "https://accounts.zoho.com.cn",
    "sa": "https://accounts.zoho.sa",
    "ca": "https://accounts.zohocloud.ca",
}
APIS: dict[str, str] = {
    "in": "https://www.zohoapis.in",
    "us": "https://www.zohoapis.com",
    "eu": "https://www.zohoapis.eu",
    "au": "https://www.zohoapis.com.au",
    "jp": "https://www.zohoapis.jp",
    "cn": "https://www.zohoapis.com.cn",
    "sa": "https://www.zohoapis.sa",
    "ca": "https://www.zohoapis.ca",
}
DC_NAMES = {
    "in": "India (zoho.in)",
    "us": "United States (zoho.com)",
    "eu": "Europe (zoho.eu)",
    "au": "Australia (zoho.com.au)",
    "jp": "Japan (zoho.jp)",
    "cn": "China (zoho.com.cn)",
    "sa": "Saudi Arabia (zoho.sa)",
    "ca": "Canada (zohocloud.ca)",
}
SCOPES = ",".join(
    (
        "ZohoCRM.bulk.read",
        "ZohoCRM.users.READ",
        "ZohoCRM.modules.leads.READ",
        "ZohoCRM.modules.contacts.READ",
        "ZohoCRM.modules.accounts.READ",
        "ZohoCRM.modules.deals.READ",
        "ZohoCRM.modules.tasks.READ",
        "ZohoCRM.modules.calls.READ",
        "ZohoCRM.modules.events.READ",
        "ZohoCRM.modules.notes.READ",
    )
)
# Janus object → Zoho modules, in the order they are fetched.
MODULES: dict[str, tuple[str, ...]] = {
    "companies": ("Accounts",),
    "customers": ("Contacts",),
    "leads": ("Leads",),
    "deals": ("Deals",),
    "activities": ("Tasks", "Calls", "Events", "Notes"),
}
ACTIVITY_TYPE = {"Tasks": "Task", "Calls": "Call", "Events": "Meeting", "Notes": "Note"}
# Lookup columns come out of Bulk Read as the other record's id. The record's own id column is
# "Id" (the CSV's first column), which the importer reads as the old system's record id.
RENAME = {"Account_Name": "Account Id", "Contact_Name": "Contact Id"}
POLL_SECONDS = 15
# Zoho limits concurrency and daily credits, not requests a second; this keeps a steady pace.
BUDGET = http.Budget(limit=30, window=10)


def redirect_uri() -> str:
    return f"{str(get_settings().public_api_url).rstrip('/')}/v1/imports/oauth/zoho_crm/callback"


def configured() -> bool:
    s = get_settings()
    return bool(s.zoho_client_id and s.zoho_client_secret.get_secret_value())


def authorize_url(dc: str, state: str) -> str:
    base = ACCOUNTS.get(dc, ACCOUNTS["in"])
    query = urlencode(
        {
            "scope": SCOPES,
            "client_id": get_settings().zoho_client_id,
            "response_type": "code",
            "access_type": "offline",
            "prompt": "consent",
            "redirect_uri": redirect_uri(),
            "state": state,
        }
    )
    return f"{base}/oauth/v2/auth?{query}"


def dc_from_callback(accounts_server: str | None, location: str | None, chosen: str) -> str:
    """Which data centre the person signed in to, from the redirect, checked against the list."""
    if accounts_server:
        server = accounts_server.rstrip("/").lower()
        for dc, url in ACCOUNTS.items():
            if server == url:
                return dc
        raise http.ProviderError("Zoho sent an unknown accounts server; try signing in again.")
    if location and location.lower() in ACCOUNTS:
        return location.lower()
    return chosen if chosen in ACCOUNTS else "in"


def api_domain(raw: str | None, dc: str) -> str:
    """The API host from the token response, only if it is one of Zoho's (never anywhere else)."""
    value = (raw or "").rstrip("/").lower()
    return value if value in APIS.values() else APIS[dc]


def _token_error(data: dict[str, Any]) -> str:
    code = str(data.get("error") or "")
    if code in ("invalid_code", "invalid_client", "invalid_redirect_uri"):
        return {
            "invalid_code": "The Zoho sign-in expired before Janus could use it; sign in again.",
            "invalid_client": "Zoho does not recognise Janus's app in this data centre; switch "
            "on Multi DC for Janus's client in Zoho's API console.",
            "invalid_redirect_uri": "Janus's sign-in address is not registered with Zoho.",
        }[code]
    return f"Zoho refused the sign-in ({code or 'no reason given'})."


async def exchange(code: str, dc: str) -> dict[str, Any]:
    s = get_settings()
    async with http.client() as c:
        response = await http.send(
            c,
            BUDGET,
            f"oauth:{dc}",
            "POST",
            f"{ACCOUNTS[dc]}/oauth/v2/token",
            data={
                "grant_type": "authorization_code",
                "client_id": s.zoho_client_id,
                "client_secret": s.zoho_client_secret.get_secret_value(),
                "redirect_uri": redirect_uri(),
                "code": code,
            },
        )
    data = response.json() if response.content else {}
    if response.status_code != 200 or "access_token" not in data or "error" in data:
        raise http.ProviderError(_token_error(data), attention=True)
    return dict(data)


async def refresh(pull: Pull) -> str:
    """A fresh access token (refreshed when it has under two minutes left)."""
    config = pull.config
    secrets = pull.secrets()
    expires = config.get("access_expires_at")
    if (
        secrets.get("access_token")
        and expires
        and expires > (now() + timedelta(minutes=2)).isoformat()
    ):
        return str(secrets["access_token"])
    dc = str(config.get("dc") or "in")
    s = get_settings()
    async with http.client() as c:
        response = await http.send(
            c,
            BUDGET,
            f"oauth:{dc}",
            "POST",
            f"{ACCOUNTS[dc]}/oauth/v2/token",
            data={
                "grant_type": "refresh_token",
                "client_id": s.zoho_client_id,
                "client_secret": s.zoho_client_secret.get_secret_value(),
                "refresh_token": pull.refresh_token(),
            },
        )
    data = response.json() if response.content else {}
    if response.status_code != 200 or "access_token" not in data:
        raise http.ProviderError(
            "Zoho no longer accepts Janus's sign-in (it was revoked or the user left). Sign in "
            "again.",
            attention=True,
        )
    pull.save_secrets({"access_token": data["access_token"]})
    pull.set_config(
        access_expires_at=(
            now() + timedelta(seconds=int(data.get("expires_in") or 3600))
        ).isoformat(),
        api_domain=api_domain(data.get("api_domain"), dc),
    )
    return str(data["access_token"])


async def revoke(pull: Pull) -> None:
    dc = str(pull.config.get("dc") or "in")
    token = pull.refresh_token()
    if not token:
        return
    async with http.client() as c:
        await http.send(
            c,
            BUDGET,
            f"oauth:{dc}",
            "POST",
            f"{ACCOUNTS[dc]}/oauth/v2/token/revoke",
            data={"token": token},
        )


def _error(response: Any) -> http.ProviderError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    item = (body.get("data") or [{}])[0] if isinstance(body.get("data"), list) else body
    code = str(item.get("code") or body.get("code") or "")
    if response.status_code == 401 or code in ("INVALID_TOKEN", "OAUTH_SCOPE_MISMATCH"):
        return http.ProviderError(
            "Zoho refused Janus's sign-in for this data; sign in again and allow every "
            "permission asked.",
            attention=True,
        )
    if code in ("NO_PERMISSION", "AUTHORIZATION_FAILED"):
        return http.ProviderError(
            "The Zoho user who signed in may not read this module. Sign in as a Zoho admin.",
            attention=True,
        )
    if code in ("LIMIT_EXCEEDED", "TOO_MANY_REQUESTS"):
        return http.RateLimited("Zoho's API limit for today is used up; Janus will continue.", 900)
    return http.ProviderError(f"Zoho answered {response.status_code} {code}".strip(), retry_in=120)


async def _get(pull: Pull, c: Any, path: str, **params: Any) -> Any:
    token = await refresh(pull)
    base = str(pull.config.get("api_domain") or APIS[str(pull.config.get("dc") or "in")])
    response = await http.send(
        c,
        BUDGET,
        f"zoho:{pull.conn.id}",
        "GET",
        f"{base}{path}",
        params=params or None,
        headers={"Authorization": f"Zoho-oauthtoken {token}"},
    )
    if response.status_code == 204:
        return None
    if response.status_code != 200:
        raise _error(response)
    return response


async def users(pull: Pull, c: Any) -> dict[str, str]:
    """Zoho user id → email (or name), so owners map to Janus members."""
    out: dict[str, str] = {}
    page = 1
    while page <= 20:
        response = await _get(pull, c, "/crm/v8/users", type="AllUsers", page=page, per_page=200)
        if response is None:
            break
        data = response.json()
        for user in data.get("users") or []:
            out[str(user.get("id"))] = str(user.get("email") or user.get("full_name") or "")
        if not (data.get("info") or {}).get("more_records"):
            break
        page += 1
    return out


def plan(objects: list[str]) -> list[dict[str, Any]]:
    return [
        {"module": module, "object": obj, "job": None, "page": 1, "token": None, "done": False}
        for obj in ("companies", "customers", "leads", "deals", "activities")
        if obj in objects
        for module in MODULES[obj]
    ]


def _csv_from_zip(data: bytes) -> list[list[str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise http.ProviderError(
            "Zoho's export file was not a ZIP; Janus will retry.", retry_in=60
        ) from error
    names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
    if not names:
        return []
    info = archive.getinfo(names[0])
    if info.file_size > 512 * 1024 * 1024:
        raise http.ProviderError("Zoho's export is larger than Janus reads at once.")
    text = archive.read(names[0]).decode("utf-8-sig", errors="replace")
    csv.field_size_limit(1024 * 1024)
    return [list(r) for r in csv.reader(io.StringIO(text, newline=""))]


ACTIVITY_HEADERS = [
    "Id",
    "Subject",
    "Description",
    "Date",
    "Status",
    "Related Id",
    "Owner",
    "Duration",
    "Activity Type",
]
# Where each activity module keeps its subject, date, status and duration (API names).
ACTIVITY_FIELDS = {
    "Tasks": ("Subject", "Due_Date", "Status", ""),
    "Calls": ("Subject", "Call_Start_Time", "Call_Status", "Call_Duration"),
    "Events": ("Event_Title", "Start_DateTime", "", ""),
}


def _shape(
    module: str, rows: list[list[str]], people: dict[str, str]
) -> tuple[list[str], list[list[str]]]:
    """Zoho's columns with owner ids as emails and lookup ids named for what they point at.
    Activities (tasks, calls, meetings) are put in one shape, with one Related Id."""
    if not rows:
        return [], []
    raw = rows[0]
    at = {h: i for i, h in enumerate(raw)}

    def cell(cells: list[str], name: str) -> str:
        i = at.get(name, -1)
        return cells[i] if name and 0 <= i < len(cells) else ""

    if module in ACTIVITY_FIELDS:
        subject, when, status, duration = ACTIVITY_FIELDS[module]
        out = []
        for cells in rows[1:]:
            owner = cell(cells, "Owner")
            out.append(
                [
                    cell(cells, "Id") or cell(cells, "id"),
                    cell(cells, subject),
                    cell(cells, "Description"),
                    cell(cells, when),
                    cell(cells, status),
                    cell(cells, "Who_Id") or cell(cells, "What_Id"),
                    people.get(owner, owner),
                    cell(cells, duration),
                    ACTIVITY_TYPE[module],
                ]
            )
        return ACTIVITY_HEADERS, out
    headers = [RENAME.get(h, h) for h in raw] if module in ("Contacts", "Deals") else list(raw)
    owner_at = at.get("Owner", -1)
    out = []
    for cells in rows[1:]:
        cells = list(cells)
        if 0 <= owner_at < len(cells):
            cells[owner_at] = people.get(cells[owner_at], cells[owner_at])
        out.append(cells)
    return headers, out


async def _notes_page(pull: Pull, c: Any, item: dict[str, Any]) -> tuple[list[list[str]], bool]:
    params: dict[str, Any] = {
        "fields": "Note_Title,Note_Content,Parent_Id,Owner,Created_Time",
        "per_page": 200,
    }
    if item.get("token"):
        params["page_token"] = item["token"]
    else:
        params["page"] = item["page"]
    response = await _get(pull, c, "/crm/v8/Notes", **params)
    if response is None:
        return [], False
    data = response.json()
    rows = []
    for note in data.get("data") or []:
        parent = note.get("Parent_Id") or {}
        owner = note.get("Owner") or {}
        rows.append(
            [
                str(note.get("id") or ""),
                str(note.get("Note_Title") or ""),
                str(note.get("Note_Content") or ""),
                str(note.get("Created_Time") or ""),
                "",
                str(parent.get("id") if isinstance(parent, dict) else parent or ""),
                str(owner.get("email") or owner.get("name") or ""),
                "",
                "Note",
            ]
        )
    info = data.get("info") or {}
    more = bool(info.get("more_records"))
    if more:
        if info.get("next_page_token"):
            item["token"] = info["next_page_token"]
        else:
            item["page"] = int(item.get("page") or 1) + 1
    return rows, more


async def step(pull: Pull) -> float | None:
    """One bounded piece of the pull. Returns seconds until the next piece, or None when done."""
    state = pull.state
    async with http.client() as c:
        if "users" not in state:
            state["users"] = await users(pull, c)
            state["modules"] = plan([p["object"] for p in pull.imp.parts])
            pull.save_state(state)
            return 0
        people: dict[str, str] = state["users"]
        item = next((m for m in state["modules"] if not m["done"]), None)
        if item is None:
            return None
        index = pull.part(item["object"])
        assert index is not None
        if item["module"] == "Notes":
            for _ in range(10):
                rows, more = await _notes_page(pull, c, item)
                pull.set_headers(index, ACTIVITY_HEADERS)
                await pull.append(index, rows)
                if not more:
                    item["done"] = True
                    break
            pull.save_state(state)
            return 0
        if not item["job"]:
            query: dict[str, Any] = {"module": {"api_name": item["module"]}}
            if item.get("token"):
                query["page_token"] = item["token"]
            else:
                query["page"] = item["page"]
            token = await refresh(pull)
            base = str(pull.config.get("api_domain"))
            response = await http.send(
                c,
                BUDGET,
                f"zoho:{pull.conn.id}",
                "POST",
                f"{base}/crm/bulk/v8/read",
                json={"query": query},
                headers={"Authorization": f"Zoho-oauthtoken {token}"},
            )
            if response.status_code not in (200, 201):
                raise _error(response)
            details = (response.json().get("data") or [{}])[0].get("details") or {}
            item["job"] = str(details.get("id") or "")
            item["polls"] = 0
            if not item["job"]:
                raise http.ProviderError(
                    "Zoho did not start the export; Janus will retry.", retry_in=60
                )
            pull.save_state(state)
            return POLL_SECONDS
        response = await _get(pull, c, f"/crm/bulk/v8/read/{item['job']}")
        job = (response.json().get("data") or [{}])[0] if response is not None else {}
        status = str(job.get("state") or "")
        if status in ("ADDED", "QUEUED", "IN PROGRESS"):
            item["polls"] = int(item.get("polls") or 0) + 1
            if item["polls"] > 480:  # two hours
                raise http.ProviderError(f"Zoho's export of {item['module']} is taking too long.")
            pull.save_state(state)
            return POLL_SECONDS
        if status != "COMPLETED":
            raise http.ProviderError(
                f"Zoho could not export {item['module']} ({status}).", retry_in=300
            )
        result = job.get("result") or {}
        path = str(result.get("download_url") or f"/crm/bulk/v8/read/{item['job']}/result")
        base = str(pull.config.get("api_domain"))
        split = urlsplit(path)
        if split.netloc and f"{split.scheme}://{split.netloc}".lower() != base:
            raise http.ProviderError("Zoho gave a download address on another host; refused.")
        token = await refresh(pull)
        download = await http.send(
            c,
            BUDGET,
            f"zoho:{pull.conn.id}",
            "GET",
            f"{base}{split.path}",
            headers={"Authorization": f"Zoho-oauthtoken {token}"},
        )
        if download.status_code != 200:
            raise _error(download)
        headers, rows = _shape(item["module"], _csv_from_zip(download.content), people)
        if headers:
            pull.set_headers(index, headers)
            current = pull.imp.parts[index]["headers"]
            if current != headers:  # a later page of the same module: line columns up by name
                position = {h: i for i, h in enumerate(headers)}
                rows = [
                    [
                        r[position[h]] if h in position and position[h] < len(r) else ""
                        for h in current
                    ]
                    for r in rows
                ]
            await pull.append(index, rows)
        if result.get("more_records"):
            item["job"] = None
            if result.get("next_page_token"):
                item["token"] = result["next_page_token"]
            else:
                item["page"] = int(item.get("page") or 1) + 1
        else:
            item["done"] = True
        pull.save_state(state)
        return 0
