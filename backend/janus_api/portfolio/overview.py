"""What other modules may read about the company itself. Read only."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.portfolio.models import CompanyRegistration, ComplianceProfile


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
