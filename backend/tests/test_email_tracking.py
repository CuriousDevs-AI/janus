# ruff: noqa: F811  (shared fixtures are imported, then used by name)
"""Email open and click tracking: a sequence email leaves the worker with an HTML version whose
links go through Janus's redirect and a 1x1 image; opens and clicks are recorded with machine
opens counted apart; the redirect only ever goes to the stored address; the customer's opt-out,
the company's switch and the company's own people are respected; numbers reach the record, the
sequence report and the template; another company sees nothing."""

import re
from email.message import EmailMessage
from typing import Any

from janus_api.crm import email_tracking
from janus_api.crm.sequences_runner import run_once
from janus_api.whatsapp.worker import run_once as send_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_chat_email import FakeSmtp, _mailbox, smtp  # noqa: F401
from tests.test_crm_field_access import _deal, _role_id
from tests.test_customer_chats import number  # noqa: F401
from tests.test_sequences import Kit, kit  # noqa: F401

CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0 Safari/537.36"
)
APPLE = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
BODY = "Hi {{contact.first_name}},\nPrice list: https://shop.example/prices.pdf\nThanks"
WINDOW = {"windowStart": "00:00", "windowEnd": "23:59", "days": [0, 1, 2, 3, 4, 5, 6]}


async def _send_all(k: Kit) -> None:
    ran = 0
    while await run_once(k.n.worker):
        ran += 1
        assert ran < 50
    while await send_once(k.n.worker):
        pass


async def _setup(k: Kit) -> tuple[dict[str, Any], str, dict[str, Any]]:
    box = await _mailbox(k.client, k.owner)
    template = await k.template("Intro", channel="email", subject="Chairs price list", body=BODY)
    seq = await k.sequence(
        [{"kind": "email", "templateId": template}], settings={**WINDOW, "mailboxId": box["id"]}
    )
    return box, template, seq


def _html(mail: EmailMessage) -> str | None:
    part = mail.get_body(("html",))
    return None if part is None else str(part.get_content())


async def _rows(k: Kit, sql: str, **values: object) -> list[Any]:
    async with k.n.admin.connect() as db:
        from sqlalchemy import text

        return list((await db.execute(text(sql), values)).all())


async def test_a_tracked_email_counts_opens_and_clicks_honestly(
    kit: Kit, smtp: type[FakeSmtp], mailbox: Mailbox
) -> None:
    h = kit.owner.headers
    _, template, seq = await _setup(kit)
    lead = await kit.lead("Asha Rao", "9800003001", "asha@buyer.example")
    await kit.enroll(seq["id"], lead["id"])
    await _send_all(kit)
    [mail] = smtp.sent
    plain = str(mail.get_body(("plain",)).get_content())  # type: ignore[union-attr]
    assert "Price list: https://shop.example/prices.pdf" in plain  # the text stays as written
    html = _html(mail)
    assert html is not None
    click = re.search(r'href="https?://[^"]+/e/c/([A-Za-z0-9_.-]+)"', html)
    pixel = re.search(r'src="https?://[^"]+/e/o/([A-Za-z0-9_.-]+)"', html)
    assert click and pixel
    assert 'href="https://shop.example/prices.pdf"' not in html
    assert "/unsubscribe/" in html  # straight to the page, not through the redirect
    # No address or name in the links: only signed numbers.
    assert "asha" not in click[1].lower() and "asha" not in pixel[1].lower()

    async def record(kind: str) -> list[dict[str, Any]]:
        got = await kit.client.get(f"/v1/email-tracking/records/{kind}/{lead['id']}", headers=h)
        assert got.status_code == 200, got.text
        return list(got.json())

    async def told() -> int:
        rows = await _rows(
            kit, "SELECT count(*) FROM notification_events WHERE kind = 'email_engaged'"
        )
        return int(rows[0][0])

    [row] = await record("lead")
    assert row["opens"] == 0 and row["summary"] == "Not opened yet" and row["source"] == "sequence"
    assert row["links"] == [
        {
            "label": "Price list",
            "url": "https://shop.example/prices.pdf",
            "clicks": 0,
            "automaticClicks": 0,
            "lastClickedAt": None,
        }
    ]

    # A scanner follows the link seconds after delivery: it still reaches the page, but counts
    # as automatic and tells nobody.
    went = await kit.client.get(f"/v1/public/email/c/{click[1]}", headers={"user-agent": CHROME})
    assert went.status_code == 302
    assert went.headers["location"] == "https://shop.example/prices.pdf"
    # The address in the request means nothing: only the stored one is ever used.
    again = await kit.client.get(
        f"/v1/public/email/c/{click[1]}?url=https://evil.example", headers={"user-agent": CHROME}
    )
    assert again.headers["location"] == "https://shop.example/prices.pdf"
    [row] = await record("lead")
    assert row["clicks"] == 2 and row["automaticClicks"] == 2 and await told() == 0

    await kit.sql("UPDATE crm_email_tracking SET sent_at = now() - interval '1 hour'")
    # Apple Mail (Privacy Protection) loads the image on its own: "may be automatic".
    image = await kit.client.get(f"/v1/public/email/o/{pixel[1]}", headers={"user-agent": APPLE})
    assert image.status_code == 200 and image.headers["content-type"] == "image/gif"
    assert image.content == email_tracking.GIF and "no-store" in image.headers["cache-control"]
    [row] = await record("lead")
    assert row["opens"] == 1 and row["automaticOpens"] == 1 and row["mayBeAutomatic"] is True
    assert row["summary"] == "Opened once (may be automatic)" and await told() == 0

    # A person in a browser: counted as likely human, and the owner hears once.
    await kit.client.get(f"/v1/public/email/o/{pixel[1]}", headers={"user-agent": CHROME})
    await kit.client.get(f"/v1/public/email/c/{click[1]}", headers={"user-agent": CHROME})
    [row] = await record("lead")
    assert row["opens"] == 2 and row["automaticOpens"] == 1 and row["mayBeAutomatic"] is False
    assert row["summary"] == "Opened 2 times" and row["lastOpenedAt"]
    assert row["clicks"] == 3 and row["automaticClicks"] == 2
    assert row["links"][0]["clicks"] == 3 and row["links"][0]["lastClickedAt"]
    assert await told() == 1
    bell = (await kit.client.get("/v1/notifications", headers=h)).json()
    item = next(n for n in bell["items"] if n["kind"] == "email_engaged")
    assert item["title"] == "Asha Rao opened “Chairs price list”"

    # The customer record shows the same email.
    contact_id = (
        await _rows(kit, "SELECT contact_id FROM leads WHERE id = :l", l=int(lead["id"]))
    )[0][0]
    got = await kit.client.get(f"/v1/email-tracking/records/customer/{contact_id}", headers=h)
    assert [r["id"] for r in got.json()] == [row["id"]]

    # Tampered, unsigned or unknown tokens: the image still answers, nothing is recorded; a link
    # is refused.
    forged = click[1][:-2] + ("AA" if not click[1].endswith("AA") else "BB")
    assert (await kit.client.get(f"/v1/public/email/c/{forged}")).status_code == 404
    tracking_id = int(row["id"])
    unknown = email_tracking.make_token("c", kit.owner.tenant_id, tracking_id, 9)
    assert (await kit.client.get(f"/v1/public/email/c/{unknown}")).status_code == 404
    bad = await kit.client.get("/v1/public/email/o/not-a-token-at-all-123456")
    assert bad.status_code == 200 and bad.content == email_tracking.GIF
    [row] = await record("lead")
    assert row["opens"] == 2

    # Past the company's expiry nothing more is recorded; the link still reaches the page.
    await kit.sql("UPDATE crm_email_tracking SET expires_at = now() - interval '1 second'")
    await kit.client.get(f"/v1/public/email/o/{pixel[1]}", headers={"user-agent": CHROME})
    late = await kit.client.get(f"/v1/public/email/c/{click[1]}", headers={"user-agent": CHROME})
    assert late.status_code == 302
    [row] = await record("lead")
    assert row["opens"] == 2 and row["clicks"] == 3

    # The sequence report and the template carry the numbers.
    report = (await kit.client.get(f"/v1/sequences/{seq['id']}/report", headers=h)).json()
    step = report["steps"][0]
    assert (step["tracked"], step["opened"], step["openedLikelyHuman"]) == (1, 1, 1)
    assert (step["clicked"], step["clickedLikelyHuman"]) == (1, 1)
    stats = (await kit.client.get(f"/v1/email-tracking/templates/{template}", headers=h)).json()
    assert stats["tracked"] == 1 and stats["openRate"] == 1.0 and stats["clickRate"] == 1.0

    # Another company sees none of it: not the record, not the template, not through a token
    # signed for itself that names this row.
    other = await signup(kit.client, mailbox, "other@example.com")
    for path in (
        f"/v1/email-tracking/records/lead/{lead['id']}",
        f"/v1/email-tracking/records/customer/{contact_id}",
        f"/v1/email-tracking/templates/{template}",
    ):
        assert (await kit.client.get(path, headers=other.headers)).status_code == 404
    theirs = email_tracking.make_token("c", other.tenant_id, tracking_id, 1)
    assert (await kit.client.get(f"/v1/public/email/c/{theirs}")).status_code == 404


async def test_opt_out_internal_people_and_the_company_switch_are_respected(
    kit: Kit, smtp: type[FakeSmtp], mailbox: Mailbox
) -> None:
    h = kit.owner.headers
    _, _, seq = await _setup(kit)
    rep_headers, _ = await kit.rep(mailbox, "rep@example.com")

    # Defaults: sales emails on, transactional off, 90 days. Only the Owner and admins change it.
    got = (await kit.client.get("/v1/email-tracking/settings", headers=h)).json()
    assert (got["sales"], got["transactional"], got["expiresDays"]) == (True, False, 90)
    denied = await kit.client.put(
        "/v1/email-tracking/settings",
        headers=rep_headers,
        json={"sales": False, "transactional": False, "expiresDays": 90},
    )
    assert denied.status_code == 403

    opted = await kit.lead("Opted Out", "9800003002", "optout@buyer.example")
    contact_id = (
        await _rows(kit, "SELECT contact_id FROM leads WHERE id = :l", l=int(opted["id"]))
    )[0][0]
    put = await kit.client.put(
        f"/v1/email-tracking/customers/{contact_id}", headers=h, json={"optOut": True}
    )
    assert put.status_code == 200 and put.json() == {"optOut": True}
    member = await kit.lead("A Colleague", "9800003003", "rep@example.com")
    own_domain = await kit.lead("Same Company", "9800003004", "accounts@shop.example")
    await kit.enroll(seq["id"], opted["id"], member["id"], own_domain["id"])
    await _send_all(kit)
    assert len(smtp.sent) == 3
    assert all(_html(mail) is None for mail in smtp.sent)
    assert (await _rows(kit, "SELECT count(*) FROM crm_email_tracking"))[0][0] == 0

    # The company switches sales emails off: plain emails.
    off = await kit.client.put(
        "/v1/email-tracking/settings",
        headers=h,
        json={"sales": False, "transactional": False, "expiresDays": 30},
    )
    assert off.status_code == 200 and off.json()["expiresDays"] == 30
    plain = await kit.lead("Plain Buyer", "9800003005", "plain@buyer.example")
    await kit.enroll(seq["id"], plain["id"])
    await _send_all(kit)
    assert len(smtp.sent) == 4 and _html(smtp.sent[-1]) is None

    # On again: tracked, for 30 days.
    await kit.client.put(
        "/v1/email-tracking/settings",
        headers=h,
        json={"sales": True, "transactional": False, "expiresDays": 30},
    )
    tracked = await kit.lead("Tracked Buyer", "9800003006", "tracked@buyer.example")
    await kit.enroll(seq["id"], tracked["id"])
    await _send_all(kit)
    assert len(smtp.sent) == 5 and _html(smtp.sent[-1]) is not None
    days = await _rows(kit, "SELECT extract(day FROM expires_at - sent_at) FROM crm_email_tracking")
    assert [int(d[0]) for d in days] == [30]


async def test_tracked_emails_on_a_record_follow_the_viewers_field_access(
    kit: Kit, smtp: type[FakeSmtp], mailbox: Mailbox
) -> None:
    """Subjects and link addresses are typed text: a role with Deal value, Phone and Email hidden
    reads them hidden (a number inside a link stays), the Owner as sent; the customer's click
    still goes to the stored address."""
    url = "https://shop.example/q?ref=9811177702&to=asha@buyer.example"
    box = await _mailbox(kit.client, kit.owner)
    template = await kit.template(
        "Quote",
        channel="email",
        subject="Quote for ₹5,00,000 call 9876543210",
        body=f"Hi,\nYour quote: {url}\nThanks",
    )
    seq = await kit.sequence(
        [{"kind": "email", "templateId": template}], settings={**WINDOW, "mailboxId": box["id"]}
    )
    rep = await accept_new(kit.client, await invite(kit.client, mailbox, kit.owner, "rep@x.in"))
    lead = await kit.lead("Asha Rao", "9800003001", "asha@buyer.example", headers=rep)
    deal = await _deal(kit.client, rep, lead["id"], "500000")
    await kit.enroll(seq["id"], lead["id"])
    await _send_all(kit)
    hide = await kit.client.put(
        f"/v1/field-access/{await _role_id(kit.client, kit.owner.headers, 'agent')}",
        headers=kit.owner.headers,
        json={"fields": {"amount": "hidden", "phone": "hidden", "email": "hidden"}},
    )
    assert hide.status_code == 200, hide.text

    records = (("lead", lead["id"]), ("deal", deal["id"]), ("customer", lead["customerId"]))
    for who, subject, address in (
        (kit.owner.headers, "Quote for ₹5,00,000 call 9876543210", url),
        (
            rep,
            "Quote for ₹ (hidden) call (phone hidden)",
            "https://shop.example/q?ref=9811177702&to=(email hidden)",
        ),
    ):
        for kind, record_id in records:
            got = await kit.client.get(
                f"/v1/email-tracking/records/{kind}/{record_id}", headers=who
            )
            assert got.status_code == 200, got.text
            [row] = got.json()
            assert row["subject"] == subject, kind
            assert [(link["label"], link["url"]) for link in row["links"]] == [
                ("Your quote", address)
            ]
            assert row["summary"] == "Not opened yet"

    html = _html(smtp.sent[0])
    assert html is not None
    click = re.search(r'href="https?://[^"]+/e/c/([A-Za-z0-9_.-]+)"', html)
    assert click
    went = await kit.client.get(f"/v1/public/email/c/{click[1]}", headers={"user-agent": CHROME})
    assert went.status_code == 302 and went.headers["location"] == url
