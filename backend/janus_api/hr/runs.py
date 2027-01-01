"""The month's payroll in HR: started, checked, approved by someone else, then locked.

One payroll for the whole of Janus: the figures are worked out by hr.payroll from HR's own records,
locking a month keeps its payslips, and the Portfolio and Finance read the same ones. Where a month
stands is its `payroll_run` record, which only these steps change:

    draft -> review (sent for approval) -> approved -> locked (payslips published)

A month in review or approved can be sent back to draft. The figures are worked out afresh until the
month is locked; if any changes after approval, locking is refused until it is approved again. The
person who sent it for approval cannot approve it, unless nobody else in the company runs HR. Only
the Owner opens a locked month again, and not once its salaries are in the books or a later month
is locked, since later tax was worked out from it.

Locking marks the expense claims paid with the salary as paid, and the loans' instalments as
repaid; opening the month again takes both back.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.calendar import today_in
from janus_api.core.errors import ApiError
from janus_api.hr import payroll, schemas
from janus_api.hr.models import HrPayslip, HrRecord

KIND = "payroll_run"
# What everyone may not read of a run: they only see which months are final.
PRIVATE = ("claims", "loans", "steps", "digest", "preparedBy", "reimbursements", "loanRepaid")


def month_of(month: str) -> date:
    return date.fromisoformat(f"{month}-01")


def _ended(month: date) -> None:
    if month >= today_in("Asia/Kolkata").replace(day=1):
        raise ApiError("month_not_over", "Payroll is run once the month is over.", 422)


async def _lock(db: AsyncSession, tenant_id: int) -> None:
    """One payroll step at a time in a company: two months never settle the same claim."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"hr-payroll:{tenant_id}"},
    )


async def _row(db: AsyncSession, tenant_id: int, month: date) -> HrRecord | None:
    row: HrRecord | None = await db.scalar(
        select(HrRecord)
        .where(
            HrRecord.tenant_id == tenant_id,
            HrRecord.kind == KIND,
            HrRecord.key == f"pay-{month:%Y-%m}",
        )
        .with_for_update()
    )
    return row


def _previous(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


async def _write(
    db: AsyncSession,
    tenant_id: int,
    month: date,
    user_id: int,
    row: HrRecord | None,
    lines: list[payroll.Line],
    changes: dict[str, Any],
) -> None:
    gross, net = sum(x.gross for x in lines), sum(x.net for x in lines)
    before = await db.scalar(
        select(func.sum(HrPayslip.net_paise)).where(
            HrPayslip.tenant_id == tenant_id, HrPayslip.month == _previous(month)
        )
    )
    last = int(before or 0) / 100
    data = {
        **(row.data if row else {}),
        "id": f"pay-{month:%Y-%m}",
        "month": f"{month:%Y-%m}",
        "employeeCount": len(lines),
        "gross": gross,
        "deductions": gross - net,
        "net": net,
        "reimbursements": sum(x.claims for x in lines),
        "loanRepaid": sum(x.loan for x in lines),
        "deltaPercent": round((net - last) / last * 100, 1) if last else 0,
        "issueCount": 0,
        "updatedAt": datetime.now(UTC).date().isoformat(),
        **changes,
    }
    if row is None:
        db.add(
            HrRecord(
                tenant_id=tenant_id,
                kind=KIND,
                key=data["id"],
                subject="company",
                approvers=[],
                data=data,
                version=1,
                updated_by=user_id,
            )
        )
    else:
        row.data = data
        row.version += 1
        row.updated_by = user_id
        row.updated_at = datetime.now(UTC)
    await db.flush()


async def _settle(
    db: AsyncSession, tenant_id: int, user_id: int, kind: str, keys: list[str]
) -> list[HrRecord]:
    """The claims or loans a month settles, held for the change."""
    if not keys:
        return []
    rows = (
        await db.scalars(
            select(HrRecord)
            .where(HrRecord.tenant_id == tenant_id, HrRecord.kind == kind, HrRecord.key.in_(keys))
            .order_by(HrRecord.id)
            .with_for_update()
        )
    ).all()
    for row in rows:
        row.version += 1
        row.updated_by = user_id
        row.updated_at = datetime.now(UTC)
    return list(rows)


async def _keep(
    db: AsyncSession, tenant_id: int, month: date, user_id: int, made: payroll.Month
) -> list[payroll.Line]:
    """Keeps the month's payslips and settles the claims and loans on them."""
    kept = await payroll.keep(db, tenant_id, month, user_id, made.slips)
    for row in await _settle(db, tenant_id, user_id, "expense", made.claims):
        row.data = {**row.data, "status": "paid", "paidWithMonth": f"{month:%Y-%m}"}
    for row in await _settle(db, tenant_id, user_id, "loan", list(made.loans)):
        repaid = payroll.rupees(row.data.get("totalRepaid")) + made.loans[row.key]
        closed = repaid >= payroll.rupees(row.data.get("amount"))
        row.data = {
            **row.data,
            "totalRepaid": repaid,
            "status": "closed" if closed else "repaying",
        }
    await db.flush()
    return [payroll.line_of(item) for item in kept]


async def _give_back(
    db: AsyncSession, tenant_id: int, user_id: int, month: date, data: dict[str, Any]
) -> None:
    """Opening a locked month again: its payslips go, its claims and instalments are due again."""
    loans = {str(key): int(value) for key, value in (data.get("loans") or {}).items()}
    for row in await _settle(db, tenant_id, user_id, "expense", data.get("claims") or []):
        if row.data.get("paidWithMonth") == f"{month:%Y-%m}":
            kept = {k: v for k, v in row.data.items() if k != "paidWithMonth"}
            row.data = {**kept, "status": "approved"}
    for row in await _settle(db, tenant_id, user_id, "loan", list(loans)):
        repaid = max(0, payroll.rupees(row.data.get("totalRepaid")) - loans[row.key])
        row.data = {
            **row.data,
            "totalRepaid": repaid,
            "status": "repaying" if repaid else "disbursed",
        }
    await db.execute(
        delete(HrPayslip).where(HrPayslip.tenant_id == tenant_id, HrPayslip.month == month)
    )
    await db.flush()


async def view(db: AsyncSession, actor: Actor, month: date) -> schemas.PayrollMonthOut:
    """A month's payroll for HR: as it was locked, or as its records make it now."""
    from janus_api.finance import service as finance
    from janus_api.org import service as org

    tenant_id = actor.session.tenant_id
    row = await _row(db, tenant_id, month)
    data = row.data if row else {}
    status = str(data.get("status") or "none")
    kept = await payroll.stored(db, tenant_id, month)
    if kept or status == "locked":
        lines = [payroll.line_of(item) for item in kept]
        digest = str(data.get("digest") or "")
    else:
        made = await payroll.work_out(db, tenant_id, month)
        lines, digest = [payroll.line_of(item) for item in made.slips], made.digest
    earlier = {
        item.employee_key: item.net_paise // 100
        for item in await payroll.stored(db, tenant_id, _previous(month))
    }
    on_slips = {line.key for line in lines}
    missing = []
    if status != "locked" and not kept:
        for person in await payroll.people(db, tenant_id):
            paid, _ = person.days(month)
            if person.key not in on_slips and paid and person.salary_for(month) <= 0:
                missing.append(person.name)
    alone = not await org.someone_else_holds(db, tenant_id, actor.user.id, "hr:manage")
    return schemas.PayrollMonthOut(
        month=f"{month:%Y-%m}",
        status=status if status in schemas.RUN_STATUSES else "none",
        lines=[
            schemas.PayrollLineOut(**line_out(line).model_dump(), previousNet=earlier.get(line.key))
            for line in lines
        ],
        withoutPay=missing,
        mayApprove=status == "review" and (data.get("preparedBy") != actor.user.id or alone),
        changedSinceApproval=status == "approved" and digest != data.get("digest"),
        posted=await finance.payroll_posted(db, tenant_id, month),
        steps=[schemas.PayrollStepOut.model_validate(step) for step in data.get("steps") or []],
    )


def line_out(line: payroll.Line) -> schemas.PayLineOut:
    return schemas.PayLineOut(
        employeeId=line.key,
        name=line.name,
        paidDays=line.paid_days,
        totalDays=line.total_days,
        unpaidDays=line.unpaid_days,
        basic=line.basic,
        hra=line.hra,
        special=line.special,
        gross=line.gross,
        pf=line.pf,
        esi=line.esi,
        pt=line.pt,
        tds=line.tds,
        net=line.net,
        claims=line.claims,
        loan=line.loan,
        payable=line.payable,
        pan=line.pan,
        uan=line.uan,
        bank=line.bank,
        note=line.note or None,
    )


FROM: dict[str, tuple[str, ...]] = {
    "start": ("none",),
    "submit": ("draft",),
    "return": ("review", "approved"),
    "approve": ("review",),
    "lock": ("approved",),
    "reopen": ("locked",),
}
TO = {
    "start": "draft",
    "submit": "review",
    "return": "draft",
    "approve": "approved",
    "lock": "locked",
    "reopen": "draft",
}


async def step(
    db: AsyncSession, actor: Actor, month: date, action: schemas.PayrollAction, reason: str
) -> schemas.PayrollMonthOut:
    """Moves a month one step on, or says why it cannot move."""
    from janus_api.finance import service as finance
    from janus_api.org import service as org

    tenant_id, user = actor.session.tenant_id, actor.user
    await _lock(db, tenant_id)
    _ended(month)
    row = await _row(db, tenant_id, month)
    data = dict(row.data) if row else {}
    status = str(data.get("status") or "none")
    if status not in FROM[action]:
        raise ApiError("payroll_moved", "This month's payroll has moved on. See it again.", 409)
    if action in ("return", "reopen") and len(reason.strip()) < 5:
        raise ApiError("reason_needed", "Say why, in a few words.", 422)
    changes: dict[str, Any] = {"status": TO[action]}
    if action == "reopen":
        if actor.role != "owner":
            raise ApiError("owner_only", "Only the Owner opens a locked payroll again.", 403)
        if await finance.payroll_posted(db, tenant_id, month):
            raise ApiError("payroll_posted", "This month's salaries are already in the books.", 409)
        later = await db.scalar(
            select(HrPayslip.id)
            .where(HrPayslip.tenant_id == tenant_id, HrPayslip.month > month)
            .limit(1)
        )
        if later is not None:
            raise ApiError(
                "later_month_locked",
                "A later month is locked, and its tax was worked out from this one.",
                409,
            )
        await _give_back(db, tenant_id, user.id, month, data)
        changes |= {"claims": [], "loans": {}, "digest": ""}
    made = await payroll.work_out(db, tenant_id, month)
    lines = [payroll.line_of(item) for item in made.slips]
    if action in ("start", "submit", "approve", "lock") and not lines:
        raise ApiError(
            "no_salaries", "Nobody has pay on record for this month. Add salaries first.", 422
        )
    if action == "submit":
        changes["preparedBy"] = user.id
    if (
        action == "approve"
        and data.get("preparedBy") == user.id
        and await org.someone_else_holds(db, tenant_id, user.id, "hr:manage")
    ):
        raise ApiError(
            "second_person", "Someone other than the person who sent it must approve it.", 403
        )
    if action == "approve":
        changes["digest"] = made.digest
    if action == "lock":
        if made.digest != data.get("digest"):
            raise ApiError(
                "payroll_changed",
                "Pay, leave or claims changed after this was approved. Send it back, check the "
                "figures and have it approved again.",
                409,
            )
        lines = await _keep(db, tenant_id, month, user.id, made)
        changes |= {"claims": made.claims, "loans": made.loans}
    changes["steps"] = [
        *(data.get("steps") or []),
        {
            "action": action,
            "by": user.name,
            "at": datetime.now(UTC).isoformat(),
            "reason": reason.strip()[:300],
        },
    ]
    await _write(db, tenant_id, month, user.id, row, lines, changes)
    return await view(db, actor, month)


async def run_now(
    db: AsyncSession, tenant_id: int, month: date, user_id: int
) -> list[payroll.Line]:
    """The Portfolio's posting of a finished month: the payslips HR locked, or, where HR has not
    started the month, the month run and locked in one go. A month HR is still working on is not
    taken out of their hands."""
    await _lock(db, tenant_id)
    row = await _row(db, tenant_id, month)
    kept = await payroll.stored(db, tenant_id, month)
    if kept:
        return [payroll.line_of(item) for item in kept]
    # A month locked before payslips were kept has a record and no slips: it is run now.
    if row is not None and row.data.get("status") != "locked":
        raise ApiError(
            "payroll_open",
            "HR is still working on this month's payroll. Lock it in HR & People first.",
            409,
        )
    made = await payroll.work_out(db, tenant_id, month)
    if not made.slips:
        return []
    lines = await _keep(db, tenant_id, month, user_id, made)
    await _write(
        db,
        tenant_id,
        month,
        user_id,
        row,
        lines,
        {
            "status": "locked",
            "digest": made.digest,
            "claims": made.claims,
            "loans": made.loans,
            "steps": [
                *((row.data.get("steps") or []) if row else []),
                {
                    "action": "posted",
                    "by": "Portfolio",
                    "at": datetime.now(UTC).isoformat(),
                    "reason": "Run and posted to the books from the Portfolio.",
                },
            ],
        },
    )
    return lines


async def payslips(db: AsyncSession, tenant_id: int, employee: str) -> list[schemas.PayslipOut]:
    """One person's payslips, newest first: only months that are locked have any."""
    rows = (
        await db.scalars(
            select(HrPayslip)
            .where(HrPayslip.tenant_id == tenant_id, HrPayslip.employee_key == employee)
            .order_by(HrPayslip.month.desc())
            .limit(120)
        )
    ).all()
    return [
        schemas.PayslipOut(
            month=f"{row.month:%Y-%m}", **line_out(payroll.line_of(row)).model_dump()
        )
        for row in rows
    ]


async def settlement(
    db: AsyncSession, tenant_id: int, employee: str, last_day: date
) -> schemas.SettlementOut:
    """The pay side of someone's final settlement: their last month as payroll makes it, whether it
    was already paid, and what they still owe on loans."""
    month = last_day.replace(day=1)
    kept = [x for x in await payroll.stored(db, tenant_id, month) if x.employee_key == employee]
    if kept:
        line: payroll.Line | None = payroll.line_of(kept[0])
    else:
        made = await payroll.person_slip(db, tenant_id, employee, month, last_day)
        line = payroll.line_of(made) if made else None
    loans = (
        await db.scalars(
            select(HrRecord.data).where(
                HrRecord.tenant_id == tenant_id,
                HrRecord.kind == "loan",
                HrRecord.subject == employee,
                HrRecord.data["status"].astext.in_(("disbursed", "repaying")),
            )
        )
    ).all()
    claims = (
        await db.scalars(
            select(HrRecord.data).where(
                HrRecord.tenant_id == tenant_id,
                HrRecord.kind == "expense",
                HrRecord.subject == employee,
                HrRecord.data["status"].astext == "approved",
            )
        )
    ).all()
    return schemas.SettlementOut(
        month=f"{month:%Y-%m}",
        line=line_out(line) if line else None,
        paidInPayroll=bool(kept),
        loanOutstanding=sum(
            max(0, payroll.rupees(x.get("amount")) - payroll.rupees(x.get("totalRepaid")))
            for x in loans
        ),
        claimsApproved=sum(payroll.rupees(x.get("amount")) for x in claims),
    )
