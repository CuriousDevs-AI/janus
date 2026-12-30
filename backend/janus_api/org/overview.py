"""What the organisation module tells other modules: which companies a person may enter, who holds
which role in a company, and the invitations still open.

Other modules read companies, memberships, roles and invitations through these functions, never
their tables. Memberships are read under the person's own context, which RLS allows for their own
rows; everything about one company is read under that company's context, which the caller sets.
"""

from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.calendar import today_in
from janus_api.core.security import now
from janus_api.org.models import Invitation, Membership, Role, Tenant


@dataclass(frozen=True)
class Company:
    id: int
    name: str
    industry: str
    company_size: str
    # What kind of business it runs, or "" when not chosen.
    business_model: str
    # The day it was created, in India.
    created_on: date


async def company(db: AsyncSession, tenant_id: int) -> Company | None:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        return None
    return Company(
        id=tenant.id,
        name=tenant.name,
        industry=tenant.industry,
        company_size=tenant.company_size,
        business_model=tenant.business_model,
        created_on=tenant.created_at.astimezone(ZoneInfo("Asia/Kolkata")).date(),
    )


async def tenants_with_permission(db: AsyncSession, user_id: int, permission: str) -> list[int]:
    """The companies where this person's active role holds the permission."""
    return list(
        (
            await db.scalars(
                select(Membership.tenant_id)
                .join(Role, Role.id == Membership.role_id)
                .where(
                    Membership.user_id == user_id,
                    Membership.status == "active",
                    Role.permissions.contains([permission]),
                )
                .order_by(Membership.tenant_id)
            )
        ).all()
    )


async def holders(db: AsyncSession, tenant_id: int, permission: str) -> dict[int, str]:
    """The company's active members whose role, or access given to them, holds the permission,
    by id with their names (app_member_names, which the worker reads too)."""
    names = func.app_member_names().table_valued("id", "name").alias("member")
    rows = await db.execute(
        select(Membership.user_id, names.c.name)
        .join(Role, Role.id == Membership.role_id)
        .join(names, names.c.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.status == "active",
            Role.permissions.contains([permission])
            | Membership.extra_permissions.contains([permission]),
        )
        .order_by(names.c.name)
    )
    return {int(user_id): str(name) for user_id, name in rows}


async def my_sandboxes(db: AsyncSession) -> set[int]:
    """The sandboxes, live or deleted, among the signed-in person's companies: copies for trying
    things, never companies of the group, the plan or the Portfolio."""
    return set((await db.scalars(text("SELECT app_my_sandboxes()"))).all())


async def owned_tenants(db: AsyncSession, user_id: int) -> list[int]:
    """The companies where this person is an active Owner."""
    return list(
        (
            await db.scalars(
                select(Membership.tenant_id)
                .join(Role, Role.id == Membership.role_id)
                .where(
                    Membership.user_id == user_id,
                    Membership.status == "active",
                    Role.tenant_id.is_(None),
                    Role.name == "owner",
                )
                .order_by(Membership.tenant_id)
            )
        ).all()
    )


async def active_member_count(db: AsyncSession, tenant_id: int) -> int:
    count = await db.scalar(
        select(func.count(Membership.id)).where(
            Membership.tenant_id == tenant_id, Membership.status == "active"
        )
    )
    return int(count or 0)


async def active_role(db: AsyncSession, tenant_id: int, user_id: int) -> str | None:
    """The name of the person's active role in the company, or None."""
    name: str | None = await db.scalar(
        select(Role.name)
        .join(Membership, Membership.role_id == Role.id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    return name


def owner_ids(tenant_id: int) -> Select[tuple[int]]:
    """The company's active Owners, for use inside another module's query."""
    return (
        select(Membership.user_id)
        .join(Role, Role.id == Membership.role_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.status == "active",
            Role.tenant_id.is_(None),
            Role.name == "owner",
        )
    )


async def owners(db: AsyncSession, tenant_id: int) -> set[int]:
    """The company's active Owners."""
    return set((await db.scalars(owner_ids(tenant_id))).all())


async def members_in_roles(
    db: AsyncSession, tenant_id: int, roles: tuple[str, ...], *, leave_out: int
) -> list[tuple[int, str]]:
    """Active members holding one of the system roles, as (user id, role name), leaving one out."""
    rows = (
        await db.execute(
            select(Membership.user_id, Role.name)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.user_id != leave_out,
                Membership.status == "active",
                Role.tenant_id.is_(None),
                Role.name.in_(roles),
            )
        )
    ).all()
    return [(int(user_id), name) for user_id, name in rows]


async def open_invitations(
    db: AsyncSession, tenant_id: int, roles: tuple[str, ...]
) -> list[tuple[str, str]]:
    """Unused, unwithdrawn, unexpired invitations to one of the system roles, as (email, role)."""
    rows = (
        await db.execute(
            select(Invitation.email, Role.name)
            .join(Role, Role.id == Invitation.role_id)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now(),
                Role.tenant_id.is_(None),
                Role.name.in_(roles),
            )
        )
    ).all()
    return [(email, name) for email, name in rows]


@dataclass(frozen=True)
class CompanyCalendar:
    """The clock and year a company counts in: every "today", week, month and FY uses these."""

    timezone: str
    fiscal_year_start: str  # "MM-DD", e.g. "04-01" for India's April–March year


DEFAULT_CALENDAR = CompanyCalendar(timezone="Asia/Kolkata", fiscal_year_start="04-01")


async def company_calendar(db: AsyncSession, tenant_id: int) -> CompanyCalendar:
    row = (
        await db.execute(
            select(Tenant.timezone, Tenant.fiscal_year_start).where(Tenant.id == tenant_id)
        )
    ).first()
    if row is None:
        return DEFAULT_CALENDAR
    return CompanyCalendar(
        timezone=row.timezone or DEFAULT_CALENDAR.timezone,
        fiscal_year_start=row.fiscal_year_start or DEFAULT_CALENDAR.fiscal_year_start,
    )


async def company_today(db: AsyncSession, tenant_id: int) -> date:
    """Today on the company's clock: what a document made now is dated and numbered by."""
    return today_in((await company_calendar(db, tenant_id)).timezone)
