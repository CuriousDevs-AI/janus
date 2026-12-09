"""Emailing scheduled builder reports (CRM & Sales → Reports). Each recipient gets the report as
their own role sees it when it is sent, never the figures of the person who set it up.

A schedule can also attach the whole report as CSV, PDF or both. Each recipient's files are made
from their own copy of the report (crm/report_builder_export.py), so a sales rep's attachment holds
only the rep's records and leaves out any column the rep's role hides.

Run by the worker beside the scheduled Business Reports (business/report_mail.py), with the same
send time (9 in the morning in India) and the same mail sender.
"""

import logging
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.backup import sandbox
from janus_api.business.report_mail import next_due
from janus_api.core import email
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.reports import Report
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import report_builder as rb
from janus_api.crm import report_builder_export as rbx
from janus_api.crm.report_builder_models import BuilderReport

MAIL_ROWS = 25
ATTACH_KINDS: dict[str, tuple[str, ...]] = {
    "none": (),
    "csv": ("csv",),
    "pdf": ("pdf",),
    "both": ("csv", "pdf"),
}
_cell = rbx.cell
_indian = rbx.indian


def message(
    name: str, company: str, saved: BuilderReport, report: Report, files: list[str] | None = None
) -> tuple[str, str]:
    """The email: the report as plain lines (the first rows), and the link to open it. `files`
    names what is attached, or says why nothing could be."""
    link = f"{get_settings().frontend_url.rstrip('/')}/reports?report={saved.id}"
    lines = [f"Hello {name},", "", f"{saved.name} at {company}, as your role sees it today."]
    if report.period is not None:
        p = report.period
        lines.append(f"Period: {p.label} ({p.start} to {p.end})")
    lines.append("")
    if not report.rows:
        lines.append("  Nothing matches this report today.")
    for row in report.rows[:MAIL_ROWS]:
        first, *rest = report.columns
        parts = [f"{c.label}: {_cell(row.get(c.key), c.type)}" for c in rest]
        lines.append(
            f"  {_cell(row.get(first.key), first.type)}"
            + (" · " if parts else "")
            + " · ".join(parts)
        )
    if len(report.rows) > MAIL_ROWS:
        lines.append(f"  … and {len(report.rows) - MAIL_ROWS} more rows in Janus.")
    if report.totals:
        first, *rest = report.columns
        parts = [
            f"{c.label}: {_cell(report.totals.get(c.key), c.type)}"
            for c in rest
            if report.totals.get(c.key) is not None
        ]
        if parts:
            lines += ["", "  Total · " + " · ".join(parts)]
    if report.note:
        lines += ["", report.note]
    if files:
        lines += ["", *files]
    lines += [
        "",
        f"Open the report (download CSV or PDF there): {link}",
        "You get this because someone in your business scheduled it for you. Ask them to take"
        " you off it in CRM & Sales → Reports.",
    ]
    return f"{saved.name} · {company}", "\n".join(lines)


async def _company_name(db: AsyncSession, tenant_id: int) -> str:
    from janus_api.org.models import Tenant

    return str(await db.scalar(select(Tenant.name).where(Tenant.id == tenant_id)) or "")


async def report_for(db: AsyncSession, saved: BuilderReport, user_id: int) -> rb.RunOut | None:
    """The saved report as this member's role sees it now; None when their role has no CRM."""
    from janus_api.org.service import membership, permissions_of

    await set_context(db, user_id=user_id, tenant_id=saved.tenant_id)
    try:
        member, role = await membership(db, user_id, saved.tenant_id)
    except ApiError:
        return None
    permissions = permissions_of(member, role)
    if "leads:read_own" not in permissions:
        return None
    viewer = await rb.viewer_for(db, saved.tenant_id, user_id, permissions)
    spec = rb.Spec.model_validate(saved.spec)
    return await rb.run(db, viewer, spec, title=saved.name)


def attachments_for(
    out: rb.RunOut, saved: BuilderReport, company: str
) -> tuple[list[email.Attachment], list[str]]:
    """The files one recipient's email carries, made from their own copy of the report, and the
    line that tells them so. Over the size cap nothing is attached and the line says why."""
    files: list[email.Attachment] = []
    for kind in ATTACH_KINDS.get(saved.schedule_attach or "none", ()):
        name = rbx.filename(saved.name, kind, out.report.asOf)
        if kind == "csv":
            files.append(email.Attachment(name, "text/csv", rbx.to_csv(out)))
        else:
            files.append(email.Attachment(name, "application/pdf", rbx.to_pdf(out, company)))
    if not files:
        return [], []
    if not email.attachments_fit(files):
        cap = email.MAX_ATTACHMENT_BYTES // (1024 * 1024)
        return [], [
            f"The report is too large to attach (over {cap} MB). Download it from the link below."
        ]
    return files, ["Attached: " + ", ".join(f.filename for f in files) + "."]


async def deliver(db: AsyncSession, saved: BuilderReport, recipients: list[dict[str, Any]]) -> None:
    # A sandbox company sends nothing, and the report says so.
    if await sandbox.is_sandbox(db, saved.tenant_id):
        saved.last_problem = sandbox.NOT_SENT
        return
    problems: list[str] = []
    sent = 0
    company = await _company_name(db, saved.tenant_id)
    for person in recipients:
        try:
            async with db.begin_nested():
                out = await report_for(db, saved, int(person["id"]))
        except (ApiError, ValidationError):
            problems.append(f"{person['name']}: the report could not be worked out for them")
            continue
        if out is None:
            problems.append(f"{person['name']}: their role does not include the CRM")
            continue
        files, lines = attachments_for(out, saved, company)
        if lines and not files:
            problems.append(f"{person['name']}: the file was too large to attach")
        subject, body = message(str(person["name"]), company, saved, out.report, lines)
        sender = email.get_sender()
        try:
            if files:
                await sender.send(person["email"], subject, body, files)
            else:
                await sender.send(person["email"], subject, body)
        except ApiError:
            problems.append(f"{person['name']}: the email could not be sent")
            continue
        sent += 1
    left = len(saved.schedule_recipients or []) - len(recipients)
    if left > 0:
        problems.append(f"{left} no longer in the business")
    await set_context(db, tenant_id=saved.tenant_id)
    if sent:
        saved.last_sent_at = now()
    saved.last_problem = ("Not sent to " + "; ".join(problems) + ".")[:500] if problems else None
    if not sent and not problems:
        saved.last_problem = "Nobody on it is still in the business."


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends one due report. The claimed row stays locked until it is rescheduled."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_crm_report_schedule()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        saved = await db.get(BuilderReport, claim.id)
        if saved is None or saved.schedule_frequency is None:
            raise RuntimeError("Claimed builder report schedule is missing")
        # Rescheduled whether or not it reached everyone, so a failure is not retried every second.
        saved.next_due_at = next_due(saved.schedule_frequency, now())
        await db.flush()
        try:
            async with db.begin_nested():
                await deliver(db, saved, list(claim.recipients))
        except Exception as error:
            await set_context(db, tenant_id=claim.tenant_id)
            saved.last_problem = "Janus could not work out the report when it was due."
            logging.getLogger("janus").error(
                '{"event": "crm_report_schedule_failed", "exception_type": "%s"}',
                type(error).__name__,
            )
        return True
