"""IT change requests, software requests and IT policies on the server. Each step needs it:manage,
as the IT screen checks, except reading a policy and acknowledging it, which everyone does.

The requester cannot approve their own change, a change is decided once, and only an approved change
can be carried out. A software request is approved twice, by two people, neither of them the
person who needs it. A policy is acknowledged only by the person who read it. Every step writes
an audit row in the same transaction as the change.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, cast, func, select, text
from sqlalchemy.dialects.postgresql import insert

from janus_api.audit import service as audit
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.it.models import (
    ITChange,
    ITPolicy,
    ITPolicyAcknowledgement,
    ITSoftwareRequest,
)
from janus_api.org.overview import active_role, company_today

router = APIRouter(prefix="/v1/it", tags=["IT"])
Manage = Annotated[Actor, Depends(require("it:manage"))]
Limit = Annotated[int, Query(ge=1, le=100)]
AfterId = Annotated[int, Query(ge=0, le=2**63 - 1)]


class ChangeCreate(BaseModel):
    title: str = Field(min_length=5, max_length=200)
    risk: Literal["low", "medium", "high"]


class ChangeDecision(BaseModel):
    approve: bool


class ChangeOut(BaseModel):
    id: str
    number: str
    title: str
    risk: str
    status: str
    requested_by: str
    decided_by: str | None
    raised_on: date


async def _names(db: Db, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.name).where(User.id.in_(ids)))
    return {row.id: row.name for row in rows.all()}


def _out(row: ITChange, names: dict[int, str]) -> ChangeOut:
    return ChangeOut(
        id=str(row.id),
        number=row.number,
        title=row.title,
        risk=row.risk,
        status=row.status,
        requested_by=names.get(row.requested_by, "Unknown"),
        decided_by=names.get(row.decided_by) if row.decided_by else None,
        raised_on=row.raised_on,
    )


async def _out_single(db: Db, row: ITChange) -> ChangeOut:
    """Resolve names for a single change (used after create/update)."""
    ids = {row.requested_by} | ({row.decided_by} if row.decided_by else set())
    names = await _names(db, ids)
    return _out(row, names)


async def _change(db: Db, tenant_id: int, change_id: int, *, lock: bool = False) -> ITChange:
    query = select(ITChange).where(ITChange.tenant_id == tenant_id, ITChange.id == change_id)
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise ApiError("not_found", "Change not found.", 404)
    return row


@router.get("/changes", response_model=list[ChangeOut])
async def list_changes(
    actor: Manage, db: Db, after_id: AfterId = 0, limit: Limit = 50
) -> list[ChangeOut]:
    query = (
        select(ITChange)
        .where(ITChange.tenant_id == actor.session.tenant_id)
        .order_by(ITChange.id.desc())
        .limit(limit)
    )
    if after_id:
        query = query.where(ITChange.id < after_id)
    rows = (await db.scalars(query)).all()
    # Batch-resolve all user ids in one query instead of per-row.
    all_ids: set[int] = set()
    for row in rows:
        all_ids.add(row.requested_by)
        if row.decided_by:
            all_ids.add(row.decided_by)
    names = await _names(db, all_ids)
    return [_out(row, names) for row in rows]


@router.post("/changes", response_model=ChangeOut, status_code=201)
async def request_change(data: ChangeCreate, actor: Manage, db: Db, request: Request) -> ChangeOut:
    tenant_id = actor.session.tenant_id
    # The number follows the count of changes in this company, as the screen always has.
    count = await db.scalar(
        select(func.count()).select_from(ITChange).where(ITChange.tenant_id == tenant_id)
    )
    row = ITChange(
        tenant_id=tenant_id,
        number=f"CHG-{1002 + (count or 0)}",
        title=data.title.strip(),
        risk=data.risk,
        status="pending",
        requested_by=actor.user.id,
        raised_on=await company_today(db, tenant_id),
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "it.change_requested",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"change": row.number, "risk": data.risk},
    )
    return await _out_single(db, row)


@router.post("/changes/{change_id}/decision", response_model=ChangeOut)
async def decide_change(
    change_id: int, data: ChangeDecision, actor: Manage, db: Db, request: Request
) -> ChangeOut:
    tenant_id = actor.session.tenant_id
    row = await _change(db, tenant_id, change_id, lock=True)
    if row.status != "pending":
        raise ApiError("decided", "Only a pending change can be decided.", 409)
    if row.requested_by == actor.user.id:
        raise ApiError("self_decision", "The person who asked for a change cannot decide it.", 403)
    row.status = "approved" if data.approve else "rejected"
    row.decided_by = actor.user.id
    await db.flush()
    audit.record(
        db,
        "it.change_decided",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"change": row.number, "status": row.status},
    )
    return await _out_single(db, row)


@router.post("/changes/{change_id}/complete", response_model=ChangeOut)
async def complete_change(change_id: int, actor: Manage, db: Db, request: Request) -> ChangeOut:
    tenant_id = actor.session.tenant_id
    row = await _change(db, tenant_id, change_id, lock=True)
    if row.status != "approved":
        raise ApiError("not_approved", "Only an approved change can be carried out.", 409)
    row.status = "done"
    await db.flush()
    audit.record(
        db,
        "it.change_completed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"change": row.number},
    )
    return await _out_single(db, row)


# ---- Software requests -------------------------------------------------------------------------


class SoftwareCreate(BaseModel):
    """`requester_id` is who needs it, someone in the company."""

    requester_id: str = Field(pattern=r"^\d{1,18}$")
    software: str = Field(min_length=2, max_length=200)
    reason: str = Field(min_length=5, max_length=500)


class SoftwareOut(BaseModel):
    id: str
    number: str
    requester_id: str | None
    requester: str
    raised_by: str | None
    software: str
    reason: str
    status: str
    raised_on: date
    manager: str | None
    it: str | None
    rejected_by: str | None
    # Why the reader cannot approve or reject it now, or None when they can.
    blocked: str | None


def _is(actor: Actor, user_id: int | None, name: str | None) -> bool:
    """Whether a step was this person's: by their account, or by name for rows from before."""
    if user_id is not None:
        return user_id == actor.user.id
    return bool(name) and (name or "").casefold() == actor.user.name.casefold()


def _blocked(row: ITSoftwareRequest, actor: Actor) -> str | None:
    if row.status not in ("pending", "manager_approved"):
        return "This request has already been decided."
    if _is(actor, row.requester_id, row.requester_name):
        return "The person who needs the software cannot decide the request."
    if row.status == "manager_approved" and _is(actor, row.manager_id, row.manager_name):
        return "You approved it for the manager; someone else approves it for IT."
    return None


def _software(row: ITSoftwareRequest, actor: Actor) -> SoftwareOut:
    return SoftwareOut(
        id=str(row.id),
        number=row.number,
        requester_id=str(row.requester_id) if row.requester_id else None,
        requester=row.requester_name or "Unknown",
        raised_by=row.raised_by_name,
        software=row.software,
        reason=row.reason,
        status=row.status,
        raised_on=row.raised_on,
        manager=row.manager_name,
        it=row.it_name,
        rejected_by=row.rejected_name,
        blocked=_blocked(row, actor),
    )


async def _request(db: Db, tenant_id: int, request_id: int) -> ITSoftwareRequest:
    row = await db.scalar(
        select(ITSoftwareRequest)
        .where(ITSoftwareRequest.tenant_id == tenant_id, ITSoftwareRequest.id == request_id)
        .with_for_update()
    )
    if row is None:
        raise ApiError("not_found", "Request not found.", 404)
    return row


@router.get("/software-requests", response_model=list[SoftwareOut])
async def list_software_requests(
    actor: Manage, db: Db, after_id: AfterId = 0, limit: Limit = 100
) -> list[SoftwareOut]:
    query = (
        select(ITSoftwareRequest)
        .where(ITSoftwareRequest.tenant_id == actor.session.tenant_id)
        .order_by(ITSoftwareRequest.id.desc())
        .limit(limit)
    )
    if after_id:
        query = query.where(ITSoftwareRequest.id < after_id)
    return [_software(row, actor) for row in (await db.scalars(query)).all()]


@router.post("/software-requests", response_model=SoftwareOut, status_code=201)
async def request_software(
    data: SoftwareCreate, actor: Manage, db: Db, request: Request
) -> SoftwareOut:
    tenant_id = actor.session.tenant_id
    who = int(data.requester_id)
    if await active_role(db, tenant_id, who) is None:
        raise ApiError("not_a_member", "Choose someone who works here.", 422)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"it-software-number:{tenant_id}"},
    )
    digits = func.nullif(func.regexp_replace(ITSoftwareRequest.number, r"\D", "", "g"), "")
    top = await db.scalar(
        select(func.max(cast(digits, BigInteger))).where(ITSoftwareRequest.tenant_id == tenant_id)
    )
    row = ITSoftwareRequest(
        tenant_id=tenant_id,
        number=f"SW-{max(int(top or 0), 1000) + 1}",
        requester_id=who,
        requester_name=(await _names(db, {who})).get(who, "Unknown"),
        raised_by_id=actor.user.id,
        raised_by_name=actor.user.name,
        software=data.software.strip(),
        reason=data.reason.strip(),
        status="pending",
        raised_on=await company_today(db, tenant_id),
    )
    db.add(row)
    await db.flush()
    _audit(db, actor, request, "it.software_requested", {"request": row.number})
    return _software(row, actor)


def _audit(db: Db, actor: Actor, request: Request, action: str, details: dict[str, str]) -> None:
    audit.record(
        db,
        action,
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details=dict(details),
    )


@router.post("/software-requests/{request_id}/decision", response_model=SoftwareOut)
async def decide_software(
    request_id: int, data: ChangeDecision, actor: Manage, db: Db, request: Request
) -> SoftwareOut:
    """The manager's approval, then IT's, by two people; either may reject it."""
    row = await _request(db, actor.session.tenant_id, request_id)
    blocked = _blocked(row, actor)
    if blocked is not None:
        decided = row.status not in ("pending", "manager_approved")
        raise ApiError("decided" if decided else "self_decision", blocked, 409 if decided else 403)
    if not data.approve:
        row.status = "rejected"
        row.rejected_id, row.rejected_name = actor.user.id, actor.user.name
    elif row.status == "pending":
        row.status = "manager_approved"
        row.manager_id, row.manager_name = actor.user.id, actor.user.name
    else:
        row.status = "it_approved"
        row.it_id, row.it_name = actor.user.id, actor.user.name
    await db.flush()
    _audit(db, actor, request, "it.software_decided", {"request": row.number, "status": row.status})
    return _software(row, actor)


@router.post("/software-requests/{request_id}/provision", response_model=SoftwareOut)
async def provision_software(
    request_id: int, actor: Manage, db: Db, request: Request
) -> SoftwareOut:
    row = await _request(db, actor.session.tenant_id, request_id)
    if row.status != "it_approved":
        raise ApiError("not_approved", "Only a request IT approved can be provisioned.", 409)
    row.status = "provisioned"
    await db.flush()
    _audit(db, actor, request, "it.software_provisioned", {"request": row.number})
    return _software(row, actor)


# ---- IT policies -------------------------------------------------------------------------------


class PolicyCreate(BaseModel):
    name: str = Field(min_length=3, max_length=200)
    version: str = Field(min_length=1, max_length=20)
    effective_on: date
    body: str = Field(min_length=10, max_length=20000)


class AcknowledgementOut(BaseModel):
    name: str
    # None: ticked before Janus kept who pressed it.
    at: datetime | None


class PolicyOut(BaseModel):
    id: str
    name: str
    version: str
    effective_on: date
    body: str
    # When the reader acknowledged it themselves.
    mine: datetime | None
    # Who did, for IT only.
    acknowledged: list[AcknowledgementOut]


async def _policies(db: Db, actor: Actor, policies: list[ITPolicy]) -> list[PolicyOut]:
    everyone = "it:manage" in actor.permissions
    query = select(ITPolicyAcknowledgement).where(
        ITPolicyAcknowledgement.tenant_id == actor.session.tenant_id,
        ITPolicyAcknowledgement.policy_id.in_([p.id for p in policies]),
    )
    if not everyone:
        query = query.where(ITPolicyAcknowledgement.user_id == actor.user.id)
    rows = (await db.scalars(query.order_by(ITPolicyAcknowledgement.id))).all()
    return [
        PolicyOut(
            id=str(p.id),
            name=p.name,
            version=p.version,
            effective_on=p.effective_on,
            body=p.body,
            mine=next(
                (
                    r.acknowledged_at
                    for r in rows
                    if r.policy_id == p.id and r.user_id == actor.user.id
                ),
                None,
            ),
            acknowledged=[
                AcknowledgementOut(name=r.name, at=r.acknowledged_at)
                for r in rows
                if everyone and r.policy_id == p.id
            ],
        )
        for p in policies
    ]


@router.get("/policies", response_model=list[PolicyOut])
async def list_policies(actor: CurrentActor, db: Db) -> list[PolicyOut]:
    """Every IT policy, for everyone in the company to read."""
    rows = await db.scalars(
        select(ITPolicy)
        .where(ITPolicy.tenant_id == actor.session.tenant_id)
        .order_by(ITPolicy.id)
        .limit(200)
    )
    return await _policies(db, actor, list(rows.all()))


@router.post("/policies", response_model=PolicyOut, status_code=201)
async def publish_policy(data: PolicyCreate, actor: Manage, db: Db, request: Request) -> PolicyOut:
    row = ITPolicy(
        tenant_id=actor.session.tenant_id,
        name=data.name.strip(),
        version=data.version.strip(),
        effective_on=data.effective_on,
        body=data.body.strip(),
        published_id=actor.user.id,
        published_name=actor.user.name,
    )
    db.add(row)
    await db.flush()
    _audit(db, actor, request, "it.policy_published", {"policy": f"{row.name} v{row.version}"})
    return (await _policies(db, actor, [row]))[0]


@router.post("/policies/{policy_id}/acknowledge", response_model=PolicyOut)
async def acknowledge_policy(
    policy_id: int, actor: CurrentActor, db: Db, request: Request
) -> PolicyOut:
    """Records that the person signed in read it: nobody can for someone else."""
    tenant_id = actor.session.tenant_id
    row = await db.scalar(
        select(ITPolicy).where(ITPolicy.tenant_id == tenant_id, ITPolicy.id == policy_id)
    )
    if row is None:
        raise ApiError("not_found", "Policy not found.", 404)
    added = await db.scalar(
        insert(ITPolicyAcknowledgement)
        .values(
            tenant_id=tenant_id,
            policy_id=row.id,
            user_id=actor.user.id,
            name=actor.user.name[:160],
            acknowledged_at=now(),
        )
        .on_conflict_do_nothing(constraint="uq_it_policy_acknowledgements_person")
        .returning(ITPolicyAcknowledgement.id)
    )
    if added is not None:
        _audit(
            db, actor, request, "it.policy_acknowledged", {"policy": f"{row.name} v{row.version}"}
        )
    return (await _policies(db, actor, [row]))[0]
