"""CRM workspace CRUD: list, create, update, archive, member management."""

import re
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.crm_access import visible_crm_ids
from janus_api.crm.models import CrmMember, CrmWorkspace, Deal, Lead
from janus_api.org.models import Membership

DEFAULT_STAGES = [
    {"key": "new", "label": "New", "color": "bg-slate-500", "probability": 10},
    {"key": "qualified", "label": "Qualified", "color": "bg-cyan-500", "probability": 20},
    {"key": "demo", "label": "Demo", "color": "bg-indigo-500", "probability": 40},
    {"key": "proposal", "label": "Proposal", "color": "bg-amber-500", "probability": 60},
    {"key": "negotiation", "label": "Negotiation", "color": "bg-orange-500", "probability": 75},
    {"key": "approval", "label": "Approval", "color": "bg-purple-500", "probability": 90},
    {"key": "won", "label": "Won", "color": "bg-emerald-500", "probability": 100},
    {"key": "lost", "label": "Lost", "color": "bg-red-500", "probability": 0},
]


def check_stages(raw: list[dict[str, object]], win_stage: str) -> list[dict[str, object]]:
    """A pipeline the rest of CRM can rely on: unique slug keys, a label, a 0–100 probability,
    and both the win stage and "lost" present."""
    import re

    stages: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in raw:
        key = str(item.get("key", "")).strip()
        label = str(item.get("label", "")).strip()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", key) or not label or key in seen:
            raise ApiError("invalid_pipeline", "Each stage needs a unique key and a name.", 422)
        try:
            probability = int(str(item.get("probability", 0)))
        except ValueError as error:
            raise ApiError("invalid_pipeline", "Probability must be a number.", 422) from error
        if not 0 <= probability <= 100:
            raise ApiError("invalid_pipeline", "Probability must be between 0 and 100.", 422)
        seen.add(key)
        stages.append(
            {
                "key": key,
                "label": label,
                "color": str(item.get("color", "")),
                "probability": probability,
            }
        )
    if win_stage not in seen or "lost" not in seen:
        raise ApiError("invalid_pipeline", "The pipeline must keep its won and lost stages.", 422)
    return stages


async def stages_for(
    db: AsyncSession, tenant_id: int, crm_id: int | None
) -> list[dict[str, object]]:
    """The pipeline of this workspace, or of the default one; the one source of stage names,
    order and probability for deals, the board and the forecast."""
    query = select(CrmWorkspace.pipeline_stages).where(CrmWorkspace.tenant_id == tenant_id)
    query = (
        query.where(CrmWorkspace.id == crm_id)
        if crm_id is not None
        else query.where(CrmWorkspace.is_default.is_(True))
    )
    stages = await db.scalar(query)
    return list(stages) if stages else list(DEFAULT_STAGES)


async def check_deal_stage(
    db: AsyncSession, tenant_id: int, crm_id: int | None, stage: str
) -> None:
    keys = {str(s["key"]) for s in await stages_for(db, tenant_id, crm_id)}
    if stage not in keys:
        raise ApiError("invalid_stage", "That stage is not in this pipeline.", 422)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "crm"


async def crm_users(db: AsyncSession, tenant_id: int) -> int:
    """Active people with CRM access: who uses a CRM that has no members (crm_access rule)."""
    from janus_api.org.models import Role
    from janus_api.org.service import permissions_of

    rows = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        )
    ).all()
    return sum(
        1 for member, role in rows if {"*", "leads:read_own"} & set(permissions_of(member, role))
    )


def _users(o: schemas.CrmWorkspaceOut, members: int, everyone: int) -> None:
    """Members when the CRM has them; otherwise everyone with CRM access, and says so."""
    o.memberCount = members or everyone
    o.membersOpen = members == 0


def _out(ws: CrmWorkspace) -> schemas.CrmWorkspaceOut:
    return schemas.CrmWorkspaceOut(
        id=str(ws.id),
        name=ws.name,
        slug=ws.slug,
        description=ws.description,
        pipelineStages=ws.pipeline_stages,
        winStage=ws.win_stage,
        assignmentMode=ws.assignment_mode or "source_owner",
        assignmentMembers=[str(m) for m in (ws.assignment_members or [])],
        isDefault=ws.is_default,
        active=ws.active,
        createdAt=ws.created_at,
        updatedAt=ws.updated_at,
    )


def _member_out(
    m: CrmMember, name: str | None = None, person: int | None = None
) -> schemas.CrmMemberOut:
    return schemas.CrmMemberOut(
        id=str(m.id),
        crmId=str(m.crm_id),
        membershipId=str(m.membership_id),
        userId=str(person) if person is not None else None,
        memberName=name,
        role=m.role,
        createdAt=m.created_at,
    )


def _counted(owners: list[int] | None, pool: bool) -> list[Any]:
    """Whose leads a person's counts cover: everyone's (None), or their own or their team's,
    and the unassigned pool only for people who hand leads out."""
    if owners is None:
        return []
    mine = Lead.owner_id.in_(owners)
    return [or_(mine, Lead.owner_id.is_(None)) if pool else mine]


async def list_crms(
    db: AsyncSession,
    tenant_id: int,
    active_only: bool = True,
    *,
    owners: list[int] | None = None,
    pool: bool = True,
    crm_ids: list[int] | None = None,
) -> list[schemas.CrmWorkspaceOut]:
    """The workspaces this person may see, with their counts as this person sees them: a rep's
    own leads and deals, a manager's team's, an owner's everyone's."""
    counted = _counted(owners, pool)
    lead_count = (
        select(func.count(Lead.id))
        .where(Lead.tenant_id == tenant_id, Lead.crm_id == CrmWorkspace.id, *counted)
        .correlate(CrmWorkspace)
        .scalar_subquery()
    )
    deal_count = (
        select(func.count(Deal.id))
        .where(
            Deal.tenant_id == tenant_id,
            Deal.crm_id == CrmWorkspace.id,
            *(
                [Deal.lead_id.in_(select(Lead.id).where(Lead.tenant_id == tenant_id, *counted))]
                if counted
                else []
            ),
        )
        .correlate(CrmWorkspace)
        .scalar_subquery()
    )
    member_count = (
        select(func.count(CrmMember.id))
        .where(CrmMember.crm_id == CrmWorkspace.id)
        .correlate(CrmWorkspace)
        .scalar_subquery()
    )
    q = (
        select(
            CrmWorkspace,
            lead_count.label("lc"),
            deal_count.label("dc"),
            member_count.label("mc"),
            User.name.label("creator_name"),
        )
        .outerjoin(User, User.id == CrmWorkspace.created_by)
        .where(CrmWorkspace.tenant_id == tenant_id)
    )
    if active_only:
        q = q.where(CrmWorkspace.active.is_(True))
    if crm_ids is not None:
        q = q.where(CrmWorkspace.id.in_(crm_ids))
    q = q.order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.name)
    rows = (await db.execute(q)).all()
    everyone = await crm_users(db, tenant_id) if any(not row.mc for row in rows) else 0
    out = []
    for row in rows:
        o = _out(row.CrmWorkspace)
        o.leadCount = row.lc
        o.dealCount = row.dc
        _users(o, row.mc, everyone)
        o.createdByName = row.creator_name
        out.append(o)
    return out


async def list_crms_brief(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str]
) -> list[schemas.CrmBrief]:
    """The active CRM workspaces this person may use, for the CRM pickers."""
    crm_ids = await visible_crm_ids(db, tenant_id, user_id, permissions)
    q = (
        select(CrmWorkspace.id, CrmWorkspace.name, CrmWorkspace.slug, CrmWorkspace.is_default)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.active.is_(True))
        .order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.name)
    )
    if crm_ids is not None:
        q = q.where(CrmWorkspace.id.in_(crm_ids))
    rows = (await db.execute(q)).all()
    return [schemas.CrmBrief(id=str(r[0]), name=r[1], slug=r[2], isDefault=r[3]) for r in rows]


async def get_crm(
    db: AsyncSession,
    tenant_id: int,
    crm_id: int,
    *,
    owners: list[int] | None = None,
    pool: bool = True,
) -> schemas.CrmWorkspaceOut:
    counted = _counted(owners, pool)
    lead_count = (
        select(func.count(Lead.id))
        .where(Lead.tenant_id == tenant_id, Lead.crm_id == crm_id, *counted)
        .scalar_subquery()
    )
    deal_count = (
        select(func.count(Deal.id))
        .where(
            Deal.tenant_id == tenant_id,
            Deal.crm_id == crm_id,
            *(
                [Deal.lead_id.in_(select(Lead.id).where(Lead.tenant_id == tenant_id, *counted))]
                if counted
                else []
            ),
        )
        .scalar_subquery()
    )
    member_count = (
        select(func.count(CrmMember.id)).where(CrmMember.crm_id == crm_id).scalar_subquery()
    )
    row = (
        await db.execute(
            select(
                CrmWorkspace,
                User.name.label("creator_name"),
                lead_count.label("lc"),
                deal_count.label("dc"),
                member_count.label("mc"),
            )
            .outerjoin(User, User.id == CrmWorkspace.created_by)
            .where(
                CrmWorkspace.tenant_id == tenant_id,
                CrmWorkspace.id == crm_id,
            )
        )
    ).first()
    if row is None:
        raise ApiError("not_found", "CRM workspace not found.", 404)
    o = _out(row.CrmWorkspace)
    o.createdByName = row.creator_name
    o.leadCount = row.lc
    o.dealCount = row.dc
    _users(o, row.mc, await crm_users(db, tenant_id) if not row.mc else 0)
    return o


async def create_crm(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.CrmWorkspaceIn,
) -> schemas.CrmWorkspaceOut:
    await _refuse_taken_name(db, tenant_id, data.name, None)
    slug = _slugify(data.name)
    existing = await db.scalar(
        select(CrmWorkspace.id).where(
            CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.slug == slug
        )
    )
    if existing:
        count = await db.scalar(
            select(func.count(CrmWorkspace.id)).where(CrmWorkspace.tenant_id == tenant_id)
        )
        slug = f"{slug}-{count or 2}"

    stages = check_stages(data.pipelineStages or DEFAULT_STAGES, "won")
    ws = CrmWorkspace(
        tenant_id=tenant_id,
        name=data.name.strip(),
        slug=slug,
        description=(data.description or "").strip(),
        pipeline_stages=stages,
        is_default=False,
        created_by=user_id,
    )
    db.add(ws)
    await db.flush()
    record(
        db,
        "crm.workspace.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": ws.id, "name": ws.name},
    )
    return _out(ws)


async def _refuse_taken_name(db: AsyncSession, tenant_id: int, name: str, keep: int | None) -> None:
    """Two workspaces with one name cannot be told apart in the switcher or on a lead."""
    clash = await db.scalar(
        select(CrmWorkspace.id).where(
            CrmWorkspace.tenant_id == tenant_id,
            CrmWorkspace.active.is_(True),
            func.lower(CrmWorkspace.name) == " ".join(name.split()).lower(),
            *([CrmWorkspace.id != keep] if keep is not None else []),
        )
    )
    if clash is not None:
        raise ApiError(
            "name_taken", "Another CRM workspace already has that name. Choose another.", 409
        )


async def update_crm(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    crm_id: int,
    data: schemas.CrmWorkspaceUpdate,
) -> schemas.CrmWorkspaceOut:
    ws = await db.scalar(
        select(CrmWorkspace)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id)
        .with_for_update()
    )
    if ws is None:
        raise ApiError("not_found", "CRM workspace not found.", 404)
    if data.name is not None:
        await _refuse_taken_name(db, tenant_id, data.name, ws.id)
        ws.name = data.name.strip()
    if data.description is not None:
        ws.description = data.description.strip()
    if data.pipelineStages is not None or data.winStage is not None:
        stages = check_stages(
            data.pipelineStages if data.pipelineStages is not None else ws.pipeline_stages,
            data.winStage or ws.win_stage,
        )
        # A stage that still holds deals cannot disappear: those deals would fall off the board.
        removed = {s["key"] for s in ws.pipeline_stages} - {s["key"] for s in stages}
        if removed:
            in_use = await db.scalar(
                select(func.count(Deal.id)).where(
                    Deal.tenant_id == tenant_id, Deal.crm_id == ws.id, Deal.stage.in_(removed)
                )
            )
            if in_use:
                raise ApiError(
                    "stage_in_use",
                    f"{in_use} deal(s) are still in a stage you removed. Move them first.",
                    409,
                )
        ws.pipeline_stages = stages
        if data.winStage is not None:
            ws.win_stage = data.winStage
    if data.assignmentMembers is not None:
        from janus_api.org.service import active_member

        members = list(dict.fromkeys(int(m) for m in data.assignmentMembers))
        for member in members:
            if not await active_member(db, tenant_id, member):
                raise ApiError(
                    "not_in_company", "Everyone in the rotation must be in this company.", 422
                )
        ws.assignment_members = members
        ws.assignment_cursor = -1
    if data.assignmentMode is not None:
        if data.assignmentMode == "round_robin" and not (
            data.assignmentMembers if data.assignmentMembers is not None else ws.assignment_members
        ):
            raise ApiError(
                "empty_rotation", "Choose who takes turns before turning round-robin on.", 422
            )
        ws.assignment_mode = data.assignmentMode
    ws.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.workspace.updated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": ws.id, "fields": sorted(data.model_fields_set)},
    )
    return _out(ws)


async def archive_crm(
    db: AsyncSession, tenant_id: int, user_id: int, crm_id: int
) -> schemas.CrmWorkspaceOut:
    ws = await db.scalar(
        select(CrmWorkspace)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id)
        .with_for_update()
    )
    if ws is None:
        raise ApiError("not_found", "CRM workspace not found.", 404)
    if ws.is_default:
        raise ApiError("cannot_archive_default", "The default CRM cannot be archived.", 409)
    ws.active = False
    ws.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.workspace.archived",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": ws.id},
    )
    return _out(ws)


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


async def list_members(db: AsyncSession, tenant_id: int, crm_id: int) -> list[schemas.CrmMemberOut]:
    from janus_api.auth.models import User

    rows = (
        await db.execute(
            select(CrmMember, User.name, Membership.user_id)
            .join(
                Membership,
                (Membership.id == CrmMember.membership_id)
                & (Membership.tenant_id == CrmMember.tenant_id),
            )
            .join(User, User.id == Membership.user_id)
            .where(CrmMember.tenant_id == tenant_id, CrmMember.crm_id == crm_id)
            .order_by(User.name)
        )
    ).all()
    return [_member_out(m, name, person) for m, name, person in rows]


async def add_member(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    crm_id: int,
    data: schemas.CrmMemberIn,
) -> schemas.CrmMemberOut:
    ws = await db.scalar(
        select(CrmWorkspace.id).where(
            CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id
        )
    )
    if ws is None:
        raise ApiError("not_found", "CRM workspace not found.", 404)
    # Only an active person of this company can be added, however they were named.
    who = (
        Membership.user_id == int(data.userId)
        if data.userId
        else Membership.id == int(data.membershipId or 0)
    )
    membership_id = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.status == "active", who
        )
    )
    if membership_id is None:
        raise ApiError("not_in_company", "Choose an active person in this company.", 422)
    exists = await db.scalar(
        select(CrmMember.id).where(
            CrmMember.crm_id == crm_id, CrmMember.membership_id == membership_id
        )
    )
    if exists:
        raise ApiError("already_member", "Already a member of this CRM.", 409)
    m = CrmMember(
        tenant_id=tenant_id,
        crm_id=crm_id,
        membership_id=membership_id,
        role=data.role or "member",
    )
    db.add(m)
    await db.flush()
    record(
        db,
        "crm.member.added",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": crm_id, "membership_id": membership_id},
    )
    return _member_out(m)


async def remove_member(
    db: AsyncSession, tenant_id: int, user_id: int, crm_id: int, member_id: int
) -> None:
    m = await db.scalar(
        select(CrmMember).where(
            CrmMember.tenant_id == tenant_id,
            CrmMember.crm_id == crm_id,
            CrmMember.id == member_id,
        )
    )
    if m is None:
        raise ApiError("not_found", "CRM member not found.", 404)
    await db.delete(m)
    record(
        db,
        "crm.member.removed",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": crm_id, "member_id": member_id},
    )


async def update_member_role(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    crm_id: int,
    member_id: int,
    role: str,
) -> schemas.CrmMemberOut:
    if role not in ("member", "manager"):
        raise ApiError("invalid_role", "Role must be 'member' or 'manager'.", 422)
    m = await db.scalar(
        select(CrmMember).where(
            CrmMember.tenant_id == tenant_id,
            CrmMember.crm_id == crm_id,
            CrmMember.id == member_id,
        )
    )
    if m is None:
        raise ApiError("not_found", "CRM member not found.", 404)
    m.role = role
    await db.flush()
    record(
        db,
        "crm.member.role_changed",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"crm_id": crm_id, "member_id": member_id, "role": role},
    )
    return _member_out(m)


# ---------------------------------------------------------------------------
# Ensure default CRM for a new tenant
# ---------------------------------------------------------------------------


async def ensure_default_crm(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    existing = await db.scalar(
        select(CrmWorkspace.id).where(
            CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.is_default.is_(True)
        )
    )
    if existing:
        return existing
    ws = CrmWorkspace(
        tenant_id=tenant_id,
        name="Sales",
        slug="sales",
        description="Default sales CRM",
        pipeline_stages=DEFAULT_STAGES,
        is_default=True,
        active=True,
        created_by=user_id,
    )
    db.add(ws)
    await db.flush()
    return ws.id
