"""What HR tells other modules about one company: its people, who is on leave, and the leave and
expense claims waiting for a decision.

Other modules read HR through these functions, never its tables. Each runs under the company's own
context (the caller sets it), so row-level security applies.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, Numeric, and_, cast, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.auth.models import User
from janus_api.hr.models import HrRecord

PENDING_LEAVE = ("pending", "needs_clarification")
PENDING_CLAIMS = ("submitted", "manager_review", "hr_review")
# The claims still with the manager; after that they wait for HR.
MANAGER_CLAIMS = ("submitted", "manager_review")


@dataclass(frozen=True)
class People:
    headcount: int
    on_leave_today: int
    pending_leave: int
    pending_claims: int
    monthly_payroll: Decimal
    claims_value: Decimal
    # On the employee list, starting on a later day: not headcount yet.
    joining: int = 0
    # Joiner tasks past their date and not done, for people still on the list.
    late_joiner_tasks: int = 0


def _of_listed(tenant_id: int) -> ColumnElement[bool]:
    """Leave and claims count only for people on the employee list (not archived), as HR's own
    pages show them: one left behind for someone with no employee record is counted nowhere."""
    staff = aliased(HrRecord)
    status = staff.data["status"].astext
    listed = select(staff.key).where(
        staff.tenant_id == tenant_id,
        staff.kind == "employee",
        or_(status.is_(None), status != "archived"),
    )
    of_listed: ColumnElement[bool] = HrRecord.data["employeeId"].astext.in_(listed)
    return of_listed


async def people(db: AsyncSession, tenant_id: int, today: date) -> People:
    """From the HR records the company keeps on the server."""
    field = HrRecord.data["status"].astext
    joining = HrRecord.data["joiningDate"].astext
    today_text = today.isoformat()
    employees = and_(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee")
    started = or_(joining.is_(None), joining <= today_text)
    of_listed = _of_listed(tenant_id)
    salary = cast(HrRecord.data["salaryMonthly"].astext, Numeric)
    headcount, joiners, payroll = (
        await db.execute(
            select(
                func.count(HrRecord.id).filter(started),
                func.count(HrRecord.id).filter(joining > today_text),
                func.coalesce(func.sum(salary).filter(started), 0),
            ).where(employees, or_(field.is_(None), field != "archived"))
        )
    ).one()
    leave = HrRecord.kind == "leave"
    due = HrRecord.data["dueAt"].astext
    # Leave and joiner tasks in one read: both count only for people on the list.
    pending_leave, on_leave, late_tasks = (
        await db.execute(
            select(
                func.count(HrRecord.id).filter(leave, field.in_(PENDING_LEAVE)),
                func.count(HrRecord.id).filter(
                    leave,
                    field == "approved",
                    HrRecord.data["from"].astext <= today_text,
                    HrRecord.data["to"].astext >= today_text,
                ),
                func.count(HrRecord.id).filter(
                    HrRecord.kind == "onboarding",
                    or_(field.is_(None), field != "done"),
                    due != "",
                    due < today_text,
                ),
            ).where(
                HrRecord.tenant_id == tenant_id,
                HrRecord.kind.in_(("leave", "onboarding")),
                of_listed,
            )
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
        joining=int(joiners or 0),
        late_joiner_tasks=int(late_tasks or 0),
        headcount=int(headcount or 0),
        on_leave_today=int(on_leave or 0),
        pending_leave=int(pending_leave or 0),
        pending_claims=int(claim_count),
        monthly_payroll=Decimal(payroll or 0),
        claims_value=Decimal(claim_value),
    )


async def pending_approvals(db: AsyncSession, tenant_id: int, reader: int) -> dict[str, int]:
    """Leave requests and expense claims the reader may decide, by the rule a save follows
    (hr.service): HR (hr:manage) decides every one; anyone else the leave that names them as an
    approver, and the leave and claims of the people who report to them, never their own."""
    from janus_api.hr.service import FULL, TEAM
    from janus_api.org import service as org

    held = org.permissions_of(*await org.membership(db, reader, tenant_id))
    status = HrRecord.data["status"].astext
    leave = and_(HrRecord.kind == "leave", status.in_(PENDING_LEAVE))
    claims = and_(
        HrRecord.kind == "expense",
        status.in_(PENDING_CLAIMS if FULL in held else MANAGER_CLAIMS),
    )
    if FULL not in held:
        me = await db.scalar(
            select(HrRecord.key)
            .join(User, func.lower(User.email) == func.lower(HrRecord.data["email"].astext))
            .where(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee", User.id == reader)
            .order_by(HrRecord.id)
            .limit(1)
        )
        if me is None:
            return {"leave": 0, "claims": 0}
        staff = aliased(HrRecord)
        reports = select(staff.key).where(
            staff.tenant_id == tenant_id,
            staff.kind == "employee",
            staff.data["managerId"].astext == me,
        )
        of_reports = HrRecord.subject.in_(reports) if set(TEAM) & set(held) else literal(False)
        others = HrRecord.subject != me
        leave = and_(leave, others, or_(of_reports, HrRecord.approvers.any(literal(me))))
        claims = and_(claims, others, of_reports)
    found = (
        await db.execute(
            select(func.count().filter(leave), func.count().filter(claims))
            .select_from(HrRecord)
            .where(HrRecord.tenant_id == tenant_id, or_(leave, claims), _of_listed(tenant_id))
        )
    ).one()
    return {"leave": int(found[0]), "claims": int(found[1])}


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
