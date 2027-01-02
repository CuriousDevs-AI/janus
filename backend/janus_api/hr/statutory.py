"""What a month's payroll owes the government: provident fund, ESI, professional tax and TDS.

Nothing here is worked out a second time. The figures start from the month's payslips (as locked, or
as HR's records make them now), and add what the employer pays on top. Filings are the company's one
register, the same the Portfolio shows, so one recorded in either place is recorded in both.

Employer's side, on the same provident fund wages (basic, up to ₹15,000): 12% split into 8.33% for
the pension scheme and the rest for the fund, 0.5% insurance (EDLI), and 0.5% administration
charges with a ₹500 minimum for the company. ESI is 3.25% from the employer.
"""

import math
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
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
    # Here, not at the top: the Portfolio reads HR's figures.
    from janus_api.portfolio import overview as portfolio

    tenant_id = actor.session.tenant_id
    run = await runs.view(db, actor, month)
    records = {
        row.key: row.data
        for row in (
            await db.scalars(
                select(HrRecord).where(HrRecord.tenant_id == tenant_id, HrRecord.kind == "employee")
            )
        ).all()
    }
    before, quarters = await _year(db, tenant_id, month)
    out, pf_rows = [], []
    due = {"pf": 0, "esi": 0, "tds": 0, "ptka": 0, "ptmh": 0}
    for line in run.lines:
        person = records.get(line.employeeId, {})
        branch = str(person.get("branch") or person.get("location") or "")
        state = payroll.tax_state(branch)
        pf = provident_fund(line)
        if pf:
            pf_rows.append(pf)
        employer_esi = math.ceil(line.gross * ESI_EMPLOYER_RATE) if line.esi else 0
        due["esi"] += line.esi + employer_esi
        due["tds"] += line.tds or 0
        if state and line.pt:
            due[f"pt{STATE_CODES[state].lower()}"] += line.pt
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
                esiEmployer=employer_esi,
                pt=line.pt,
                branch=branch,
                ptState=state,
                tds=line.tds,
                grossThisYear=gross + line.gross,
                tdsThisYear=deducted + (line.tds or 0),
            )
        )
    total = _pf_total(pf_rows)
    due["pf"] = total.employee + total.employer + total.eps + total.edli + total.admin
    filings = await portfolio.payroll_filings(
        db, tenant_id, month, [code for code, amount in due.items() if amount > 0]
    )
    return schemas.StatutoryMonthOut(
        month=run.month,
        status=run.status,
        lines=out,
        pfTotal=total,
        quarters=quarters,
        filings=[
            schemas.StatutoryFilingOut(
                key=item.key,
                label=item.label,
                dueOn=item.due_on,
                status=item.status,
                amount=due[item.key.split("_")[0]],
                filedOn=item.filed_on,
                acknowledgement=item.acknowledgement,
                paid=item.paid,
                filedBy=item.filed_by,
            )
            for item in filings
        ],
    )
