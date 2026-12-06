"""CRM & Sales → Reports: build a report, see it live, save it in folders, share it, pin it to the
CRM Overview and have it emailed (/v1/crm/report-builder/...).

Anyone with CRM access may build and save reports: a report only ever shows the records the
person looking at it may see, so sharing a report shares its definition, never anyone's figures.
Only its owner (or someone who manages the business settings) changes, shares, schedules or
deletes it. Saving, sharing, scheduling and deleting are written to the audit log.
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core import reports as rp
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import report_builder as rb
from janus_api.crm.report_builder_models import BuilderReport, BuilderReportPin
from janus_api.org.models import Membership

router = APIRouter(prefix="/v1/crm/report-builder", tags=["CRM"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Visibility = Literal["private", "team", "company"]
Frequency = Literal["daily", "weekly", "monthly"]
Attach = Literal["none", "csv", "pdf", "both"]
MAX_REPORTS = 200
MAX_RECIPIENTS = 50
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Folder = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]
Words = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: rb.Spec
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""


class SavedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: Words = ""
    folder: Folder = ""
    visibility: Visibility = "private"
    spec: rb.Spec


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frequency: Frequency | None
    recipients: list[Identifier] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    # The report as a file on each email, made for each recipient's own role.
    attach: Attach = "none"


class PinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pinned: bool


class ChatPeriod(BaseModel):
    label: str = Field(max_length=120)
    start: date
    end: date


class FromChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=60)
    period: ChatPeriod | None = None


class ScheduleOut(BaseModel):
    frequency: Frequency
    recipients: list[str]
    attach: Attach
    nextDueAt: datetime | None
    lastSentAt: datetime | None
    lastProblem: str | None


class SavedOut(BaseModel):
    id: str
    name: str
    description: str
    folder: str
    visibility: Visibility
    spec: dict[str, Any]
    owner: dict[str, str]
    mine: bool
    canEdit: bool
    pinned: bool
    schedule: ScheduleOut | None
    updatedAt: datetime


# ── Who may see and change a saved report ──
async def _team(db: AsyncSession, actor: Actor) -> set[int] | None:
    """Whose team-shared reports this person sees: their teammates and the people they manage;
    None for everyone (company-wide readers)."""
    from janus_api.crm.service import visible_owners
    from janus_api.org.service import teammate_user_ids

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    owners = await visible_owners(db, tenant_id, user_id, actor.permissions)
    if owners is None:
        return None
    return set(owners) | set(await teammate_user_ids(db, tenant_id, user_id))


async def _visible(db: AsyncSession, actor: Actor) -> Any:
    team = await _team(db, actor)
    shared = (
        BuilderReport.visibility == "team"
        if team is None
        else (BuilderReport.visibility == "team") & BuilderReport.owner_id.in_(team)
    )
    return select(BuilderReport).where(
        BuilderReport.tenant_id == actor.session.tenant_id,
        or_(
            BuilderReport.owner_id == actor.user.id,
            BuilderReport.visibility == "company",
            shared,
        ),
    )


def _may_edit(actor: Actor, saved: BuilderReport) -> bool:
    return saved.owner_id == actor.user.id or (
        saved.visibility != "private" and "settings:manage" in actor.permissions
    )


async def _get(
    db: AsyncSession, actor: Actor, report_id: int, *, edit: bool = False
) -> BuilderReport:
    saved = await db.scalar((await _visible(db, actor)).where(BuilderReport.id == report_id))
    if saved is None:
        raise ApiError("not_found", "Report not found.", 404)
    if edit and not _may_edit(actor, saved):
        raise ApiError("forbidden", "Only the person who made this report can change it.", 403)
    return saved


async def _out(
    db: AsyncSession,
    actor: Actor,
    saved: BuilderReport,
    names: dict[int, str] | None = None,
    pins: set[int] | None = None,
) -> SavedOut:
    from janus_api.crm import analytics as engine

    names = names if names is not None else await engine.names(db)
    if pins is None:
        pins = set(
            (
                await db.scalars(
                    select(BuilderReportPin.report_id).where(
                        BuilderReportPin.tenant_id == actor.session.tenant_id,
                        BuilderReportPin.user_id == actor.user.id,
                    )
                )
            ).all()
        )
    schedule = None
    if saved.schedule_frequency:
        schedule = ScheduleOut(
            frequency=saved.schedule_frequency,  # type: ignore[arg-type]
            recipients=[str(i) for i in saved.schedule_recipients or []],
            attach=saved.schedule_attach or "none",  # type: ignore[arg-type]
            nextDueAt=saved.next_due_at,
            lastSentAt=saved.last_sent_at,
            lastProblem=saved.last_problem,
        )
    return SavedOut(
        id=str(saved.id),
        name=saved.name,
        description=saved.description,
        folder=saved.folder,
        visibility=saved.visibility,  # type: ignore[arg-type]
        spec=saved.spec,
        owner={"id": str(saved.owner_id), "name": names.get(saved.owner_id, "A former member")},
        mine=saved.owner_id == actor.user.id,
        canEdit=_may_edit(actor, saved),
        pinned=saved.id in pins,
        schedule=schedule,
        updatedAt=saved.updated_at,
    )


async def _viewer(db: AsyncSession, actor: Actor) -> rb.Viewer:
    return await rb.viewer_for(db, actor.session.tenant_id, actor.user.id, actor.permissions)


def _audit(
    db: AsyncSession,
    actor: Actor,
    request: Request,
    action: str,
    saved: BuilderReport,
    **extra: str | int | bool,
) -> None:
    record(
        db,
        action,
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"report_id": saved.id, "name": saved.name, **extra},
    )


# ── Building ──
@router.get("/catalog", response_model=rb.CatalogOut)
async def catalog(actor: Reader, db: Db) -> rb.CatalogOut:
    """The sources, fields, operators and periods a report can use, as this person may see them."""
    return await rb.catalog(db, await _viewer(db, actor))


@router.post("/run", response_model=rb.RunOut)
async def run(data: RunIn, actor: Reader, db: Db) -> rb.RunOut:
    """The live preview: the report worked out now, as this person may see it."""
    return await rb.run(db, await _viewer(db, actor), data.spec, title=data.title or None)


@router.post("/from-chat")
async def from_chat(data: FromChatIn, actor: Reader, db: Db) -> dict[str, Any]:
    """A Janus Intelligence chat report as a builder report to adjust and save."""
    from janus_api.core import calendar as cal
    from janus_api.org.overview import company_calendar

    preset: str | None = None
    custom: tuple[date, date] | None = None
    if data.period is not None:
        clock = await company_calendar(db, actor.session.tenant_id)
        today = cal.today_in(clock.timezone)
        for kind in rb.PRESET_LABELS:
            if kind in ("all", "custom", "last_30_days", "last_90_days"):
                continue
            named = rp.named(kind, today, clock.fiscal_year_start)  # type: ignore[arg-type]
            if (named.start, named.end) == (data.period.start, data.period.end):
                preset = kind
                break
        else:
            preset, custom = "custom", (data.period.start, data.period.end)
    spec = rb.spec_from_chat(data.kind, preset)
    if spec is None:
        raise ApiError(
            "not_buildable", "This chat report cannot be opened in the report builder.", 404
        )
    if custom is not None:
        spec.dateRange.start, spec.dateRange.end = custom
    return {"spec": spec.model_dump(mode="json")}


@router.post("/export")
async def export(
    data: RunIn,
    actor: Reader,
    db: Db,
    request: Request,
    format: Literal["csv", "pdf"] = "csv",
) -> Response:
    """The report as this person sees it, as a CSV or PDF file: the same rows, totals and notes,
    with any column their role hides left out and named. Written to the audit log, like every
    CRM list export."""
    from janus_api.crm import report_builder_export as rbx
    from janus_api.org.models import Tenant

    out = await rb.run(db, await _viewer(db, actor), data.spec, title=data.title or None)
    record(
        db,
        "crm.report.exported",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={
            "name": out.report.title,
            "source": data.spec.source,
            "format": format,
            "rows": len(out.report.rows),
        },
    )
    name = rbx.filename(out.report.title, format, out.report.asOf)
    if format == "csv":
        body, media = rbx.to_csv(out), "text/csv; charset=utf-8"
    else:
        company = await db.scalar(select(Tenant.name).where(Tenant.id == actor.session.tenant_id))
        body, media = rbx.to_pdf(out, str(company or "")), "application/pdf"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{name}\"; filename*=UTF-8''{urlquote(name)}"
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ── Saved reports ──
@router.get("/reports", response_model=list[SavedOut])
async def list_reports(actor: Reader, db: Db, pinned: bool = False) -> list[SavedOut]:
    from janus_api.crm import analytics as engine

    query = await _visible(db, actor)
    pins = set(
        (
            await db.scalars(
                select(BuilderReportPin.report_id).where(
                    BuilderReportPin.tenant_id == actor.session.tenant_id,
                    BuilderReportPin.user_id == actor.user.id,
                )
            )
        ).all()
    )
    if pinned:
        query = query.where(BuilderReport.id.in_(pins or {0}))
    rows = (await db.scalars(query.order_by(BuilderReport.folder, BuilderReport.name))).all()
    names = await engine.names(db)
    return [await _out(db, actor, r, names, pins) for r in rows]


async def _check(db: AsyncSession, actor: Actor, spec: rb.Spec) -> None:
    """A report is saved only if it runs for the person saving it (fields, operators, values)."""
    await rb.run(db, await _viewer(db, actor), spec.model_copy(update={"limit": 1}))


@router.post("/reports", response_model=SavedOut, status_code=201)
async def save_report(data: SavedIn, actor: Reader, db: Db, request: Request) -> SavedOut:
    count = await db.scalar(
        select(func.count()).where(
            BuilderReport.tenant_id == actor.session.tenant_id,
            BuilderReport.owner_id == actor.user.id,
        )
    )
    if (count or 0) >= MAX_REPORTS:
        raise ApiError("too_many_reports", f"You can keep up to {MAX_REPORTS} reports.", 422)
    await _check(db, actor, data.spec)
    saved = BuilderReport(
        tenant_id=actor.session.tenant_id,
        owner_id=actor.user.id,
        name=data.name,
        description=data.description,
        folder=data.folder,
        visibility=data.visibility,
        spec=data.spec.model_dump(mode="json"),
        schedule_recipients=[],
    )
    db.add(saved)
    await db.flush()
    await db.refresh(saved)
    _audit(db, actor, request, "crm.report.saved", saved, visibility=data.visibility)
    return await _out(db, actor, saved)


@router.get("/reports/{report_id}", response_model=SavedOut)
async def get_report(report_id: Identifier, actor: Reader, db: Db) -> SavedOut:
    return await _out(db, actor, await _get(db, actor, report_id))


@router.put("/reports/{report_id}", response_model=SavedOut)
async def update_report(
    report_id: Identifier, data: SavedIn, actor: Reader, db: Db, request: Request
) -> SavedOut:
    saved = await _get(db, actor, report_id, edit=True)
    await _check(db, actor, data.spec)
    shared_before = saved.visibility
    saved.name, saved.description, saved.folder = data.name, data.description, data.folder
    saved.visibility = data.visibility
    saved.spec = data.spec.model_dump(mode="json")
    saved.updated_at = now()
    await db.flush()
    extra: dict[str, str | int | bool] = {}
    if shared_before != data.visibility:
        extra = {"shared_from": shared_before, "shared_with": data.visibility}
    _audit(db, actor, request, "crm.report.updated", saved, **extra)
    return await _out(db, actor, saved)


@router.delete("/reports/{report_id}", status_code=204)
async def delete_report(report_id: Identifier, actor: Reader, db: Db, request: Request) -> None:
    saved = await _get(db, actor, report_id, edit=True)
    _audit(db, actor, request, "crm.report.deleted", saved)
    await db.execute(
        delete(BuilderReportPin).where(
            BuilderReportPin.tenant_id == actor.session.tenant_id,
            BuilderReportPin.report_id == saved.id,
        )
    )
    await db.delete(saved)


@router.post("/reports/{report_id}/duplicate", response_model=SavedOut, status_code=201)
async def duplicate_report(
    report_id: Identifier, actor: Reader, db: Db, request: Request
) -> SavedOut:
    """A private copy for this person, to change without touching the original."""
    source = await _get(db, actor, report_id)
    name = f"Copy of {source.name}"[:120]
    return await save_report(
        SavedIn(
            name=name,
            description=source.description,
            folder=source.folder,
            visibility="private",
            spec=rb.Spec.model_validate(source.spec),
        ),
        actor,
        db,
        request,
    )


@router.get("/reports/{report_id}/run", response_model=rb.RunOut)
async def run_saved(report_id: Identifier, actor: Reader, db: Db) -> rb.RunOut:
    saved = await _get(db, actor, report_id)
    try:
        spec = rb.Spec.model_validate(saved.spec)
    except ValidationError as error:
        raise ApiError("invalid_report", "This report needs to be saved again.", 422) from error
    return await rb.run(db, await _viewer(db, actor), spec, title=saved.name)


@router.put("/reports/{report_id}/schedule", response_model=SavedOut)
async def schedule_report(
    report_id: Identifier, data: ScheduleIn, actor: Reader, db: Db, request: Request
) -> SavedOut:
    """Email the report daily, weekly or monthly to chosen members, each as their role sees it."""
    from janus_api.business.report_mail import next_due

    saved = await _get(db, actor, report_id, edit=True)
    if data.frequency is None:
        saved.schedule_frequency, saved.schedule_recipients = None, []
        saved.schedule_attach = "none"
        saved.next_due_at, saved.last_problem = None, None
        _audit(db, actor, request, "crm.report.unscheduled", saved)
        await db.flush()
        return await _out(db, actor, saved)
    wanted = list(dict.fromkeys(int(i) for i in data.recipients))
    if not wanted:
        raise ApiError("invalid_schedule", "Choose at least one person to send it to.", 422)
    members = set(
        (
            await db.scalars(
                select(Membership.user_id).where(
                    Membership.tenant_id == actor.session.tenant_id,
                    Membership.status == "active",
                    Membership.user_id.in_(wanted),
                )
            )
        ).all()
    )
    if set(wanted) - members:
        raise ApiError("invalid_schedule", "Send it only to active members of this business.", 422)
    saved.schedule_frequency = data.frequency
    saved.schedule_recipients = wanted
    saved.schedule_attach = data.attach
    saved.next_due_at = next_due(data.frequency, now())
    saved.last_problem = None
    await db.flush()
    _audit(
        db,
        actor,
        request,
        "crm.report.scheduled",
        saved,
        frequency=data.frequency,
        recipients=len(wanted),
        attach=data.attach,
    )
    return await _out(db, actor, saved)


@router.put("/reports/{report_id}/pin", response_model=SavedOut)
async def pin_report(report_id: Identifier, data: PinIn, actor: Reader, db: Db) -> SavedOut:
    """Show (or stop showing) the report on this person's own CRM Overview."""
    saved = await _get(db, actor, report_id)
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    existing = await db.scalar(
        select(BuilderReportPin).where(
            BuilderReportPin.tenant_id == tenant_id,
            BuilderReportPin.user_id == user_id,
            BuilderReportPin.report_id == saved.id,
        )
    )
    if data.pinned and existing is None:
        count = await db.scalar(
            select(func.count()).where(
                BuilderReportPin.tenant_id == tenant_id, BuilderReportPin.user_id == user_id
            )
        )
        if (count or 0) >= 6:
            raise ApiError("too_many_pins", "Pin up to 6 reports to the CRM Overview.", 422)
        db.add(BuilderReportPin(tenant_id=tenant_id, user_id=user_id, report_id=saved.id))
    elif not data.pinned and existing is not None:
        await db.delete(existing)
    await db.flush()
    return await _out(db, actor, saved)
