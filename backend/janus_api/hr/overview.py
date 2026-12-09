"""What HR tells other modules about one company: its people, who is on leave, and the leave and
expense claims waiting for a decision.

Other modules read HR through these functions, never its tables. Each runs under the company's own
context (the caller sets it), so row-level security applies.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import Numeric, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.hr.models import HrRecord

PENDING_LEAVE = ("pending", "needs_clarification")
PENDING_CLAIMS = ("submitted", "manager_review", "hr_review")


@dataclass(frozen=True)
class People:
    headcount: int
    on_leave_today: int
    pending_leave: int
    pending_claims: int
    monthly_payroll: Decimal
    claims_value: Decimal


async def people(db: AsyncSession, tenant_id: int, today: date) -> People:
    """From the HR records the company keeps on the server."""
    field = HrRecord.data["status"].astext
    joining = HrRecord.data["joiningDate"].astext
    today_text = today.isoformat()
    employees = and_(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee")
    active = and_(
        employees,
        or_(field.is_(None), field != "archived"),
        or_(joining.is_(None), joining <= today_text),
    )
    # Leave and claims count only for people on the employee list (not archived), as HR's own
    # pages show them: one left behind for someone with no employee record is counted nowhere.
    staff = aliased(HrRecord)
    status = staff.data["status"].astext
    listed = select(staff.key).where(
        staff.tenant_id == tenant_id,
        staff.kind == "employee",
        or_(status.is_(None), status != "archived"),
    )
    of_listed = HrRecord.data["employeeId"].astext.in_(listed)
    headcount, payroll = (
        await db.execute(
            select(
                func.count(HrRecord.id),
                func.coalesce(func.sum(cast(HrRecord.data["salaryMonthly"].astext, Numeric)), 0),
            ).where(active)
        )
    ).one()
    leave = and_(HrRecord.tenant_id == tenant_id, HrRecord.kind == "leave", of_listed)
    pending_leave, on_leave = (
        await db.execute(
            select(
                func.count(HrRecord.id).filter(field.in_(PENDING_LEAVE)),
                func.count(HrRecord.id).filter(
                    field == "approved",
                    HrRecord.data["from"].astext <= today_text,
                    HrRecord.data["to"].astext >= today_text,
                ),
            ).where(leave)
        )
    ).one()
    claims = and_(
        HrRecord.tenant_id == tenant_id,
        HrRecord.kind == "expense",
        field.in_(PENDING_CLAIMS),
        of_listed,
    )
    claim_count, claim_value = (
        await db.execute(
            select(
                func.count(HrRecord.id),
                func.coalesce(func.sum(cast(HrRecord.data["amount"].astext, Numeric)), 0),
            ).where(claims)
        )
    ).one()
    return People(
        headcount=int(headcount or 0),
        on_leave_today=int(on_leave or 0),
        pending_leave=int(pending_leave or 0),
        pending_claims=int(claim_count),
        monthly_payroll=Decimal(payroll or 0),
        claims_value=Decimal(claim_value),
    )


@dataclass(frozen=True)
class Department:
    id: str
    name: str
    # The work emails (lower case) of the people in it who are not archived.
    emails: frozenset[str]


async def departments(db: AsyncSession, tenant_id: int) -> list[Department]:
    """The company's active departments (HR's org.departments setting), each with its people."""
    config = await db.scalar(
        select(HrRecord).where(
            HrRecord.tenant_id == tenant_id,
            HrRecord.kind == "config",
            HrRecord.key == "org.departments",
        )
    )
    listed: list[dict[str, object]] = ((config.data if config else None) or {}).get("value", [])
    if not listed:
        return []
    employees = (
        await db.scalars(
            select(HrRecord).where(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee")
        )
    ).all()
    emails: dict[str, set[str]] = {}
    for employee in employees:
        data = employee.data or {}
        name = data.get("department", "")
        email = (data.get("email") or "").lower()
        if data.get("status", "active") == "archived" or not name or not email:
            continue
        emails.setdefault(name, set()).add(email)
    found = []
    for item in listed:
        dept_id, name = str(item.get("id", "")), str(item.get("name", ""))
        if item.get("active", True) and dept_id and name:
            found.append(Department(dept_id, name, frozenset(emails.get(name, set()))))
    return found
