from decimal import Decimal

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.billing import service as billing
from janus_api.business import access, schemas
from janus_api.business.access import ensure_on as ensure_on
from janus_api.business.engine import end_runs_about as end_runs_about
from janus_api.business.engine import enqueue_event as enqueue_event
from janus_api.business.models import AutomationExecution, AutomationWorkflow, BusinessWorkspace
from janus_api.core.errors import ApiError
from janus_api.crm.models import Deal, Lead
from janus_api.org.models import Membership, Tenant

WORKSPACE_NAMES = {
    "crm_sales": "CRM & Sales",
    "hr_people": "HR & People",
    "finance_accounting": "Finance & Accounting",
    "projects_delivery": "Projects & Delivery",
    "customer_support": "Customer Support & Success",
    "operations_inventory": "Operations & Inventory",
    "it_infrastructure": "IT & Infrastructure",
}


def awaiting_approval(run_id: SQLColumnExpression[int | None]) -> ColumnElement[bool]:
    """True where the workflow run (by id) still waits for someone to approve it. A notice or bell
    line asking for that approval is settled for every approver once anyone decides the run
    (approves, turns it down or cancels it)."""
    return (
        select(AutomationExecution.id)
        .where(AutomationExecution.id == run_id, AutomationExecution.status == "pending_approval")
        .exists()
    )


async def ensure_crm_workspace(db: AsyncSession, tenant_id: int, user_id: int) -> None:
    exists = await db.scalar(
        select(BusinessWorkspace.id).where(
            BusinessWorkspace.tenant_id == tenant_id,
            BusinessWorkspace.workspace_type == "crm_sales",
        )
    )
    if exists:
        return
    item = BusinessWorkspace(
        tenant_id=tenant_id,
        workspace_type="crm_sales",
        name=WORKSPACE_NAMES["crm_sales"],
        description="Customer relationships, leads and sales pipeline.",
        created_by=user_id,
    )
    db.add(item)
    await db.flush()


def workspace_out(
    item: BusinessWorkspace, level: str = "member", reach: schemas.WorkspaceAccess | None = None
) -> schemas.WorkspaceOut:
    return schemas.WorkspaceOut(
        id=str(item.id),
        type=item.workspace_type,
        name=item.name,
        description=item.description,
        status=item.status,
        accessLevel=level,
        createdAt=item.created_at,
        access=reach,
    )


async def get_setup(db: AsyncSession, tenant_id: int) -> schemas.SetupOut:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Business not found.", 404)
    completed = list((tenant.business_hours or {}).get("setup_steps", []))
    steps = ["business_details", "workspaces", "members", "team_chat", "data_connections"]
    return schemas.SetupOut(
        businessName=tenant.name,
        industry=tenant.industry,
        companySize=tenant.company_size,
        timezone=tenant.timezone,
        businessHoursStart=(tenant.business_hours or {}).get("start"),
        businessHoursEnd=(tenant.business_hours or {}).get("end"),
        setupCompleted=all(s in completed for s in steps),
        completedSteps=completed,
        nextStep=next((step for step in steps if step not in completed), None),
    )


async def update_setup(
    db: AsyncSession, tenant_id: int, user_id: int, data: schemas.SetupUpdate, ip: str
) -> schemas.SetupOut:
    tenant = await db.get(Tenant, tenant_id, with_for_update={"key_share": True})
    if tenant is None:
        raise ApiError("not_found", "Business not found.", 404)
    from janus_api.org.company import guard_identity

    # One rule wherever the company is renamed: only its Owner changes who it is.
    await guard_identity(
        db,
        tenant,
        user_id,
        {
            key: value
            for key, value in (
                ("name", data.businessName),
                ("industry", data.industry),
                ("companySize", data.companySize),
            )
            if value is not None
        },
    )
    for key, value in (
        ("name", data.businessName),
        ("industry", data.industry),
        ("company_size", data.companySize),
        ("timezone", data.timezone),
        ("default_channel", data.defaultChannel),
    ):
        if value is not None:
            setattr(tenant, key, value)
    hours = dict(tenant.business_hours or {})
    if data.businessHoursStart is not None:
        hours["start"] = data.businessHoursStart
    if data.businessHoursEnd is not None:
        hours["end"] = data.businessHoursEnd
    if data.businessHoursStart is not None or data.businessHoursEnd is not None:
        tenant.business_hours = hours
    if data.completedSteps is not None:
        tenant.business_hours = {
            **(tenant.business_hours or {}),
            "setup_steps": data.completedSteps,
        }
    record(db, "business.setup_updated", tenant_id=tenant_id, user_id=user_id, ip=ip)
    from janus_api.portfolio.summary import invalidate_summary

    invalidate_summary(user_id)
    return await get_setup(db, tenant_id)


async def list_workspaces(
    db: AsyncSession, tenant_id: int, permissions: list[str], include_off: bool = False
) -> list[schemas.WorkspaceOut]:
    """The business's workspaces with, for each, how many people can open it and who leads it,
    read from one pass over the members (role permissions plus extra access): the one access
    model, so this never promises what the server does not do."""
    from janus_api.org.models import Role
    from janus_api.org.service import permissions_of

    query = select(BusinessWorkspace).where(BusinessWorkspace.tenant_id == tenant_id)
    if not include_off:
        query = query.where(BusinessWorkspace.status == "active")
    items = list((await db.scalars(query.order_by(BusinessWorkspace.id))).all())
    people = (
        await db.execute(
            select(Membership, Role, User.name)
            .join(Role, Role.id == Membership.role_id)
            .join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
            .order_by(User.name)
        )
    ).all()
    held = [(name, role.name, set(permissions_of(member, role))) for member, role, name in people]
    mine = set(permissions)
    out = []
    for item in items:
        kind = item.workspace_type
        opens = [entry for entry in held if access.may_open(kind, entry[2])]
        leaders = [
            name for name, role, perms in opens if role != "owner" and access.leads(kind, perms)
        ]
        out.append(
            workspace_out(
                item,
                "manager" if access.leads(kind, mine) else "member",
                schemas.WorkspaceAccess(
                    people=len(opens),
                    managers=leaders[:3],
                    managerCount=len(leaders),
                    canOpen=access.may_open(kind, mine),
                ),
            )
        )
    return out


async def create_workspace(
    db: AsyncSession, tenant_id: int, user_id: int, data: schemas.WorkspaceCreate, ip: str
) -> schemas.WorkspaceOut:
    # A workspace the plan does not include is not switched on (again); one already on stays on.
    await billing.check_entitled(db, tenant_id, data.type)
    found = await db.scalar(
        select(BusinessWorkspace).where(
            BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.workspace_type == data.type
        )
    )
    if found is not None and found.status == "active":
        raise ApiError("workspace_exists", "This workspace already exists for the business.", 409)
    if found is not None:
        # Switched off before: switching it on again brings back everything it had, and its
        # workflows start running again (the runner skips a switched-off workspace's runs).
        found.status = "active"
        if data.name:
            found.name = data.name
        await db.flush()
        record(
            db,
            "business.workspace_reactivated",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=ip,
            details={"workspace_id": found.id, "type": found.workspace_type},
        )
        return workspace_out(found, "manager")
    item = BusinessWorkspace(
        tenant_id=tenant_id,
        workspace_type=data.type,
        name=data.name or WORKSPACE_NAMES[data.type],
        description=data.description,
        created_by=user_id,
    )
    db.add(item)
    await db.flush()
    record(
        db,
        "business.workspace_created",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"workspace_id": item.id, "type": data.type},
    )
    return workspace_out(item, "manager")


async def deactivate_workspace(
    db: AsyncSession, tenant_id: int, user_id: int, workspace_id: int, ip: str
) -> None:
    """Switches a workspace off. Every record it holds is kept; while it is off the server refuses
    its pages and data for everyone (business/access.py) and its workflows do not run. Switching
    it on again brings all of it back."""
    item = await db.scalar(
        select(BusinessWorkspace)
        .where(BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.id == workspace_id)
        .with_for_update()
    )
    if item is None or item.status != "active":
        raise ApiError("not_found", "Workspace not found.", 404)
    item.status = "inactive"
    await db.flush()
    paused = int(
        await db.scalar(
            select(func.count(AutomationWorkflow.id)).where(
                AutomationWorkflow.tenant_id == tenant_id,
                AutomationWorkflow.workspace_id == item.id,
                AutomationWorkflow.status == "active",
            )
        )
        or 0
    )
    record(
        db,
        "business.workspace_deactivated",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"workspace_id": item.id, "type": item.workspace_type, "workflows_paused": paused},
    )


async def _resolve(db: AsyncSession, tenant_id: int, raw: str) -> BusinessWorkspace | None:
    workspace: BusinessWorkspace | None = await db.scalar(
        select(BusinessWorkspace).where(
            BusinessWorkspace.tenant_id == tenant_id,
            or_(
                BusinessWorkspace.workspace_type == raw.replace("-", "_"),
                BusinessWorkspace.id == int(raw) if raw.isdigit() else false(),
            ),
        )
    )
    return workspace


async def _permissions(db: AsyncSession, tenant_id: int, user_id: int) -> set[str]:
    from janus_api.org.service import membership, permissions_of

    member, role = await membership(db, user_id, tenant_id)
    return set(permissions_of(member, role))


async def accessible_workspace_ids(db: AsyncSession, tenant_id: int, user_id: int) -> list[int]:
    """The switched-on workspaces this person's permissions open."""
    held = await _permissions(db, tenant_id, user_id)
    rows = (
        await db.execute(
            select(BusinessWorkspace.id, BusinessWorkspace.workspace_type).where(
                BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.status == "active"
            )
        )
    ).all()
    return [int(row[0]) for row in rows if access.may_open(str(row[1]), held)]


async def ensure_workspace_access(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    workspace_ref: str | int | None,
) -> int | None:
    """Resolve a UI workspace id or type; it must be switched on and this person's permissions
    must open it (the same rule the menus and the workspace routes use)."""
    if workspace_ref is None or str(workspace_ref) in {"", "business"}:
        return None
    workspace = await _resolve(db, tenant_id, str(workspace_ref))
    if workspace is None:
        raise ApiError("not_found", "Workspace not found.", 404)
    if workspace.status != "active":
        access.refuse_off(workspace.workspace_type)
    if not access.may_open(workspace.workspace_type, await _permissions(db, tenant_id, user_id)):
        raise ApiError("forbidden", "You do not have access to this workspace.", 403)
    return workspace.id


async def report_summary(
    db: AsyncSession, tenant_id: int, workspace_id: int | None = None
) -> schemas.ReportSummary:
    if workspace_id is not None:
        workspace = await db.scalar(
            select(BusinessWorkspace).where(
                BusinessWorkspace.id == workspace_id,
                BusinessWorkspace.tenant_id == tenant_id,
                BusinessWorkspace.status == "active",
            )
        )
        if workspace is None or workspace.workspace_type != "crm_sales":
            return schemas.ReportSummary(
                leads=0,
                openDeals=0,
                wonDeals=0,
                pipelineValue="0",
                dataSources=[],
                unavailable=["workspace records are not connected"],
            )
    leads = int(
        await db.scalar(select(func.count(Lead.id)).where(Lead.tenant_id == tenant_id)) or 0
    )
    open_deals = int(
        await db.scalar(
            select(func.count(Deal.id)).where(
                Deal.tenant_id == tenant_id, Deal.stage.not_in(("won", "lost"))
            )
        )
        or 0
    )
    won = int(
        await db.scalar(
            select(func.count(Deal.id)).where(Deal.tenant_id == tenant_id, Deal.stage == "won")
        )
        or 0
    )
    pipeline = await db.scalar(
        select(func.coalesce(func.sum(Deal.amount), 0)).where(
            Deal.tenant_id == tenant_id, Deal.stage.not_in(("won", "lost"))
        )
    )
    return schemas.ReportSummary(
        leads=leads,
        openDeals=open_deals,
        wonDeals=won,
        pipelineValue=str(Decimal(pipeline or 0)),
        dataSources=["CRM leads", "CRM deals"],
        unavailable=["expenses", "cash flow", "department metrics"],
    )


async def structure(db: AsyncSession, tenant_id: int) -> schemas.StructureOut:
    """Departments from HR & People (its org.departments setting), each with its head and how many
    people it has. Counted in SQL over the employee records, never by sending them all."""
    from janus_api.hr.models import HrRecord

    hr_on = await db.scalar(
        select(BusinessWorkspace.id).where(
            BusinessWorkspace.tenant_id == tenant_id,
            BusinessWorkspace.workspace_type == "hr_people",
            BusinessWorkspace.status == "active",
        )
    )
    if hr_on is None:
        return schemas.StructureOut(hrOn=False, departments=[], unplaced=0)
    setting = await db.scalar(
        select(HrRecord.data).where(
            HrRecord.tenant_id == tenant_id,
            HrRecord.kind == "config",
            HrRecord.key == "org.departments",
        )
    )
    raw = (setting or {}).get("value")
    listed = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    active = [item for item in listed if item.get("active") is not False and item.get("name")]
    department = HrRecord.data["department"].astext
    counts: dict[str | None, int] = dict(
        (
            await db.execute(
                select(department, func.count(HrRecord.id))
                .where(
                    HrRecord.tenant_id == tenant_id,
                    HrRecord.kind == "employee",
                    func.coalesce(HrRecord.data["status"].astext, "") != "archived",
                )
                .group_by(department)
            )
        )
        .tuples()
        .all()
    )
    heads = [str(item.get("headId")) for item in active if item.get("headId")]
    names: dict[str, str | None] = (
        dict(
            (
                await db.execute(
                    select(HrRecord.data["id"].astext, HrRecord.data["name"].astext).where(
                        HrRecord.tenant_id == tenant_id,
                        HrRecord.kind == "employee",
                        HrRecord.data["id"].astext.in_(heads),
                    )
                )
            )
            .tuples()
            .all()
        )
        if heads
        else {}
    )
    known = {str(item["name"]) for item in active}
    return schemas.StructureOut(
        hrOn=True,
        departments=[
            schemas.Department(
                id=str(item.get("id") or item["name"]),
                name=str(item["name"]),
                head=names.get(str(item.get("headId"))),
                people=int(counts.get(str(item["name"]), 0)),
            )
            for item in active
        ],
        unplaced=sum(int(count) for name, count in counts.items() if name not in known),
    )


async def deal_value_hidden(db: AsyncSession, tenant_id: int, user_id: int) -> bool:
    """Whether deal value is hidden from this person by their role (field-level security), for
    other modules that report CRM money (the weekly Portfolio digest)."""
    from janus_api.business.report_figures import deal_value_hidden as hidden

    return await hidden(db, tenant_id, user_id)
