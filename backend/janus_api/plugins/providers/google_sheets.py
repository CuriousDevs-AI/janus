"""Google Sheets as a lead source: sign in with the narrow drive.file scope, the admin picks one
spreadsheet in the Google Picker, Janus reads new rows every few minutes.

Docs this follows:
- OAuth for web server apps (authorization code, offline access, PKCE S256, refresh, revoke):
  https://developers.google.com/identity/protocols/oauth2/web-server
- drive.file is non-sensitive and covers only files the person opens with the app (the Picker
  with this project's app id): https://developers.google.com/workspace/drive/api/guides/api-specific-auth
  and https://developers.google.com/workspace/drive/picker/guides/overview
- Sheets API v4 spreadsheets.get / spreadsheets.values.batchGet:
  https://developers.google.com/workspace/sheets/api/reference/rest
- Limits: 60 read requests per minute per user, 300 per minute per project; over the limit is
  HTTP 429; truncated exponential backoff: https://developers.google.com/workspace/sheets/api/limits
- The id_token from the token endpoint may be read without checking its signature, because it
  came straight from Google over TLS:
  https://developers.google.com/identity/openid-connect/openid-connect#obtainuserinfo

Rows are read by position, but a lead is recognised by a fingerprint of the columns mapped to
lead fields (and the sheet's timestamp column, if any), so a row inserted in the middle, a
re-sorted sheet or a second read never makes the same lead twice; the receipt key is the
fingerprint. See plan_rows for exactly which rows are new.
"""

import base64
import difflib
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins.providers import forms_oauth

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
# drive.file: only files this person picks for Janus. openid + email: which Google account it is
# (shown on the connection, and so disconnecting one sheet never revokes another sheet's access).
SCOPES = "openid email https://www.googleapis.com/auth/drive.file"
SPREADSHEET_ID = re.compile(r"^[A-Za-z0-9_-]{20,128}$")

POLL_EVERY = 180  # seconds between reads of one sheet
CATCH_UP_EVERY = 20  # while a backlog of existing rows is being imported
LOOKBACK = 100  # rows above the cursor re-read each time, to catch rows inserted above it
PAGE = 1000  # rows read per request
MAX_PER_POLL = 300  # leads made per poll; the rest follow on the next one
LAST_COLUMN = "ZZ"

# What a column can feed. city and product are not lead fields of their own: they go into the
# requirement text and are kept on the event, so a route can filter or assign by them.
TARGETS = (
    "name",
    "first_name",
    "last_name",
    "phone",
    "email",
    "company",
    "city",
    "product",
    "requirement",
    "campaign",
    "owner_email",
)

# Header words, English, Hindi and Hinglish, as people actually title their columns.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "first_name": ("first name", "firstname", "pehla naam", "पहला नाम"),
    "last_name": ("last name", "lastname", "surname", "upnaam", "उपनाम"),
    "name": (
        "name",
        "full name",
        "customer name",
        "client name",
        "lead name",
        "contact name",
        "your name",
        "naam",
        "nam",
        "grahak ka naam",
        "नाम",
        "पूरा नाम",
        "ग्राहक का नाम",
    ),
    "phone": (
        "phone",
        "phone no",
        "phone number",
        "mobile",
        "mobile no",
        "mobile number",
        "mob",
        "mob no",
        "contact",
        "contact no",
        "contact number",
        "whatsapp",
        "whatsapp no",
        "whatsapp number",
        "cell",
        "telephone",
        "number",
        "phone_number",
        "mobile_number",
        "फ़ोन",
        "फोन",
        "मोबाइल",
        "मोबाइल नंबर",
        "फोन नंबर",
    ),
    "email": ("email", "e-mail", "email id", "email address", "mail", "mail id", "ईमेल"),
    "company": (
        "company",
        "company name",
        "firm",
        "firm name",
        "business",
        "business name",
        "organisation",
        "organization",
        "kampani",
        "dukan",
        "shop name",
        "कंपनी",
        "फर्म",
    ),
    "city": (
        "city",
        "location",
        "town",
        "district",
        "area",
        "shahar",
        "shehar",
        "sheher",
        "jila",
        "शहर",
        "जिला",
        "स्थान",
    ),
    "product": (
        "product",
        "products",
        "item",
        "service",
        "interested in",
        "course",
        "model",
        "उत्पाद",
        "सेवा",
    ),
    "requirement": (
        "requirement",
        "requirements",
        "message",
        "query",
        "enquiry",
        "inquiry",
        "remarks",
        "comments",
        "details",
        "description",
        "notes",
        "zaroorat",
        "jarurat",
        "sandesh",
        "जरूरत",
        "ज़रूरत",
        "संदेश",
        "विवरण",
    ),
    "campaign": ("campaign", "campaign name", "utm campaign", "utm_campaign", "ad name"),
    "owner_email": ("owner email", "assigned to email", "sales rep email", "agent email"),
}
TIMESTAMP_WORDS = ("timestamp", "time stamp", "submitted at", "date", "samay", "दिनांक", "समय")


class GoogleError(Exception):
    """kind: auth (sign-in no longer works), forbidden, not_found, bad_range, rate_limited,
    unavailable."""

    def __init__(self, kind: str, retry_after: int = 0, detail: str = ""):
        super().__init__(kind)
        self.kind, self.retry_after, self.detail = kind, retry_after, detail


# ── Sign-in ───────────────────────────────────────────────────────────────────────────────────


def configured() -> bool:
    s = get_settings()
    return bool(
        s.google_client_id
        and s.google_client_secret.get_secret_value()
        and s.google_picker_api_key
        and s.google_app_id
    )


def missing(_: object = None) -> str | None:
    """None when this server can offer Google sign-in, else the honest reason it cannot."""
    if configured():
        return None
    return (
        "Waiting for setup: this Janus server does not have its Google sign-in yet (client id "
        "and secret, Picker key and project number), and Google is still checking the Janus app."
    )


def redirect_uri() -> str:
    return get_settings().frontend_url.rstrip("/") + "/plugins/connect/google"


def authorize_url(state: str, challenge: str, login_hint: str | None = None) -> str:
    params = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        # consent: Google sends a refresh token every time, so a reconnect always works.
        "prompt": "consent select_account",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(params)}"


def _client_auth() -> dict[str, str]:
    s = get_settings()
    return {
        "client_id": s.google_client_id,
        "client_secret": s.google_client_secret.get_secret_value(),
    }


async def exchange(code: str, verifier: str) -> dict[str, Any]:
    async with forms_oauth.client() as http:
        response = await http.post(
            TOKEN_URL,
            data={
                **_client_auth(),
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri(),
            },
        )
    tokens = forms_oauth.tokens_of(response)
    if response.status_code != 200 or not tokens.get("access_token"):
        raise ApiError(
            "google_sign_in_failed",
            "Google did not accept the sign-in. Start again from Plugins.",
            400,
        )
    if "https://www.googleapis.com/auth/drive.file" not in str(tokens.get("scope", "")).split():
        raise ApiError(
            "google_scope_missing",
            "Tick the box that lets Janus see the files you pick, then try again.",
            400,
        )
    if not tokens.get("refresh_token"):
        raise ApiError(
            "google_no_refresh",
            "Google did not give Janus lasting access. Remove Janus in your Google account's "
            "third-party access page, then connect again.",
            400,
        )
    return tokens


async def refresh(refresh_token: str) -> dict[str, Any]:
    try:
        async with forms_oauth.client() as http:
            response = await http.post(
                TOKEN_URL,
                data={
                    **_client_auth(),
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
    except httpx.HTTPError as error:
        raise GoogleError("unavailable") from error
    tokens = forms_oauth.tokens_of(response)
    if response.status_code in (400, 401) and tokens.get("error") in (
        "invalid_grant",
        "unauthorized_client",
        "invalid_client",
    ):
        raise GoogleError("auth", detail=str(tokens.get("error")))
    if response.status_code == 429:
        raise GoogleError("rate_limited", forms_oauth.retry_after(response, 60))
    if response.status_code != 200 or not tokens.get("access_token"):
        raise GoogleError("unavailable")
    return tokens


async def revoke(token: str) -> bool:
    """The token goes in the form body, never the URL (URLs end up in logs)."""
    try:
        async with forms_oauth.client(10) as http:
            response = await http.post(REVOKE_URL, data={"token": token})
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def account_of(tokens: dict[str, Any]) -> dict[str, str]:
    """The Google account's stable id and email from the id_token's claims."""
    raw = str(tokens.get("id_token") or "")
    parts = raw.split(".")
    if len(parts) != 3:
        return {}
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except ValueError:
        return {}
    out = {}
    if isinstance(claims.get("sub"), str):
        out["sub"] = claims["sub"][:64]
    if isinstance(claims.get("email"), str):
        out["email"] = claims["email"][:320]
    return out


# ── Sheets API ────────────────────────────────────────────────────────────────────────────────


def _raise_for(response: httpx.Response) -> None:
    if response.status_code == 200:
        return
    if response.status_code == 401:
        raise GoogleError("auth")
    if response.status_code == 429:
        raise GoogleError("rate_limited", forms_oauth.retry_after(response, 60))
    if response.status_code == 403:
        reason = json.dumps(forms_oauth.tokens_of(response))[:300]
        if "RATE_LIMIT" in reason.upper() or "rateLimitExceeded" in reason:
            raise GoogleError("rate_limited", forms_oauth.retry_after(response, 60))
        raise GoogleError("forbidden", detail=reason)
    if response.status_code == 404:
        raise GoogleError("not_found")
    if response.status_code == 400:
        raise GoogleError("bad_range")
    raise GoogleError("unavailable", forms_oauth.retry_after(response, 30))


async def spreadsheet(access_token: str, spreadsheet_id: str) -> dict[str, Any]:
    """Title and tabs (id, title, rows in the grid)."""
    if not SPREADSHEET_ID.fullmatch(spreadsheet_id):
        raise GoogleError("not_found")
    try:
        async with forms_oauth.client() as http:
            response = await http.get(
                f"{SHEETS}/{spreadsheet_id}",
                params={
                    "fields": "properties.title,sheets.properties(sheetId,title,index,"
                    "sheetType,gridProperties.rowCount)"
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError as error:
        raise GoogleError("unavailable") from error
    _raise_for(response)
    data = forms_oauth.tokens_of(response)
    tabs = []
    for sheet in data.get("sheets") or []:
        props = sheet.get("properties") or {}
        if props.get("sheetType", "GRID") != "GRID":
            continue
        tabs.append(
            {
                "sheetId": int(props.get("sheetId", 0)),
                "title": str(props.get("title", ""))[:100],
                "rows": int((props.get("gridProperties") or {}).get("rowCount", 0)),
            }
        )
    return {"title": str((data.get("properties") or {}).get("title", ""))[:200], "tabs": tabs}


def a1(tab: str, first: int, last: int) -> str:
    """'Leads – Delhi'!A2:ZZ1001 (quotes inside a tab name are doubled)."""
    return "'" + tab.replace("'", "''") + f"'!A{first}:{LAST_COLUMN}{last}"


async def read(access_token: str, spreadsheet_id: str, ranges: list[str]) -> list[list[list[str]]]:
    """values:batchGet, formatted as the sheet shows them; one read request for all ranges."""
    if not SPREADSHEET_ID.fullmatch(spreadsheet_id):
        raise GoogleError("not_found")
    query: list[tuple[str, str | int | float | bool | None]] = [
        *(("ranges", r) for r in ranges),
        ("majorDimension", "ROWS"),
        ("valueRenderOption", "FORMATTED_VALUE"),
    ]
    try:
        async with forms_oauth.client(60) as http:
            response = await http.get(
                f"{SHEETS}/{quote(spreadsheet_id)}/values:batchGet",
                params=query,
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError as error:
        raise GoogleError("unavailable") from error
    _raise_for(response)
    out = []
    for item in forms_oauth.tokens_of(response).get("valueRanges") or []:
        rows = item.get("values") or []
        out.append([[_cell(c) for c in row] for row in rows if isinstance(row, list)])
    while len(out) < len(ranges):
        out.append([])
    return out


def _cell(value: object) -> str:
    text = value if isinstance(value, str) else "" if value is None else str(value)
    return text.replace("\x00", "").strip()[:4000]


# ── Headers and mapping ───────────────────────────────────────────────────────────────────────


def _words(header: str) -> str:
    text = unicodedata.normalize("NFKC", header).casefold()
    text = re.sub(r"[\s_.:\-/()*?#]+", " ", text).strip()
    return text


def guess(header: str) -> str | None:
    words = _words(header)
    if not words:
        return None
    for target, names in SYNONYMS.items():
        if words in {_words(n) for n in names}:
            return target
    # "Your mobile number (10 digits)", "Customer's City": a known word inside the header.
    for target in ("email", "phone", "first_name", "last_name", "city", "company", "product"):
        for name in SYNONYMS[target]:
            if len(_words(name)) >= 4 and re.search(rf"\b{re.escape(_words(name))}\b", words):
                return target
    if re.search(r"\b(naam|name)\b", words):
        return "name"
    return None


def suggest(headers: list[str]) -> list[dict[str, str | None]]:
    """A target for each column (None: not used), each target at most once."""
    used: set[str] = set()
    out: list[dict[str, str | None]] = []
    for header in headers:
        target = guess(header)
        if target in used:
            target = None
        if target:
            used.add(target)
        out.append({"header": header, "target": target})
    if "name" in used and ({"first_name", "last_name"} & used):
        for item in out:
            if item["target"] in ("first_name", "last_name"):
                item["target"] = None
    return out


def detect_header(rows: list[list[str]]) -> int:
    """1-based header row among the first rows: the first with two or more text cells that are
    not numbers or emails. Defaults to row 1."""
    for index, row in enumerate(rows[:10]):
        cells = [c for c in row if c]
        texts = [c for c in cells if not re.fullmatch(r"[+\d\s().-]+", c) and "@" not in c]
        if len(texts) >= 2 and len(texts) >= len(cells) * 0.6:
            return index + 1
    return 1


def slug(header: str, taken: set[str]) -> str:
    base = re.sub(r"\W+", "_", unicodedata.normalize("NFKC", header).casefold()).strip("_")
    base = (base or "column")[:50]
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def resolve(headers: list[str], columns: list[dict[str, Any]]) -> dict[str, int]:
    """Where each mapped column is now, by its header text (columns may have moved)."""
    positions: dict[str, int] = {}
    seen: dict[str, int] = {}
    for index, header in enumerate(headers):
        seen.setdefault(_words(header), index)
    for column in columns:
        target = column.get("target")
        key = _words(str(column.get("header", "")))
        if target and key in seen:
            positions[str(target)] = seen[key]
    return positions


def timestamp_column(headers: list[str]) -> int | None:
    for index, header in enumerate(headers):
        if _words(header) in {_words(w) for w in TIMESTAMP_WORDS}:
            return index
    return None


# ── Rows ──────────────────────────────────────────────────────────────────────────────────────


def _at(row: list[str], index: int | None) -> str:
    return row[index] if index is not None and index < len(row) else ""


def fingerprint(row: list[str], positions: dict[str, int], stamp: int | None) -> str:
    parts = [f"{t}={_at(row, i).casefold()}" for t, i in sorted(positions.items())]
    if stamp is not None and stamp not in positions.values():
        parts.append(f"ts={_at(row, stamp)}")
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def memory(row: list[str], positions: dict[str, int], stamp: int | None) -> str:
    """What Janus keeps about a row it has read: its fingerprint and a short hash of each lead
    column, so an edited row can still be told apart from a new one next to it."""
    cells = ",".join(
        hashlib.sha256(f"{t}={_at(row, i).casefold()}".encode()).hexdigest()[:6]
        for t, i in sorted(positions.items())
        if _at(row, i)
    )
    return f"{fingerprint(row, positions, stamp)}|{cells}"


def _likeness(a: str, b: str) -> int:
    left = set(a.partition("|")[2].split(",")) - {""}
    return len(left & set(b.partition("|")[2].split(",")))


def has_any(row: list[str], positions: dict[str, int]) -> bool:
    return any(_at(row, i) for i in positions.values())


def reachable(row: list[str], positions: dict[str, int]) -> bool:
    return bool(_at(row, positions.get("phone")) or _at(row, positions.get("email")))


@dataclass
class Plan:
    new_rows: list[int]
    cursor: int
    # Fingerprints of the rows Janus has read, in sheet order, for the rows just above the cursor.
    seen: list[str]
    more: bool = False
    fps: dict[int, str] = field(default_factory=dict)


def plan_rows(
    window: dict[int, list[str]],
    start: int,
    seen: list[str],
    positions: dict[str, int],
    stamp: int | None,
    *,
    top: bool,
) -> Plan:
    """Which rows of the window (row number → cells, read from row `start`) are new leads.

    Janus remembers the fingerprints of the last rows it read, in order, and lines them up with
    what the sheet holds now, the way a diff does:
    - rows that line up are known (a sorted, shifted or annotated sheet changes nothing, since
      only the lead columns count);
    - rows that appear between known rows, or after them, are new (inserted or added);
    - a known row whose lead columns changed lines up with its old self and is an edit, not a
      new lead; only rows beyond the ones replaced are new.
    Only rows with a phone or email count, so a row someone is still typing comes in once it
    is complete. `top` says the window starts right under the header; otherwise rows that
    appear before the first known row only slid in from above (rows inserted higher up).
    """
    rows = sorted(n for n in window if reachable(window[n], positions))
    kept = {n: memory(window[n], positions, stamp) for n in rows}
    fps = {n: kept[n].partition("|")[0] for n in rows}
    current = [fps[n] for n in rows]
    old = [s.partition("|")[0] for s in seen]
    fresh: list[int] = []
    matcher = difflib.SequenceMatcher(None, old, current, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            if j1 == 0 and seen and not top:
                continue
            fresh.extend(rows[j1:j2])
        elif tag == "replace":
            # Each old row pairs with the most alike new row there (an edit); the rest are new.
            candidates = list(rows[j1:j2])
            for before in seen[i1:i2]:
                if not candidates:
                    break
                likeness = {n: _likeness(before, kept[n]) for n in candidates}
                best = max(candidates, key=likeness.__getitem__)
                # Nothing in common: the row was overwritten with someone new.
                if likeness[best]:
                    candidates.remove(best)
            fresh.extend(sorted(candidates))
    last = max((n for n, row in window.items() if any(row)), default=start - 1)
    new_rows, left = fresh[:MAX_PER_POLL], set(fresh[MAX_PER_POLL:])
    # With a backlog the cursor stops at the last lead made; the rest follow next time.
    cursor = new_rows[-1] if left else max(last, start - 1)
    keep_from = cursor - LOOKBACK
    return Plan(
        new_rows=new_rows,
        cursor=cursor,
        seen=[kept[n] for n in rows if keep_from < n <= cursor and n not in left],
        more=bool(left),
        fps=fps,
    )


def shape(
    row: list[str],
    headers: list[str],
    positions: dict[str, int],
    meta: dict[str, Any],
    number: int,
) -> dict[str, object]:
    """The event Janus keeps for one row: lead fields on top, every column under "columns"."""
    value = {t: _at(row, i) for t, i in positions.items() if _at(row, i)}
    name = value.get("name") or " ".join(
        filter(None, (value.get("first_name"), value.get("last_name")))
    )
    payload: dict[str, object] = {}
    if name:
        payload["name"] = name[:160]
    for key in ("phone", "email", "company", "campaign", "owner_email", "city", "product"):
        if value.get(key):
            payload[key] = value[key]
    if payload.get("email") and "@" not in str(payload["email"]):
        payload.pop("email")
    details = [value.get("requirement", "")]
    if value.get("product"):
        details.append(f"Product: {value['product']}")
    if value.get("city"):
        details.append(f"City: {value['city']}")
    requirement = " · ".join(d for d in details if d)
    if requirement:
        payload["requirement"] = requirement[:4000]
    taken: set[str] = set()
    payload["columns"] = {
        slug(h, taken): _at(row, i) for i, h in enumerate(headers) if h and _at(row, i)
    }
    payload["sheet"] = {
        "spreadsheet_id": meta.get("spreadsheet_id"),
        "title": meta.get("spreadsheet_title"),
        "tab": meta.get("tab"),
        "row": number,
    }
    payload["source_detail"] = f"{meta.get('spreadsheet_title') or 'Sheet'} / {meta.get('tab')}"
    return payload


def receipt_key(meta: dict[str, Any], fp: str) -> str:
    raw = f"{meta.get('spreadsheet_id')}|{meta.get('sheet_id')}|{fp}"
    return "gs:" + hashlib.sha256(raw.encode()).hexdigest()[:48]
