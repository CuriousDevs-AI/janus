"""Moving a company's CRM in from Zoho CRM, HubSpot and LeadSquared (provider APIs mocked)."""

import csv
import io
import json
import zipfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.core.config import get_settings
from janus_api.imports import service
from janus_api.imports import worker as worker_steps
from janus_api.imports.providers import http as provider_http
from janus_api.imports.providers import zoho
from tests.conftest import Mailbox
from tests.helpers import Account, signup
from tests.test_data_imports import count, drain, get, run, settle, uploads, worker

assert uploads and worker  # fixtures shared with the file importer's tests


@pytest.fixture(autouse=True)
def database_clock_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    """Janus runs two seconds ahead of the database: work that is ready still runs."""
    for module in (service, worker_steps):
        monkeypatch.setattr(module, "now", lambda: datetime.now(UTC) + timedelta(seconds=2))


def zipped(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("export.csv", out.getvalue())
    return data.getvalue()


def mock(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[no-any-return]

    monkeypatch.setattr(provider_http, "TRANSPORT", httpx.MockTransport(record))
    return seen


async def sign_in(
    client: httpx.AsyncClient, owner: Account, provider: str, **body: Any
) -> tuple[str, str]:
    """Starts the sign-in; returns (the provider's authorize URL, the state Janus sent)."""
    started = await client.post(
        f"/v1/imports/oauth/{provider}/start", headers=owner.headers, json=body
    )
    assert started.status_code == 200, started.text
    url = started.json()["url"]
    return url, parse_qs(urlsplit(url).query)["state"][0]


async def test_zoho_without_app_credentials_says_so(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    monkeypatch.setattr(get_settings(), "zoho_client_id", "")
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    plugin = next(p for c in catalog for p in c["plugins"] if p["key"] == "zoho_crm")
    methods = {m["method"]: m for m in plugin["methods"]}
    assert plugin["availability"] == "available"  # its export files still import
    assert not methods["oauth"]["available"] and "waiting" in methods["oauth"]["reason"]
    assert methods["upload"]["available"]
    refused = await client.post(
        "/v1/imports/oauth/zoho_crm/start", headers=owner.headers, json={"dc": "in"}
    )
    assert refused.status_code == 422


async def test_zoho_india_data_centre_and_bulk_read_polling(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    settings = get_settings()
    monkeypatch.setattr(settings, "zoho_client_id", "1000.CLIENT")
    monkeypatch.setattr(settings, "zoho_client_secret", type(settings.zoho_client_secret)("s3cr3t"))
    monkeypatch.setattr(zoho, "POLL_SECONDS", 0)
    polls: Counter[str] = Counter()
    jobs = {"Contacts": "j1", "Deals": "j2", "Tasks": "j3", "Calls": "j4", "Events": "j5"}
    files = {
        "j1": [
            ["Id", "First_Name", "Last_Name", "Email", "Mobile", "Owner", "Account_Name"],
            ["501", "Rakesh", "Gupta", "rakesh@gupta.in", "9811122334", "u1", ""],
        ],
        "j2": [
            ["Id", "Deal_Name", "Amount", "Stage", "Contact_Name", "Owner", "Closing_Date"],
            ["601", "Annual supply", "120000", "Closed Won", "501", "u1", "2025-03-31"],
        ],
        "j3": [
            ["Id", "Subject", "Due_Date", "Status", "Who_Id", "What_Id", "Owner"],
            ["701", "Send samples", "2030-01-10", "Not Started", "501", "", "u1"],
        ],
        "j4": [["Id", "Subject", "Call_Start_Time", "Call_Duration", "Who_Id", "Owner"]],
        "j5": [["Id", "Event_Title", "Start_DateTime", "Who_Id", "Owner"]],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "accounts.zoho.in" and url.path == "/oauth/v2/token/revoke":
            assert parse_qs(request.content.decode())["token"] == ["rt-1"]
            return httpx.Response(200, json={"status": "success"})
        if url.host == "accounts.zoho.in" and url.path == "/oauth/v2/token":
            form = parse_qs(request.content.decode())
            assert form["client_secret"] == ["s3cr3t"]
            if form["grant_type"] == ["authorization_code"]:
                assert form["code"] == ["grant-1"]
            return httpx.Response(
                200,
                json={
                    "access_token": "at-1",
                    "refresh_token": "rt-1",
                    "expires_in": 3600,
                    "api_domain": "https://www.zohoapis.in",
                    "token_type": "Bearer",
                },
            )
        assert url.host == "www.zohoapis.in", url  # every API call goes to the India DC
        assert request.headers["Authorization"] == "Zoho-oauthtoken at-1"
        if url.path == "/crm/v8/users":
            return httpx.Response(
                200,
                json={
                    "users": [{"id": "u1", "email": "owner@example.com", "full_name": "Owner"}],
                    "info": {"more_records": False},
                },
            )
        if url.path == "/crm/bulk/v8/read" and request.method == "POST":
            module = json.loads(request.content)["query"]["module"]["api_name"]
            return httpx.Response(
                201,
                json={
                    "data": [
                        {"status": "success", "details": {"id": jobs[module], "state": "ADDED"}}
                    ]
                },
            )
        if url.path.startswith("/crm/bulk/v8/read/") and url.path.endswith("/result"):
            job = url.path.split("/")[-2]
            return httpx.Response(200, content=zipped(files[job]))
        if url.path.startswith("/crm/bulk/v8/read/"):
            job = url.path.rsplit("/", 1)[-1]
            polls[job] += 1
            if polls[job] == 1:
                return httpx.Response(200, json={"data": [{"state": "IN PROGRESS"}]})
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "state": "COMPLETED",
                            "result": {
                                "page": 1,
                                "count": 1,
                                "more_records": False,
                                "download_url": f"/crm/bulk/v8/read/{job}/result",
                            },
                        }
                    ]
                },
            )
        if url.path == "/crm/v8/Notes":
            assert "Note_Content" in url.params["fields"]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "801",
                            "Note_Title": "Visit",
                            "Note_Content": "Met at the Surat office",
                            "Parent_Id": {"id": "601"},
                            "Owner": {"email": "owner@example.com"},
                            "Created_Time": "2024-02-01T10:00:00+05:30",
                        }
                    ],
                    "info": {"more_records": False},
                },
            )
        raise AssertionError(f"Unexpected call {request.method} {url}")

    seen = mock(monkeypatch, handler)
    url, state = await sign_in(client, owner, "zoho_crm", dc="in")
    assert url.startswith("https://accounts.zoho.in/oauth/v2/auth?")
    query = parse_qs(urlsplit(url).query)
    assert query["access_type"] == ["offline"] and "ZohoCRM.bulk.read" in query["scope"][0]

    # A redirect naming an accounts server that is not Zoho's is refused, nothing is called.
    _, bad_state = await sign_in(client, owner, "zoho_crm", dc="in")
    refused = await client.get(
        "/v1/imports/oauth/zoho_crm/callback",
        params={
            "code": "x",
            "state": bad_state,
            "accounts-server": "https://accounts.evil.example",
        },
    )
    assert refused.status_code == 303 and "import_error" in refused.headers["location"]
    assert not seen

    back = await client.get(
        "/v1/imports/oauth/zoho_crm/callback",
        params={
            "code": "grant-1",
            "state": state,
            "location": "in",
            "accounts-server": "https://accounts.zoho.in",
        },
    )
    assert back.status_code == 303, back.text
    target = parse_qs(urlsplit(back.headers["location"]).query)
    connection_id = target["import_connected"][0]
    # The state works once.
    again = await client.get(
        "/v1/imports/oauth/zoho_crm/callback", params={"code": "grant-1", "state": state}
    )
    assert "import_error" in again.headers["location"]
    async with admin_engine.connect() as db:
        stored = (
            await db.execute(
                text("SELECT config, credentials_encrypted FROM plugin_connections WHERE id = :i"),
                {"i": int(connection_id)},
            )
        ).one()
    assert stored[0]["dc"] == "in" and stored[0]["api_domain"] == "https://www.zohoapis.in"
    assert "rt-1" not in stored[1] and "at-1" not in stored[1]

    listed = (await client.get("/v1/imports/connections", headers=owner.headers)).json()
    assert listed[0]["detail"] == "Zoho data centre: India (zoho.in)"
    fetched = await client.post(
        f"/v1/imports/connections/{connection_id}/fetch",
        headers=owner.headers,
        json={"objects": ["deals", "customers", "activities"]},
    )
    assert fetched.status_code == 201, fetched.text
    imp = fetched.json()
    assert imp["objects"] == ["customers", "deals", "activities"]
    await drain(worker)
    detail = await get(client, owner, imp["id"])
    assert detail["status"] == "mapping", detail
    assert [p["rows"] for p in detail["parts"]] == [1, 1, 2]
    assert polls["j1"] == 2  # polled until Zoho finished the export
    customers = detail["parts"][0]["mapping"]
    assert customers["Id"] == "external_id" and customers["Owner"] == "owner"
    assert detail["parts"][1]["mapping"]["Contact Id"] == "contact_external_id"
    ready = await settle(client, owner, worker, imp["id"])
    assert [p["errors"] for p in ready["preview"]] == [0, 0, 0]
    owners = ready["preview"][0]["owners"]
    assert owners[0]["value"] == "owner@example.com" and owners[0]["matched"]
    done = await run(client, owner, worker, imp["id"])
    assert done["status"] == "completed", done
    async with admin_engine.connect() as db:
        deal = (
            await db.execute(
                text(
                    "SELECT d.stage, d.amount, c.email, d.owner_id FROM deals d JOIN leads l ON "
                    "l.id = d.lead_id JOIN contacts c ON c.id = l.contact_id"
                )
            )
        ).one()
        task = (
            await db.execute(
                text(
                    "SELECT kind, subject, source, completed_at IS NULL FROM crm_activities"
                    " WHERE kind <> 'note'"
                )
            )
        ).one()
    assert (deal[0], int(deal[1]), deal[2], deal[3]) == (
        "won",
        120000,
        "rakesh@gupta.in",
        owner.user_id,
    )
    assert tuple(task) == ("task", "Send samples", "import", True)
    assert (
        await count(
            admin_engine,
            "SELECT count(*) FROM crm_activities"
            " WHERE kind = 'note' AND description LIKE '%Surat%'",
        )
        == 1
    )

    # Disconnect revokes the sign-in at Zoho and forgets the tokens; the import stays.
    seen.clear()
    gone = await client.post(
        f"/v1/imports/connections/{connection_id}/disconnect", headers=owner.headers
    )
    assert gone.status_code == 204
    assert [r.url.path for r in seen] == ["/oauth/v2/token/revoke"]
    assert await count(admin_engine, "SELECT count(*) FROM deals") == 1


async def test_hubspot_paging_associations_and_rate_limit(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    settings = get_settings()
    monkeypatch.setattr(settings, "hubspot_client_id", "hs-client")
    monkeypatch.setattr(
        settings, "hubspot_client_secret", type(settings.hubspot_client_secret)("hs-secret")
    )
    limited = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "api.hubspot.com" and url.path == "/oauth/v3/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "hat",
                    "refresh_token": "hrt",
                    "expires_in": 1800,
                    "hub_id": 4242,
                },
            )
        assert url.host == "api.hubapi.com"
        assert request.headers["Authorization"] == "Bearer hat"
        if url.path == "/crm/v3/owners":
            return httpx.Response(
                200,
                json={
                    "results": [{"id": "o1", "email": "owner@example.com", "firstName": "Owner"}]
                },
            )
        if url.path == "/crm/v3/pipelines/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "default",
                            "label": "Sales",
                            "stages": [
                                {"id": "closedwon", "label": "Closed won"},
                                {"id": "s2", "label": "Proposal"},
                            ],
                        }
                    ]
                },
            )
        if url.path == "/crm/v3/objects/companies":
            if not limited["done"]:
                limited["done"] = True
                return httpx.Response(
                    429,
                    headers={"X-HubSpot-RateLimit-Interval-Milliseconds": "10000"},
                    json={"errorType": "RATE_LIMIT"},
                )
            if url.params.get("after") != "2":
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": "101",
                                "properties": {"name": "Gupta & Sons", "hubspot_owner_id": "o1"},
                            }
                        ],
                        "paging": {"next": {"after": "2"}},
                    },
                )
            return httpx.Response(
                200, json={"results": [{"id": "102", "properties": {"name": "Shree Traders"}}]}
            )
        if url.path == "/crm/v3/objects/contacts":
            assert url.params["associations"] == "companies"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "101",
                            "properties": {
                                "firstname": "Rakesh",
                                "lastname": "Gupta",
                                "email": "rakesh@gupta.in",
                                "lifecyclestage": "customer",
                                "hubspot_owner_id": "o1",
                            },
                            "associations": {
                                "companies": {
                                    "results": [{"id": "101", "type": "contact_to_company"}]
                                }
                            },
                        },
                        {
                            "id": "102",
                            "properties": {
                                "firstname": "Ravi",
                                "phone": "9822233445",
                                "lifecyclestage": "lead",
                                "hs_lead_status": "IN_PROGRESS",
                            },
                        },
                    ]
                },
            )
        if url.path == "/crm/v3/objects/deals":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "301",
                            "properties": {
                                "dealname": "Annual supply",
                                "amount": "50000",
                                "dealstage": "closedwon",
                                "pipeline": "default",
                            },
                            "associations": {"contacts": {"results": [{"id": "101"}]}},
                        }
                    ]
                },
            )
        if url.path == "/crm/v3/objects/notes":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "901",
                            "properties": {
                                "hs_note_body": "<p>Asked for <b>GST invoice</b></p>",
                                "hs_timestamp": "2024-01-05T10:00:00Z",
                            },
                            "associations": {"deals": {"results": [{"id": "301"}]}},
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected call {request.method} {url}")

    mock(monkeypatch, handler)
    url, state = await sign_in(client, owner, "hubspot")
    assert url.startswith("https://app.hubspot.com/oauth/authorize?")
    assert "crm.objects.deals.read" in parse_qs(urlsplit(url).query)["scope"][0]
    back = await client.get(
        "/v1/imports/oauth/hubspot/callback", params={"code": "c1", "state": state}
    )
    connection_id = parse_qs(urlsplit(back.headers["location"]).query)["import_connected"][0]
    made = (
        await client.post(
            f"/v1/imports/connections/{connection_id}/fetch",
            headers=owner.headers,
            json={"objects": ["companies", "customers", "leads", "deals", "activities"]},
        )
    ).json()
    await drain(worker)
    # HubSpot said "slow down": the pull waits instead of looping.
    assert (await get(client, owner, made["id"]))["status"] == "fetching"
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE data_imports SET available_at = now()"))
    await drain(worker)
    detail = await get(client, owner, made["id"])
    assert detail["status"] == "mapping", detail
    assert [p["object"] for p in detail["parts"]] == [
        "companies",
        "customers",
        "leads",
        "deals",
        "activities",
    ]
    assert [p["rows"] for p in detail["parts"]] == [2, 1, 1, 1, 1]  # two pages of companies
    await settle(client, owner, worker, made["id"])
    done = await run(client, owner, worker, made["id"])
    assert done["status"] == "completed", done
    async with admin_engine.connect() as db:
        rakesh = (
            await db.execute(
                text(
                    "SELECT c.company, a.name FROM contacts c "
                    "JOIN crm_accounts a ON a.id = c.account_id "
                    "WHERE c.email = 'rakesh@gupta.in'"
                )
            )
        ).one()
        deal = (
            await db.execute(
                text(
                    "SELECT d.stage, c.email FROM deals d JOIN leads l ON l.id = d.lead_id "
                    "JOIN contacts c ON c.id = l.contact_id"
                )
            )
        ).one()
        ravi = (
            await db.execute(
                text(
                    "SELECT l.stage FROM leads l JOIN contacts c ON c.id = l.contact_id "
                    "WHERE c.phone_e164 = '+919822233445'"
                )
            )
        ).scalar_one()
        note = (
            await db.execute(text("SELECT description FROM crm_activities WHERE kind = 'note'"))
        ).scalar_one()
    assert tuple(rakesh) == ("Gupta & Sons", "Gupta & Sons")
    assert tuple(deal) == ("won", "rakesh@gupta.in")
    assert ravi == "contacted"
    assert note == "Asked for GST invoice"


async def test_leadsquared_keys_in_headers_leads_and_activities(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)

    def handler(request: httpx.Request) -> httpx.Response:
        url = request.url
        assert url.host == "api-in21.leadsquared.com"
        assert "secretKey" not in str(url) and "AKEY" not in str(url)
        if request.headers.get("x-LSQ-AccessKey") != "AKEY-12345":
            return httpx.Response(401, json={"Status": "Error", "ExceptionMessage": "Invalid key"})
        assert request.headers["x-LSQ-SecretKey"] == "SKEY-67890"
        if url.path == "/v2/UserManagement.svc/Users.Get":
            return httpx.Response(
                200, json=[{"ID": "lu1", "FirstName": "Owner", "EmailAddress": "owner@example.com"}]
            )
        if url.path == "/v2/LeadManagement.svc/Leads.RecentlyModified":
            body = json.loads(request.content)
            assert body["Paging"]["PageIndex"] == 1
            return httpx.Response(
                200,
                json={
                    "RecordCount": 2,
                    "Leads": [
                        {
                            "LeadPropertyList": [
                                {"Attribute": "ProspectID", "Value": "p-1"},
                                {"Attribute": "FirstName", "Value": "Sunita"},
                                {"Attribute": "Mobile", "Value": "+91-9833344556"},
                                {"Attribute": "ProspectStage", "Value": "Prospect"},
                                {"Attribute": "OwnerId", "Value": "lu1"},
                                {"Attribute": "CreatedOn", "Value": "2024-04-01 04:30:00.000"},
                            ]
                        },
                        {
                            "LeadPropertyList": [
                                {"Attribute": "ProspectID", "Value": "p-2"},
                                {"Attribute": "EmailAddress", "Value": "anil@example.in"},
                                {"Attribute": "ProspectStage", "Value": "Not Interested"},
                            ]
                        },
                    ],
                },
            )
        if url.path == "/v2/ProspectActivity.svc/RetrieveRecentlyModified":
            return httpx.Response(
                200,
                json={
                    "RecordCount": 2,
                    "ProspectActivities": [
                        {
                            "Id": "a-1",
                            "EventName": "Outbound Phone Call Activity",
                            "RelatedProspectId": "p-1",
                            "CreatedOn": "2024-04-02 05:00:00",
                            "Data": [{"Key": "NotableEventDescription", "Value": "Wants a quote"}],
                            "Fields": [{"Key": "Owner", "Value": "lu1"}],
                        },
                        {
                            "Id": "a-2",
                            "EventName": "Page Visited on Website",
                            "RelatedProspectId": "p-1",
                            "CreatedOn": "2024-04-02 06:00:00",
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected call {request.method} {url}")

    mock(monkeypatch, handler)
    bad_host = await client.post(
        "/v1/imports/connections/leadsquared",
        headers=owner.headers,
        json={"host": "169.254.169.254", "accessKey": "AKEY-12345", "secretKey": "SKEY-67890"},
    )
    assert bad_host.status_code == 422
    wrong_key = await client.post(
        "/v1/imports/connections/leadsquared",
        headers=owner.headers,
        json={
            "host": "api-in21.leadsquared.com",
            "accessKey": "WRONG-KEY",
            "secretKey": "SKEY-67890",
        },
    )
    assert wrong_key.status_code == 422 and "refused" in wrong_key.json()["error"]["message"]
    made = await client.post(
        "/v1/imports/connections/leadsquared",
        headers=owner.headers,
        json={
            "host": "https://api-in21.leadsquared.com/",
            "accessKey": "AKEY-12345",
            "secretKey": "SKEY-67890",
        },
    )
    assert made.status_code == 201, made.text
    connection = made.json()
    assert connection["detail"] == "Host api-in21.leadsquared.com"
    deals = await client.post(
        f"/v1/imports/connections/{connection['id']}/fetch",
        headers=owner.headers,
        json={"objects": ["deals"]},
    )
    assert deals.status_code == 422  # opportunities need the opportunity type's code
    imp = (
        await client.post(
            f"/v1/imports/connections/{connection['id']}/fetch",
            headers=owner.headers,
            json={"objects": ["leads", "activities"]},
        )
    ).json()
    await drain(worker)
    detail = await get(client, owner, imp["id"])
    assert detail["status"] == "mapping", detail
    assert [p["rows"] for p in detail["parts"]] == [2, 1]
    assert "website visits" in detail["fetchNote"]
    ready = await settle(client, owner, worker, imp["id"])
    stages = {s["value"]: s["target"] for s in ready["preview"][0]["stages"]}
    assert stages == {"Prospect": "new", "Not Interested": "lost"}
    await run(client, owner, worker, imp["id"])
    async with admin_engine.connect() as db:
        lead = (
            await db.execute(
                text(
                    "SELECT l.owner_id, l.created_at AT TIME ZONE 'UTC' FROM leads l "
                    "JOIN contacts c ON "
                    "c.id = l.contact_id WHERE c.phone_e164 = '+919833344556'"
                )
            )
        ).one()
        call = (
            await db.execute(
                text("SELECT kind, description, completed_at IS NOT NULL FROM crm_activities")
            )
        ).one()
    assert lead[0] == owner.user_id
    assert lead[1].isoformat() == "2024-04-01T04:30:00"  # LeadSquared times are UTC
    assert tuple(call) == ("call", "Wants a quote", True)
