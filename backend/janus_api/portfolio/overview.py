"""What other modules may read about the company itself. Read only."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.portfolio.compliance import plan as compliance
from janus_api.portfolio.models import CompanyRegistration, ComplianceProfile
from janus_api.portfolio.schemas import BusinessModel, CompliancePlan, Registration

__all__ = ["BusinessModel", "Registration", "Seller", "filing_gaps", "registration", "seller"]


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
