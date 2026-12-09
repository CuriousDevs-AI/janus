"""Report builder files: CSV and PDF downloads, and the attachments on scheduled report emails,
each made for the person it goes to (their records, their role's hidden fields)."""

import csv
import io
import os

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from janus_api.core import email
from janus_api.core.errors import ApiError
from janus_api.crm import report_builder_mail as rbm
from janus_api.crm.report_builder_mail import run_once as builder_report_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

EXPORT = "/v1/crm/report-builder/export"


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], name: str, n: int) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": f"rbx-{name}-{n}"},
        json={"name": name, "phone": f"97{n:08d}", "source": "website"},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(client: httpx.AsyncClient, headers: dict[str, str], lead: str, amount: str) -> None:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=headers,
        json={"name": f"Deal {lead}", "amount": amount, "stage": "new"},
    )
    assert made.status_code == 200, made.text


def _rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


async def _hide_amount_from_agents(
    client: httpx.AsyncClient, owner_headers: dict[str, str]
) -> None:
    roles = (await client.get("/v1/field-access", headers=owner_headers)).json()["roles"]
    agent = next(r["id"] for r in roles if r["name"] == "agent")
    saved = await client.put(
        f"/v1/field-access/{agent}", headers=owner_headers, json={"fields": {"amount": "hidden"}}
    )
    assert saved.status_code == 200, saved.text


async def test_csv_and_pdf_downloads_are_the_report_as_the_viewer_sees_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    for n, amount in enumerate(("120000.00", "30000.50")):
        await _deal(
            client, owner.headers, await _lead(client, owner.headers, f"Own {n}", n), amount
        )
    await _deal(client, rep, await _lead(client, rep, "Rep lead", 9), "45000.00")
    await _hide_amount_from_agents(client, owner.headers)

    body = {
        "title": "Open deals",
        "spec": {
            "source": "deals",
            "columns": ["name", "amount", "stage"],
            "filters": [{"field": "stage", "op": "is", "value": ["new"]}],
            "summaries": [{"fn": "sum", "field": "amount"}],
        },
    }
    owner_csv = await client.post(f"{EXPORT}?format=csv", headers=owner.headers, json=body)
    assert owner_csv.status_code == 200, owner_csv.text
    assert owner_csv.headers["content-type"].startswith("text/csv")
    assert "open-deals-" in owner_csv.headers["content-disposition"]
    rows = _rows(owner_csv.content)
    about = {r[0]: r[1] for r in rows[:6] if len(r) == 2}
    assert about["Report"] == "Open deals"
    assert about["Period"] == "All time"
    assert about["Filters"].startswith("Stage is ")
    assert "Generated" in about and "Note" not in about
    header = rows.index(["Deal", "Amount (Rs)", "Stage"])
    table = rows[header + 1 :]
    assert len(table) == 4 and all(r[0].startswith("Deal ") for r in table[:-1])
    assert table[-1][0] == "Total" and float(table[-1][1]) == pytest.approx(195000.5)
    # Money as exact rupees and paise, as the PDF prints it, never a float ("195000.5", "…0002").
    assert table[-1][1] == "195000.50"
    assert all(r[1].endswith((".00", ".50")) and r[1].count(".") == 1 for r in table)

    # The rep's file: only the rep's deal, no amount column, and a note saying why.
    rep_csv = await client.post(
        f"{EXPORT}?format=csv",
        headers=rep,
        json={
            "title": "Open deals",
            "spec": {**body["spec"], "summaries": []},
        },
    )
    assert rep_csv.status_code == 200, rep_csv.text
    rep_rows = _rows(rep_csv.content)
    assert ["Note", "Hidden for your role: Amount"] in rep_rows
    assert ["Deal", "Stage"] in rep_rows
    assert "45000" not in rep_csv.text and "Deal 1" not in rep_csv.text
    assert len([r for r in rep_rows if r and r[0].startswith("Deal ")]) == 1

    pdf = await client.post(f"{EXPORT}?format=pdf", headers=owner.headers, json=body)
    assert pdf.status_code == 200, pdf.text
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    rep_pdf = await client.post(
        f"{EXPORT}?format=pdf",
        headers=rep,
        json={
            "title": "Open deals",
            "spec": {**body["spec"], "summaries": []},
        },
    )
    assert rep_pdf.status_code == 200 and rep_pdf.content.startswith(b"%PDF")

    # A sum over a field the rep's role hides is refused, not quietly dropped.
    refused = await client.post(f"{EXPORT}?format=csv", headers=rep, json=body)
    assert refused.status_code in (403, 422)

    audit = (await client.get("/v1/audit/events?area=sales", headers=owner.headers)).json()
    assert "crm.report.exported" in str(audit) or "Downloaded a report" in str(audit)


async def test_scheduled_attachments_are_built_for_each_recipient(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    rep_id = int((await client.get("/v1/me", headers=rep)).json()["user"]["id"])
    for n in range(2):
        await _deal(
            client, owner.headers, await _lead(client, owner.headers, f"Own {n}", n), "50000.00"
        )
    await _deal(client, rep, await _lead(client, rep, "Rep lead", 9), "45000.00")
    await _hide_amount_from_agents(client, owner.headers)

    saved = await client.post(
        "/v1/crm/report-builder/reports",
        headers=owner.headers,
        json={
            "name": "All deals",
            "visibility": "company",
            "spec": {"source": "deals", "columns": ["name", "amount", "stage"]},
        },
    )
    assert saved.status_code == 201, saved.text
    rid = saved.json()["id"]
    scheduled = await client.put(
        f"/v1/crm/report-builder/reports/{rid}/schedule",
        headers=owner.headers,
        json={"frequency": "daily", "recipients": [owner.user_id, rep_id], "attach": "both"},
    )
    assert scheduled.status_code == 200, scheduled.text
    assert scheduled.json()["schedule"]["attach"] == "both"

    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        mailbox.messages.clear()
        mailbox.files.clear()
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("UPDATE crm_reports SET next_due_at = now() - interval '1 minute'")
            )
        assert await builder_report_once(factory)
    finally:
        await engine.dispose()

    by_person = {
        to: (body, mailbox.files.get(i, [])) for i, (to, _, body) in enumerate(mailbox.messages)
    }
    assert set(by_person) == {"owner@example.com", "rep@example.com"}
    for to, (body, files) in by_person.items():
        assert [f.content_type for f in files] == ["text/csv", "application/pdf"], to
        assert files[1].data.startswith(b"%PDF")
        assert "Attached: all-deals-" in body
        assert f"/reports?report={rid}" in body

    owner_csv = _rows(by_person["owner@example.com"][1][0].data)
    assert ["Deal", "Amount (Rs)", "Stage"] in owner_csv
    assert len([r for r in owner_csv if r and r[0].startswith("Deal ")]) == 3
    rep_csv = _rows(by_person["rep@example.com"][1][0].data)
    assert ["Deal", "Stage"] in rep_csv
    assert ["Note", "Hidden for your role: Amount"] in rep_csv
    assert len([r for r in rep_csv if r and r[0].startswith("Deal ")]) == 1
    assert "45000" not in by_person["rep@example.com"][1][0].data.decode("utf-8-sig")

    after = await client.get(f"/v1/crm/report-builder/reports/{rid}", headers=owner.headers)
    assert after.json()["schedule"]["lastProblem"] is None


async def test_attachments_over_the_cap_are_refused_and_the_email_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    small = email.Attachment("a.csv", "text/csv", b"x" * 10)
    await email.ConsoleEmailSender().send("a@example.com", "Hi", "Body", [small])
    printed = capsys.readouterr().out
    assert '"attachments": [{"name": "a.csv", "type": "text/csv", "bytes": 10}]' in printed

    big = email.Attachment("b.pdf", "application/pdf", b"x" * (email.MAX_ATTACHMENT_BYTES + 1))
    assert not email.attachments_fit([big])
    with pytest.raises(ApiError) as refused:
        await email.ConsoleEmailSender().send("a@example.com", "Hi", "Body", [big])
    assert refused.value.code == "attachment_too_large"
    with pytest.raises(ApiError):
        await email.SMTPEmailSender().send("a@example.com", "Hi", "Body", [big])

    # A scheduled report too big to attach still goes, without the file, and says why.
    monkeypatch.setattr(email, "MAX_ATTACHMENT_BYTES", 50)
    from datetime import UTC, datetime

    from janus_api.core.reports import Report, ReportColumn
    from janus_api.crm import report_builder as rb
    from janus_api.crm.report_builder_models import BuilderReport

    out = rb.RunOut(
        report=Report(
            kind="builder_leads",
            title="Leads",
            period=None,
            columns=[ReportColumn(key="name", label="Customer")],
            rows=[{"name": f"Customer {n}"} for n in range(20)],
            asOf=datetime.now(UTC),
        ),
        matched=20,
        truncated=False,
    )
    saved = BuilderReport(id=1, name="Leads", schedule_attach="csv")
    files, lines = rbm.attachments_for(out, saved, "Acme")
    assert files == []
    assert "too large to attach" in lines[0]
    monkeypatch.setattr(email, "MAX_ATTACHMENT_BYTES", 10 * 1024 * 1024)
    files, lines = rbm.attachments_for(out, saved, "Acme")
    assert [f.filename.endswith(".csv") for f in files] == [True]
    assert rbm.attachments_for(
        out, BuilderReport(id=1, name="L", schedule_attach="none"), "Acme"
    ) == ([], [])


async def test_smtp_sends_attachments_as_mime_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    import smtplib
    from unittest.mock import MagicMock

    from janus_api.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_ssl", False)
    monkeypatch.setattr(settings, "smtp_username", "")
    smtp = MagicMock()
    smtp.__enter__.return_value = smtp
    monkeypatch.setattr(smtplib, "SMTP", MagicMock(return_value=smtp))
    files = [
        email.Attachment("leads.csv", "text/csv", b"Customer\r\nAsha\r\n"),
        email.Attachment("leads.pdf", "application/pdf", b"%PDF-1.4 test"),
    ]
    await email.SMTPEmailSender().send("a@example.com", "Leads", "Body text", files)
    message = smtp.send_message.call_args.args[0]
    parts = list(message.iter_attachments())
    assert [(p.get_filename(), p.get_content_type()) for p in parts] == [
        ("leads.csv", "text/csv"),
        ("leads.pdf", "application/pdf"),
    ]
    assert parts[1].get_content() == b"%PDF-1.4 test"
    assert message.get_body(("plain",)).get_content().strip() == "Body text"
