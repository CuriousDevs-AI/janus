"""The company's own record, kept in one place for Business Management and the Portfolio alike.

Identity lives on the tenant (name, kind of business, industry, size, timezone, financial year,
working hours). Legal, tax and contact details live in company_registrations, the record the
Portfolio's compliance reads. This page reads and writes both, under one rule: only the Owner
changes the name, kind of business, industry and size; whoever manages settings changes the rest.

Locations (offices, warehouses, branches) are typed rows with their own GSTIN, checked here.
"""

from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Request, Response
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.org import gstin as gst
from janus_api.org.models import CompanyLocation, Tenant
from janus_api.org.schemas import (
    BusinessHours,
    DateFormat,
    NumberLocale,
    date_format,
    number_locale,
)
from janus_api.org.schemas import (
    business_hours_of as _hours,
)
from janus_api.org.service import membership
from janus_api.portfolio import schemas as portfolio
from janus_api.portfolio.compliance import plan as compliance
from janus_api.portfolio.models import CompanyRegistration, ComplianceProfile

router = APIRouter(tags=["Company profile"])
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]

# What only the Owner may change: who the company is.
OWNER_FIELDS = ("name", "industry", "companySize", "businessModel")
OWNER_ONLY = "Only the Owner can change the company's name, kind of business, industry and size."


async def lock_tenant(db: AsyncSession, tenant_id: int) -> Tenant:
    """The company's row, locked, so two saves (or two new locations) happen one after another.
    The route has already checked the permission, including one given as extra access."""
    tenant = await db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    return tenant


async def is_owner(db: AsyncSession, user_id: int, tenant_id: int) -> bool:
    _, role = await membership(db, user_id, tenant_id)
    return role.name == "owner" and role.tenant_id is None


async def guard_identity(
    db: AsyncSession, tenant: Tenant, user_id: int, wanted: dict[str, object]
) -> None:
    """Refuses a change to the name, kind of business, industry or size unless by the Owner.
    Sending a field unchanged (a form that saves everything) is not a change."""
    current = {
        "name": tenant.name,
        "industry": tenant.industry,
        "companySize": tenant.company_size,
        "businessModel": tenant.business_model,
    }
    changed = [key for key in OWNER_FIELDS if key in wanted and wanted[key] != current[key]]
    if changed and not await is_owner(db, user_id, tenant.id):
        raise ApiError("owner_only", OWNER_ONLY, 403)


# --- The profile ---------------------------------------------------------------------------


class CompanyProfileOut(BaseModel):
    id: str
    name: str
    businessModel: str
    industry: str
    companySize: str
    country: str
    timezone: str
    fiscalYearStart: str
    businessHours: BusinessHours
    # How dates and numbers are written across the app. Currency is shown, not chosen: the books,
    # GST and payroll are kept in rupees.
    dateFormat: str
    defaultLanguage: str
    currency: str
    # None for someone who does not manage settings: tax and legal details are not theirs to see.
    registration: portfolio.Registration | None
    # Set with the GST returns in Portfolio → Compliance, shown here.
    gstin: str | None
    # What the filings need and the record lacks, in words.
    missing: list[str]
    canEdit: bool
    canRename: bool


class CompanyProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]
        | None
    ) = None
    businessModel: portfolio.BusinessModel | None = None
    industry: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    companySize: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = (
        None
    )
    country: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    timezone: str | None = None
    fiscalYearStart: Literal["01-01", "04-01", "07-01", "10-01"] | None = None
    businessHours: BusinessHours | None = None
    dateFormat: DateFormat | None = None
    defaultLanguage: NumberLocale | None = None
    # The whole registration as the form shows it; the same checks as the Portfolio's editor.
    registration: portfolio.Registration | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Unknown timezone") from error
        return value


async def _registration_row(db: AsyncSession, tenant_id: int) -> CompanyRegistration | None:
    row: CompanyRegistration | None = await db.scalar(
        select(CompanyRegistration).where(CompanyRegistration.tenant_id == tenant_id)
    )
    return row


async def _gstin_and_missing(
    db: AsyncSession, tenant_id: int, registration: portfolio.Registration | None
) -> tuple[str | None, list[str]]:
    """The GSTIN on the filing plan and what this one company's record lacks. Only this company is
    read: the Portfolio summary computes every company and is far too heavy for this page."""
    profile = await db.scalar(
        select(ComplianceProfile).where(ComplianceProfile.tenant_id == tenant_id)
    )
    plan = (
        portfolio.CompliancePlan(
            gstin=profile.gstin,
            gstFiling=profile.gst_filing,
            tds=profile.tds,
            pfEsi=profile.pf_esi,
            company=profile.company,
        )
        if profile
        else portfolio.CompliancePlan()
    )
    gaps = compliance.gaps(plan, registration, 0, False)
    return plan.gstin, [gap.text for gap in gaps if gap.kind == "missing"]


async def read_profile(db: AsyncSession, actor: Actor) -> CompanyProfileOut:
    tenant_id = actor.session.tenant_id
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    can_edit = "settings:manage" in actor.permissions
    registration = compliance.registration_out(await _registration_row(db, tenant_id))
    gstin, missing = await _gstin_and_missing(db, tenant_id, registration)
    return CompanyProfileOut(
        id=str(tenant.id),
        name=tenant.name,
        businessModel=tenant.business_model or "",
        industry=tenant.industry,
        companySize=tenant.company_size,
        country=tenant.country or "India",
        timezone=tenant.timezone,
        fiscalYearStart=tenant.fiscal_year_start or "04-01",
        businessHours=_hours(tenant.business_hours),
        dateFormat=date_format(tenant.date_format),
        defaultLanguage=number_locale(tenant.default_language),
        currency=tenant.currency or "INR",
        registration=registration if can_edit else None,
        gstin=gstin if can_edit else None,
        missing=missing if can_edit else [],
        canEdit=can_edit,
        canRename=await is_owner(db, actor.user.id, tenant_id),
    )


@router.get("/organization/profile", response_model=CompanyProfileOut)
async def get_profile(actor: CurrentActor, db: Db) -> CompanyProfileOut:
    """The company's record. Everyone sees who the company is; tax and legal details are shown
    to those who manage settings."""
    return await read_profile(db, actor)


@router.patch("/organization/profile", response_model=CompanyProfileOut)
async def update_profile(
    data: CompanyProfileUpdate, actor: SettingsManager, db: Db, request: Request
) -> CompanyProfileOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    tenant = await lock_tenant(db, tenant_id)
    sent = data.model_dump(exclude_unset=True)
    await guard_identity(db, tenant, user_id, sent)
    columns = {
        "name": "name",
        "businessModel": "business_model",
        "industry": "industry",
        "companySize": "company_size",
        "country": "country",
        "timezone": "timezone",
        "fiscalYearStart": "fiscal_year_start",
        "dateFormat": "date_format",
        "defaultLanguage": "default_language",
    }
    changed: list[str] = []
    for key, column in columns.items():
        if key in sent and sent[key] is not None and getattr(tenant, column) != sent[key]:
            setattr(tenant, column, sent[key])
            changed.append(key)
    if data.businessHours is not None and data.businessHours != _hours(tenant.business_hours):
        tenant.business_hours = {**(tenant.business_hours or {}), **data.businessHours.model_dump()}
        changed.append("businessHours")
    if data.registration is not None:
        reg = data.registration
        row = await _registration_row(db, tenant_id)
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
        changed.append("registration")
    if changed:
        record(
            db,
            "organization.profile_updated",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=request_ip(request),
            details={"fields": ",".join(sorted(changed))},
        )
        if "name" in changed:
            record(
                db,
                "organization.renamed",
                tenant_id=tenant_id,
                user_id=user_id,
                ip=request_ip(request),
                details={"name": tenant.name},
            )
    await db.flush()
    from janus_api.portfolio.summary import invalidate_summary

    invalidate_summary(user_id)
    return await read_profile(db, actor)


# --- Locations -----------------------------------------------------------------------------

LocationKind = Literal["office", "warehouse", "branch"]


def _blank_to_none(value: object) -> object:
    if isinstance(value, str):
        value = value.strip()
        return value.upper() or None
    return value


Gstin = Annotated[str | None, BeforeValidator(_blank_to_none)]
StateCode = Annotated[str | None, BeforeValidator(_blank_to_none)]


class LocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    kind: LocationKind
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=400)] = ""
    city: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    stateCode: StateCode = Field(default=None, pattern=r"^[0-9]{2}$")
    pincode: Annotated[str | None, BeforeValidator(_blank_to_none)] = Field(
        default=None, pattern=r"^[1-9][0-9]{5}$"
    )
    gstin: Gstin = None
    primary: bool = False


class LocationOut(BaseModel):
    id: int
    name: str
    kind: LocationKind
    address: str
    city: str
    stateCode: str | None
    state: str | None
    pincode: str | None
    gstin: str | None
    primary: bool
    updatedAt: datetime


def _out(row: CompanyLocation) -> LocationOut:
    return LocationOut(
        id=row.ref,
        name=row.name,
        kind=row.kind,  # type: ignore[arg-type]
        address=row.address,
        city=row.city,
        stateCode=row.state_code,
        state=gst.REGISTRABLE.get(row.state_code) if row.state_code else None,
        pincode=row.pincode,
        gstin=row.gstin,
        primary=row.is_primary,
        updatedAt=row.updated_at,
    )


def _checked(data: LocationIn) -> tuple[str | None, str | None]:
    """The state code and GSTIN to keep. A GSTIN names its state: with no state chosen, it gives
    it; with one chosen, they must agree."""
    state = data.stateCode
    if state is not None and state not in gst.REGISTRABLE:
        raise ApiError("invalid_state", f"{state} is not a GST state code.", 422)
    if data.gstin:
        problem = gst.problem(data.gstin, state)
        if problem:
            raise ApiError("invalid_gstin", problem, 422)
        state = state or data.gstin[:2]
    return state, data.gstin


async def _rows(db: AsyncSession, tenant_id: int) -> list[CompanyLocation]:
    return list(
        (
            await db.scalars(
                select(CompanyLocation)
                .where(CompanyLocation.tenant_id == tenant_id, CompanyLocation.removed_at.is_(None))
                .order_by(CompanyLocation.is_primary.desc(), CompanyLocation.ref)
            )
        ).all()
    )


async def _row(db: AsyncSession, tenant_id: int, ref: int) -> CompanyLocation:
    row = await db.scalar(
        select(CompanyLocation)
        .where(
            CompanyLocation.tenant_id == tenant_id,
            CompanyLocation.ref == ref,
            CompanyLocation.removed_at.is_(None),
        )
        .with_for_update()
    )
    if row is None:
        raise ApiError("not_found", "Location not found.", 404)
    return row


async def _save(
    db: AsyncSession, tenant_id: int, row: CompanyLocation, data: LocationIn, *, new: bool = False
) -> None:
    state, gstin = _checked(data)
    if data.primary and not row.is_primary:
        # Only one primary: the one marked now takes over.
        await db.execute(
            update(CompanyLocation)
            .where(
                CompanyLocation.tenant_id == tenant_id,
                CompanyLocation.is_primary,
                CompanyLocation.removed_at.is_(None),
            )
            .values(is_primary=False)
        )
        await db.flush()
    row.name, row.kind, row.address, row.city = data.name, data.kind, data.address, data.city
    row.state_code, row.pincode, row.gstin = state, data.pincode, gstin
    row.is_primary = data.primary
    if new:
        db.add(row)
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as error:
        raise ApiError(
            "location_exists", "A location with this name already exists.", 409
        ) from error


@router.get("/organization/locations", response_model=list[LocationOut])
async def list_locations(actor: CurrentActor, db: Db) -> list[LocationOut]:
    """Every office, warehouse and branch, the primary first. Everyone in the company reads them:
    stock, people and invoices are kept against them."""
    return [_out(row) for row in await _rows(db, actor.session.tenant_id)]


@router.post("/organization/locations", response_model=LocationOut, status_code=201)
async def add_location(
    data: LocationIn, actor: SettingsManager, db: Db, request: Request
) -> LocationOut:
    tenant_id = actor.session.tenant_id
    await lock_tenant(db, tenant_id)
    ref = int(
        await db.scalar(
            select(func.coalesce(func.max(CompanyLocation.ref), 0)).where(
                CompanyLocation.tenant_id == tenant_id
            )
        )
        or 0
    )
    row = CompanyLocation(tenant_id=tenant_id, ref=ref + 1, created_by=actor.user.id)
    await _save(db, tenant_id, row, data, new=True)
    record(
        db,
        "organization.location_added",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"location": row.ref, "name": row.name, "kind": row.kind},
    )
    await db.refresh(row)
    return _out(row)


@router.patch("/organization/locations/{ref}", response_model=LocationOut)
async def update_location(
    ref: int, data: LocationIn, actor: SettingsManager, db: Db, request: Request
) -> LocationOut:
    tenant_id = actor.session.tenant_id
    await lock_tenant(db, tenant_id)
    row = await _row(db, tenant_id, ref)
    await _save(db, tenant_id, row, data)
    record(
        db,
        "organization.location_updated",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"location": row.ref, "name": row.name, "kind": row.kind},
    )
    await db.refresh(row)
    return _out(row)


@router.delete("/organization/locations/{ref}", status_code=204)
async def remove_location(ref: int, actor: SettingsManager, db: Db, request: Request) -> Response:
    """Removes a location from every list. Its number is never given to another location, so
    stock already recorded against it is never shown at a new one."""
    tenant_id = actor.session.tenant_id
    await lock_tenant(db, tenant_id)
    row = await _row(db, tenant_id, ref)
    record(
        db,
        "organization.location_removed",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"location": row.ref, "name": row.name},
    )
    row.removed_at, row.is_primary = now(), False
    return Response(status_code=204)
