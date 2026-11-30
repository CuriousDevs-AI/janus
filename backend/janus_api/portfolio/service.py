"""What other modules may change in the Portfolio: the company's registration record, which
Business Management's company page edits too."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.security import now
from janus_api.portfolio.models import CompanyRegistration
from janus_api.portfolio.schemas import Registration


async def save_registration(
    db: AsyncSession, tenant_id: int, user_id: int, reg: Registration
) -> None:
    """Writes the whole registration as the form shows it. The caller has checked who may, and
    records the change in its own words."""
    row = await db.scalar(
        select(CompanyRegistration).where(CompanyRegistration.tenant_id == tenant_id)
    )
    if row is None:
        row = CompanyRegistration(tenant_id=tenant_id, updated_by=user_id, directors=[])
        db.add(row)
    row.entity_type, row.legal_name, row.cin = reg.entityType, reg.legalName, reg.cin
    row.pan, row.tan, row.epf_code, row.esi_code = reg.pan, reg.tan, reg.epfCode, reg.esiCode
    row.pt_state, row.udyam, row.incorporated_on = reg.ptState, reg.udyam, reg.incorporatedOn
    row.registered_address = reg.registeredAddress
    row.website, row.email, row.phone = reg.website, reg.email, reg.phone
    row.city, row.state = reg.city, reg.state
    row.directors = [item.model_dump() for item in reg.directors]
    row.updated_by, row.updated_at = user_id, now()
