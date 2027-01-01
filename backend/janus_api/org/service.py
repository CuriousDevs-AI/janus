from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import Select, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.billing import service as billing
from janus_api.core.email import send_token
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now, random_token
from janus_api.core.tenancy import set_context
from janus_api.org import schemas
from janus_api.org.access_log import access_words as access_words
from janus_api.org.models import Invitation, Membership, Role, Team, TeamMember, Tenant
from janus_api.org.overview import my_sandboxes
from janus_api.org.schemas import TenantOut, date_format, number_locale

PERMISSIONS = {
    "leads:read_own",
    "leads:read_team",
    "leads:read_all",
    "leads:write",
    "leads:assign",
    "members:manage",
    "roles:manage",
    "sources:manage",
    "ai:manage",
    "settings:manage",
    "billing:manage",
    "workspaces:manage",
    "reports:read",
    "agents:manage",
    "automations:manage",
    "approvals:manage",
    "stock:adjust",
    "projects:manage",
    "hr:self",
    "hr:read",
    "hr:team",
    "hr:approve",
    "hr:manage",
    "announcements:post",
    "goals:manage",
    "forecast:submit",
    "forecast:adjust",
    "forecast:read_all",
    "portfolio:read",
    "portfolio:finance",
    "portfolio:share",
    "templates:manage",
    "channels:manage",
    "messages:send_marketing",
    # CRM finish (migration 0137): build sequences, approve quote discounts, manage knowledge.
    "sequences:manage",
    "quotes:approve",
    "knowledge:manage",
    # IT & Infrastructure (migration 0173): its own permission, so IT access no longer means
    # changing every business setting.
    "it:manage",
}

# What every member holds whatever their role: their own HR (profile, leave, attendance, pay).
# It comes with the membership, so nobody has to grant it person by person.
MEMBER_PERMISSIONS = frozenset({"hr:self"})
# What can be given to one member on top of their role, so a department works in its own workspace
# without a broader role: Finance, stock, projects, IT, approvals and reports. Business settings are
# not among them: they come with a role (Admin, or a custom role) only.
GRANTABLE = frozenset(
    {
        "billing:manage",
        "stock:adjust",
        "projects:manage",
        "it:manage",
        "approvals:manage",
        "reports:read",
    }
)


# Reading leads beyond one's own (a team's, the company's) includes opening CRM & Sales.
LEAD_READS = frozenset({"leads:read_team", "leads:read_all"})


def with_implied(permissions: Iterable[str]) -> set[str]:
    """Permissions with what they bring: a wider lead read carries the CRM's own (read_own), and
    changing leads and deals needs a way to open them, so leads:write never stands alone."""
    held = set(permissions)
    if held & LEAD_READS:
        held.add("leads:read_own")
    if "leads:read_own" not in held:
        held.discard("leads:write")
    return held


def permissions_of(member: Membership, role: Role) -> list[str]:
    """A member's permissions: their role's, every member's own, and workspace access given."""
    extra = set(member.extra_permissions or []) & GRANTABLE
    return sorted(with_implied(set(role.permissions) | MEMBER_PERMISSIONS | extra))


SYSTEM_ROLES = {
    "owner": sorted(PERMISSIONS),
    # Reads this company's figures (migration 0083); sharing it stays the Owner's.
    "admin": sorted(PERMISSIONS - {"billing:manage", "portfolio:share"}),
    "manager": [
        "forecast:adjust",
        "forecast:read_all",
        "forecast:submit",
        "goals:manage",
        "leads:read_own",
        "leads:read_team",
        "leads:write",
        "leads:assign",
        "stock:adjust",
        "projects:manage",
        "hr:team",
        "hr:approve",
        "automations:manage",
        "sequences:manage",
        "quotes:approve",
        # Since migration 0124: sales managers write message templates and send marketing.
        "templates:manage",
        "messages:send_marketing",
    ],
    "agent": ["forecast:submit", "leads:read_own", "leads:write"],
    # Portfolio access an Owner shares across their companies (migration 0048).
    "group_finance": ["portfolio:finance", "portfolio:read", "reports:read"],
    "group_analyst": ["portfolio:read", "reports:read"],
    # The six Portfolio roles (migration 0062): the Owner, these four, and Group analyst as
    # Read-only. Each is held company by company, so its scope is the companies shared.
    "group_admin": [
        "members:manage",
        "portfolio:finance",
        "portfolio:read",
        "portfolio:share",
        "reports:read",
    ],
    "company_admin": sorted(PERMISSIONS - {"billing:manage", "portfolio:share"}),
    "finance_manager": [
        "approvals:manage",
        "billing:manage",
        "portfolio:finance",
        "portfolio:read",
        "reports:read",
    ],
    "operations_manager": [
        "approvals:manage",
        "portfolio:read",
        "projects:manage",
        "reports:read",
        "stock:adjust",
    ],
}


async def create_workspace(db: AsyncSession, user_id: int, name: str) -> int:
    result = await db.scalar(text("SELECT create_workspace(:name)"), {"name": name})
    tenant_id = int(result)
    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    # Every business starts with one real CRM workspace. Department workspaces
    # are explicitly created by the Owner during setup.
    from janus_api.business.service import ensure_crm_workspace

    await ensure_crm_workspace(db, tenant_id, user_id)
    from janus_api.crm import service as crm

    await crm.ensure_default_crm(db, tenant_id, user_id)
    return tenant_id


async def membership(db: AsyncSession, user_id: int, tenant_id: int) -> tuple[Membership, Role]:
    result = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.user_id == user_id,
                Membership.tenant_id == tenant_id,
                Membership.status == "active",
            )
        )
    ).first()
    if not result:
        raise ApiError("membership_inactive", "No active membership in this workspace.", 403)
    return result[0], result[1]


async def list_workspaces(
    db: AsyncSession, user_id: int, current_tenant: int | None
) -> list[TenantOut]:
    from janus_api.backup.service import is_restored_copy, is_sandbox

    memberships = list(
        (
            await db.scalars(
                select(Membership)
                .where(Membership.user_id == user_id)
                .order_by(Membership.tenant_id)
            )
        ).all()
    )
    output = []
    for member in memberships:
        await set_context(db, user_id=user_id, tenant_id=member.tenant_id)
        tenant = await db.get(Tenant, member.tenant_id)
        role = await db.get(Role, member.role_id)
        if tenant and role:
            output.append(
                TenantOut(
                    id=str(tenant.id),
                    name=tenant.name,
                    timezone=tenant.timezone,
                    role=role.name,
                    status=member.status,
                    dateFormat=date_format(tenant.date_format),
                    locale=number_locale(tenant.default_language),
                    currency=tenant.currency or "INR",
                    sandbox=await is_sandbox(db, tenant.id),
                    restored=await is_restored_copy(db, tenant.id),
                    portfolio="portfolio:read" in role.permissions,
                )
            )
    await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return output


async def first_workspace(db: AsyncSession, user_id: int) -> int:
    tenant_id = await db.scalar(
        select(Membership.tenant_id)
        .where(Membership.user_id == user_id, Membership.status == "active")
        .order_by(Membership.id)
        .limit(1)
    )
    if tenant_id is None:
        raise ApiError("membership_inactive", "No active workspace membership.", 403)
    return tenant_id


async def disable_memberships_for_deletion(db: AsyncSession, user_id: int) -> None:
    memberships = list(
        (
            await db.scalars(
                select(Membership)
                .where(Membership.user_id == user_id)
                .order_by(Membership.tenant_id)
            )
        ).all()
    )
    for member in memberships:
        await set_context(db, user_id=user_id, tenant_id=member.tenant_id)
        await db.scalar(
            select(Tenant).where(Tenant.id == member.tenant_id).with_for_update(key_share=True)
        )
        # A concurrent role change may have completed while waiting for the tenant lock.
        await db.refresh(member)
        role = await db.get(Role, member.role_id)
        if role and role.name == "owner" and member.status == "active":
            await ensure_other_owner(db, member.tenant_id, member.id)
        if member.status == "active":
            await tell_left_behind(db, member, None)
        member.status = "disabled"
        await db.flush()
    await set_context(db, user_id=user_id)


async def create_invitation(
    db: AsyncSession, tenant_id: int, user_id: int, email: str, role_name: str, ip: str
) -> dict[str, str]:
    created, token = await make_invitation(db, tenant_id, user_id, email, role_name, ip)
    await send_token(email.casefold(), "invite", token)
    return created


async def someone_else_holds(
    db: AsyncSession, tenant_id: int, user_id: int, permission: str
) -> bool:
    """Whether another active member holds this permission, so a second person can check a step."""
    rows = await db.execute(
        select(Membership, Role)
        .join(Role, Role.id == Membership.role_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.status == "active",
            Membership.user_id != user_id,
        )
    )
    return any(permission in permissions_of(member, role) for member, role in rows)


def holds_all(giver: Membership, giver_role: Role, wanted: Iterable[str]) -> bool:
    """Nobody hands out more than they hold: what they hold is their role's permissions and the
    access given to them on top (permissions_of), the same as their session; the Owner holds
    everything. One rule for invitations, role changes, custom roles and extra access."""
    return giver_role.name == "owner" or set(wanted) <= set(permissions_of(giver, giver_role))


def ensure_can_give(giver: Membership, giver_role: Role, role: Role) -> None:
    """A role with a permission the giver does not hold is the Owner's to give (an invitation, a
    role change, the role single sign-on newcomers get)."""
    if not holds_all(giver, giver_role, role.permissions):
        raise ApiError("forbidden", "That role can do more than yours. Ask an Owner.", 403)


async def make_invitation(
    db: AsyncSession, tenant_id: int, user_id: int, email: str, role_name: str, ip: str
) -> tuple[dict[str, str], str]:
    """Creates the invitation and returns it with its token, sending nothing: a Portfolio share
    sends one email for every company at once."""
    await lock_workspace(db, tenant_id, user_id, "members:manage")
    role = await resolve_role(db, tenant_id, role_name)
    caller, caller_role = await membership(db, user_id, tenant_id)
    if role_name == "owner" and caller_role.name != "owner":
        raise ApiError("forbidden", "Only an Owner can invite another Owner.", 403)
    ensure_can_give(caller, caller_role, role)
    await check_invitee(db, tenant_id, email.casefold())
    await billing.check_room(db, tenant_id)
    token = random_token()
    invite = Invitation(
        tenant_id=tenant_id,
        email=email.casefold(),
        role_id=role.id,
        inviter_id=user_id,
        token_hash=digest(token),
        expires_at=now() + timedelta(days=7),
    )
    db.add(invite)
    await db.flush()
    record(
        db,
        "invitation.created",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"invitation_id": invite.id},
    )
    return {"id": str(invite.id), "message": "Invitation sent."}, token


async def check_invitee(
    db: AsyncSession,
    tenant_id: int,
    address: str,
    *,
    exclude_id: int = 0,
) -> None:
    from janus_api.auth.service import user_id_for_email

    existing_user = await user_id_for_email(db, address)
    if existing_user and await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.user_id == existing_user
        )
    ):
        raise ApiError(
            "already_member",
            "This person is already a member; manage their existing membership.",
            409,
        )
    pending = await db.scalar(
        select(Invitation.id).where(
            Invitation.tenant_id == tenant_id,
            Invitation.id != exclude_id,
            Invitation.email == address,
            Invitation.used_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > now(),
        )
    )
    if pending:
        raise ApiError(
            "invitation_pending", "An invitation is already pending. Resend or revoke it.", 409
        )


async def find_invitation(db: AsyncSession, token: str, *, lock: bool = False) -> Invitation:
    token_hash = digest(token)
    tenant_id = await db.scalar(text("SELECT invitation_tenant(:hash)"), {"hash": token_hash})
    if tenant_id is None:
        # Accepted already, often together with the others of a Portfolio share: say so.
        if await db.scalar(text("SELECT invitation_used(:hash)"), {"hash": token_hash}):
            raise ApiError(
                "invitation_used",
                "This invitation was already accepted, so you are in. Sign in to open the company.",
                409,
            )
        raise ApiError("invalid_token", "Invalid or expired invitation.", 400)
    actor = await db.scalar(text("SELECT app_user()"))
    await set_context(db, tenant_id=int(tenant_id), user_id=actor)
    if lock:
        # Use the same tenant -> invitation lock order as resend/revoke.
        await db.scalar(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update(key_share=True)
        )
    statement = select(Invitation).where(
        Invitation.token_hash == token_hash,
        Invitation.used_at.is_(None),
        Invitation.revoked_at.is_(None),
        Invitation.expires_at > now(),
    )
    if lock:
        statement = statement.with_for_update()
    invite = await db.scalar(statement)
    if invite is None:
        raise ApiError("invalid_token", "Invalid or expired invitation.", 400)
    return invite


async def invitation_labels(db: AsyncSession, invite: Invitation) -> tuple[str, str]:
    tenant, role = await db.get(Tenant, invite.tenant_id), await db.get(Role, invite.role_id)
    if not tenant or not role:
        raise ApiError("invalid_token", "Invalid invitation.")
    return tenant.name, role.name


async def accept_siblings(
    db: AsyncSession, token: str, invite: Invitation, user_id: int
) -> list[int]:
    """Accepts the other open invitations sent with this one (same email, same person inviting, same
    role), company by company under each one's context. Returns the companies joined. One whose
    membership was disabled is left as it is."""
    tenants = (
        await db.scalars(
            text("SELECT * FROM sibling_invitation_tenants(:hash)"), {"hash": digest(token)}
        )
    ).all()
    joined: list[int] = []
    for tenant_id in tenants:
        await set_context(db, tenant_id=int(tenant_id), user_id=user_id)
        other = await db.scalar(
            select(Invitation)
            .where(
                Invitation.tenant_id == int(tenant_id),
                Invitation.email == invite.email,
                Invitation.inviter_id == invite.inviter_id,
                Invitation.role_id == invite.role_id,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now(),
            )
            .with_for_update()
        )
        if other is None:
            continue
        try:
            await accept_membership(db, other, user_id)
        except ApiError:
            continue
        record(db, "auth.invitation_accepted", user_id=user_id, tenant_id=int(tenant_id))
        joined.append(int(tenant_id))
    await set_context(db, tenant_id=invite.tenant_id, user_id=user_id)
    return joined


async def accept_membership(db: AsyncSession, invite: Invitation, user_id: int) -> None:
    await set_context(db, tenant_id=invite.tenant_id, user_id=user_id)
    await db.scalar(
        select(Tenant).where(Tenant.id == invite.tenant_id).with_for_update(key_share=True)
    )
    existing = await db.scalar(
        select(Membership).where(
            Membership.tenant_id == invite.tenant_id, Membership.user_id == user_id
        )
    )
    if existing and existing.status != "active":
        raise ApiError(
            "membership_inactive", "A workspace administrator must reactivate membership.", 403
        )
    if not existing:
        db.add(Membership(tenant_id=invite.tenant_id, user_id=user_id, role_id=invite.role_id))
    invite.used_at = now()
    await db.flush()


async def update_membership(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    member_id: int,
    data: schemas.MembershipUpdate,
    ip: str,
) -> schemas.MemberOut:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    member = await db.scalar(
        select(Membership).where(Membership.id == member_id, Membership.tenant_id == tenant_id)
    )
    if member is None:
        raise ApiError("not_found", "Member not found.", 404)
    actor, actor_role = await membership(db, actor_id, tenant_id)
    role = await db.get(Role, member.role_id)
    assert role is not None
    next_role = await resolve_role(db, tenant_id, data.role) if data.role is not None else role
    if data.role is not None and "roles:manage" not in actor_role.permissions:
        raise ApiError("forbidden", "You do not have permission to change roles.", 403)
    if next_role.id != role.id:
        ensure_can_give(actor, actor_role, next_role)
    if "owner" in (role.name, next_role.name) and actor_role.name != "owner":
        raise ApiError("forbidden", "Only an Owner can change ownership or another Owner.", 403)
    next_status = data.status or member.status
    if (
        role.name == "owner"
        and member.status == "active"
        and (next_role.name != "owner" or next_status != "active")
    ):
        await ensure_other_owner(db, tenant_id, member.id)
    if next_status == "active":
        from janus_api.auth.service import account_is_active

        if not await account_is_active(db, member.user_id):
            raise ApiError("account_deleted", "A deleted account cannot be reactivated.", 409)
    switched_off = next_status == "disabled" and member.status == "active"
    if switched_off:
        member.suspended_at = now()
        member.suspended_by = actor_id
    elif next_status == "active" and member.status == "disabled":
        member.suspended_at = None
        member.suspended_by = None
    member.role_id, member.status = next_role.id, next_status
    if "manager_id" in data.model_fields_set:
        member.manager_id = data.manager_id
    handed: dict[str, int] | None = None
    if data.handover_to is not None:
        if next_status != "disabled":
            raise ApiError(
                "still_active", "Someone who can sign in keeps their work. Switch them off.", 422
            )
        handed = await _hand_over(db, tenant_id, actor_id, member, data.handover_to)
    elif switched_off:
        await tell_left_behind(db, member, actor_id)
    record(
        db,
        "membership.updated",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={
            "membership_id": member.id,
            "status": next_status,
            "role": next_role.name,
            **({"manager_id": data.manager_id} if "manager_id" in data.model_fields_set else {}),
            **({"handover_to": data.handover_to, **handed} if handed is not None else {}),
        },
    )
    return (await member_outputs(db, [(member, next_role)]))[0]


async def member_work(db: AsyncSession, tenant_id: int, member_id: int) -> dict[str, int]:
    """What a member still has open: asked about before they are switched off."""
    from janus_api.crm import overview as crm

    user_id = await db.scalar(
        select(Membership.user_id).where(
            Membership.id == member_id, Membership.tenant_id == tenant_id
        )
    )
    if user_id is None:
        raise ApiError("not_found", "Member not found.", 404)
    return await crm.open_work(db, tenant_id, user_id)


async def _hand_over(
    db: AsyncSession, tenant_id: int, actor_id: int, leaver: Membership, taker_id: int
) -> dict[str, int]:
    """What a switched-off member still had open goes to another member who can work on it."""
    from janus_api.crm import overview as crm

    row = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.id == taker_id,
                Membership.tenant_id == tenant_id,
                Membership.status == "active",
                Membership.id != leaver.id,
            )
        )
    ).first()
    if row is None:
        raise ApiError("invalid_owner", "Choose someone else who can sign in to take over.", 422)
    if "leads:read_own" not in permissions_of(row[0], row[1]):
        raise ApiError(
            "invalid_owner", "That person's role does not open CRM & Sales. Choose another.", 422
        )
    return await crm.hand_over(db, tenant_id, actor_id, leaver.user_id, row[0].user_id)


async def tell_left_behind(db: AsyncSession, member: Membership, actor_id: int | None) -> None:
    """Their access ended and nobody took over: their manager is told, or the Owners when they
    have none who can sign in."""
    from janus_api.crm import overview as crm

    told = (
        await db.scalars(
            select(Membership.user_id).where(
                Membership.id == member.manager_id,
                Membership.tenant_id == member.tenant_id,
                Membership.status == "active",
            )
        )
    ).all() or (
        await db.scalars(
            select(Membership.user_id)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.tenant_id == member.tenant_id,
                Membership.status == "active",
                Membership.id != member.id,
                Role.name == "owner",
            )
        )
    ).all()
    await crm.left_behind(db, member.tenant_id, member.user_id, list(told), actor_id)


async def lock_workspace(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    permission: str,
) -> Tenant:
    """One change to the company's people, roles or settings at a time. Everywhere this row is
    locked it is FOR NO KEY UPDATE (key_share): a full lock also stops anyone adding a row that
    points at the company, so the same person signing in at that moment deadlocked with it."""
    tenant = await db.scalar(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update(key_share=True)
    )
    if tenant is None:
        raise ApiError("not_found", "Workspace not found.", 404)
    # Permissions may have changed while waiting for a concurrent workspace mutation.
    _, role = await membership(db, actor_id, tenant_id)
    if permission not in role.permissions:
        raise ApiError("forbidden", "You do not have permission for this action.", 403)
    return tenant


async def system_role(db: AsyncSession, name: str) -> Role:
    role = await db.scalar(select(Role).where(Role.name == name, Role.tenant_id.is_(None)))
    if role is None:
        raise ApiError("invalid_role", "Unknown system role.", 422)
    return role


async def ensure_other_owner(db: AsyncSession, tenant_id: int, member_id: int) -> None:
    count = await db.scalar(
        select(func.count())
        .select_from(Membership)
        .join(Role)
        .where(
            Membership.tenant_id == tenant_id,
            Role.name == "owner",
            Membership.status == "active",
            Membership.id != member_id,
        )
    )
    if not count:
        raise ApiError("last_owner", "A workspace must retain an active Owner.", 409)


def workspace_out(tenant: Tenant) -> schemas.WorkspaceOut:
    return schemas.WorkspaceOut(
        id=str(tenant.id),
        name=tenant.name,
        industry=tenant.industry,
        companySize=tenant.company_size,
        timezone=tenant.timezone,
        businessHours=schemas.business_hours_of(tenant.business_hours),
        defaultChannel=tenant.default_channel,
    )


async def get_workspace(db: AsyncSession, tenant_id: int) -> schemas.WorkspaceOut:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Workspace not found.", 404)
    return workspace_out(tenant)


async def update_workspace(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    data: schemas.WorkspaceUpdate,
    ip: str,
) -> schemas.WorkspaceOut:
    tenant = await lock_workspace(db, tenant_id, actor_id, "settings:manage")
    from janus_api.org.company import guard_identity

    # One rule wherever the company is renamed: only its Owner changes who it is.
    await guard_identity(db, tenant, actor_id, data.model_dump(exclude_unset=True))
    fields = {
        "companySize": "company_size",
        "businessHours": "business_hours",
        "defaultChannel": "default_channel",
    }
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(tenant, fields.get(key, key), value)
    record(
        db,
        "workspace.updated",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"fields": ",".join(sorted(data.model_fields_set))},
    )
    return workspace_out(tenant)


async def member_outputs(
    db: AsyncSession,
    rows: list[tuple[Membership, Role]],
) -> list[schemas.MemberOut]:
    from janus_api.auth.service import user_directory

    profiles = await user_directory(db, [member.user_id for member, _ in rows])
    users = [member.user_id for member, _ in rows]
    active = await last_active(db, rows[0][0].tenant_id, users) if rows else {}
    return [
        schemas.MemberOut(
            id=str(member.id),
            user_id=str(member.user_id),
            name=profiles[member.user_id].name,
            email=profiles[member.user_id].email,
            avatar_url=profiles[member.user_id].avatar_url,
            role=role.name,
            status=member.status,
            extra_permissions=sorted(member.extra_permissions or []),
            manager_id=str(member.manager_id) if member.manager_id else None,
            last_active_at=active.get(member.user_id),
            suspended_at=member.suspended_at,
            suspended_by=str(member.suspended_by) if member.suspended_by else None,
        )
        for member, role in rows
    ]


# A sign-in, a session refresh (every few minutes while Janus is open) or moving into the company.
ACTIVE_ACTIONS = ("auth.login", "auth.refresh", "auth.tenant_switched", "auth.invitation_accepted")


async def last_active(db: AsyncSession, tenant_id: int, user_ids: list[int]) -> dict[int, datetime]:
    """When each person last used Janus in this company, from the audit log."""
    from janus_api.audit.models import AuditLog

    rows = await db.execute(
        select(AuditLog.user_id, func.max(AuditLog.created_at))
        .where(
            AuditLog.tenant_id == tenant_id,
            AuditLog.user_id.in_(user_ids),
            AuditLog.action.in_(ACTIVE_ACTIONS),
        )
        .group_by(AuditLog.user_id)
    )
    return {user_id: at for user_id, at in rows if user_id is not None}


async def list_members(
    db: AsyncSession,
    tenant_id: int,
    after_id: int,
    limit: int,
) -> list[schemas.MemberOut]:
    rows = (
        await db.execute(
            select(Membership, Role)
            .join(Role)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.id > after_id,
            )
            .order_by(Membership.id)
            .limit(limit)
        )
    ).all()
    return await member_outputs(db, [(member, role) for member, role in rows])


# Only an Owner shares the company on the Portfolio, so a custom role never carries it: the Owner
# role stays the one way to every power, and the last Owner can never be removed (see
# ensure_other_owner).
OWNER_ONLY = frozenset({"portfolio:share"})
# messages:send_marketing is checked nowhere: sequences are sent by whoever works the lead
# (leads:write) and built with sequences:manage. Roles saved with it keep it harmlessly, but it is
# not offered, so nobody believes that leaving it out stops someone from sending.
UNUSED = frozenset({"messages:send_marketing"})
# What a custom role may hold: every permission Janus knows, less the Owner's own, what every
# member holds anyway and what does nothing.
ROLE_PERMISSIONS = frozenset(PERMISSIONS - OWNER_ONLY - MEMBER_PERMISSIONS - UNUSED)
# Names a custom role may not take, so it is never mistaken for a built-in one (the code checks
# "owner" by name).
RESERVED_ROLE_NAMES = frozenset(
    {*SYSTEM_ROLES, "read-only", "read only"} | {name.replace("_", " ") for name in SYSTEM_ROLES}
)


async def resolve_role(db: AsyncSession, tenant_id: int, name: str) -> Role:
    """A built-in role by its name, or one of this company's own roles by its name."""
    role = await db.scalar(select(Role).where(Role.name == name, Role.tenant_id.is_(None)))
    if role is None:
        role = await db.scalar(select(Role).where(Role.name == name, Role.tenant_id == tenant_id))
    if role is None:
        raise ApiError("invalid_role", "That role does not exist in this company.", 422)
    return role


async def _role_counts(db: AsyncSession, tenant_id: int) -> dict[int, int]:
    rows = await db.execute(
        select(Membership.role_id, func.count())
        .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        .group_by(Membership.role_id)
    )
    return {role_id: int(total) for role_id, total in rows}


def role_out(role: Role, members: int) -> schemas.RoleOut:
    return schemas.RoleOut(
        id=str(role.id),
        name=role.name,
        permissions=sorted(set(role.permissions) | MEMBER_PERMISSIONS),
        builtIn=role.tenant_id is None,
        members=members,
    )


async def list_roles(db: AsyncSession, tenant_id: int) -> list[schemas.RoleOut]:
    """The built-in roles, then this company's own, each with how many active people hold it."""
    roles = (
        await db.scalars(
            select(Role)
            .where((Role.tenant_id.is_(None)) | (Role.tenant_id == tenant_id))
            .order_by(Role.tenant_id.is_not(None), Role.id)
        )
    ).all()
    counts = await _role_counts(db, tenant_id)
    return [role_out(role, counts.get(role.id, 0)) for role in roles]


async def _check_role_permissions(
    db: AsyncSession, tenant_id: int, actor_id: int, wanted: Iterable[str]
) -> list[str]:
    chosen = set(wanted) - MEMBER_PERMISSIONS
    unknown = chosen - PERMISSIONS
    if unknown:
        raise ApiError(
            "invalid_permissions", f"Unknown permissions: {', '.join(sorted(unknown))}.", 422
        )
    if chosen & OWNER_ONLY:
        raise ApiError(
            "invalid_permissions",
            "Sharing the company on the Portfolio stays with the Owner; a custom role cannot "
            "include it.",
            422,
        )
    if "leads:write" in chosen and not chosen & {"leads:read_own", *LEAD_READS}:
        raise ApiError(
            "invalid_permissions",
            "Changing leads, deals and customers needs a way to open them: also tick “Open CRM & "
            "Sales and work their own leads and deals” or “See every lead and deal”.",
            422,
        )
    chosen = with_implied(chosen)
    await _check_holds(db, tenant_id, actor_id, chosen)
    return sorted(chosen)


async def _check_holds(db: AsyncSession, tenant_id: int, actor_id: int, chosen: set[str]) -> None:
    caller, caller_role = await membership(db, actor_id, tenant_id)
    if not holds_all(caller, caller_role, chosen):
        raise ApiError(
            "forbidden", "A role cannot do more than you can. Ask an Owner to set it up.", 403
        )


async def _check_role_name(db: AsyncSession, tenant_id: int, name: str, exclude_id: int = 0) -> str:
    name = " ".join(name.split())
    if name.casefold() in RESERVED_ROLE_NAMES:
        raise ApiError("role_name_taken", "A built-in role has that name. Choose another.", 409)
    taken = await db.scalar(
        select(Role.id).where(
            Role.tenant_id == tenant_id,
            func.lower(Role.name) == name.casefold(),
            Role.id != exclude_id,
        )
    )
    if taken:
        raise ApiError("role_name_taken", "This company already has a role with that name.", 409)
    return name


async def _own_role(db: AsyncSession, tenant_id: int, role_id: int) -> Role:
    role = await db.scalar(
        select(Role).where(
            Role.id == role_id, (Role.tenant_id.is_(None)) | (Role.tenant_id == tenant_id)
        )
    )
    if role is None:
        raise ApiError("not_found", "Role not found.", 404)
    if role.tenant_id is None:
        raise ApiError(
            "built_in_role", "Built-in roles cannot be changed. Copy it to a new role.", 403
        )
    return role


async def create_role(
    db: AsyncSession, tenant_id: int, actor_id: int, data: schemas.RoleCreate, ip: str
) -> schemas.RoleOut:
    await lock_workspace(db, tenant_id, actor_id, "roles:manage")
    name = await _check_role_name(db, tenant_id, data.name)
    permissions = await _check_role_permissions(db, tenant_id, actor_id, data.permissions)
    role = Role(tenant_id=tenant_id, name=name, permissions=permissions)
    db.add(role)
    await db.flush()
    record(
        db,
        "role.created",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"role_id": role.id, "name": name, "permissions": ",".join(permissions)},
    )
    return role_out(role, 0)


async def update_role(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    role_id: int,
    data: schemas.RoleUpdate,
    ip: str,
) -> schemas.RoleOut:
    await lock_workspace(db, tenant_id, actor_id, "roles:manage")
    role = await _own_role(db, tenant_id, role_id)
    # Nobody changes a role that already does more than they can.
    await _check_holds(db, tenant_id, actor_id, set(role.permissions))
    if data.name is not None:
        role.name = await _check_role_name(db, tenant_id, data.name, exclude_id=role.id)
    if data.permissions is not None:
        role.permissions = await _check_role_permissions(db, tenant_id, actor_id, data.permissions)
    await db.flush()
    record(
        db,
        "role.updated",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={
            "role_id": role.id,
            "name": role.name,
            "permissions": ",".join(sorted(role.permissions)),
        },
    )
    return role_out(role, (await _role_counts(db, tenant_id)).get(role.id, 0))


async def delete_role(
    db: AsyncSession, tenant_id: int, actor_id: int, role_id: int, ip: str
) -> None:
    await lock_workspace(db, tenant_id, actor_id, "roles:manage")
    role = await _own_role(db, tenant_id, role_id)
    holders = int(
        await db.scalar(
            select(func.count()).select_from(Membership).where(Membership.role_id == role.id)
        )
        or 0
    )
    if holders:
        raise ApiError(
            "role_in_use",
            f"{holders} {'person holds' if holders == 1 else 'people hold'} this role, counting "
            "anyone switched off. Give them another role first.",
            409,
        )
    pending = int(
        await db.scalar(
            select(func.count())
            .select_from(Invitation)
            .where(
                Invitation.role_id == role.id,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now(),
            )
        )
        or 0
    )
    if pending:
        raise ApiError(
            "role_in_use",
            "An open invitation offers this role. Cancel it in Invitations first.",
            409,
        )
    # Used, cancelled or expired invitations still point at the role. They are history: keep them,
    # moved to the narrowest built-in role.
    narrowest = await system_role(db, "agent")
    await db.execute(
        update(Invitation).where(Invitation.role_id == role.id).values(role_id=narrowest.id)
    )
    name = role.name
    await db.delete(role)
    await db.flush()
    record(
        db,
        "role.deleted",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"role_id": role_id, "name": name},
    )


async def list_invitations(
    db: AsyncSession,
    tenant_id: int,
    after_id: int,
    limit: int,
) -> list[schemas.PendingInvitationOut]:
    rows = (
        await db.execute(
            select(Invitation, Role.name)
            .join(Role)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.id > after_id,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now(),
            )
            .order_by(Invitation.id)
            .limit(limit)
        )
    ).all()
    return [
        schemas.PendingInvitationOut(
            id=str(invite.id),
            email=invite.email,
            role=role,
            inviter_id=str(invite.inviter_id),
            created_at=invite.created_at,
            expires_at=invite.expires_at,
            last_sent_at=invite.last_sent_at,
        )
        for invite, role in rows
    ]


async def manage_invitation(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    invitation_id: int,
    ip: str,
    *,
    resend: bool,
) -> schemas.InvitationReceipt:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    invite = await db.scalar(
        select(Invitation)
        .where(
            Invitation.id == invitation_id,
            Invitation.tenant_id == tenant_id,
            Invitation.used_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        .with_for_update()
    )
    if invite is None:
        raise ApiError("not_found", "Pending invitation not found.", 404)
    _, actor_role = await membership(db, actor_id, tenant_id)
    role = await db.get(Role, invite.role_id)
    if role and role.name == "owner" and actor_role.name != "owner":
        raise ApiError("forbidden", "Only an Owner can manage an Owner invitation.", 403)
    if resend:
        await check_invitee(db, tenant_id, invite.email, exclude_id=invite.id)
        if invite.last_sent_at > now() - timedelta(seconds=60):
            raise ApiError("rate_limited", "Wait one minute before resending.", 429)
        token = random_token()
        invite.token_hash = digest(token)
        invite.expires_at = now() + timedelta(days=7)
        invite.last_sent_at = now()
        await send_token(invite.email, "invite", token)
    else:
        invite.revoked_at = now()
    record(
        db,
        "invitation.resent" if resend else "invitation.revoked",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"invitation_id": invite.id},
    )
    return schemas.InvitationReceipt(
        id=str(invite.id), message="Invitation sent." if resend else "Invitation revoked."
    )


async def get_team(db: AsyncSession, tenant_id: int, team_id: int) -> Team:
    team = await db.scalar(select(Team).where(Team.id == team_id, Team.tenant_id == tenant_id))
    if team is None:
        raise ApiError("not_found", "Team not found.", 404)
    return team


async def _check_team_links(
    db: AsyncSession, tenant_id: int, parent_id: int | None, lead_id: int | None
) -> None:
    """A team's parent and lead are this company's own team and member."""
    if parent_id is not None:
        parent = select(Team.id).where(Team.tenant_id == tenant_id, Team.id == parent_id)
        if await db.scalar(parent) is None:
            raise ApiError("invalid_team", "Choose a parent team from this company.", 422)
    if lead_id is not None:
        lead = select(Membership.id).where(
            Membership.tenant_id == tenant_id, Membership.id == lead_id
        )
        if await db.scalar(lead) is None:
            raise ApiError(
                "invalid_team", "Choose a team lead who is a member of this company.", 422
            )


def team_output(team: Team, member_count: int) -> schemas.TeamOut:
    return schemas.TeamOut(
        id=str(team.id),
        name=team.name,
        description=team.description,
        parent_id=str(team.parent_id) if team.parent_id else None,
        lead_id=str(team.lead_id) if team.lead_id else None,
        member_count=member_count,
    )


async def team_count(db: AsyncSession, team_id: int) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(TeamMember)
            .join(Membership, Membership.id == TeamMember.membership_id)
            .where(TeamMember.team_id == team_id, Membership.status == "active")
        )
        or 0
    )


async def list_teams(
    db: AsyncSession, tenant_id: int, after_id: int, limit: int
) -> list[schemas.TeamOut]:
    counts = (
        select(TeamMember.team_id.label("team_id"), func.count().label("total"))
        .join(Membership, Membership.id == TeamMember.membership_id)
        .where(Membership.status == "active")
        .group_by(TeamMember.team_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(Team, func.coalesce(counts.c.total, 0))
            .outerjoin(counts, counts.c.team_id == Team.id)
            .where(Team.tenant_id == tenant_id, Team.id > after_id)
            .order_by(Team.id)
            .limit(limit)
        )
    ).all()
    return [team_output(team, count) for team, count in rows]


async def create_team(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    data: schemas.TeamCreate,
    ip: str,
) -> schemas.TeamOut:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    await _check_team_links(db, tenant_id, data.parent_id, data.lead_id)
    team = Team(tenant_id=tenant_id, **data.model_dump())
    db.add(team)
    await db.flush()
    record(
        db,
        "team.created",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"team_id": team.id},
    )
    return team_output(team, 0)


async def update_team(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    team_id: int,
    data: schemas.TeamUpdate,
    ip: str,
) -> schemas.TeamOut:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    team = await get_team(db, tenant_id, team_id)
    await _check_team_links(db, tenant_id, data.parent_id, data.lead_id)
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(team, key, value)
    record(
        db,
        "team.updated",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"team_id": team.id, "fields": ",".join(sorted(data.model_fields_set))},
    )
    return team_output(team, await team_count(db, team.id))


async def delete_team(
    db: AsyncSession, tenant_id: int, actor_id: int, team_id: int, ip: str
) -> None:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    team = await get_team(db, tenant_id, team_id)
    await db.delete(team)
    record(
        db,
        "team.deleted",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"team_id": team_id},
    )


async def list_team_members(
    db: AsyncSession,
    tenant_id: int,
    team_id: int,
    after_id: int,
    limit: int,
) -> list[schemas.MemberOut]:
    await get_team(db, tenant_id, team_id)
    rows = (
        await db.execute(
            select(Membership, Role)
            .join(Role)
            .join(TeamMember, TeamMember.membership_id == Membership.id)
            .where(
                TeamMember.team_id == team_id,
                Membership.tenant_id == tenant_id,
                Membership.status == "active",
                Membership.id > after_id,
            )
            .order_by(Membership.id)
            .limit(limit)
        )
    ).all()
    return await member_outputs(db, [(member, role) for member, role in rows])


async def add_team_member(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    team_id: int,
    member_id: int,
    ip: str,
) -> None:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    await get_team(db, tenant_id, team_id)
    member = await db.scalar(
        select(Membership).where(
            Membership.id == member_id,
            Membership.tenant_id == tenant_id,
        )
    )
    if member is None:
        raise ApiError("not_found", "Member not found.", 404)
    if member.status != "active":
        raise ApiError("membership_inactive", "Only active members can join a team.", 409)
    if await db.scalar(
        select(TeamMember.id).where(
            TeamMember.team_id == team_id,
            TeamMember.membership_id == member_id,
        )
    ):
        return
    db.add(TeamMember(tenant_id=tenant_id, team_id=team_id, membership_id=member_id))
    record(
        db,
        "team.member_added",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"team_id": team_id, "membership_id": member_id},
    )


async def remove_team_member(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    team_id: int,
    member_id: int,
    ip: str,
) -> None:
    await lock_workspace(db, tenant_id, actor_id, "members:manage")
    await get_team(db, tenant_id, team_id)
    removed = await db.scalar(
        delete(TeamMember)
        .where(
            TeamMember.tenant_id == tenant_id,
            TeamMember.team_id == team_id,
            TeamMember.membership_id == member_id,
        )
        .returning(TeamMember.id)
    )
    if removed is None:
        raise ApiError("not_found", "Team member not found.", 404)
    record(
        db,
        "team.member_removed",
        tenant_id=tenant_id,
        user_id=actor_id,
        ip=ip,
        details={"team_id": team_id, "membership_id": member_id},
    )


async def active_member(db: AsyncSession, tenant_id: int, user_id: int) -> bool:
    return bool(
        await db.scalar(
            select(Membership.id).where(
                Membership.tenant_id == tenant_id,
                Membership.user_id == user_id,
                Membership.status == "active",
            )
        )
    )


def active_user_select(tenant_id: int) -> Select[tuple[int]]:
    """The user IDs of the company's active members, for use inside another module's query."""
    return select(Membership.user_id).where(
        Membership.tenant_id == tenant_id, Membership.status == "active"
    )


async def active_user_ids(
    db: AsyncSession, tenant_id: int, user_ids: Iterable[int] | None = None
) -> set[int]:
    """Which of these people (or everyone, without a list) are active members of the company."""
    query = active_user_select(tenant_id)
    if user_ids is not None:
        query = query.where(Membership.user_id.in_(list(user_ids)))
    return set((await db.scalars(query)).all())


async def active_people(db: AsyncSession, tenant_id: int) -> list[tuple[int, str, str]]:
    """The company's active members as (user ID, name, email), by name."""
    rows = await db.execute(
        select(User.id, User.name, User.email)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        .order_by(User.name)
    )
    return [(user_id, name, email) for user_id, name, email in rows.all()]


async def teammate_user_ids(db: AsyncSession, tenant_id: int, user_id: int) -> list[int]:
    own_teams = (
        select(TeamMember.team_id)
        .join(Membership, Membership.id == TeamMember.membership_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    return list(
        (
            await db.scalars(
                select(Membership.user_id)
                .join(TeamMember, TeamMember.membership_id == Membership.id)
                .where(
                    Membership.tenant_id == tenant_id,
                    Membership.status == "active",
                    TeamMember.team_id.in_(own_teams),
                )
                .distinct()
            )
        ).all()
    )


async def disable_role_membership(
    db: AsyncSession, tenant_id: int, user_id: int, roles: tuple[str, ...]
) -> int | None:
    """Ends the person's active membership when it holds one of these roles. Returns its id, or
    None when they hold no such role here."""
    member = await db.scalar(
        select(Membership)
        .join(Role, Role.id == Membership.role_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
            Role.name.in_(roles),
        )
    )
    if member is None:
        return None
    member.status = "disabled"
    return int(member.id)


async def revoke_open_invitations(
    db: AsyncSession, tenant_id: int, email: str, roles: tuple[str, ...]
) -> list[int]:
    """Withdraws the unused invitations sent to this address for one of the system roles, and
    returns their ids."""
    invites = (
        await db.scalars(
            select(Invitation)
            .join(Role, Role.id == Invitation.role_id)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.email == email,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Role.tenant_id.is_(None),
                Role.name.in_(roles),
            )
        )
    ).all()
    for invite in invites:
        invite.revoked_at = now()
    return [int(invite.id) for invite in invites]


async def set_industry(db: AsyncSession, tenant_id: int, industry: str) -> None:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    tenant.industry = industry


async def update_profile(
    db: AsyncSession,
    tenant_id: int,
    name: str,
    industry: str,
    company_size: str,
    business_model: str | None = None,
) -> None:
    """Renames the company and sets its industry and size, and its kind of business when given."""
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    tenant.name, tenant.industry, tenant.company_size = name, industry, company_size
    if business_model is not None:
        tenant.business_model = business_model


async def set_business_model(db: AsyncSession, tenant_id: int, business_model: str) -> None:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    tenant.business_model = business_model


async def set_workspace_access(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    member_id: int,
    permissions: list[str],
    ip: str,
) -> schemas.MemberOut:
    """Gives a member workspace access on top of their role. Only permissions in GRANTABLE, and only
    those the person giving them holds; an Owner's membership is not changed this way."""
    await lock_workspace(db, tenant_id, user_id, "members:manage")
    wanted = sorted(set(permissions))
    unknown = set(wanted) - GRANTABLE
    if unknown:
        raise ApiError(
            "invalid_permissions", f"These cannot be given here: {', '.join(sorted(unknown))}.", 422
        )
    caller, caller_role = await membership(db, user_id, tenant_id)
    if not holds_all(caller, caller_role, wanted):
        raise ApiError("forbidden", "You can only give access you hold yourself.", 403)
    row = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.id == member_id, Membership.tenant_id == tenant_id)
        )
    ).first()
    if row is None:
        raise ApiError("not_found", "Member not found.", 404)
    member, role = row
    if role.name == "owner":
        raise ApiError("invalid_member", "An Owner already holds every permission.", 422)
    member.extra_permissions = wanted
    record(
        db,
        "membership.workspace_access_set",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"membership_id": member.id, "permissions": ",".join(wanted) or "none"},
    )
    await db.flush()
    return (await member_outputs(db, [(member, role)]))[0]


# Archiving by plan: an account that moves to a smaller plan keeps what fits and archives the rest,
# and gets it back when the plan has room. An archived membership is kept but closed, so nobody can
# open an archived company or sign in to it, and its records stay as they are.


async def owner_companies(db: AsyncSession, user_id: int) -> list[tuple[int, str, str]]:
    """The companies this person owns, active or archived, as (id, name, status), oldest first,
    sandboxes left out (they are not companies of the plan). Read under the person's own context;
    each name under its company's."""
    sandboxes = await my_sandboxes(db)
    rows = (
        await db.execute(
            select(Membership.tenant_id, Membership.status)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.user_id == user_id,
                Membership.status.in_(("active", "archived")),
                Role.tenant_id.is_(None),
                Role.name == "owner",
            )
            .order_by(Membership.tenant_id)
        )
    ).all()
    out = []
    for tenant_id, status in rows:
        if tenant_id in sandboxes:
            continue
        await set_context(db, user_id=user_id, tenant_id=tenant_id)
        tenant = await db.get(Tenant, tenant_id)
        out.append((int(tenant_id), tenant.name if tenant else str(tenant_id), str(status)))
    return out


async def seat_holders(
    db: AsyncSession, tenant_id: int
) -> tuple[list[tuple[int, int, str, bool]], list[tuple[int, str]]]:
    """Under the company's context: its memberships that hold or held a seat, as (membership id,
    user id, status, is an Owner), oldest first; and its open invitations, as (id, email)."""
    members = (
        await db.execute(
            select(Membership.id, Membership.user_id, Membership.status, Role.name)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.status.in_(("active", "archived")),
            )
            .order_by(Membership.id)
        )
    ).all()
    invites = (
        await db.execute(
            select(Invitation.id, Invitation.email)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now(),
            )
            .order_by(Invitation.id)
        )
    ).all()
    return (
        [
            (int(m_id), int(u_id), str(status), role == "owner")
            for m_id, u_id, status, role in members
        ],
        [(int(i_id), str(email)) for i_id, email in invites],
    )


async def set_membership_status(
    db: AsyncSession, tenant_id: int, membership_ids: Iterable[int], status: str
) -> None:
    """Archives (`archived`) or restores (`active`) memberships, under the company's context.
    Only active and archived memberships move; a disabled one stays as it is."""
    ids = list(membership_ids)
    if not ids:
        return
    for member in (
        await db.scalars(
            select(Membership).where(
                Membership.tenant_id == tenant_id,
                Membership.id.in_(ids),
                Membership.status.in_(("active", "archived")),
            )
        )
    ).all():
        member.status = status


async def archive_company(db: AsyncSession, tenant_id: int) -> None:
    """Closes a company: every active membership archived, open invitations withdrawn."""
    members, invites = await seat_holders(db, tenant_id)
    await set_membership_status(
        db, tenant_id, [m_id for m_id, _, status, _ in members if status == "active"], "archived"
    )
    await withdraw_invitations(db, tenant_id, [i_id for i_id, _ in invites])


async def withdraw_invitations(db: AsyncSession, tenant_id: int, ids: Iterable[int]) -> None:
    wanted = list(ids)
    if not wanted:
        return
    for invite in (
        await db.scalars(
            select(Invitation).where(Invitation.tenant_id == tenant_id, Invitation.id.in_(wanted))
        )
    ).all():
        invite.revoked_at = now()


# ---------------------------------------------------------------------------
# Reporting lines
# ---------------------------------------------------------------------------


async def reports_under(
    db: AsyncSession, tenant_id: int, membership_id: int, *, direct_only: bool = False
) -> list[int]:
    """User IDs of everyone who reports under a membership, via manager_id chain.

    With direct_only=True, only immediate reports. Otherwise walks the full tree.
    """
    if direct_only:
        return list(
            (
                await db.scalars(
                    select(Membership.user_id).where(
                        Membership.tenant_id == tenant_id,
                        Membership.manager_id == membership_id,
                        Membership.status == "active",
                    )
                )
            ).all()
        )

    # BFS to walk the full reporting tree
    result: list[int] = []
    queue = [membership_id]
    seen: set[int] = {membership_id}
    while queue:
        children = (
            await db.execute(
                select(Membership.id, Membership.user_id).where(
                    Membership.tenant_id == tenant_id,
                    Membership.manager_id.in_(queue),
                    Membership.status == "active",
                )
            )
        ).all()
        queue = []
        for mid, uid in children:
            result.append(uid)
            if mid not in seen:
                seen.add(mid)
                queue.append(mid)
    return result


async def manager_chain(db: AsyncSession, tenant_id: int, membership_id: int) -> list[int]:
    """Membership IDs from the given member's manager up to the top of the chain."""
    chain: list[int] = []
    current = membership_id
    seen: set[int] = set()
    while current and current not in seen:
        seen.add(current)
        mgr = await db.scalar(
            select(Membership.manager_id).where(
                Membership.tenant_id == tenant_id,
                Membership.id == current,
            )
        )
        if mgr is None:
            break
        chain.append(mgr)
        current = mgr
    return chain


async def team_tree(db: AsyncSession, tenant_id: int) -> dict[int, list[int]]:
    """Map of team_id -> child team_ids, using Team.parent_id."""
    rows = (
        await db.execute(select(Team.id, Team.parent_id).where(Team.tenant_id == tenant_id))
    ).all()
    tree: dict[int, list[int]] = {}
    for tid, pid in rows:
        if pid is not None:
            tree.setdefault(pid, []).append(tid)
    return tree


async def membership_for_user(db: AsyncSession, tenant_id: int, user_id: int) -> int | None:
    """The membership ID for a user in a tenant, or None."""
    membership_id: int | None = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    return membership_id
