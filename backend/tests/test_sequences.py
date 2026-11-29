# ruff: noqa: F811  (the shared `number` fixture is imported, then used by name)
"""Sequences, P0-1 to P0-3 and P0-6: building, the status moves, who may do what, checks before a
sequence goes live, versions, previews, enrolment with a reason for every lead left out, the
workflow step, the report and the unsubscribe link. Business-time maths is tested on its own."""

import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.channels.unsubscribe import generate_unsubscribe_token
from janus_api.crm import sequences_time as timing
from janus_api.crm.sequences import enroll_from_workflow
from janus_api.whatsapp import meta
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_customer_chats import Number, number  # noqa: F401

IST = ZoneInfo("Asia/Kolkata")
ALWAYS = {"windowStart": "00:00", "windowEnd": "23:59", "days": [0, 1, 2, 3, 4, 5, 6]}
_keys = itertools.count(1)


@dataclass
class Kit:
    """A company with a connected WhatsApp number whose Meta answers are faked."""

    n: Number
    templates: list[dict[str, Any]]

    @property
    def client(self) -> httpx.AsyncClient:
        return self.n.client

    @property
    def owner(self) -> Account:
        return self.n.owner

    async def sql(self, statement: str, **values: object) -> Any:
        return await self.n.sql(statement, **values)

    async def lead(
        self,
        name: str,
        phone: str | None = None,
        email: str | None = None,
        *,
        headers: dict[str, str] | None = None,
        opt_in: bool = True,
    ) -> dict[str, Any]:
        made = await self.client.post(
            "/v1/leads",
            headers={**(headers or self.owner.headers), "Idempotency-Key": f"l-{next(_keys)}"},
            json={"name": name, "phone": phone, "email": email, "skipDuplicateCheck": True},
        )
        assert made.status_code == 201, made.text
        lead = dict(made.json())
        if opt_in:
            await self.sql(
                "UPDATE contacts SET whatsapp_opt_in = true WHERE id = "
                "(SELECT contact_id FROM leads WHERE id = :l)",
                l=int(lead["id"]),
            )
        return lead

    async def template(
        self,
        name: str,
        channel: str = "whatsapp",
        status: str = "approved",
        body: str = "Hi {{1}}, thanks for your enquiry.",
        subject: str = "",
        tenant_id: int | None = None,
        meta_body: str | None = None,
    ) -> str:
        row = await self.sql(
            "INSERT INTO message_templates (tenant_id, name, channel, status, category, "
            "language, components, subject, body_text, created_by) VALUES (:t, :n, :c, :s, "
            "'utility', 'en', CAST(:comp AS jsonb), :subj, :bt, :u) RETURNING id",
            t=tenant_id or self.owner.tenant_id,
            n=name,
            c=channel,
            s=status,
            comp='{"body": ' + _json(body) + "}" if channel == "whatsapp" else "null",
            subj=subject,
            bt=body if channel == "email" else "",
            u=self.owner.user_id,
        )
        if channel == "whatsapp" and status == "approved":
            self.templates.append(
                {
                    "name": name,
                    "language": "en",
                    "status": "APPROVED",
                    "components": [{"type": "BODY", "text": meta_body or body}],
                }
            )
        return str(row[0])

    async def sequence(
        self,
        steps: list[dict[str, Any]],
        *,
        name: str = "Welcome drip",
        settings: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        visibility: str = "company",
        activate: bool = True,
    ) -> dict[str, Any]:
        headers = headers or self.owner.headers
        made = await self.client.post(
            "/v1/sequences",
            headers=headers,
            json={"name": name, "visibility": visibility, "settings": settings or ALWAYS},
        )
        assert made.status_code == 201, made.text
        sid = made.json()["id"]
        put = await self.client.put(
            f"/v1/sequences/{sid}/steps", headers=headers, json={"steps": steps}
        )
        assert put.status_code == 200, put.text
        if activate:
            on = await self.client.post(f"/v1/sequences/{sid}/activate", headers=headers)
            assert on.status_code == 200, on.text
            return dict(on.json())
        return dict(put.json())

    async def enroll(
        self, sid: str, *lead_ids: str, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        done = await self.client.post(
            f"/v1/sequences/{sid}/enrollments",
            headers=headers or self.owner.headers,
            json={"leadIds": list(lead_ids)},
        )
        assert done.status_code == 200, done.text
        return dict(done.json())

    async def people(self, sid: str, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        got = await self.client.get(
            f"/v1/sequences/{sid}/enrollments", headers=headers or self.owner.headers
        )
        assert got.status_code == 200, got.text
        return list(got.json()["items"])

    async def rep(self, mailbox: Mailbox, address: str) -> tuple[dict[str, str], int]:
        headers = await accept_new(
            self.client, await invite(self.client, mailbox, self.owner, address)
        )
        me = (await self.client.get("/v1/me", headers=headers)).json()
        return headers, int(me["user"]["id"])


def _json(value: str) -> str:
    import json

    return json.dumps(value)


@pytest.fixture
async def kit(number: Number, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Kit]:
    templates: list[dict[str, Any]] = []
    sent_by_chat = meta.request

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("message_templates"):
            wanted = (kwargs.get("params") or {}).get("name")
            return {"data": [t for t in templates if not wanted or t["name"] == wanted]}
        return await sent_by_chat(method, path, token, **kwargs)

    monkeypatch.setattr(meta, "request", fake)
    yield Kit(number, templates)


CALL = {"kind": "call", "config": {"subject": "Call {{contact.first_name}}"}}


# --- P0-1: the basics ----------------------------------------------------------------------


async def test_create_from_ui_payload_pause_resume_and_archive(kit: Kit) -> None:
    h = kit.owner.headers
    made = await kit.client.post(
        "/v1/sequences",
        headers=h,
        json={"name": "Demo follow-up", "description": "", "visibility": "company"},
    )
    assert made.status_code == 201, made.text
    seq = made.json()
    assert seq["status"] == "draft" and seq["canEdit"]
    # The send window starts from the company's own working hours (09:00 at signup).
    assert seq["settings"]["windowStart"] == "09:00" and seq["settings"]["days"] == [
        0,
        1,
        2,
        3,
        4,
        5,
    ]
    assert seq["problems"][0]["code"] == "no_steps"
    sid = seq["id"]
    # The old page's payload (active, description null) is refused cleanly, not with a crash.
    old = await kit.client.post(
        "/v1/sequences", headers=h, json={"name": "x", "description": None, "active": False}
    )
    assert old.status_code == 422
    await kit.client.put(f"/v1/sequences/{sid}/steps", headers=h, json={"steps": [CALL]})
    for action, status in (("activate", "active"), ("pause", "paused"), ("resume", "active")):
        moved = await kit.client.post(f"/v1/sequences/{sid}/{action}", headers=h)
        assert moved.status_code == 200, moved.text
        assert moved.json()["status"] == status
        listed = (await kit.client.get("/v1/sequences", headers=h)).json()
        assert [(s["id"], s["status"]) for s in listed] == [(sid, status)]
    lead = await kit.lead("Ravi Kumar", "9876500001")
    await kit.enroll(sid, lead["id"])
    archived = await kit.client.post(f"/v1/sequences/{sid}/archive", headers=h)
    assert archived.json()["status"] == "archived"
    assert (await kit.client.get("/v1/sequences", headers=h)).json() == []
    shown = (await kit.client.get("/v1/sequences?status=archived", headers=h)).json()
    assert [s["id"] for s in shown] == [sid]
    people = await kit.people(sid)
    assert people[0]["status"] == "stopped" and people[0]["stopReason"] == "sequence_archived"
    # An archived sequence is read-only; a copy can be used again.
    assert (await kit.client.post(f"/v1/sequences/{sid}/resume", headers=h)).status_code == 409
    copy = await kit.client.post(f"/v1/sequences/{sid}/duplicate", headers=h)
    assert copy.status_code == 201 and copy.json()["status"] == "draft"
    assert copy.json()["steps"][0]["kind"] == "call"
    audit = await kit.sql(
        "SELECT string_agg(action, ',' ORDER BY id) FROM audit_log "
        "WHERE action LIKE 'crm.sequence.%' AND tenant_id = :t",
        t=kit.owner.tenant_id,
    )
    for action in ("created", "steps_changed", "activated", "paused", "resumed", "archived"):
        assert f"crm.sequence.{action}" in audit[0]


async def test_reps_build_private_sequences_and_enrol_only_their_own_leads(
    kit: Kit, mailbox: Mailbox
) -> None:
    rep, rep_id = await kit.rep(mailbox, "neha@example.com")
    other, _ = await kit.rep(mailbox, "amit@example.com")
    company = await kit.sequence([CALL], name="Company drip")
    # A rep sees the company sequence but cannot change it or create a company one.
    assert (await kit.client.get(f"/v1/sequences/{company['id']}", headers=rep)).json()[
        "canEdit"
    ] is False
    refused = await kit.client.patch(
        f"/v1/sequences/{company['id']}", headers=rep, json={"name": "Mine now"}
    )
    assert refused.status_code == 403
    assert (
        await kit.client.post("/v1/sequences", headers=rep, json={"name": "x"})
    ).status_code == 403
    mine = await kit.sequence([CALL], name="Neha's", headers=rep, visibility="private")
    assert mine["canEdit"] and mine["visibility"] == "private"
    # Neither the other rep nor the company list (for them) shows Neha's private sequence.
    theirs = (await kit.client.get("/v1/sequences", headers=other)).json()
    assert [s["name"] for s in theirs] == ["Company drip"]
    own = await kit.lead("Own lead", "9876500002", headers=rep)
    not_own = await kit.lead("Amit's lead", "9876500003", headers=other)
    result = await kit.enroll(company["id"], own["id"], not_own["id"], headers=rep)
    assert [a["leadId"] for a in result["added"]] == [own["id"]]
    assert result["skipped"] == [
        {
            "leadId": not_own["id"],
            "name": f"Lead #{not_own['id']}",
            "reason": "not_found",
            "message": "You cannot see this lead",
        }
    ]
    # The owner enrols Amit's lead; Neha's People tab and report still show only hers.
    await kit.enroll(company["id"], not_own["id"])
    assert [p["leadId"] for p in await kit.people(company["id"], rep)] == [own["id"]]
    assert len(await kit.people(company["id"])) == 2
    report = (await kit.client.get(f"/v1/sequences/{company['id']}/report", headers=rep)).json()
    assert report["counts"]["enrolled"] == 1
    listed = (await kit.client.get("/v1/sequences", headers=rep)).json()
    assert next(s for s in listed if s["id"] == company["id"])["counts"]["enrolled"] == 1
    # Owner of a lead enrolled by someone else is still the lead's owner (who the sends go as).
    neha = next(p for p in await kit.people(company["id"]) if p["leadId"] == own["id"])
    assert neha["ownerId"] == str(rep_id)


# --- P0-2: builder checks, versions and preview -------------------------------------------


async def test_activation_is_refused_until_every_step_can_run(
    kit: Kit, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    h = kit.owner.headers
    pending = await kit.template("welcome_offer", status="submitted")
    seq = await kit.sequence(
        [
            {
                "kind": "whatsapp",
                "templateId": pending,
                "config": {"parameters": ["contact.first_name"]},
            }
        ],
        activate=False,
    )
    on = await kit.client.post(f"/v1/sequences/{seq['id']}/activate", headers=h)
    assert on.status_code == 422
    assert on.json()["error"]["message"] == (
        "Step 1: template “welcome_offer” is waiting for Meta approval."
    )
    # Approved, but the {{1}} has no value chosen.
    approved = await kit.template("welcome_ok")
    await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps",
        headers=h,
        json={"steps": [{"kind": "whatsapp", "templateId": approved}]},
    )
    on = await kit.client.post(f"/v1/sequences/{seq['id']}/activate", headers=h)
    assert on.json()["error"]["code"] == "missing_parameter"
    # An email step needs a connected mailbox, which this company does not have.
    mail = await kit.template("Intro mail", channel="email", subject="Hello {{contact.first_name}}")
    await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps",
        headers=h,
        json={
            "steps": [
                {
                    "kind": "whatsapp",
                    "templateId": approved,
                    "config": {"parameters": ["contact.first_name"]},
                },
                {"kind": "email", "templateId": mail},
            ]
        },
    )
    on = await kit.client.post(f"/v1/sequences/{seq['id']}/activate", headers=h)
    assert on.json()["error"]["code"] == "email_not_connected"
    # Another company's template cannot be used at all.
    stranger = await signup(client, mailbox, "other@example.com")
    foreign = await kit.template("theirs", tenant_id=stranger.tenant_id)
    wrong = await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps",
        headers=h,
        json={"steps": [{"kind": "whatsapp", "templateId": foreign}]},
    )
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "template_not_found"
    await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps",
        headers=h,
        json={
            "steps": [
                {
                    "kind": "whatsapp",
                    "templateId": approved,
                    "config": {"parameters": ["contact.first_name"]},
                }
            ]
        },
    )
    on = await kit.client.post(f"/v1/sequences/{seq['id']}/activate", headers=h)
    assert on.status_code == 200 and on.json()["problems"] == []


async def test_people_keep_their_version_when_steps_change(kit: Kit) -> None:
    h = kit.owner.headers
    seq = await kit.sequence([CALL])
    assert seq["version"] == 1
    # Nobody enrolled yet: the steps are replaced in place.
    again = await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps", headers=h, json={"steps": [CALL, CALL]}
    )
    assert again.json()["version"] == 1
    lead = await kit.lead("Asha", "9876500004")
    await kit.enroll(seq["id"], lead["id"])
    changed = await kit.client.put(
        f"/v1/sequences/{seq['id']}/steps",
        headers=h,
        json={"steps": [{"kind": "task", "config": {"subject": "Send brochure"}}]},
    )
    body = changed.json()
    assert body["version"] == 2 and [s["kind"] for s in body["steps"]] == ["task"]
    assert body["enrolledOnOlderVersions"] == 1
    person = (await kit.people(seq["id"]))[0]
    assert person["version"] == 1 and person["stepsTotal"] == 2


async def test_preview_fills_in_the_lead(kit: Kit) -> None:
    h = kit.owner.headers
    mail = await kit.template(
        "Intro",
        channel="email",
        subject="For {{contact.company}}",
        body="Hi {{contact.first_name}}, …",
    )
    seq = await kit.sequence([{"kind": "email", "templateId": mail}], activate=False)
    lead = await kit.lead("Ravi Kumar", "9876500005", "ravi@example.com")
    shown = await kit.client.post(
        f"/v1/sequences/{seq['id']}/preview", headers=h, json={"position": 0, "leadId": lead["id"]}
    )
    assert shown.status_code == 200, shown.text
    assert shown.json()["body"] == "Hi Ravi, …" and shown.json()["leadName"] == "Ravi Kumar"
    assert shown.json()["missing"] == ["contact.company"]
    sample = await kit.client.post(
        f"/v1/sequences/{seq['id']}/preview", headers=h, json={"position": 0}
    )
    assert sample.json()["body"] == "Hi Priya, …" and sample.json()["sample"] is True


def test_business_time_in_india() -> None:
    week = timing.defaults("Asia/Kolkata", {})
    # 22:00 IST on a Friday: the next window start is Saturday 09:30 (Saturday works).
    friday_night = datetime(2026, 11, 27, 22, 0, tzinfo=IST)
    assert timing.next_window(friday_night, week) == datetime(2026, 11, 28, 9, 30, tzinfo=IST)
    # Saturday 17:00 + 1 working day: Sunday is off, so Monday 17:00.
    saturday = datetime(2026, 11, 28, 17, 0, tzinfo=IST)
    assert timing.after_delay(saturday, 1440, week) == datetime(2026, 11, 30, 17, 0, tzinfo=IST)
    # Friday 17:00 + 1 working day with a Monday-to-Friday week: Monday 17:00.
    weekdays = {**week, "days": [0, 1, 2, 3, 4]}
    friday = datetime(2026, 11, 27, 17, 0, tzinfo=IST)
    assert timing.after_delay(friday, 1440, weekdays) == datetime(2026, 11, 30, 17, 0, tzinfo=IST)
    # Two hours after 17:30 falls after 18:30: the next morning.
    late = datetime(2026, 11, 30, 17, 30, tzinfo=IST)
    assert timing.after_delay(late, 120, week) == datetime(2026, 12, 1, 9, 30, tzinfo=IST)
    # Counting calendar days instead.
    calendar = {**week, "businessDaysOnly": False}
    assert timing.after_delay(saturday, 1440, calendar) == datetime(2026, 11, 30, 9, 30, tzinfo=IST)


# --- P0-3: enrolment ----------------------------------------------------------------------


async def test_every_lead_left_out_has_a_reason(kit: Kit) -> None:
    h = kit.owner.headers
    mail = await kit.template("Intro", channel="email", subject="Hi")
    seq = await kit.sequence(
        [{"kind": "email", "templateId": mail}, CALL],
        activate=False,
    )
    # No mailbox here, so the API would refuse to activate (tested above): switch it on directly.
    await kit.sql("UPDATE crm_sequences SET status = 'active' WHERE id = :i", i=int(seq["id"]))
    good = await kit.lead("Good", "9876500010", "good@example.com")
    dnd = await kit.lead("Dnd", "9876500011", "dnd@example.com")
    await kit.sql(
        "UPDATE contacts SET do_not_contact = true WHERE id = (SELECT contact_id FROM leads "
        "WHERE id = :l)",
        l=int(dnd["id"]),
    )
    no_mail = await kit.lead("No mail", "9876500012")
    won = await kit.lead("Won", "9876500013", "won@example.com")
    await kit.sql("UPDATE leads SET stage = 'won' WHERE id = :l", l=int(won["id"]))
    gone = await kit.lead("Unsubscribed", "9876500014", "gone@example.com")
    await kit.sql(
        "INSERT INTO suppression_list (tenant_id, channel, recipient, reason) "
        "VALUES (:t, 'email', 'gone@example.com', 'unsubscribe')",
        t=kit.owner.tenant_id,
    )
    result = await kit.enroll(
        seq["id"], good["id"], dnd["id"], no_mail["id"], won["id"], gone["id"], "999999"
    )
    assert [a["name"] for a in result["added"]] == ["Good"]
    assert result["added"][0]["nextStepAt"] is not None
    assert {s["name"]: s["reason"] for s in result["skipped"]} == {
        "Dnd": "dnd",
        "No mail": "no_email",
        "Won": "closed",
        "Unsubscribed": "email_suppressed",
        "Lead #999999": "not_found",
    }
    again = await kit.enroll(seq["id"], good["id"])
    assert again["skipped"][0]["reason"] == "already_enrolled"
    bad = await kit.client.post(
        f"/v1/sequences/{seq['id']}/enrollments", headers=h, json={"leadIds": ["12a"]}
    )
    assert bad.status_code == 422
    # Enrolling into a draft sequence is refused with words, not a crash.
    draft = await kit.sequence([CALL], name="Draft", activate=False)
    refused = await kit.client.post(
        f"/v1/sequences/{draft['id']}/enrollments", headers=h, json={"leadIds": [good["id"]]}
    )
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "sequence_not_live"
    # The lead's own card lists the sequence.
    cards = (await kit.client.get(f"/v1/leads/{good['id']}/sequences", headers=h)).json()
    assert [c["sequenceName"] for c in cards] == ["Welcome drip"]


async def test_whatsapp_opt_in_and_stop_are_respected_when_enrolling(kit: Kit) -> None:
    template = await kit.template("follow_up")
    seq = await kit.sequence(
        [
            {
                "kind": "whatsapp",
                "templateId": template,
                "config": {"parameters": ["contact.first_name"]},
            }
        ]
    )
    no_opt_in = await kit.lead("Quiet", "9876500020", opt_in=False)
    await kit.n.customer_says("919876500021", "STOP")
    stopped = (await kit.client.get("/v1/leads", headers=kit.owner.headers)).json()
    stop_lead = next(lead for lead in stopped if lead["phone"] == "+919876500021")
    result = await kit.enroll(seq["id"], no_opt_in["id"], stop_lead["id"])
    assert {s["reason"] for s in result["skipped"]} == {"no_whatsapp_opt_in", "opted_out"}


async def test_the_workflow_step_enrols_once(kit: Kit, admin_engine: AsyncEngine) -> None:
    from janus_api.core.db import session_factory
    from janus_api.core.tenancy import set_context

    seq = await kit.sequence([CALL])
    lead = await kit.lead("From IndiaMART", "9876500030")
    perms = ["leads:read_own", "leads:write", "leads:read_all"]
    for expected in (
        "Added to the sequence “Welcome drip”",
        "Already in the sequence “Welcome drip”",
    ):
        async with session_factory()() as db, db.begin():
            await set_context(db, tenant_id=kit.owner.tenant_id, user_id=kit.owner.user_id)
            out = await enroll_from_workflow(
                db,
                tenant_id=kit.owner.tenant_id,
                user_id=kit.owner.user_id,
                permissions=perms,
                sequence_id=int(seq["id"]),
                lead_id=int(lead["id"]),
            )
        assert out["detail"] == expected
    person = (await kit.people(seq["id"]))[0]
    assert person["source"] == "workflow"


# --- Unsubscribe --------------------------------------------------------------------------


async def test_unsubscribe_link_suppresses_the_address_and_stops_the_sequence(kit: Kit) -> None:
    seq = await kit.sequence([CALL])
    lead = await kit.lead("Meera", "9876500040", "Meera@Example.com")
    await kit.enroll(seq["id"], lead["id"])
    contact = await kit.sql("SELECT contact_id FROM leads WHERE id = :l", l=int(lead["id"]))
    token = generate_unsubscribe_token(kit.owner.tenant_id, int(contact[0]))
    assert (await kit.client.get("/v1/unsubscribe/1:2:email:forged")).status_code == 400
    info = await kit.client.get(f"/v1/unsubscribe/{token}")
    assert info.json() == {
        "company": "Mumbai Traders",
        "email": "m••••@example.com",
        "unsubscribed": False,
    }
    done = await kit.client.post(f"/v1/unsubscribe/{token}")
    assert done.status_code == 200
    assert (await kit.client.get(f"/v1/unsubscribe/{token}")).json()["unsubscribed"] is True
    row = await kit.sql(
        "SELECT s.recipient, c.email_opt_in, c.consent_source FROM suppression_list s "
        "JOIN contacts c ON c.id = s.contact_id WHERE s.tenant_id = :t",
        t=kit.owner.tenant_id,
    )
    assert tuple(row) == ("meera@example.com", False, "email_unsubscribe")
    person = (await kit.people(seq["id"]))[0]
    assert person["status"] == "stopped" and person["stopReason"] == "unsubscribed"
