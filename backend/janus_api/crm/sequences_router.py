"""Sequences API (crm/sequences.py) and the public unsubscribe page's lookup."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.channels.unsubscribe import unsubscribe_info
from janus_api.core.deps import Db, require
from janus_api.crm import sequences
from janus_api.crm import sequences_schemas as s
from janus_api.crm.field_security import FieldSecureRoute

# Field access applies: previews and the call queue show no field hidden from the asker's role.
router = APIRouter(prefix="/v1", tags=["Sequences"], route_class=FieldSecureRoute)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]
Limit = Annotated[int, Query(ge=1, le=100)]
AfterId = Annotated[int, Query(ge=0, le=2**63 - 1)]
Day = Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")]


def who(actor: Actor) -> sequences.Who:
    return sequences.Who(actor.session.tenant_id, actor.user.id, list(actor.permissions))


@router.get("/sequences", response_model=list[s.SequenceListItem])
async def list_sequences(
    actor: Reader,
    db: Db,
    status: Annotated[str | None, Query(pattern=r"^(draft|active|paused|archived|all)$")] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> list[s.SequenceListItem]:
    return await sequences.list_sequences(db, who(actor), status, q)


@router.post("/sequences", response_model=s.SequenceOut, status_code=201)
async def create_sequence(data: s.SequenceIn, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.create(db, who(actor), data)


@router.get("/sequences/options", response_model=s.OptionsOut)
async def builder_options(actor: Reader, db: Db) -> s.OptionsOut:
    return await sequences.options(db, who(actor))


@router.get("/sequences/queue", response_model=list[s.QueueItem])
async def task_queue(actor: Reader, db: Db, everyone: bool = False) -> list[s.QueueItem]:
    return await sequences.queue(db, who(actor), everyone)


@router.get("/sequences/{sequence_id}", response_model=s.SequenceOut)
async def get_sequence(sequence_id: Identifier, actor: Reader, db: Db) -> s.SequenceOut:
    return await sequences.detail(db, who(actor), sequence_id)


@router.patch("/sequences/{sequence_id}", response_model=s.SequenceOut)
async def update_sequence(
    sequence_id: Identifier, data: s.SequencePatch, actor: Writer, db: Db
) -> s.SequenceOut:
    return await sequences.patch(db, who(actor), sequence_id, data)


@router.put("/sequences/{sequence_id}/steps", response_model=s.SequenceOut)
async def replace_steps(
    sequence_id: Identifier, data: s.StepsIn, actor: Writer, db: Db
) -> s.SequenceOut:
    return await sequences.put_steps(db, who(actor), sequence_id, data)


@router.post("/sequences/{sequence_id}/activate", response_model=s.SequenceOut)
async def activate(sequence_id: Identifier, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.activate(db, who(actor), sequence_id)


@router.post("/sequences/{sequence_id}/pause", response_model=s.SequenceOut)
async def pause(sequence_id: Identifier, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.pause(db, who(actor), sequence_id)


@router.post("/sequences/{sequence_id}/resume", response_model=s.SequenceOut)
async def resume(sequence_id: Identifier, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.resume(db, who(actor), sequence_id)


@router.post("/sequences/{sequence_id}/archive", response_model=s.SequenceOut)
async def archive(sequence_id: Identifier, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.archive(db, who(actor), sequence_id)


@router.post("/sequences/{sequence_id}/duplicate", response_model=s.SequenceOut, status_code=201)
async def duplicate(sequence_id: Identifier, actor: Writer, db: Db) -> s.SequenceOut:
    return await sequences.duplicate(db, who(actor), sequence_id)


@router.post("/sequences/{sequence_id}/preview", response_model=s.PreviewOut)
async def preview(
    sequence_id: Identifier, data: s.PreviewIn, actor: Reader, db: Db
) -> s.PreviewOut:
    return await sequences.preview(db, who(actor), sequence_id, data)


@router.get("/sequences/{sequence_id}/enrollments", response_model=s.EnrollmentPage)
async def list_enrollments(
    sequence_id: Identifier,
    actor: Reader,
    db: Db,
    status: Annotated[str | None, Query(max_length=20)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    after_id: AfterId = 0,
    limit: Limit = 50,
) -> s.EnrollmentPage:
    return await sequences.enrollments(db, who(actor), sequence_id, status, q, after_id, limit)


@router.post("/sequences/{sequence_id}/enrollments", response_model=s.EnrollOut)
async def enroll(sequence_id: Identifier, data: s.EnrollIn, actor: Writer, db: Db) -> s.EnrollOut:
    source = "bulk" if len(data.leadIds) > 1 else "manual"
    return await sequences.enroll(
        db, who(actor), sequence_id, [int(i) for i in data.leadIds], source
    )


@router.get("/sequences/{sequence_id}/report", response_model=s.ReportOut)
async def report(
    sequence_id: Identifier,
    actor: Reader,
    db: Db,
    from_date: Annotated[Day, Query(alias="from")] = None,
    to_date: Annotated[Day, Query(alias="to")] = None,
) -> s.ReportOut:
    return await sequences.report(db, who(actor), sequence_id, from_date, to_date)


@router.post("/sequence-enrollments/bulk", response_model=s.BulkOut)
async def change_enrollments(data: s.BulkAction, actor: Writer, db: Db) -> s.BulkOut:
    return await sequences.change_enrollments(db, who(actor), data)


@router.post("/sequence-tasks/{activity_id}/outcome")
async def task_outcome(
    activity_id: Identifier, data: s.OutcomeIn, actor: Writer, db: Db
) -> dict[str, str]:
    return await sequences.task_outcome(db, who(actor), activity_id, data)


@router.get("/leads/{lead_id}/sequences", response_model=list[s.EnrollmentOut])
async def lead_sequences(lead_id: Identifier, actor: Reader, db: Db) -> list[s.EnrollmentOut]:
    return await sequences.lead_sequences(db, who(actor), lead_id)


@router.get("/unsubscribe/{token}", response_model=s.UnsubscribeInfo)
async def unsubscribe_page(token: str, db: Db) -> s.UnsubscribeInfo:
    """Public: what the unsubscribe page shows (the company and a masked address)."""
    return s.UnsubscribeInfo.model_validate(await unsubscribe_info(db, token[:200]))
