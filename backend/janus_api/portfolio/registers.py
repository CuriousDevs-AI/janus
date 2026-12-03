"""A shared company's invoice and bill registers, read from the Portfolio by those who see its
money (Group finance among them), so every figure there can be traced to its documents. Reading
only: changing them stays in that company's own Finance."""

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.tenancy import set_context
from janus_api.finance.bills import BillOut, bill_page
from janus_api.finance.records import InvoiceOut, invoice_page
from janus_api.portfolio.access import enter_company


async def invoices(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    company_id: str,
    limit: int,
    after_id: int,
) -> list[InvoiceOut]:
    try:
        tenant_id = await enter_company(db, user_id, company_id, "portfolio:finance")
        return await invoice_page(db, tenant_id, limit, after_id)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)


async def bills(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    company_id: str,
    limit: int,
    after_id: int,
) -> list[BillOut]:
    try:
        tenant_id = await enter_company(db, user_id, company_id, "portfolio:finance")
        return await bill_page(db, tenant_id, limit, after_id)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
