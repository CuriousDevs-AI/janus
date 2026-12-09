from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from janus_api.audit import events as trail
from janus_api.audit.events import Area, AuditPage, Filters
from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require, require_any
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm.field_security import hidden_for

router = APIRouter(prefix="/v1", tags=["Audit"])
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]
# People & Access → Access history is this log, filtered: whoever manages members reads its
# access areas (people and sign-ins); everything else stays with settings:manage.
AuditReader = Annotated[Actor, Depends(require_any("settings:manage", "members:manage"))]
ACCESS_AREAS = ("people", "sign-in")


def readable(actor: Actor, chosen: Filters) -> None:
    if "settings:manage" in actor.permissions:
        return
    if not actor.user.email_verified_at:
        raise ApiError("email_unverified", "Verify your email before this action.", 403)
    if chosen.area not in ACCESS_AREAS:
        raise ApiError(
            "forbidden",
            "Managing members shows the People & access and Sign-ins parts of the audit log only.",
            403,
        )


def filters(
    area: Area | None = None,
    person: Annotated[int | None, Query(ge=1, description="A user id")] = None,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
) -> Filters:
    if date_from and date_to and date_from > date_to:
        raise ApiError("invalid_dates", "The start date is after the end date.", 422)
    return Filters(area=area, user_id=person, date_from=date_from, date_to=date_to)


Filtered = Annotated[Filters, Depends(filters)]


@router.get("/audit/events", response_model=AuditPage)
async def audit_events(
    actor: AuditReader,
    db: Db,
    chosen: Filtered,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AuditPage:
    """Who changed what in this company, newest first, without page reads and token refreshes.
    Filter by area, person (user id) and dates (India days, inclusive); `next` starts the page
    after this one. Someone who manages members but not settings reads the people and sign-in
    areas only."""
    readable(actor, chosen)
    hidden = await hidden_for(db, actor.session.tenant_id, actor.user.id)
    return await trail.events(db, actor.session.tenant_id, chosen, before, limit, hidden)


class AuditExport(BaseModel):
    filename: str
    rows: int
    truncated: bool
    csv: str


@router.get("/audit/export", response_model=AuditExport)
async def audit_export(
    actor: AuditReader, db: Db, chosen: Filtered, request: Request
) -> AuditExport:
    """The same filtered trail as a CSV file (up to 50,000 events, newest first). Audited."""
    readable(actor, chosen)
    hidden = await hidden_for(db, actor.session.tenant_id, actor.user.id)
    body, rows, truncated = await trail.export_csv(db, actor.session.tenant_id, chosen, hidden)
    details: dict[str, str | int | bool] = {"rows": rows}
    if chosen.area:
        details["area"] = chosen.area
    if chosen.date_from:
        details["from"] = chosen.date_from.isoformat()
    if chosen.date_to:
        details["to"] = chosen.date_to.isoformat()
    record(
        db,
        "business.audit_exported",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details=details,
    )
    stamp = now().astimezone(trail.IST).strftime("%Y-%m-%d")
    return AuditExport(
        filename=f"janus-audit-log-{stamp}.csv", rows=rows, truncated=truncated, csv=body
    )


class AuditSettings(BaseModel):
    retentionYears: int
    canChange: bool


class AuditSettingsIn(BaseModel):
    retentionYears: int


class AuditSettingsOut(AuditSettings):
    removed: int = 0


@router.get("/audit/settings", response_model=AuditSettings)
async def audit_settings(actor: SettingsManager, db: Db) -> AuditSettings:
    """How long this company keeps its audit trail. Only the Owner changes it."""
    years = await trail.retention_years(db, actor.session.tenant_id)
    return AuditSettings(retentionYears=years, canChange=actor.role == "owner")


@router.put("/audit/settings", response_model=AuditSettingsOut)
async def set_audit_settings(
    data: AuditSettingsIn, actor: SettingsManager, db: Db, request: Request
) -> AuditSettingsOut:
    """Keep the trail for 1, 2 or 7 years. Events older than that are removed now and from then on,
    and cannot be brought back."""
    if actor.role != "owner":
        raise ApiError("forbidden", "Only the Owner decides how long the audit log is kept.", 403)
    if data.retentionYears not in trail.RETENTION_YEARS:
        raise ApiError("invalid_retention", "Keep the audit log for 1, 2 or 7 years.", 422)
    tenant_id = actor.session.tenant_id
    previous = await trail.retention_years(db, tenant_id)
    removed = await trail.set_retention_years(db, tenant_id, data.retentionYears)
    record(
        db,
        "business.audit_retention_set",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"years": data.retentionYears, "previous_years": previous, "removed": removed},
    )
    return AuditSettingsOut(retentionYears=data.retentionYears, canChange=True, removed=removed)
