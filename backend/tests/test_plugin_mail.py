"""Email inboxes beyond forwarding: IMAP pull, Microsoft 365 and Gmail sign-in (provider HTTP and
IMAP mocked). Mail lands in Chats exactly like forwarded mail, replies go out through the same
account, and the sign-in is honest about what this server has been approved for."""

import base64
import json
from collections.abc import Iterator
from email.message import EmailMessage
from email.parser import BytesParser
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins.providers import mail_imap, mail_oauth, mail_send
from janus_api.plugins.pulls import pull_once
from janus_api.whatsapp.providers import email as email_provider
from janus_api.whatsapp.worker import run_once as send_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_chat_email import FakeSmtp
from tests.test_plugins import drain
from tests.test_plugins import worker as worker  # noqa: F401  (fixture)


def mail(message_id: str, sender: str = "Asha Rao <asha@buyer.example>", body: str = "Hi") -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "sales@shop.example"
    message["Subject"] = "Quote for chairs"
    message["Message-ID"] = message_id
    message["Date"] = "Mon, 30 Nov 2026 10:00:00 +0530"
    message.set_content(body)
    return bytes(message)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> type[FakeSmtp]:
    from janus_api.core import blobstore

    FakeSmtp.sent = []
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    return FakeSmtp


@pytest.fixture(autouse=True)
def fresh_tokens() -> Iterator[None]:
    mail_send._ACCESS.clear()
    yield
    mail_send._ACCESS.clear()


async def chats(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    return list((await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json())


# ── IMAP ──────────────────────────────────────────────────────────────────────────────────────


class FakeImap:
    """Just enough IMAP: a folder with UIDs 1..n, UIDVALIDITY 7."""

    boxes: dict[int, bytes] = {}
    calls: list[tuple[Any, ...]] = []
    readonly: list[bool] = []

    def __init__(self, host: str, address: str) -> None:
        assert address == "203.0.113.10"

    def login(self, user: str, password: str) -> None:
        if password != "app-password":
            raise mail_imap.imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        FakeImap.readonly.append(readonly)
        return "OK", [str(len(self.boxes)).encode()]

    def response(self, code: str) -> tuple[str, list[bytes]]:
        return code, [b"7"]

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        FakeImap.calls.append((command, *args))
        uids = sorted(self.boxes)
        if command == "SEARCH":
            if args[1] == "UID":
                low = int(args[2].split(":")[0])
                # Like a real server, "n:*" also answers the newest message.
                chosen = [u for u in uids if u >= low] or uids[-1:]
            else:
                chosen = uids
            return "OK", [" ".join(map(str, chosen)).encode()]
        if command == "FETCH" and args[1] == "(RFC822.SIZE)":
            return "OK", [f"{args[0]} (UID {args[0]} RFC822.SIZE 300)".encode()]
        if command == "FETCH":
            assert args[1] == "(BODY.PEEK[])"  # never marks mail as read
            return "OK", [(b"1 (UID 1 BODY[] {300}", self.boxes[int(args[0])]), b")"]
        return "OK", []

    def logout(self) -> None:
        return None


def test_imap_reads_only_new_mail_without_marking_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mail_imap, "PinnedImap", FakeImap)
    monkeypatch.setattr(mail_imap, "public_address", lambda host, port=993: "203.0.113.10")
    FakeImap.boxes = {1: mail("<a@x>"), 2: mail("<b@x>")}
    FakeImap.calls, FakeImap.readonly = [], []
    first = mail_imap.fetch("imap.zoho.in", "sales@shop.example", "app-password", {})
    assert len(first.messages) == 2 and first.cursor == {"uidvalidity": 7, "last_uid": 2}
    assert FakeImap.readonly == [True]  # EXAMINE: read-only
    again = mail_imap.fetch("imap.zoho.in", "u", "app-password", first.cursor)
    assert again.messages == [] and again.cursor["last_uid"] == 2
    FakeImap.boxes[3] = mail("<c@x>")
    third = mail_imap.fetch("imap.zoho.in", "u", "app-password", again.cursor)
    assert len(third.messages) == 1 and third.cursor["last_uid"] == 3
    with pytest.raises(ApiError) as refused:
        mail_imap.fetch("imap.zoho.in", "u", "wrong", {})
    assert refused.value.code == "provider_auth_failed"


def test_imap_server_must_be_public_and_imaps() -> None:
    with pytest.raises(ApiError) as port:
        mail_imap.public_address("imap.zoho.in", 143)
    assert port.value.code == "imap_port_invalid"
    with pytest.raises(ApiError) as private:
        mail_imap.public_address("127.0.0.1")
    assert private.value.code == "imap_host_invalid"
    with pytest.raises(ApiError):
        mail_imap.public_address("localhost")


async def test_imap_inbox_files_mail_in_chats_and_replies_by_smtp(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    smtp: type[FakeSmtp],
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[tuple[str, ...]] = []
    monkeypatch.setattr(mail_imap, "check", lambda *args: checked.append(args))
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/plugins/email/imap",
        headers=owner.headers,
        json={
            "label": "Sales (Zoho)",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "imapHost": "imap.zoho.in",
            "smtpHost": "smtp.zoho.in",
            "smtpPort": 465,
            "smtpSecurity": "ssl",
            "password": "app-password",
        },
    )
    assert made.status_code == 201, made.text
    assert made.json()["provider"] == "email" and made.json()["channel"] == "email"
    assert checked == [("imap.zoho.in", "sales@shop.example", "app-password", "INBOX")]

    batches = [
        mail_imap.Batch(
            [mail("<m1@buyer.example>"), b"not an email"], {"uidvalidity": 7, "last_uid": 9}, False
        ),
    ]
    seen_cursors: list[dict[str, int]] = []

    def fetch(host: str, user: str, password: str, cursor: dict[str, int], **kw: Any) -> Any:
        assert (host, user, password) == ("imap.zoho.in", "sales@shop.example", "app-password")
        assert kw["mark_read"] is False and kw["backfill_days"] == 7
        seen_cursors.append(cursor)
        return batches.pop(0)

    monkeypatch.setattr(mail_imap, "fetch", fetch)
    assert await pull_once(worker)
    assert not await pull_once(worker)  # next one in two minutes
    await drain(worker)
    found = await chats(client, owner)
    assert len(found) == 1 and found[0]["email"] == "asha@buyer.example"
    async with admin_engine.connect() as db:
        cursor = await db.scalar(text("SELECT cursor::text FROM plugin_pull_state"))
    assert json.loads(cursor) == {"uidvalidity": 7, "last_uid": 9, "backfill_days": 7}
    reply = await client.post(
        f"/v1/whatsapp/conversations/{found[0]['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "imap-reply"},
        json={"kind": "email", "body": "Quote soon."},
    )
    assert reply.status_code == 202, reply.text
    assert await send_once(worker)
    assert smtp.sent[-1]["In-Reply-To"] == "<m1@buyer.example>"
    connection = next(
        c
        for c in (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
        if c["plugin"] == "email_inbox"
    )
    status = await client.get(
        f"/v1/plugins/connections/{connection['id']}/mail", headers=owner.headers
    )
    assert status.json()["provider"] == "imap_smtp" and status.json()["lastSyncAt"]
    assert connection["health"] == "connected"


# ── Microsoft 365 ─────────────────────────────────────────────────────────────────────────────


async def test_an_inbox_is_connected_again_only_by_people_who_may_use_its_workspace(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    smtp: type[FakeSmtp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[str] = []
    monkeypatch.setattr(mail_imap, "check", lambda host, *args: checked.append(host))
    owner = await signup(client, mailbox)
    inbox = {
        "label": "Exports",
        "address": "exports@shop.example",
        "imapHost": "imap.zoho.in",
        "smtpHost": "smtp.zoho.in",
        "password": "app-password",
    }
    made = await client.post("/v1/plugins/email/imap", headers=owner.headers, json=inbox)
    assert made.status_code == 201, made.text
    # It files its chats in Exports, where only Rohan is a member.
    crm = (
        await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    ).json()["id"]
    rohan = await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text
    (route,) = (await client.get("/v1/plugins/routes", headers=owner.headers)).json()
    moved = await client.patch(
        f"/v1/plugins/routes/{route['id']}", headers=owner.headers, json={"crmId": int(crm)}
    )
    assert moved.status_code == 200, moved.text
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Lead desk", "permissions": ["sources:manage", "leads:read_own"]},
    )
    assert role.status_code == 201, role.text
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead desk")
    )
    refused = await client.post(
        "/v1/plugins/email/imap", headers=desk, json={**inbox, "imapHost": "imap.other.example"}
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "shared_connection"
    assert checked == ["imap.zoho.in"]  # refused before the mail server is asked
    again = await client.post("/v1/plugins/email/imap", headers=owner.headers, json=inbox)
    assert again.status_code == 201, again.text


class Graph:
    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.tokens: list[dict[str, list[str]]] = []
        self.refused = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth2/v2.0/token"):
            form = parse_qs(request.content.decode())
            self.tokens.append(form)
            if self.refused:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": f"access-{len(self.tokens)}",
                    "refresh_token": f"refresh-{len(self.tokens)}",
                    "expires_in": 3599,
                },
            )
        assert request.headers["Authorization"].startswith("Bearer access-")
        if "/me?" in url:
            return httpx.Response(200, json={"mail": "Sales@Shop.Example", "displayName": "Sales"})
        if "/messages/delta" in url:
            assert request.headers["Prefer"].startswith("odata.maxpagesize=")
            if "deltatoken" in url:
                return httpx.Response(200, json={"value": [], "@odata.deltaLink": url})
            return httpx.Response(
                200,
                json={
                    "value": [{"id": "AAA"}, {"id": "gone", "@removed": {"reason": "deleted"}}],
                    "@odata.deltaLink": "https://graph.microsoft.com/v1.0/me/mailFolders('inbox')"
                    "/messages/delta?$deltatoken=xyz",
                },
            )
        if url.endswith("/me/messages/AAA/$value"):
            return httpx.Response(200, content=mail("<ms1@buyer.example>"))
        if url.endswith("/me/sendMail"):
            self.sent.append(base64.b64decode(request.content))
            assert request.headers["Content-Type"] == "text/plain"
            return httpx.Response(202)
        return httpx.Response(404)


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> Graph:
    fake = Graph()
    monkeypatch.setattr(mail_oauth, "transport", httpx.MockTransport(fake))
    settings = get_settings()
    monkeypatch.setattr(settings, "microsoft_client_id", "client-1")
    monkeypatch.setattr(settings, "microsoft_client_secret", type(settings.jwt_secret)("shh"))
    return fake


async def test_microsoft_sign_in_reads_inbox_and_replies_through_graph(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from janus_api.core import blobstore

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    owner = await signup(client, mailbox)
    ways = {
        w["provider"]: w
        for w in (await client.get("/v1/plugins/email/ways", headers=owner.headers)).json()
    }
    assert ways["microsoft"]["available"] and not ways["gmail"]["available"]
    assert "Waiting for Google approval" in ways["gmail"]["reason"]

    started = (
        await client.get("/v1/plugins/email/oauth/microsoft/start", headers=owner.headers)
    ).json()
    query = parse_qs(urlsplit(started["url"]).query)
    assert urlsplit(started["url"]).netloc == "login.microsoftonline.com"
    assert query["code_challenge_method"] == ["S256"] and query["client_id"] == ["client-1"]
    assert "Mail.Read" in query["scope"][0] and "offline_access" in query["scope"][0]
    state = query["state"][0]
    assert query["redirect_uri"] == [started["redirectUri"]]

    forged = await client.post(
        "/v1/plugins/email/oauth/microsoft/finish",
        headers=owner.headers,
        json={"code": "code-1", "state": state[:-3] + "AAA"},
    )
    assert forged.json()["error"]["code"] == "oauth_state_invalid"
    done = await client.post(
        "/v1/plugins/email/oauth/microsoft/finish",
        headers=owner.headers,
        json={"code": "code-1", "state": state},
    )
    assert done.status_code == 201, done.text
    assert done.json()["channel"] == "email"
    assert done.json()["displayPhone"] == "sales@shop.example"
    exchange = graph.tokens[0]
    assert exchange["grant_type"] == ["authorization_code"] and exchange["code_verifier"]
    async with admin_engine.connect() as db:
        row = (
            await db.execute(
                text(
                    "SELECT refresh_token_encrypted, token_expires_at FROM plugin_connections "
                    "WHERE plugin = 'email_inbox'"
                )
            )
        ).one()
    assert row[0] and "refresh-1" not in row[0] and row[1] is not None

    assert await pull_once(worker)
    await drain(worker)
    found = await chats(client, owner)
    assert len(found) == 1 and found[0]["email"] == "asha@buyer.example"
    reply = await client.post(
        f"/v1/whatsapp/conversations/{found[0]['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "ms-reply"},
        json={"kind": "email", "body": "Thank you."},
    )
    assert reply.status_code == 202, reply.text
    assert await send_once(worker)
    sent = BytesParser().parsebytes(graph.sent[-1])
    assert sent["In-Reply-To"] == "<ms1@buyer.example>" and sent["To"] == "asha@buyer.example"
    assert sent["Subject"] == "Re: Quote for chairs"

    # Microsoft withdraws the sign-in: the inbox needs attention, in words.
    graph.refused = True
    mail_send._ACCESS.clear()
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE plugin_connections SET config = '{}'::jsonb WHERE plugin = 'email_inbox'")
        )
        await db.execute(text("UPDATE plugin_pull_state SET next_at = now()"))
    from janus_api.plugins import mail

    mail.plugin_cache.clear()
    assert await pull_once(worker)
    connection = next(
        c
        for c in (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
        if c["plugin"] == "email_inbox"
    )
    assert connection["health"] == "needs_attention"
    assert "sign in again" in connection["healthReason"]

    gone = await client.post(
        f"/v1/plugins/connections/{connection['id']}/disconnect", headers=owner.headers
    )
    assert gone.status_code == 204
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM plugin_pull_state")) == 0
        assert (
            await db.scalar(text("SELECT refresh_token_encrypted FROM plugin_connections")) is None
        )


async def test_sign_in_needs_the_same_person_and_approval(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    ms = await client.get("/v1/plugins/email/oauth/microsoft/start", headers=owner.headers)
    assert (
        ms.status_code == 422 and "Waiting for Microsoft approval" in ms.json()["error"]["message"]
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "google_client_id", "g-1")
    monkeypatch.setattr(settings, "google_client_secret", type(settings.jwt_secret)("g-secret"))
    waiting = await client.get("/v1/plugins/email/oauth/gmail/start", headers=owner.headers)
    assert "restricted-scope review" in waiting.json()["error"]["message"]
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    inbox = next(p for c in catalog for p in c["plugins"] if p["key"] == "email_inbox")
    assert inbox["availability"] == "available"
    oauth = next(m for m in inbox["methods"] if m["method"] == "oauth")
    assert not oauth["available"] and "approval" in oauth["reason"]
    # A state made for one company and person is refused for another.
    state = mail_oauth.make_state(owner.tenant_id, owner.user_id, "gmail")
    with pytest.raises(ApiError):
        mail_oauth.read_state(state, owner.tenant_id + 1, owner.user_id, "gmail")
    with pytest.raises(ApiError):
        mail_oauth.read_state(state, owner.tenant_id, owner.user_id, "microsoft")
    assert mail_oauth.read_state(state, owner.tenant_id, owner.user_id, "gmail").provider == "gmail"


# ── Gmail ─────────────────────────────────────────────────────────────────────────────────────


async def test_gmail_when_approved_reads_history_and_revokes_on_disconnect(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from janus_api.core import blobstore

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    settings = get_settings()
    monkeypatch.setattr(settings, "google_client_id", "g-1")
    monkeypatch.setattr(settings, "google_client_secret", type(settings.jwt_secret)("g-secret"))
    monkeypatch.setattr(settings, "gmail_approved", True)
    calls: list[str] = []
    history = {"expired": False}

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url == "https://oauth2.googleapis.com/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "g-access",
                    "refresh_token": "g-refresh",
                    "expires_in": 3599,
                    "scope": "openid https://www.googleapis.com/auth/gmail.readonly "
                    "https://www.googleapis.com/auth/gmail.send",
                },
            )
        if url == "https://oauth2.googleapis.com/revoke":
            assert parse_qs(request.content.decode())["token"] == ["g-refresh"]
            return httpx.Response(200)
        assert request.headers["Authorization"] == "Bearer g-access"
        if url.endswith("/users/me/profile"):
            return httpx.Response(200, json={"emailAddress": "shop@gmail.com", "historyId": "100"})
        if "/users/me/messages?" in url:
            return httpx.Response(200, json={"messages": [{"id": "g1", "threadId": "t1"}]})
        if "/users/me/history" in url:
            if history["expired"]:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "history": [{"messagesAdded": [{"message": {"id": "g2"}}]}],
                    "historyId": "120",
                },
            )
        if "/users/me/messages/g1" in url:
            raw = base64.urlsafe_b64encode(mail("<g1@buyer.example>")).decode()
            return httpx.Response(200, json={"raw": raw})
        if "/users/me/messages/g2" in url:
            raw = base64.urlsafe_b64encode(
                mail("<g2@buyer.example>", sender="Ravi <ravi@buyer.example>")
            ).decode()
            return httpx.Response(200, json={"raw": raw})
        return httpx.Response(404)

    monkeypatch.setattr(mail_oauth, "transport", httpx.MockTransport(respond))
    owner = await signup(client, mailbox)
    started = (
        await client.get("/v1/plugins/email/oauth/gmail/start", headers=owner.headers)
    ).json()
    query = parse_qs(urlsplit(started["url"]).query)
    assert query["access_type"] == ["offline"] and query["prompt"] == ["consent"]
    assert "gmail.readonly" in query["scope"][0] and "gmail.send" in query["scope"][0]
    done = await client.post(
        "/v1/plugins/email/oauth/gmail/finish",
        headers=owner.headers,
        json={"code": "code-g", "state": query["state"][0]},
    )
    assert done.status_code == 201, done.text
    assert done.json()["displayPhone"] == "shop@gmail.com"
    assert await pull_once(worker)  # first look: profile + the last week
    await drain(worker)
    assert len(await chats(client, owner)) == 1
    await due(admin_engine)
    assert await pull_once(worker)  # history since 100
    await drain(worker)
    assert len(await chats(client, owner)) == 2
    history["expired"] = True
    await due(admin_engine)
    assert await pull_once(worker)  # 404: starts again from the last two days, no error
    connection = next(
        c
        for c in (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
        if c["plugin"] == "email_inbox"
    )
    assert connection["health"] == "connected"
    await client.post(
        f"/v1/plugins/connections/{connection['id']}/disconnect", headers=owner.headers
    )
    assert "https://oauth2.googleapis.com/revoke" in calls


async def due(admin_engine: AsyncEngine) -> None:
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE plugin_pull_state SET next_at = now() - interval '1 second'"))
