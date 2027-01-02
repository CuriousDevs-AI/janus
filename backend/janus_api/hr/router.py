from datetime import date
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)

from janus_api.audit.service import record, record_coalesced
from janus_api.auth.service import Actor
from janus_api.core.db import session_factory
from janus_api.core.deps import CurrentActor, Db, request_ip, require, same_session
from janus_api.core.tenancy import set_context
from janus_api.hr import files, runs, schemas, service, statutory
from janus_api.team import service as team

router = APIRouter(prefix="/v1/hr", tags=["HR"])
# The HR screens change leave and claims with an entry in HR's own trail (kind "audit"), which the
# audit log tells as one line; the records' own saves would repeat it.
TOLD_BY_TRAIL = ("leave", "expense", "expense_evidence")
# A page left open on another company neither reads, uploads nor changes records here.
SAME_SESSION = [Depends(same_session)]
Key = Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")]


@router.get("/records", response_model=schemas.RecordsOut, dependencies=SAME_SESSION)
async def records(actor: CurrentActor, db: Db) -> schemas.RecordsOut:
    return await service.list_records(db, actor)


async def _sync_dept_channels(tenant_id: int, user_id: int) -> None:
    async with session_factory()() as db:
        await set_context(db, tenant_id=tenant_id, user_id=user_id)
        await team.sync_department_channels(db, tenant_id, user_id)


@router.put("/records/{kind}/{key}", response_model=schemas.RecordOut, dependencies=SAME_SESSION)
async def save(
    kind: schemas.Kind,
    key: Key,
    body: schemas.RecordIn,
    actor: CurrentActor,
    db: Db,
    background: BackgroundTasks,
    request: Request,
) -> schemas.RecordOut:
    result = await service.save(db, actor, kind, key, body)
    tenant_id = actor.session.tenant_id
    if kind == "audit":
        # A step (asked for, approved, rejected…) and whose record, never what is in it.
        subject = await service.trail_subject(db, tenant_id, str(body.data.get("recordId", "")))
        record(
            db,
            "hr.step_recorded",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=request_ip(request),
            details={"step": str(body.data.get("action", ""))[:40], "record": subject},
        )
    elif kind not in TOLD_BY_TRAIL:
        # Which record changed, never what is in it (salaries, bank details stay out of the trail).
        person = await service.whose(db, tenant_id, kind, key)
        await record_coalesced(
            db,
            "hr.record_saved",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=request_ip(request),
            details={"kind": kind, "key": key} | ({"person": person} if person else {}),
            same=("kind", "key"),
        )
    if kind == "config" and key == "org.departments":
        background.add_task(_sync_dept_channels, actor.session.tenant_id, actor.user.id)
    if kind == "employee":
        background.add_task(_sync_dept_channels, actor.session.tenant_id, actor.user.id)
    return result


@router.delete("/records/{kind}/{key}", status_code=204, dependencies=SAME_SESSION)
async def delete(
    kind: schemas.Kind, key: Key, actor: CurrentActor, db: Db, request: Request
) -> Response:
    person = await service.whose(db, actor.session.tenant_id, kind, key)
    await service.delete(db, actor, kind, key)
    record(
        db,
        "hr.record_deleted",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"kind": kind, "key": key} | ({"person": person} if person else {}),
    )
    return Response(status_code=204)


@router.post("/records/seed", response_model=schemas.RecordsOut, dependencies=SAME_SESSION)
async def seed(
    body: schemas.BatchIn, actor: CurrentActor, db: Db, request: Request
) -> schemas.RecordsOut:
    result = await service.seed(db, actor, body)
    record(
        db,
        "hr.records_uploaded",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"kinds": ",".join(sorted(body.records))},
    )
    return result


# ---- Payroll: the steps of a month, and each person's own payslips -------------------------

Manage = Annotated[Actor, Depends(require("hr:manage"))]
Month = Annotated[str, Path(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")]


@router.get("/payroll/{month}", response_model=schemas.PayrollMonthOut, dependencies=SAME_SESSION)
async def payroll_month(month: Month, actor: Manage, db: Db) -> schemas.PayrollMonthOut:
    return await runs.view(db, actor, runs.month_of(month))


@router.post(
    "/payroll/{month}/{action}",
    response_model=schemas.PayrollMonthOut,
    dependencies=SAME_SESSION,
)
async def payroll_step(
    month: Month,
    action: schemas.PayrollAction,
    body: schemas.PayrollStepIn,
    actor: Manage,
    db: Db,
    request: Request,
) -> schemas.PayrollMonthOut:
    result = await runs.step(db, actor, runs.month_of(month), action, body.reason)
    record(
        db,
        "hr.payroll_step",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"step": action, "month": month},
    )
    return result


FilingKey = Annotated[str, Path(pattern=r"^(pf|esi|tds|ptka|ptmh)_20[0-9]{2}-(0[1-9]|1[0-2])$")]


@router.get(
    "/statutory/filings", response_model=schemas.StatutoryFilingsOut, dependencies=SAME_SESSION
)
async def recent_filings(actor: Manage, db: Db) -> schemas.StatutoryFilingsOut:
    """The last year's payroll filings: what is due, late and done."""
    return await statutory.recent(db, actor)


@router.get(
    "/statutory/{month}", response_model=schemas.StatutoryMonthOut, dependencies=SAME_SESSION
)
async def statutory_month(month: Month, actor: Manage, db: Db) -> schemas.StatutoryMonthOut:
    """What the month's payroll owes: provident fund, ESI, professional tax and TDS."""
    return await statutory.view(db, actor, runs.month_of(month))


@router.put("/statutory/filings/{key}", status_code=204, dependencies=SAME_SESSION)
async def record_filing(
    key: FilingKey, body: schemas.StatutoryFiledIn, actor: Manage, db: Db, request: Request
) -> None:
    """Records that a payroll filing was made. One already on record is not written over."""
    from janus_api.portfolio import overview as portfolio

    await portfolio.record_payroll_filing(
        db,
        actor.session.tenant_id,
        actor.user.id,
        key,
        filed_on=body.filedOn,
        acknowledgement=(body.acknowledgement or "").strip() or None,
        paid=body.paid,
        ip=request_ip(request),
    )


@router.delete("/statutory/filings/{key}", status_code=204, dependencies=SAME_SESSION)
async def remove_filing(key: FilingKey, actor: Manage, db: Db, request: Request) -> None:
    from janus_api.portfolio import overview as portfolio

    await portfolio.remove_payroll_filing(
        db, actor.session.tenant_id, actor.user.id, key, ip=request_ip(request)
    )


@router.get("/payslips", response_model=list[schemas.PayslipOut], dependencies=SAME_SESSION)
async def payslips(actor: CurrentActor, db: Db) -> list[schemas.PayslipOut]:
    """The signed-in person's own payslips: one for each locked month they were paid in."""
    me = await service.my_key(db, actor)
    return await runs.payslips(db, actor.session.tenant_id, me) if me else []


@router.get("/settlement/{key}", response_model=schemas.SettlementOut, dependencies=SAME_SESSION)
async def settlement(
    key: Key, last_day: Annotated[date, Query()], actor: Manage, db: Db
) -> schemas.SettlementOut:
    return await runs.settlement(db, actor.session.tenant_id, key, last_day)


# ---- Files ---------------------------------------------------------------------------------


@router.post(
    "/files/{kind}/{key}",
    response_model=schemas.FileOut,
    status_code=201,
    dependencies=SAME_SESSION,
)
async def upload_file(
    kind: files.FileKind,
    key: Key,
    file: UploadFile,
    subject: Annotated[str, Form(min_length=1, max_length=80)],
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.FileOut:
    # Read one byte past the limit, so a larger file is refused without holding all of it.
    data = await file.read(files.MAX_BYTES + 1)
    row = await files.add(db, actor, kind, key, subject, file.filename or "file", data)
    record(
        db,
        "hr.file_added",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"kind": kind, "key": key},
    )
    return schemas.FileOut(key=row.file_key, name=row.name, mime=row.mime, size=row.size_bytes)


INLINE = ("image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf")


@router.get("/files/{file_key}", dependencies=SAME_SESSION)
async def open_file(
    file_key: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")], actor: CurrentActor, db: Db
) -> Response:
    row, data = await files.open_file(db, actor, file_key)
    inline = row.mime in INLINE
    return Response(
        content=data,
        media_type=row.mime if inline else "application/octet-stream",
        headers={
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; "
            f"filename*=UTF-8''{quote(row.name)}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "private, no-cache",
        },
    )


# ---- Equipment: what each person has, and what IT is to issue ------------------------------

IssuesEquipment = Annotated[Actor, Depends(require("it:manage"))]


@router.get("/my-assets", response_model=list[schemas.MyAssetOut], dependencies=SAME_SESSION)
async def my_assets(actor: CurrentActor, db: Db) -> list[schemas.MyAssetOut]:
    return await service.my_assets(db, actor)


@router.get("/asset-requests", response_model=list[schemas.AssetRequestOut])
async def asset_requests(actor: IssuesEquipment, db: Db) -> list[schemas.AssetRequestOut]:
    return await service.asset_requests(db, actor.session.tenant_id)


@router.post("/asset-requests/{key}", response_model=schemas.AssetRequestOut)
async def move_asset_request(
    key: Key, body: schemas.AssetRequestMove, actor: IssuesEquipment, db: Db, request: Request
) -> schemas.AssetRequestOut:
    result = await service.move_asset_request(db, actor, key, body.status)
    record(
        db,
        "hr.asset_request_moved",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"step": body.status, "key": key},
    )
    return result
