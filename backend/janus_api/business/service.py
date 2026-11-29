from decimal import Decimal

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.business import schemas
from janus_api.business.engine import enqueue_event as enqueue_event
from janus_api.business.models import (
    BusinessSettings,
    BusinessWorkspace,
    WorkspaceMember,
)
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
    membership_id = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.user_id == user_id
        )
    )
    if membership_id:
        db.add(
            WorkspaceMember(
                tenant_id=tenant_id,
                workspace_id=item.id,
                membership_id=membership_id,
                access_level="owner",
                permissions=["read", "write", "manage"],
            )
        )


def workspace_out(item: BusinessWorkspace, access: str = "member") -> schemas.WorkspaceOut:
    return schemas.WorkspaceOut(
        id=str(item.id),
        type=item.workspace_type,
        name=item.name,
        description=item.description,
        status=item.status,
        accessLevel=access,
        createdAt=item.created_at,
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
    tenant = await db.get(Tenant, tenant_id, with_for_update=True)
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
    db: AsyncSession, tenant_id: int, membership_id: int
) -> list[schemas.WorkspaceOut]:
    rows = (
        await db.execute(
            select(BusinessWorkspace, WorkspaceMember.access_level)
            .outerjoin(
                WorkspaceMember,
                (WorkspaceMember.workspace_id == BusinessWorkspace.id)
                & (WorkspaceMember.membership_id == membership_id),
            )
            .where(BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.status == "active")
            .order_by(BusinessWorkspace.id)
        )
    ).all()
    return [workspace_out(row[0], row[1] or "member") for row in rows]


async def create_workspace(
    db: AsyncSession, tenant_id: int, user_id: int, data: schemas.WorkspaceCreate, ip: str
) -> schemas.WorkspaceOut:
    found = await db.scalar(
        select(BusinessWorkspace).where(
            BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.workspace_type == data.type
        )
    )
    if found is not None and found.status == "active":
        raise ApiError("workspace_exists", "This workspace already exists for the business.", 409)
    if found is not None:
        # Switched off before: switching it on again brings back everything it had.
        found.status = "active"
        await db.flush()
        record(
            db,
            "business.workspace_reactivated",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=ip,
            details={"workspace_id": found.id, "type": found.workspace_type},
        )
        return workspace_out(found, "owner")
    item = BusinessWorkspace(
        tenant_id=tenant_id,
        workspace_type=data.type,
        name=data.name or WORKSPACE_NAMES[data.type],
        description=data.description,
        created_by=user_id,
    )
    db.add(item)
    await db.flush()
    membership_id = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.user_id == user_id
        )
    )
    if membership_id:
        db.add(
            WorkspaceMember(
                tenant_id=tenant_id,
                workspace_id=item.id,
                membership_id=membership_id,
                access_level="owner",
                permissions=["read", "write", "manage"],
            )
        )
    record(
        db,
        "business.workspace_created",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"workspace_id": item.id, "type": data.type},
    )
    return workspace_out(item, "owner")


async def deactivate_workspace(
    db: AsyncSession, tenant_id: int, user_id: int, workspace_id: int, ip: str
) -> None:
    """Switches a workspace off: it leaves the menus and its people lose it, and every record it
    holds is kept, so switching it on again brings all of it back."""
    item = await db.scalar(
        select(BusinessWorkspace).where(
            BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.id == workspace_id
        )
    )
    if item is None or item.status != "active":
        raise ApiError("not_found", "Workspace not found.", 404)
    item.status = "inactive"
    await db.flush()
    record(
        db,
        "business.workspace_deactivated",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"workspace_id": item.id, "type": item.workspace_type},
    )


async def list_workspace_members(
    db: AsyncSession, tenant_id: int, workspace_id: int
) -> list[schemas.WorkspaceMemberOut]:
    rows = (
        await db.execute(
            select(WorkspaceMember, Membership, User)
            .join(Membership, Membership.id == WorkspaceMember.membership_id)
            .join(User, User.id == Membership.user_id)
            .where(
                WorkspaceMember.tenant_id == tenant_id,
                WorkspaceMember.workspace_id == workspace_id,
                Membership.status == "active",
            )
            .order_by(WorkspaceMember.id)
        )
    ).all()
    return [
        schemas.WorkspaceMemberOut(
            membershipId=str(member.id),
            userId=str(user.id),
            name=user.name,
            email=user.email,
            accessLevel=member.access_level,
            permissions=member.permissions or [],
        )
        for member, _, user in rows
    ]


async def accessible_workspace_ids(db: AsyncSession, tenant_id: int, user_id: int) -> list[int]:
    """Return active department workspaces this user is explicitly assigned to."""
    return list(
        (
            await db.scalars(
                select(WorkspaceMember.workspace_id)
                .join(Membership, Membership.id == WorkspaceMember.membership_id)
                .where(
                    WorkspaceMember.tenant_id == tenant_id,
                    Membership.tenant_id == tenant_id,
                    Membership.user_id == user_id,
                    Membership.status == "active",
                )
            )
        ).all()
    )


async def ensure_workspace_access(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    workspace_ref: str | int | None,
) -> int | None:
    """Resolve a UI workspace id/type and require an active assignment."""
    if workspace_ref is None or str(workspace_ref) in {"", "business"}:
        return None
    raw = str(workspace_ref)
    workspace = await db.scalar(
        select(BusinessWorkspace).where(
            BusinessWorkspace.tenant_id == tenant_id,
            BusinessWorkspace.status == "active",
            or_(
                BusinessWorkspace.workspace_type == raw.replace("-", "_"),
                BusinessWorkspace.id == int(raw) if raw.isdigit() else false(),
            ),
        )
    )
    if workspace is None:
        raise ApiError("not_found", "Workspace not found.", 404)
    assigned = await db.scalar(
        select(WorkspaceMember.id)
        .join(Membership, Membership.id == WorkspaceMember.membership_id)
        .where(
            WorkspaceMember.tenant_id == tenant_id,
            WorkspaceMember.workspace_id == workspace.id,
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    if assigned is None:
        raise ApiError("forbidden", "You do not have access to this workspace.", 403)
    return workspace.id


async def update_workspace_member(
    db: AsyncSession,
    tenant_id: int,
    workspace_id: int,
    membership_id: int,
    data: schemas.WorkspaceMemberUpdate,
    user_id: int,
    ip: str,
) -> schemas.WorkspaceMemberOut:
    row = (
        await db.execute(
            select(WorkspaceMember, Membership, User)
            .join(Membership, Membership.id == WorkspaceMember.membership_id)
            .join(User, User.id == Membership.user_id)
            .where(
                WorkspaceMember.tenant_id == tenant_id,
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.membership_id == membership_id,
            )
            .with_for_update()
        )
    ).first()
    if row is None:
        raise ApiError("not_found", "Workspace member not found.", 404)
    member, membership_record, user = row
    member.access_level = data.accessLevel
    member.permissions = data.permissions
    record(
        db,
        "business.workspace_member_updated",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"workspace_id": workspace_id, "membership_id": membership_id},
    )
    return schemas.WorkspaceMemberOut(
        membershipId=str(member.id),
        userId=str(user.id),
        name=user.name,
        email=user.email,
        accessLevel=member.access_level,
        permissions=member.permissions or [],
    )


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


# --- Business settings persistence ---


async def get_settings(
    db: AsyncSession, tenant_id: int, category: str
) -> schemas.BusinessSettingsOut:
    if category not in schemas.SETTINGS_CATEGORIES:
        raise ApiError("invalid_category", f"Unknown settings category: {category}", 400)
    row = await db.scalar(
        select(BusinessSettings).where(
            BusinessSettings.tenant_id == tenant_id,
            BusinessSettings.category == category,
        )
    )
    return schemas.BusinessSettingsOut(
        category=category,
        settings=row.settings if row else {},
        updatedAt=row.updated_at if row else None,
    )


async def get_all_settings(db: AsyncSession, tenant_id: int) -> list[schemas.BusinessSettingsOut]:
    rows = (
        await db.scalars(select(BusinessSettings).where(BusinessSettings.tenant_id == tenant_id))
    ).all()
    result = []
    for category in sorted(schemas.SETTINGS_CATEGORIES):
        row = next((r for r in rows if r.category == category), None)
        result.append(
            schemas.BusinessSettingsOut(
                category=category,
                settings=row.settings if row else {},
                updatedAt=row.updated_at if row else None,
            )
        )
    return result


async def update_settings(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    category: str,
    data: schemas.BusinessSettingsUpdate,
    ip: str,
) -> schemas.BusinessSettingsOut:
    if category not in schemas.SETTINGS_CATEGORIES:
        raise ApiError("invalid_category", f"Unknown settings category: {category}", 400)
    row = await db.scalar(
        select(BusinessSettings)
        .where(
            BusinessSettings.tenant_id == tenant_id,
            BusinessSettings.category == category,
        )
        .with_for_update()
    )
    if row is None:
        row = BusinessSettings(
            tenant_id=tenant_id,
            category=category,
            settings=data.settings,
            updated_by=user_id,
        )
        db.add(row)
    else:
        row.settings = data.settings
        row.updated_by = user_id
    await db.flush()
    # updated_at is set by the database on each save; read it back here, as an async session
    # cannot load an expired column later (a second save used to fail).
    await db.refresh(row, ["updated_at"])
    record(
        db,
        f"business.settings_{category}_updated",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"category": category},
    )
    return schemas.BusinessSettingsOut(
        category=category,
        settings=row.settings,
        updatedAt=row.updated_at,
    )
