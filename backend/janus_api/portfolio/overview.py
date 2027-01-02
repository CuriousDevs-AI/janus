"""What other modules may read about the company itself, and HR's entries in its filing register."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.portfolio.compliance import due_dates
from janus_api.portfolio.compliance import plan as compliance
from janus_api.portfolio.models import CompanyRegistration, ComplianceFiling, ComplianceProfile
from janus_api.portfolio.periods import today_ist
from janus_api.portfolio.schemas import BusinessModel, CompliancePlan, Registration, RegistrationIn

if TYPE_CHECKING:
    from janus_api.auth.service import Actor

__all__ = [
    "BusinessModel",
    "Registration",
    "RegistrationIn",
    "Seller",
    "chat_as_read",
    "filing_gaps",
    "payroll_filings",
    "record_payroll_filing",
    "registration",
    "remove_payroll_filing",
    "seller",
]


@dataclass(frozen=True)
class Seller:
    """The company as on its own quotes: only what someone recorded, never guessed."""

    legal_name: str | None
    gstin: str | None
    address: str | None
    city: str | None
    state: str | None
    email: str | None
    phone: str | None


async def seller(db: AsyncSession, tenant_id: int) -> Seller:
    gstin = await db.scalar(
        select(ComplianceProfile.gstin).where(ComplianceProfile.tenant_id == tenant_id)
    )
    reg = await db.scalar(
        select(CompanyRegistration).where(CompanyRegistration.tenant_id == tenant_id)
    )
    return Seller(
        legal_name=reg.legal_name if reg else None,
        gstin=(gstin or "").strip().upper() or None,
        address=reg.registered_address if reg else None,
        city=reg.city if reg else None,
        state=reg.state if reg else None,
        email=reg.email if reg else None,
        phone=reg.phone if reg else None,
    )


async def registration(db: AsyncSession, tenant_id: int) -> Registration | None:
    """The company's registration details as the forms show them; None before any are saved."""
    row = await db.scalar(
        select(CompanyRegistration).where(CompanyRegistration.tenant_id == tenant_id)
    )
    return compliance.registration_out(row)


async def filing_gaps(
    db: AsyncSession, tenant_id: int, registration: Registration | None
) -> tuple[str | None, list[str]]:
    """The GSTIN on the filing plan and what this one company's record lacks, in words. Only this
    company is read: the Portfolio summary computes every company and is far too heavy for this."""
    profile = await db.scalar(
        select(ComplianceProfile).where(ComplianceProfile.tenant_id == tenant_id)
    )
    plan = (
        CompliancePlan(
            gstin=profile.gstin,
            gstFiling=profile.gst_filing,
            tds=profile.tds,
            pfEsi=profile.pf_esi,
            company=profile.company,
        )
        if profile
        else CompliancePlan()
    )
    gaps = compliance.gaps(plan, registration, 0, False)
    return plan.gstin, [gap.text for gap in gaps if gap.kind == "missing"]


@dataclass(frozen=True)
class PayrollFiling:
    key: str
    label: str
    due_on: date
    status: Literal["filed", "overdue", "due_soon", "upcoming"]
    filed_on: date | None
    acknowledgement: str | None
    # In rupees, where someone recorded it.
    paid: int | None
    filed_by: str | None


def _payroll_dues(month: date) -> dict[str, due_dates.Due]:
    """A month's payroll filings by their code (pf, esi, tds, ptka, ptmh)."""
    found = {}
    for state in ("KA", "MH"):
        rules = due_dates.Profile("none", tds=True, pf_esi=True, company=False, pt_state=state)
        for due in due_dates.dues(rules, month, month + timedelta(days=75)):
            code, _, period = due.key.partition("_")
            if period == f"{month:%Y-%m}" and code in ("pf", "esi", "tds", "ptka", "ptmh"):
                found[code] = due
    return found


async def payroll_filings(
    db: AsyncSession, tenant_id: int, months: dict[date, list[str]]
) -> list[PayrollFiling]:
    """Each month's payroll filings that apply (its codes) or are on record, soonest due first."""
    from janus_api.auth.models import User

    dues = [
        (due, code in codes)
        for month, codes in months.items()
        for code, due in _payroll_dues(month).items()
    ]
    rows = (
        await db.execute(
            select(ComplianceFiling, User.name)
            .outerjoin(User, User.id == ComplianceFiling.filed_by)
            .where(
                ComplianceFiling.tenant_id == tenant_id,
                ComplianceFiling.item_key.in_([due.key for due, _ in dues]),
            )
        )
    ).all()
    filed = {row.item_key: (row, name) for row, name in rows}
    today = today_ist()
    out = []
    for due, applies in dues:
        row, name = filed.get(due.key, (None, None))
        if row is None and not applies:
            continue
        out.append(
            PayrollFiling(
                key=due.key,
                label=due.label,
                due_on=due.due_on,
                status=due_dates.status(due.due_on, row is not None, today),
                filed_on=row.filed_on if row else None,
                acknowledgement=row.acknowledgement if row else None,
                paid=row.amount_paise // 100 if row and row.amount_paise is not None else None,
                filed_by=name,
            )
        )
    return sorted(out, key=lambda item: (item.due_on, item.key))


async def record_payroll_filing(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    key: str,
    *,
    filed_on: date,
    acknowledgement: str | None,
    paid: int | None,
    ip: str,
) -> None:
    """Puts a payroll filing HR made in the company's register. The caller has checked they run HR;
    one already there stays as it is, whoever recorded it."""
    from janus_api.portfolio.summary import invalidate_summary

    first = date.fromisoformat(f"{key.partition('_')[2]}-01")
    if not first <= filed_on <= today_ist():
        raise ApiError("invalid_date", "Choose a day from the month it is for up to today.", 422)
    added = await db.scalar(
        insert(ComplianceFiling)
        .values(
            tenant_id=tenant_id,
            item_key=key,
            filed_on=filed_on,
            filed_by=user_id,
            acknowledgement=acknowledgement,
            amount_paise=None if paid is None else paid * 100,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "item_key"])
        .returning(ComplianceFiling.id)
    )
    if added is None:
        raise ApiError("already_filed", "This filing is already recorded. See it again.", 409)
    record(
        db,
        "portfolio.filing_marked",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"item": key},
    )
    invalidate_summary(user_id)


async def remove_payroll_filing(
    db: AsyncSession, tenant_id: int, user_id: int, key: str, *, ip: str
) -> None:
    from janus_api.portfolio.summary import invalidate_summary

    row = await db.scalar(
        select(ComplianceFiling).where(
            ComplianceFiling.tenant_id == tenant_id, ComplianceFiling.item_key == key
        )
    )
    if row is None:
        raise ApiError("not_found", "This filing is not on record.", 404)
    await db.delete(row)
    record(
        db,
        "portfolio.filing_unmarked",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"item": key},
    )
    invalidate_summary(user_id)


async def chat_as_read(
    db: AsyncSession, actor: "Actor", turns: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A Business or department chat's saved turns (ai/chats) as their answers read live for this
    reader now. Those are Portfolio answers: a deal's value is never given to someone whose CRM
    role hides it (deals are counted), but the books' figures are, so only deal-value rupees and
    report columns go, with hidden phones and emails. A model's answer reads as given while no
    field is hidden from them that was not when it was given (it was not told deal values then
    either), else as `crm.ASK_AGAIN` (`crm.saved_turn`). The stored turns are not changed."""
    # Here, not at the top: org reads this module, and the reports read org.
    from janus_api.crm import overview as crm
    from janus_api.portfolio import reports

    hidden = await crm.hidden_for(db, actor.session.tenant_id, actor.user.id)
    out = []
    for saved in turns:
        turn, as_given = crm.saved_turn(saved, hidden)
        meta = turn["meta"]
        if "amount" in hidden and isinstance(meta.get("report"), dict):
            meta["report"] = reports.kept_without_deal_value(meta["report"])
        shut = hidden - {"amount"} if as_given else hidden
        out.append(dict(crm.read_outside_crm(turn, shut)) if shut else turn)
    return out
