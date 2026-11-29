"""CRM product catalog: items a company sells, used as line items on deals and quotes."""

from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.crm import schemas
from janus_api.crm.models import CrmProduct


def _out(p: CrmProduct) -> schemas.ProductOut:
    return schemas.ProductOut(
        id=str(p.id),
        name=p.name,
        sku=p.sku,
        description=p.description,
        unitPrice=format(p.unit_price, ".2f"),
        unit=p.unit,
        hsn=p.hsn,
        taxPct=format(p.tax_pct, ".2f"),
        active=p.active,
        createdAt=p.created_at,
    )


ProductStatus = Literal["active", "inactive", "all"]
ProductKind = Literal["in-house", "external", "service"]
# Priced by time: a service. Marked as bought in: external. Everything else is the company's own.
SERVICE_UNITS = ("hour", "day", "month", "year")
EXTERNAL_WORDS = ("[external]", "third-party", "reseller")


def _filters(
    tenant_id: int, status: ProductStatus, q: str | None, kind: ProductKind | None
) -> list[Any]:
    where: list[Any] = [CrmProduct.tenant_id == tenant_id]
    if status != "all":
        where.append(CrmProduct.active.is_(status == "active"))
    text = (q or "").strip()
    if text:
        where.append(
            or_(
                CrmProduct.name.icontains(text, autoescape=True),
                CrmProduct.sku.icontains(text, autoescape=True),
                CrmProduct.description.icontains(text, autoescape=True),
                CrmProduct.hsn.icontains(text, autoescape=True),
            )
        )
    if kind is not None:
        service = CrmProduct.unit.in_(SERVICE_UNITS)
        words = func.lower(CrmProduct.name + " " + CrmProduct.description)
        external = or_(*(words.contains(w, autoescape=True) for w in EXTERNAL_WORDS))
        if kind == "service":
            where.append(service)
        elif kind == "external":
            where.extend((~service, external))
        else:
            where.extend((~service, ~external))
    return where


async def list_products(
    db: AsyncSession,
    tenant_id: int,
    *,
    status: ProductStatus = "active",
    q: str | None = None,
    kind: ProductKind | None = None,
    limit: int = 500,
    offset: int = 0,
) -> tuple[list[schemas.ProductOut], int]:
    """One page of the catalogue by name, and how many products match in all."""
    where = _filters(tenant_id, status, q, kind)
    total = int(await db.scalar(select(func.count()).select_from(CrmProduct).where(*where)) or 0)
    rows = await db.scalars(
        select(CrmProduct)
        .where(*where)
        .order_by(func.lower(CrmProduct.name), CrmProduct.id)
        .limit(limit)
        .offset(offset)
    )
    return [_out(p) for p in rows.all()], total


async def summary(db: AsyncSession, tenant_id: int) -> schemas.ProductSummaryOut:
    """Counts over the whole catalogue, not one page."""
    blank_sku = CrmProduct.sku.is_(None) | (CrmProduct.sku == "")
    blank_hsn = CrmProduct.hsn.is_(None) | (CrmProduct.hsn == "")
    total, active, no_sku, no_hsn, average = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(CrmProduct.active.is_(True)),
                func.count().filter(blank_sku),
                func.count().filter(blank_hsn),
                func.coalesce(func.avg(CrmProduct.unit_price), 0),
            ).where(CrmProduct.tenant_id == tenant_id)
        )
    ).one()
    return schemas.ProductSummaryOut(
        total=int(total),
        active=int(active),
        inactive=int(total) - int(active),
        missingSku=int(no_sku),
        missingHsn=int(no_hsn),
        averagePrice=format(Decimal(average).quantize(Decimal("0.01")), ".2f"),
    )


async def set_active(
    db: AsyncSession, tenant_id: int, user_id: int, ids: list[int], active: bool
) -> int:
    """Switch many products on or off in one go; returns how many changed."""
    changed = (
        await db.scalars(
            update(CrmProduct)
            .where(
                CrmProduct.tenant_id == tenant_id,
                CrmProduct.id.in_(ids),
                CrmProduct.active.is_not(active),
            )
            .values(active=active)
            .returning(CrmProduct.id)
        )
    ).all()
    if changed:
        record(
            db,
            "product.bulk_activated" if active else "product.bulk_deactivated",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"product_ids": sorted(changed), "count": len(changed)},
        )
    return len(changed)


async def create_product(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.ProductIn,
) -> schemas.ProductOut:
    p = CrmProduct(
        tenant_id=tenant_id,
        name=data.name.strip(),
        sku=data.sku.strip() if data.sku else None,
        description=data.description.strip(),
        unit_price=data.unitPrice,
        unit=data.unit.strip(),
        hsn=data.hsn,
        tax_pct=Decimal(data.taxPct),
    )
    db.add(p)
    await db.flush()
    record(
        db,
        "product.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"product_id": p.id, "name": p.name},
    )
    return _out(p)


async def update_product(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    product_id: int,
    data: schemas.ProductUpdate,
) -> schemas.ProductOut:
    p = await db.scalar(
        select(CrmProduct)
        .where(CrmProduct.tenant_id == tenant_id, CrmProduct.id == product_id)
        .with_for_update()
    )
    if p is None:
        raise ApiError("not_found", "Product not found.", 404)
    if data.name is not None:
        p.name = data.name.strip()
    if data.sku is not None:
        p.sku = data.sku.strip() or None
    if data.description is not None:
        p.description = data.description.strip()
    if data.unitPrice is not None:
        p.unit_price = data.unitPrice
    if data.unit is not None:
        p.unit = data.unit.strip()
    if data.taxPct is not None:
        p.tax_pct = Decimal(data.taxPct)
    if "hsn" in data.model_fields_set:
        p.hsn = data.hsn
    if data.active is not None:
        p.active = data.active
    await db.flush()
    record(
        db,
        "product.updated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"product_id": p.id, "name": p.name},
    )
    return _out(p)


async def delete_product(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    product_id: int,
) -> None:
    p = await db.scalar(
        select(CrmProduct)
        .where(CrmProduct.tenant_id == tenant_id, CrmProduct.id == product_id)
        .with_for_update()
    )
    if p is None:
        raise ApiError("not_found", "Product not found.", 404)
    p.active = False
    await db.flush()
    record(
        db,
        "product.deactivated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"product_id": p.id, "name": p.name},
    )
