"""CRM workspace visibility: which CRMs an actor may see."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.errors import ApiError
from janus_api.crm.models import Activity, CrmMember, CrmWorkspace, Deal, Lead
from janus_api.org.models import Membership


async def visible_crm_ids(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str]
) -> list[int] | None:
    """CRM workspaces this person may use, or None for all (company-wide readers).

    The rule the workspace page states: a workspace with no members is open to everyone with CRM
    access; once it has members, only they may use it.
    """
    if "leads:read_all" in permissions:
        return None
    membership_id = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    restricted = select(CrmMember.crm_id).where(CrmMember.tenant_id == tenant_id)
    mine = select(CrmMember.crm_id).where(
        CrmMember.tenant_id == tenant_id, CrmMember.membership_id == membership_id
    )
    rows = (
        (
            await db.execute(
                select(CrmWorkspace.id).where(
                    CrmWorkspace.tenant_id == tenant_id,
                    or_(CrmWorkspace.id.not_in(restricted), CrmWorkspace.id.in_(mine)),
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def can_access_crm(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], crm_id: int
) -> bool:
    ids = await visible_crm_ids(db, tenant_id, user_id, permissions)
    if ids is None:
        return True
    return crm_id in ids


@dataclass(frozen=True)
class CrmScope:
    """What one person may see in CRM: whose records (owners) and which workspaces.

    Every CRM read uses these filters, so a rep sees the same slice on every screen and a
    workspace's members are the only ones who see its records. `None` means "no limit".
    """

    tenant_id: int
    user_id: int
    owners: list[int] | None
    crm_ids: list[int] | None
    # Records saved before workspaces existed have no crm_id; they belong to the default workspace.
    include_no_crm: bool

    def workspace(self, column: Any) -> list[Any]:
        if self.crm_ids is None:
            return []
        allowed = column.in_(self.crm_ids)
        return [or_(allowed, column.is_(None)) if self.include_no_crm else allowed]

    def leads(self) -> list[Any]:
        f: list[Any] = [Lead.tenant_id == self.tenant_id, *self.workspace(Lead.crm_id)]
        if self.owners is not None:
            # Unassigned leads are shared; anyone in the workspace may see and claim one.
            f.append(or_(Lead.owner_id.in_(self.owners), Lead.owner_id.is_(None)))
        return f

    def deals(self) -> list[Any]:
        """Deals whose lead this person may see (deal visibility follows the lead's owner)."""
        f: list[Any] = [Deal.tenant_id == self.tenant_id, *self.workspace(Deal.crm_id)]
        if self.owners is not None:
            f.append(
                Deal.lead_id.in_(
                    select(Lead.id).where(
                        Lead.tenant_id == self.tenant_id,
                        or_(Lead.owner_id.in_(self.owners), Lead.owner_id.is_(None)),
                    )
                )
            )
        return f

    def activities(self) -> list[Any]:
        f: list[Any] = [
            Activity.tenant_id == self.tenant_id,
            Activity.deleted_at.is_(None),
            *self.workspace(Activity.crm_id),
        ]
        if self.owners is not None:
            f.append(Activity.assigned_to.in_(self.owners))
        return f


async def crm_scope(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    crm_id: int | None = None,
) -> CrmScope:
    """The scope for this person, narrowed to one workspace when `crm_id` is given.

    Asking for a workspace the person may not see is "not found", never an empty answer that looks
    like real zeros.
    """
    from janus_api.crm.service import visible_owners

    owners = await visible_owners(db, tenant_id, user_id, permissions)
    crm_ids = await visible_crm_ids(db, tenant_id, user_id, permissions)
    default_id = await db.scalar(
        select(CrmWorkspace.id).where(
            CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.is_default.is_(True)
        )
    )
    if crm_id is not None:
        exists = await db.scalar(
            select(CrmWorkspace.id).where(
                CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id
            )
        )
        if exists is None or (crm_ids is not None and crm_id not in crm_ids):
            raise ApiError("not_found", "CRM workspace not found.", 404)
        crm_ids = [crm_id]
    include_no_crm = crm_ids is None or (default_id is not None and default_id in crm_ids)
    return CrmScope(tenant_id, user_id, owners, crm_ids, include_no_crm)


async def crm_for_new(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], crm_id: int | None
) -> int:
    """The workspace a lead or customer this person adds goes into: the one chosen, else the
    default when they may use it, else the only one they are in."""
    from janus_api.crm.crm_workspace import ensure_default_crm

    # Before the scope is read: a company without a default gets one here.
    default = await ensure_default_crm(db, tenant_id, user_id)
    # A CRM this person may not use is "not found", the same as on every CRM list.
    scope = await crm_scope(db, tenant_id, user_id, permissions, crm_id)
    if crm_id is not None:
        return crm_id
    if scope.crm_ids is None or default in scope.crm_ids:
        return default
    mine = (
        await db.scalars(
            select(CrmWorkspace.id).where(
                CrmWorkspace.tenant_id == tenant_id,
                CrmWorkspace.id.in_(scope.crm_ids),
                CrmWorkspace.active.is_(True),
            )
        )
    ).all()
    if not mine:
        raise ApiError(
            "no_crm_workspace",
            "You are not in any CRM workspace yet, so there is nowhere to add this. Ask your"
            " company's Owner or an admin to add you to one.",
            403,
        )
    if len(mine) > 1:
        raise ApiError("choose_crm", "Choose which CRM workspace this goes into.", 422)
    return mine[0]
