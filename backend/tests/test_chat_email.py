"""Customer chats, phase 5: email in the same inbox. Mail forwarded to a mailbox becomes a lead
with an owner like a WhatsApp message; replies go out through the mailbox's SMTP and thread in
the customer's mail app; quoted history, loops and auto-replies are handled."""

import os
from collections.abc import AsyncIterator
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from janus_api.core import blobstore
from janus_api.whatsapp.providers import email as email_provider
from janus_api.whatsapp.worker import run_once as send_once
from janus_api.worker.service import run_once as ingest_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

PDF = b"%PDF-1.4 quote"


class FakeSmtp:
    sent: list[EmailMessage] = []

    def send_message(self, message: EmailMessage) -> None:
        FakeSmtp.sent.append(message)

    def quit(self) -> None:
        return None


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> type[FakeSmtp]:
    FakeSmtp.sent = []
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    return FakeSmtp


async def _mailbox(client: httpx.AsyncClient, owner: Account) -> dict[str, Any]:
    made = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=owner.headers,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


def _mail(
    *,
    sender: str = "Asha Rao <asha@buyer.example>",
    subject: str = "Quote for 50 chairs",
    message_id: str = "<m1@buyer.example>",
    body: str = "Please send a quote.",
    in_reply_to: str = "",
    attach: bool = False,
    auto: bool = False,
) -> bytes:
    mail = EmailMessage()
    mail["From"] = sender
    mail["To"] = "sales@shop.example"
    mail["Subject"] = subject
    mail["Message-ID"] = message_id
    mail["Date"] = "Sun, 29 Nov 2026 10:00:00 +0530"
    if in_reply_to:
        mail["In-Reply-To"] = in_reply_to
    if auto:
        mail["Auto-Submitted"] = "auto-replied"
    mail.set_content(body)
    if attach:
        mail.add_attachment(PDF, maintype="application", subtype="pdf", filename="specs.pdf")
    return bytes(mail)


async def test_mail_in_becomes_a_chat_with_a_lead_and_replies_thread(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    smtp: type[FakeSmtp],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    box = await _mailbox(client, owner)
    assert box["channel"] == "email" and box["capabilities"] == ["inbound", "media", "session"]
    path = httpx.URL(box["callbackUrl"]).path
    headers = {"Content-Type": "message/rfc822"}

    first = _mail(
        body="Please send a quote.\n\nOn Sat, 28 Nov 2026 someone wrote:\n> old text",
        attach=True,
    )
    assert (await client.post(path, content=first, headers=headers)).status_code == 200
    assert (await client.post(path, content=first, headers=headers)).status_code == 200  # dup
    assert await ingest_once(worker)
    assert not await ingest_once(worker)
    chats = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()
    assert len(chats) == 1
    chat = chats[0]
    assert chat["channel"] == "email" and chat["email"] == "asha@buyer.example"
    assert chat["name"] == "Asha Rao" and chat["subject"] == "Quote for 50 chairs"
    assert chat["assignedUserId"] == str(owner.user_id) and chat["awaitingSince"]
    leads = (await client.get("/v1/leads", headers=owner.headers)).json()
    assert leads[0]["source"] == "email"
    rows = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()
    inbound = rows[0]
    assert inbound["body"] == "Please send a quote."  # the quoted history is left out
    assert inbound["subject"] == "Quote for 50 chairs"
    assert inbound["media"]["status"] == "stored" and inbound["media"]["filename"] == "specs.pdf"
    file = await client.get(f"/v1/whatsapp/media/{inbound['media']['id']}", headers=owner.headers)
    assert file.content == PDF

    # A WhatsApp-style message is refused on an email chat; an email goes.
    wrong = await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "wrong-kind"},
        json={"kind": "text", "body": "hi"},
    )
    assert wrong.json()["error"]["code"] == "email_kind_required"
    reply = await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "mail-reply"},
        json={"kind": "email", "body": "Quote attached soon.\nRegards"},
    )
    assert reply.status_code == 202, reply.text
    assert reply.json()["subject"] == "Re: Quote for 50 chairs"
    assert await send_once(worker)
    sent = smtp.sent[-1]
    assert sent["To"] == "asha@buyer.example"
    assert sent["From"] == "Shop Sales <sales@shop.example>"
    assert sent["In-Reply-To"] == "<m1@buyer.example>"
    assert sent["Subject"] == "Re: Quote for 50 chairs"
    ours = sent["Message-ID"]
    assert ours.endswith("@shop.example>")
    after = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}", headers=owner.headers)
    ).json()
    assert after["awaitingSince"] is None
    assert (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()[-1]["status"] == "accepted"

    # The customer answers our mail: same chat, quoting our message.
    answer = _mail(
        subject="Re: Quote for 50 chairs",
        message_id="<m2@buyer.example>",
        in_reply_to=ours,
        body="Thanks!",
    )
    await client.post(path, content=answer, headers=headers)
    assert await ingest_once(worker)
    rows = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()
    assert rows[-1]["body"] == "Thanks!" and rows[-1]["replyTo"]["direction"] == "outbound"
    assert len((await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()) == 1

    # An out-of-office reply is filed but starts no wait; our own address never loops in.
    await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "mail-2"},
        json={"kind": "email", "body": "Following up"},
    )
    assert await send_once(worker)
    auto = _mail(subject="Out of office", message_id="<m3@buyer.example>", body="Away", auto=True)
    await client.post(path, content=auto, headers=headers)
    assert await ingest_once(worker)
    assert (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}", headers=owner.headers)
    ).json()["awaitingSince"] is None
    loop = _mail(sender="sales@shop.example", message_id="<m4@shop.example>")
    await client.post(path, content=loop, headers=headers)
    assert not await ingest_once(worker)


async def test_postmark_json_and_safe_mail_servers(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    smtp: type[FakeSmtp],
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    box = await _mailbox(client, owner)
    postmark = {
        "FromFull": {"Email": "Ravi@Buyer.example", "Name": "Ravi"},
        "Subject": "Bulk order",
        "TextBody": "Need 200 units",
        "StrippedTextReply": "",
        "Date": "Sun, 29 Nov 2026 11:00:00 +0530",
        "MessageID": "pm-1",
        "Headers": [{"Name": "Message-ID", "Value": "<pm1@buyer.example>"}],
        "Attachments": [],
    }
    sent = await client.post(httpx.URL(box["callbackUrl"]).path, json=postmark)
    assert sent.status_code == 200, sent.text
    assert await ingest_once(worker)
    chat = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()[0]
    assert chat["email"] == "ravi@buyer.example" and chat["subject"] == "Bulk order"

    # The mail server must be a public one: no reaching into Janus's own network.
    monkeypatch.undo()
    for host in ("localhost", "127.0.0.1", "10.0.0.5"):
        refused = await client.post(
            "/v1/whatsapp/numbers/email",
            headers=owner.headers,
            json={
                "address": "x@shop.example",
                "smtpHost": host,
                "smtpPort": 587,
                "smtpPassword": "pw",
            },
        )
        assert refused.json()["error"]["code"] == "smtp_host_invalid", host
    port = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=owner.headers,
        json={
            "address": "x@shop.example",
            "smtpHost": "smtp.example.com",
            "smtpPort": 22,
            "smtpPassword": "pw",
        },
    )
    assert port.json()["error"]["code"] == "smtp_port_invalid"
