"""What a month's payroll owes the government: provident fund, ESI, professional tax and TDS.

Nothing here is worked out a second time. The figures start from the month's payslips (as locked, or
as HR's records make them now), and add what the employer pays on top. Filings are the company's one
register, the same the Portfolio shows, so one recorded in either place is recorded in both.

Employer's side, on the same provident fund wages (basic, up to ₹15,000): 12% split into 8.33% for
the pension scheme and the rest for the fund, 0.5% insurance (EDLI), and 0.5% administration
charges with a ₹500 minimum for the company. ESI is 3.25% from the employer.
"""

import math
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.calendar import today_in
from janus_api.hr import payroll, runs, schemas
from janus_api.hr.models import HrPayslip, HrRecord

EPS_RATE = Decimal("0.0833")
EDLI_RATE = ADMIN_RATE = Decimal("0.005")
ADMIN_MINIMUM = 500
ESI_EMPLOYER_RATE = Decimal("0.0325")
STATE_CODES = {"Karnataka": "KA", "Maharashtra": "MH"}


def provident_fund(line: schemas.PayLineOut) -> schemas.StatutoryPfOut | None:
    if line.pf <= 0:
        return None
    wages = min(line.basic, payroll.PF_WAGE_CEILING)
    eps = payroll._round(wages * EPS_RATE)
    return schemas.StatutoryPfOut(
        wages=wages,
        employee=line.pf,
        employer=line.pf - eps,
        eps=eps,
        edli=payroll._round(wages * EDLI_RATE),
        admin=payroll._round(wages * ADMIN_RATE),
    )


def _pf_total(rows: list[schemas.StatutoryPfOut]) -> schemas.StatutoryPfOut:
    """The challan's own sums: EPFO charges insurance and administration on the total wages."""
    wages = sum(x.wages for x in rows)
    return schemas.StatutoryPfOut(
        wages=wages,
        employee=sum(x.employee for x in rows),
        employer=sum(x.employer for x in rows),
        eps=sum(x.eps for x in rows),
        edli=payroll._round(wages * EDLI_RATE),
        admin=max(ADMIN_MINIMUM, payroll._round(wages * ADMIN_RATE)) if rows else 0,
    )


def employer_esi(line: schemas.PayLineOut) -> int:
    return math.ceil(line.gross * ESI_EMPLOYER_RATE) if line.esi else 0


def _branch(person: dict[str, Any]) -> str:
    return str(person.get("branch") or person.get("location") or "")


def _branches(records: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {key: _branch(person) for key, person in records.items()}


def owed(lines: list[schemas.PayLineOut], branches: dict[str, str]) -> dict[str, int]:
    """What a month's payslips make due, by filing code, leaving out what is nothing."""
    due = {"pf": 0, "esi": 0, "tds": 0, "ptka": 0, "ptmh": 0}
    for line in lines:
        due["esi"] += line.esi + employer_esi(line)
        due["tds"] += line.tds or 0
        state = payroll.tax_state(branches.get(line.employeeId, ""))
        if state and line.pt:
            due[f"pt{STATE_CODES[state].lower()}"] += line.pt
    pf = _pf_total([row for line in lines if (row := provident_fund(line))])
    due["pf"] = pf.employee + pf.employer + pf.eps + pf.edli + pf.admin
    return {code: amount for code, amount in due.items() if amount > 0}


async def _employees(db: AsyncSession, tenant_id: int) -> dict[str, dict[str, Any]]:
    rows = await db.scalars(
        select(HrRecord).where(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee")
    )
    return {row.key: row.data for row in rows.all()}


async def _filings(
    db: AsyncSession, tenant_id: int, months: dict[date, dict[str, int]]
) -> list[schemas.StatutoryFilingOut]:
    """The filings of these months, each with what its payroll makes due."""
    # Here, not at the top: the Portfolio reads HR's figures.
    from janus_api.portfolio import overview as portfolio

    found = await portfolio.payroll_filings(
        db, tenant_id, {month: list(amounts) for month, amounts in months.items()}
    )
    out = []
    for item in found:
        code, _, period = item.key.partition("_")
        out.append(
            schemas.StatutoryFilingOut(
                key=item.key,
                label=item.label,
                month=period,
                dueOn=item.due_on,
                status=item.status,
                amount=months[runs.month_of(period)].get(code, 0),
                filedOn=item.filed_on,
                acknowledgement=item.acknowledgement,
                paid=item.paid,
                filedBy=item.filed_by,
            )
        )
    return out


async def recent(db: AsyncSession, actor: Actor) -> schemas.StatutoryFilingsOut:
    """The payroll filings of the last year: every month locked in Janus, the month just over and
    the one running now. An earlier month with no payroll in Janus is shown only for a filing on
    record, as Janus cannot tell what it owed."""
    tenant_id = actor.session.tenant_id
    current = today_in("Asia/Kolkata").replace(day=1)
    first = current.replace(year=current.year - 1)
    branches = _branches(await _employees(db, tenant_id))
    kept: dict[date, list[schemas.PayLineOut]] = {}
    rows = await db.scalars(
        select(HrPayslip).where(HrPayslip.tenant_id == tenant_id, HrPayslip.month >= first)
    )
    for row in rows.all():
        kept.setdefault(row.month, []).append(runs.line_out(payroll.line_of(row)))
    months: dict[date, dict[str, int]] = {}
    last = (current - timedelta(days=1)).replace(day=1)
    month = first
    while month <= current:
        lines = kept.get(month, [])
        if not lines and month in (last, current):
            made = await payroll.preview(db, tenant_id, month)
            lines = [runs.line_out(payroll.line_of(item)) for item in made]
        months[month] = owed(lines, branches)
        month = (month + timedelta(days=31)).replace(day=1)
    return schemas.StatutoryFilingsOut(
        filings=await _filings(db, tenant_id, months),
        lockedMonths=[f"{item:%Y-%m}" for item in sorted(kept)],
    )


async def _year(
    db: AsyncSession, tenant_id: int, month: date
) -> tuple[dict[str, tuple[int, int]], list[schemas.StatutoryQuarterOut]]:
    """The financial year's locked payslips: each person's (gross, TDS) before this month, and the
    TDS of each quarter with how many of its months are locked."""
    start = payroll.fy_start(month)
    rows = (
        await db.scalars(
            select(HrPayslip).where(
                HrPayslip.tenant_id == tenant_id,
                HrPayslip.month >= start,
                HrPayslip.month < date(start.year + 1, 4, 1),
            )
        )
    ).all()
    before: dict[str, tuple[int, int]] = {}
    tds = [0, 0, 0, 0]
    locked: list[set[date]] = [set(), set(), set(), set()]
    for row in rows:
        amount = (row.tds_paise or 0) // 100
        quarter = (row.month.month - 4) % 12 // 3
        tds[quarter] += amount
        locked[quarter].add(row.month)
        if row.month < month:
            gross, deducted = before.get(row.employee_key, (0, 0))
            before[row.employee_key] = (gross + row.gross_paise // 100, deducted + amount)
    return before, [
        schemas.StatutoryQuarterOut(quarter=n + 1, tds=tds[n], monthsLocked=len(locked[n]))
        for n in range(4)
    ]


async def view(db: AsyncSession, actor: Actor, month: date) -> schemas.StatutoryMonthOut:
    tenant_id = actor.session.tenant_id
    run = await runs.view(db, actor, month)
    records = await _employees(db, tenant_id)
    before, quarters = await _year(db, tenant_id, month)
    out, pf_rows = [], []
    for line in run.lines:
        person = records.get(line.employeeId, {})
        branch = _branch(person)
        state = payroll.tax_state(branch)
        pf = provident_fund(line)
        if pf:
            pf_rows.append(pf)
        gross, deducted = before.get(line.employeeId, (0, 0))
        out.append(
            schemas.StatutoryLineOut(
                employeeId=line.employeeId,
                name=line.name,
                paidDays=line.paidDays,
                totalDays=line.totalDays,
                unpaidDays=line.unpaidDays,
                gross=line.gross,
                # The number on the payslip, or the one added to the record since.
                uan=line.uan or str(person.get("uan") or "").strip() or None,
                esiNumber=str(person.get("esiNumber") or "").strip() or None,
                pan=line.pan or str(person.get("pan") or "").strip() or None,
                pf=pf,
                esi=line.esi,
                esiEmployer=employer_esi(line),
                pt=line.pt,
                branch=branch,
                ptState=state,
                tds=line.tds,
                grossThisYear=gross + line.gross,
                tdsThisYear=deducted + (line.tds or 0),
            )
        )
    amounts = {month: owed(list(run.lines), _branches(records))}
    return schemas.StatutoryMonthOut(
        month=run.month,
        status=run.status,
        lines=out,
        pfTotal=_pf_total(pf_rows),
        quarters=quarters,
        filings=await _filings(db, tenant_id, amounts),
    )
