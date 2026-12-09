"""Who sees the Portfolio: entering a company from it, and an Owner sharing it with co-owners and
the two group roles."""

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth import reach
from janus_api.auth.service import user_directory, user_id_for_email
from janus_api.core.email import send_portfolio_invite
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.org import overview as org
from janus_api.org import service as org_service
from janus_api.portfolio import schemas

# The roles the Portfolio is shared with, and those an Owner or Portfolio administrator can take
# away again here (a co-owner's ownership is changed company by company).
ACCESS_ROLES = (
    "owner",
    "group_admin",
    "company_admin",
    "finance_manager",
    "operations_manager",
    "group_finance",
    "group_analyst",
)
GROUP_ROLES = ACCESS_ROLES[1:]
# Roles only an Owner of the company gives: they own it, or share the Portfolio themselves.
OWNER_GIVES = ("owner", "group_admin")
# The roles as people read them in an invitation.
ROLE_NAMES = {
    "owner": "Owner",
    "group_admin": "Portfolio administrator",
    "company_admin": "Company administrator",
    "finance_manager": "Finance manager",
    "operations_manager": "Operations manager",
    "group_finance": "Group finance",
    "group_analyst": "Read-only",
}
# `enter_company`'s need for changing a company's records from the Portfolio (registration, filings,
# documents, payroll, statements, history, logo). Seeing money (`portfolio:finance`) is not enough:
# Group finance sees it and changes nothing. Kept the same as `edits` in
# features/portfolio/lib/companies.ts.
EDITS_MONEY = "edits_money"
MONEY_EDITORS = frozenset({"owner", "admin", "group_admin", "company_admin", "finance_manager"})


async def _companies(
    db: AsyncSession,
    user_id: int,
    permission: str,
    keep: int | None = None,
    *,
    reachable: bool = True,
) -> list[int]:
    """The companies where this person's role holds the permission, leaving out sandboxes: a
    sandbox is a copy for trying things, never one of the group's companies. `keep` is a
    sandbox to leave in, the one Business Management has open. Companies whose sign-in rules
    this session has not met (single sign-on, approved networks: auth/reach.py) are left out
    too, unless `reachable` is False."""
    left_out = await org.my_sandboxes(db) - {keep}
    if reachable:
        left_out |= await reach.shut_out(db, user_id)
    ids = await org.tenants_with_permission(db, user_id, permission)
    return [tenant_id for tenant_id in ids if tenant_id not in left_out]


async def readable_companies(db: AsyncSession, user_id: int, keep: int | None = None) -> list[int]:
    """The companies whose Portfolio this person may see: owned, or shared by an Owner."""
    return await _companies(db, user_id, "portfolio:read", keep)


async def enter_company(db: AsyncSession, user_id: int, company_id: str, need: str) -> int:
    """Moves the session's context into one company and checks the person's role there.

    `need` is "owner", `EDITS_MONEY` or a permission. The caller returns the context to its own
    company.
    """
    if not company_id.isdigit():
        raise ApiError("not_found", "Company not found.", 404)
    tenant_id = int(company_id)
    if tenant_id not in await _companies(db, user_id, "portfolio:read", reachable=False):
        raise ApiError("not_found", "Company not found.", 404)
    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    # Refused with the company's own reason when this session has not met its sign-in rules.
    await reach.check(db, user_id, tenant_id)
    _, role = await org_service.membership(db, user_id, tenant_id)
    if need == "owner":
        allowed = role.name == "owner"
    elif need == EDITS_MONEY:
        allowed = role.name in MONEY_EDITORS and "portfolio:finance" in role.permissions
    else:
        allowed = need in role.permissions
    if not allowed:
        raise ApiError("forbidden", "Your role in this company cannot change this.", 403)
    return tenant_id


async def _shareable(db: AsyncSession, user_id: int, wanted: list[str]) -> list[int]:
    """The companies to share: those asked for, in all of which this person must be an Owner or
    Portfolio administrator, or every such company when none is named."""
    mine = await _companies(db, user_id, "portfolio:share")
    if not mine:
        raise ApiError(
            "forbidden", "Only an Owner or Portfolio administrator can share the Portfolio.", 403
        )
    if not wanted:
        return mine
    ids = {int(item) for item in wanted if item.isdigit()}
    if len(ids) != len(set(wanted)) or not ids <= set(mine):
        raise ApiError("forbidden", "You can share only companies you own or administer.", 403)
    return sorted(ids)


async def _is_owner(db: AsyncSession, user_id: int, tenant_id: int) -> bool:
    _, role = await org_service.membership(db, user_id, tenant_id)
    return bool(role.name == "owner")


async def list_access(db: AsyncSession, user_id: int, current_tenant: int) -> schemas.AccessList:
    """Everyone who holds, or is invited to, a Portfolio role in a company this Owner owns."""
    people: dict[str, schemas.AccessPerson] = {}
    try:
        for tenant_id in await _companies(db, user_id, "portfolio:share"):
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            company = await org.company(db, tenant_id)
            if company is None:
                continue
            members = await org.members_in_roles(db, tenant_id, ACCESS_ROLES, leave_out=user_id)
            profiles = await user_directory(db, [member for member, _ in members])
            for member, role in members:
                profile = profiles[member]
                person = people.setdefault(
                    profile.email,
                    schemas.AccessPerson(email=profile.email, name=profile.name, companies=[]),
                )
                person.companies.append(
                    schemas.AccessCompany(
                        id=str(tenant_id), name=company.name, role=role, status="active"
                    )
                )
            for email, role in await org.open_invitations(db, tenant_id, ACCESS_ROLES):
                person = people.setdefault(
                    email, schemas.AccessPerson(email=email, name=None, companies=[])
                )
                person.companies.append(
                    schemas.AccessCompany(
                        id=str(tenant_id), name=company.name, role=role, status="invited"
                    )
                )
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return schemas.AccessList(people=sorted(people.values(), key=lambda person: person.email))


async def grant_access(
    db: AsyncSession, user_id: int, current_tenant: int, data: schemas.AccessGrant, ip: str
) -> schemas.AccessResult:
    """Invites the person into each chosen company with the role. A company where they are already a
    member, or already invited, is skipped with the reason; the others still go out."""
    done: list[str] = []
    skipped: list[schemas.AccessSkipped] = []
    tokens: list[str] = []
    try:
        for tenant_id in await _shareable(db, user_id, data.companies):
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            company = await org.company(db, tenant_id)
            name = company.name if company else str(tenant_id)
            if data.role in OWNER_GIVES and not await _is_owner(db, user_id, tenant_id):
                skipped.append(
                    schemas.AccessSkipped(company=name, reason="Only its Owner can give that role.")
                )
                continue
            try:
                _, token = await org_service.make_invitation(
                    db, tenant_id, user_id, str(data.email), data.role, ip
                )
            except ApiError as error:
                skipped.append(schemas.AccessSkipped(company=name, reason=error.message))
                continue
            done.append(name)
            tokens.append(token)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    # One email for the whole share: accepting its link joins every company invited with it.
    if tokens:
        inviter = (await user_directory(db, [user_id])).get(user_id)
        await send_portfolio_invite(
            str(data.email).casefold(),
            tokens[0],
            inviter.name if inviter and inviter.name else "Your Owner",
            [(company, ROLE_NAMES.get(data.role, data.role)) for company in done],
        )
    return schemas.AccessResult(done=done, skipped=skipped)


async def remove_access(
    db: AsyncSession, user_id: int, current_tenant: int, data: schemas.AccessRemove, ip: str
) -> schemas.AccessResult:
    """Takes the person's group role away in every company this Owner owns, and withdraws open
    Portfolio invitations. A co-owner stays: ownership is changed company by company."""
    address = str(data.email).casefold()
    done: list[str] = []
    skipped: list[schemas.AccessSkipped] = []
    try:
        for tenant_id in await _shareable(db, user_id, []):
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            tenant = await org_service.lock_workspace(db, tenant_id, user_id, "members:manage")
            changed = False
            person = await user_id_for_email(db, address)
            role = (
                await org.active_role(db, tenant_id, person)
                if person is not None and person != user_id
                else None
            )
            # A Portfolio administrator is removed by an Owner only.
            removable = GROUP_ROLES if await _is_owner(db, user_id, tenant_id) else GROUP_ROLES[1:]
            membership_id = (
                await org_service.disable_role_membership(db, tenant_id, person, removable)
                if person is not None and role in removable
                else None
            )
            if membership_id is not None:
                changed = True
                record(
                    db,
                    "portfolio.access_removed",
                    user_id=user_id,
                    tenant_id=tenant_id,
                    ip=ip,
                    details={"membership_id": membership_id},
                )
            elif role == "owner":
                skipped.append(
                    schemas.AccessSkipped(
                        company=tenant.name, reason="Co-owner: change ownership in the company."
                    )
                )
            for invitation_id in await org_service.revoke_open_invitations(
                db, tenant_id, address, ACCESS_ROLES
            ):
                changed = True
                record(
                    db,
                    "invitation.revoked",
                    user_id=user_id,
                    tenant_id=tenant_id,
                    ip=ip,
                    details={"invitation_id": invitation_id},
                )
            if changed:
                done.append(tenant.name)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return schemas.AccessResult(done=done, skipped=skipped)
