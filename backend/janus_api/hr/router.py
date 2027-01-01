from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Request, Response

from janus_api.audit.service import record, record_coalesced
from janus_api.core.db import session_factory
from janus_api.core.deps import CurrentActor, Db, request_ip, same_session
from janus_api.core.tenancy import set_context
from janus_api.hr import schemas, service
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
