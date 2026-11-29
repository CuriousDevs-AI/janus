"""Google Sheets, Google Forms, Typeform and website forms (the forms family of plugins), with
Google's and Typeform's APIs mocked at the HTTP layer."""

import base64
import hashlib
import hmac
import json
import os
import re
from collections.abc import AsyncIterator, Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.core.config import get_settings
from janus_api.plugins.providers import forms_family, forms_oauth
from janus_api.plugins.providers import google_sheets as gs
from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

SHEET_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    while await run_once(worker):
        pass


class Fake:
    """Google and Typeform as far as Janus uses them."""

    def __init__(self) -> None:
        self.rows: list[list[str]] = []
        self.calls: list[httpx.Request] = []
        self.fail_next: int | None = None
        self.revoked: list[str] = []
        self.webhooks: dict[str, dict[str, Any]] = {}
        self.responses: list[dict[str, Any]] = []
        self.refreshes = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = request.url
        if self.fail_next is not None and url.host == "sheets.googleapis.com":
            status, self.fail_next = self.fail_next, None
            return httpx.Response(status, json={"error": {"code": status}})
        if url.host == "oauth2.googleapis.com" and url.path == "/token":
            form = parse_qs(request.content.decode())
            assert form["client_secret"] == ["google-secret"]
            if form["grant_type"] == ["authorization_code"]:
                assert form["code_verifier"][0] and form["code"] == ["good-code"]
                claims = {"sub": "g-123", "email": "owner@example.in"}
                body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
                return httpx.Response(
                    200,
                    json={
                        "access_token": "g-access",
                        "expires_in": 3599,
                        "refresh_token": "g-refresh",
                        "scope": "openid https://www.googleapis.com/auth/drive.file "
                        "https://www.googleapis.com/auth/userinfo.email",
                        "id_token": f"e30.{body}.sig",
                    },
                )
            self.refreshes += 1
            return httpx.Response(200, json={"access_token": "g-access-2", "expires_in": 3599})
        if url.host == "oauth2.googleapis.com" and url.path == "/revoke":
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        if url.host == "sheets.googleapis.com":
            assert request.headers["Authorization"].startswith("Bearer g-access")
            if url.path == f"/v4/spreadsheets/{SHEET_ID}":
                return httpx.Response(
                    200,
                    json={
                        "properties": {"title": "Website leads"},
                        "sheets": [
                            {
                                "properties": {
                                    "sheetId": 0,
                                    "title": "Leads",
                                    "gridProperties": {"rowCount": 1000},
                                }
                            }
                        ],
                    },
                )
            if url.path == f"/v4/spreadsheets/{SHEET_ID}/values:batchGet":
                ranges = url.params.get_list("ranges")
                out = []
                for r in ranges:
                    first, last = map(int, re.findall(r"A(\d+):ZZ(\d+)", r)[0])
                    out.append({"range": r, "values": self.rows[first - 1 : last]})
                return httpx.Response(200, json={"valueRanges": out})
        if url.host == "api.typeform.com":
            if url.path == "/oauth/token":
                form = parse_qs(request.content.decode())
                if form["grant_type"] == ["authorization_code"]:
                    return httpx.Response(
                        200,
                        json={
                            "access_token": "t-access",
                            "refresh_token": "t-refresh",
                            "expires_in": 604800,
                            "token_type": "Bearer",
                        },
                    )
                return httpx.Response(
                    200, json={"access_token": "t-access-2", "refresh_token": "t-refresh-2"}
                )
            assert request.headers["Authorization"].startswith("Bearer t-access")
            if url.path == "/forms":
                return httpx.Response(
                    200,
                    json={"items": [{"id": "abc123", "title": "Enquiry"}], "page_count": 1},
                )
            if url.path == "/forms/abc123":
                return httpx.Response(
                    200,
                    json={
                        "title": "Enquiry",
                        "fields": [
                            {
                                "id": "f1",
                                "ref": "your_name",
                                "title": "Aapka naam?",
                                "type": "short_text",
                            },
                            {
                                "id": "f2",
                                "ref": "mobile",
                                "title": "Mobile number",
                                "type": "phone_number",
                            },
                            {
                                "id": "g1",
                                "ref": "group",
                                "type": "group",
                                "properties": {
                                    "fields": [
                                        {
                                            "id": "f3",
                                            "ref": "city",
                                            "title": "Shahar",
                                            "type": "dropdown",
                                        }
                                    ]
                                },
                            },
                        ],
                        "hidden": ["utm_campaign"],
                    },
                )
            match = re.fullmatch(r"/forms/abc123/webhooks/(janus-\d+)", url.path)
            if match:
                if request.method == "PUT":
                    self.webhooks[match[1]] = json.loads(request.content)
                    return httpx.Response(200, json={"tag": match[1]})
                if request.method == "DELETE":
                    self.webhooks.pop(match[1], None)
                    return httpx.Response(204)
            if url.path == "/forms/abc123/responses":
                return httpx.Response(200, json={"items": self.responses, "page_count": 1})
        return httpx.Response(404, json={"error": "not mocked: " + str(url)})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    f = Fake()
    monkeypatch.setattr(forms_oauth, "TRANSPORT", httpx.MockTransport(f.handler))
    settings = get_settings()
    monkeypatch.setattr(settings, "google_client_id", SecretStr("google-client"))
    monkeypatch.setattr(settings, "google_client_secret", SecretStr("google-secret"))
    monkeypatch.setattr(settings, "google_picker_api_key", "picker-key")
    monkeypatch.setattr(settings, "google_app_id", "123456789012")
    monkeypatch.setattr(settings, "typeform_client_id", SecretStr("tf-client"))
    monkeypatch.setattr(settings, "typeform_client_secret", SecretStr("tf-secret"))
    yield f


async def leads(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    response = await client.get("/v1/leads", headers=owner.headers)
    assert response.status_code == 200, response.text
    return list(response.json())


async def due_now(admin_engine: AsyncEngine, connection_id: str) -> None:
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE plugin_connections SET config = (config - 'lease_until') || "
                "jsonb_build_object('next_run_at', now()::text) WHERE id = :id"
            ),
            {"id": int(connection_id)},
        )


async def config_of(admin_engine: AsyncEngine, connection_id: str) -> dict[str, Any]:
    async with admin_engine.begin() as db:
        value = await db.scalar(
            text("SELECT config FROM plugin_connections WHERE id = :id"), {"id": int(connection_id)}
        )
    return dict(value)


async def catalogue(client: httpx.AsyncClient, owner: Account) -> dict[str, dict[str, Any]]:
    response = await client.get("/v1/plugins/catalog", headers=owner.headers)
    return {p["key"]: p for c in response.json() for p in c["plugins"]}


async def test_catalogue_waits_honestly_without_platform_credentials(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    by_key = await catalogue(client, owner)
    for key in ("google_sheets", "google_forms", "typeform"):
        assert by_key[key]["availability"] == "needs_approval", key
        assert "Waiting for setup" in by_key[key]["availabilityNote"]
        assert not any(m["available"] for m in by_key[key]["methods"])
    started = await client.post(
        "/v1/plugins/google/start", headers=owner.headers, json={"label": "Leads"}
    )
    assert started.status_code == 422 and "Waiting for setup" in started.text
    assert "Pub/Sub" in by_key["google_forms"]["note"]
    assert any("Send test data" in s for s in by_key["google_ads"]["steps"])


async def connect_sheet(client: httpx.AsyncClient, owner: Account, fake: Fake) -> str:
    started = await client.post(
        "/v1/plugins/google/start", headers=owner.headers, json={"label": "Google Sheets"}
    )
    assert started.status_code == 200, started.text
    url = urlparse(started.json()["authorizeUrl"])
    query = parse_qs(url.query)
    assert url.netloc == "accounts.google.com"
    assert "https://www.googleapis.com/auth/drive.file" in query["scope"][0].split()
    assert "spreadsheets" not in query["scope"][0]  # never the wide Sheets scope
    assert query["code_challenge_method"] == ["S256"] and query["access_type"] == ["offline"]
    finished = await client.post(
        "/v1/plugins/google/finish",
        headers=owner.headers,
        json={"code": "good-code", "state": query["state"][0]},
    )
    assert finished.status_code == 200, finished.text
    return str(finished.json()["connectionId"])


async def test_google_sheet_rows_become_leads_once(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: Fake,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    assert (await catalogue(client, owner))["google_sheets"]["availability"] == "available"
    cid = await connect_sheet(client, owner, fake)
    base = f"/v1/plugins/google/connections/{cid}"
    listed = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    mine = next(c for c in listed if c["id"] == cid)
    assert mine["health"] == "needs_attention" and "Pick the sheet" in mine["healthReason"]
    assert mine["endpoint"]["ingestUrl"] is None  # nothing to paste anywhere
    assert mine["tokenExpiresAt"] is None  # an hour-long access token is not a "sign-in expiry"

    picker = await client.post(f"{base}/picker", headers=owner.headers)
    assert picker.json() == {
        "accessToken": "g-access",
        "developerKey": "picker-key",
        "appId": "123456789012",
        "accountEmail": "owner@example.in",
    }
    assert picker.headers["cache-control"] == "no-store"
    picked = await client.post(
        f"{base}/pick", headers=owner.headers, json={"spreadsheetId": SHEET_ID}
    )
    assert picked.json()["tabs"] == [{"sheetId": 0, "title": "Leads", "rows": 1000}]

    fake.rows = [
        ["Naam", "Mobile No", "Shahar", "Email ID", "Zaroorat", "Status"],
        ["Asha Verma", "98765 43210", "Delhi", "", "40 chairs", ""],
        ["Ravi", "", "Pune", "ravi@example.in", "Sofa", "called"],
    ]
    preview = await client.post(
        f"{base}/preview", headers=owner.headers, json={"spreadsheetId": SHEET_ID, "sheetId": 0}
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["headerRow"] == 1 and len(data["sample"]) == 2
    assert [c["target"] for c in data["suggested"]] == [
        "name",
        "phone",
        "city",
        "email",
        "requirement",
        None,
    ]
    no_contact = await client.put(
        f"{base}/setup",
        headers=owner.headers,
        json={
            "spreadsheetId": SHEET_ID,
            "sheetId": 0,
            "headerRow": 1,
            "columns": [{"header": "Naam", "target": "name"}],
            "start": "existing",
        },
    )
    assert no_contact.status_code == 422
    setup = await client.put(
        f"{base}/setup",
        headers=owner.headers,
        json={
            "spreadsheetId": SHEET_ID,
            "sheetId": 0,
            "headerRow": 1,
            "columns": [
                {"header": h, "target": c["target"]}
                for h, c in zip(data["headers"], data["suggested"], strict=True)
            ],
            "start": "existing",
        },
    )
    assert setup.status_code == 200, setup.text
    assert setup.json()["setup"] == "ready"

    assert await forms_family.run_once(worker)
    await drain(worker)
    made = await leads(client, owner)
    assert len(made) == 2
    asha = next(lead for lead in made if "40 chairs" in (lead["requirement"] or ""))
    assert asha["requirement"] == "40 chairs · City: Delhi" and asha["source"] == "webhook"
    connections = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    mine = next(c for c in connections if c["id"] == cid)
    assert mine["health"] == "connected" and mine["label"] == "Website leads – Leads"

    # A row inserted above, a row added below, a remark added and a typo fixed in old rows:
    # two new leads, nothing twice.
    fake.rows = [
        fake.rows[0],
        ["Asha Verma", "98765 43210", "Delhi", "", "40 chairs", "called back"],
        ["Meena", "9123456780", "Jaipur", "", "Tables", ""],
        ["Ravi K", "", "Pune", "ravi@example.in", "Sofa", "called"],
        ["Karan", "9988776655", "Noida", "", "Desk", ""],
    ]
    await due_now(admin_engine, cid)
    assert await forms_family.run_once(worker)
    await drain(worker)
    assert len(await leads(client, owner)) == 4

    # Read again with nothing new: nothing made.
    await due_now(admin_engine, cid)
    assert await forms_family.run_once(worker)
    await drain(worker)
    assert len(await leads(client, owner)) == 4

    # Someone still typing a row (no phone yet): it waits and comes in once complete.
    fake.rows.append(["Neha", "", "", "", "", ""])
    await due_now(admin_engine, cid)
    await forms_family.run_once(worker)
    fake.rows[-1] = ["Neha", "9876501234", "", "", "", ""]
    await due_now(admin_engine, cid)
    await forms_family.run_once(worker)
    await drain(worker)
    assert len(await leads(client, owner)) == 5

    # Google says slow down: Janus backs off quietly, without an alarm.
    fake.fail_next = 429
    await due_now(admin_engine, cid)
    assert await forms_family.run_once(worker)
    config = await config_of(admin_engine, cid)
    assert config["failures"] == 1 and "attention" not in config

    # The sheet's access is removed: the connection says so plainly.
    fake.fail_next = 403
    await due_now(admin_engine, cid)
    await forms_family.run_once(worker)
    mine = (await client.get(f"/v1/plugins/connections/{cid}", headers=owner.headers)).json()
    assert mine["health"] == "needs_attention" and "can no longer open" in mine["healthReason"]

    test = await client.post(f"/v1/plugins/connections/{cid}/test", headers=owner.headers, json={})
    names = {c["name"]: c["ok"] for c in test.json()["checks"]}
    assert names["Google sign-in"] and names["Sheet"]
    assert "Token" not in names

    # A second sheet from the same account, then disconnecting the first keeps the grant.
    another = await client.post(
        f"{base}/another", headers=owner.headers, json={"label": "Second sheet"}
    )
    assert another.status_code == 201, another.text
    gone = await client.post(f"/v1/plugins/connections/{cid}/disconnect", headers=owner.headers)
    assert gone.status_code == 204 and fake.revoked == []
    again = await client.post(f"/v1/plugins/connections/{cid}/reconnect", headers=owner.headers)
    assert again.status_code == 422 and "Sign in with Google again" in again.text
    second = another.json()["connectionId"]
    await client.post(f"/v1/plugins/connections/{second}/disconnect", headers=owner.headers)
    assert fake.revoked == ["g-refresh"]


async def test_google_only_new_rows_from_now(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: Fake,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    cid = await connect_sheet(client, owner, fake)
    base = f"/v1/plugins/google/connections/{cid}"
    await client.post(f"{base}/pick", headers=owner.headers, json={"spreadsheetId": SHEET_ID})
    fake.rows = [
        ["Timestamp", "Name", "Phone"],
        ["1/12/2026 10:00:00", "Old one", "9876543210"],
    ]
    setup = await client.put(
        f"{base}/setup",
        headers=owner.headers,
        json={
            "spreadsheetId": SHEET_ID,
            "sheetId": 0,
            "headerRow": 1,
            "columns": [
                {"header": "Name", "target": "name"},
                {"header": "Phone", "target": "phone"},
            ],
            "start": "new",
        },
    )
    assert setup.status_code == 200, setup.text
    await forms_family.run_once(worker)
    await drain(worker)
    assert await leads(client, owner) == []
    # The same person sending the form again later is a new response (its own timestamp).
    fake.rows.append(["2/12/2026 09:00:00", "Old one", "9876543210"])
    await due_now(admin_engine, cid)
    await forms_family.run_once(worker)
    await drain(worker)
    assert len(await leads(client, owner)) == 1


async def test_google_sign_in_state_belongs_to_its_starter(
    client: httpx.AsyncClient, mailbox: Mailbox, fake: Fake
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    started = await client.post(
        "/v1/plugins/google/start", headers=owner.headers, json={"label": "Leads"}
    )
    state = parse_qs(urlparse(started.json()["authorizeUrl"]).query)["state"][0]
    stolen = await client.post(
        "/v1/plugins/google/finish",
        headers=other.headers,
        json={"code": "good-code", "state": state},
    )
    assert stolen.status_code == 400
    forged = await client.post(
        "/v1/plugins/google/finish",
        headers=owner.headers,
        json={"code": "good-code", "state": "x" * 40},
    )
    assert forged.status_code == 400


def test_plan_rows_rules() -> None:
    positions = {"name": 0, "phone": 1}
    rows = {2: ["A", "1"], 3: ["B", "2"]}
    first = gs.plan_rows(rows, 2, [], positions, None, top=True)
    assert first.new_rows == [2, 3] and first.cursor == 3
    # An edit: not new.
    edited = gs.plan_rows(
        {2: ["A", "1"], 3: ["Bee", "2"]}, 2, first.seen, positions, None, top=True
    )
    assert edited.new_rows == [] and len(edited.seen) == 2
    # An insert between known rows, an edit and an added row together.
    mixed = gs.plan_rows(
        {2: ["Ay", "1"], 3: ["New", "9"], 4: ["Bee", "2"], 5: ["Last", "7"]},
        2,
        edited.seen,
        positions,
        None,
        top=True,
    )
    assert mixed.new_rows == [3, 5] and mixed.cursor == 5
    # Rows sliding into a window that does not start at the header are not new.
    slid = gs.plan_rows(
        {50: ["Above", "5"], 51: ["Ay", "1"], 52: ["New", "9"]},
        50,
        [fingerprint for fingerprint in mixed.seen[:2]],
        positions,
        None,
        top=False,
    )
    assert slid.new_rows == []
    # A backlog is capped per read and the cursor waits at the last lead made.
    big = {n: [f"P{n}", str(n)] for n in range(2, 2 + gs.MAX_PER_POLL + 5)}
    capped = gs.plan_rows(big, 2, [], positions, None, top=True)
    assert len(capped.new_rows) == gs.MAX_PER_POLL and capped.more
    assert capped.cursor == capped.new_rows[-1]
    assert gs.guess("Mobile No.") == "phone" and gs.guess("शहर") == "city"
    assert gs.guess("Your WhatsApp number") == "phone" and gs.guess("Aapka naam") == "name"
    assert gs.detect_header([["Leads export"], ["Name", "Phone"], ["A", "98"]]) == 2


async def test_typeform_forms_webhook_and_backfill(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: Fake,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    started = await client.post(
        "/v1/plugins/typeform/start", headers=owner.headers, json={"label": "Typeform"}
    )
    query = parse_qs(urlparse(started.json()["authorizeUrl"]).query)
    assert query["scope"] == ["forms:read webhooks:write responses:read offline"]
    finished = await client.post(
        "/v1/plugins/typeform/finish",
        headers=owner.headers,
        json={"code": "tf-code", "state": query["state"][0]},
    )
    assert finished.status_code == 200, finished.text
    cid = finished.json()["connectionId"]
    base = f"/v1/plugins/typeform/connections/{cid}"
    forms = await client.get(f"{base}/forms", headers=owner.headers)
    assert forms.json() == [{"id": "abc123", "title": "Enquiry", "selected": False}]
    fields = (await client.get(f"{base}/forms/abc123", headers=owner.headers)).json()
    assert [(c["ref"], c["target"]) for c in fields["columns"]] == [
        ("your_name", "name"),
        ("mobile", "phone"),
        ("city", "city"),
    ]
    answer = {
        "token": "resp-1",
        "submitted_at": "2026-11-29T10:00:00Z",
        "answers": [
            {"field": {"ref": "your_name"}, "type": "text", "text": "Asha"},
            {"field": {"ref": "mobile"}, "type": "phone_number", "phone_number": "+919876543210"},
            {"field": {"ref": "city"}, "type": "choice", "choice": {"label": "Delhi"}},
        ],
        "hidden": {"utm_campaign": "diwali"},
    }
    fake.responses = [answer]
    saved = await client.put(
        f"{base}/forms",
        headers=owner.headers,
        json={
            "forms": [{"id": "abc123", "title": "Enquiry", "columns": fields["columns"]}],
            "backfill": True,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["imported"] == 1
    (hook,) = fake.webhooks.values()
    assert hook["event_types"] == {"form_response": True} and hook["enabled"] is True
    path = urlparse(hook["url"]).path
    assert path.startswith("/v1/ingest/typeform/")

    def delivery(response: dict[str, Any], secret: str) -> tuple[bytes, dict[str, str]]:
        body = json.dumps(
            {
                "event_id": "e1",
                "event_type": "form_response",
                "form_response": {**response, "form_id": "abc123"},
            }
        ).encode()
        sign = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest())
        return body, {"Typeform-Signature": "sha256=" + sign.decode()}

    body, headers = delivery(answer, hook["secret"])
    again = await client.post(path, content=body, headers=headers)
    assert again.status_code == 200  # the backfilled response again: kept once
    second = {
        **answer,
        "token": "resp-2",
        "answers": [
            {"field": {"ref": "mobile"}, "type": "phone_number", "phone_number": "+919123456780"}
        ],
    }
    body, headers = delivery(second, hook["secret"])
    assert (await client.post(path, content=body, headers=headers)).status_code == 200
    body, headers = delivery(second, "wrong-secret")
    assert (await client.post(path, content=body, headers=headers)).status_code == 401
    # The generic webhook door never accepts it.
    key = path.rsplit("/", 1)[1]
    generic = await client.post(f"/v1/ingest/webhooks/{key}", json={})
    assert generic.status_code == 404
    await drain(worker)
    made = await leads(client, owner)
    assert len(made) == 2
    assert any(lead["requirement"] == "City: Delhi" for lead in made)

    gone = await client.post(f"/v1/plugins/connections/{cid}/disconnect", headers=owner.headers)
    assert gone.status_code == 204 and fake.webhooks == {}


async def test_website_form_html_post_works_without_javascript(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    bad = await client.post(
        "/v1/web-forms",
        headers=owner.headers,
        json={"name": "Bad", "slug": "bad", "redirectUrl": "javascript:alert(1)"},
    )
    assert bad.status_code == 422
    made = await client.post(
        "/v1/web-forms",
        headers=owner.headers,
        json={
            "name": "Contact",
            "slug": "contact",
            "fieldsConfig": [
                {"name": "name", "label": "Name", "required": True},
                {"name": "phone", "label": "Phone", "type": "tel", "required": True},
                {"name": "requirement", "label": "Message", "type": "textarea"},
            ],
        },
    )
    assert made.status_code == 201, made.text
    form_id = made.json()["id"]
    embed = (await client.get(f"/v1/web-forms/{form_id}/embed", headers=owner.headers)).json()
    api = str(get_settings().public_api_url).rstrip("/")
    assert f'action="{api}/v1/web-forms/contact/submit"' in embed["html"]
    assert 'name="_janus_hp"' in embed["html"] and "<textarea" in embed["html"]

    form = {"Content-Type": "application/x-www-form-urlencoded"}
    page = await client.post(
        "/v1/web-forms/contact/submit",
        content="name=Asha&phone=9876543210&requirement=40+chairs&_janus_hp=",
        headers=form,
    )
    assert page.status_code == 200 and "Thank you" in page.text
    assert page.headers["content-type"].startswith("text/html")
    trap = await client.post(
        "/v1/web-forms/contact/submit",
        content="name=Bot&phone=9000000000&_janus_hp=x",
        headers=form,
    )
    assert trap.status_code == 200
    empty = await client.post("/v1/web-forms/contact/submit", content="name=NoPhone", headers=form)
    assert empty.status_code == 422 and "phone number or email" in empty.text

    await client.patch(
        f"/v1/web-forms/{form_id}",
        headers=owner.headers,
        json={"redirectUrl": "https://www.example.in/thanks"},
    )
    redirected = await client.post(
        "/v1/web-forms/contact/submit", content="name=Ravi&phone=9123456780", headers=form
    )
    assert redirected.status_code == 303
    assert redirected.headers["location"] == "https://www.example.in/thanks"
    script = await client.post(
        "/v1/web-forms/contact/submit",
        content="name=Meena&phone=9988776655&_janus_key=k-1",
        headers={**form, "Accept": "application/json"},
    )
    assert (
        script.status_code == 201
        and script.json()["redirectUrl"] == "https://www.example.in/thanks"
    )
    assert script.headers["access-control-allow-origin"] == "*"
    await drain(worker)
    assert len(await leads(client, owner)) == 3
