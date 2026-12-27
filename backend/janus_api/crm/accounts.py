"""Accounts: company customers and the people in them.

A company name typed on a person ("Gupta & Sons", "gupta  & sons") maps to one account, created on
first use, so a B2B customer's people, deals and billing details sit together. Everything here is
limited to the accounts whose people this person may see (CrmScope); totals count only what they
may see.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import false, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core import gst, paging
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.field_security import current, kept_text, searchable, text_like
from janus_api.crm.models import Contact, CrmAccount, Deal, Lead


def name_key(name: str) -> str:
    """How company names are compared: single spaces, lower case."""
    return " ".join(name.split()).lower()


async def account_for_company(
    db: AsyncSession, tenant_id: int, company: str, user_id: int | None = None
) -> int | None:
    """The account for this company name, created if it is new; None for an empty name."""
    if not company or not company.strip():
        return None
    key = name_key(company)
    created = await db.scalar(
        insert(CrmAccount)
        .values(
            tenant_id=tenant_id, name=" ".join(company.split()), name_key=key, created_by=user_id
        )
        .on_conflict_do_nothing(constraint="uq_crm_accounts_tenant_name")
        .returning(CrmAccount.id)
    )
    if created is not None:
        return created
    found: int | None = await db.scalar(
        select(CrmAccount.id).where(CrmAccount.tenant_id == tenant_id, CrmAccount.name_key == key)
    )
    return found


BILLING_COLUMNS = ("gstin", "place_of_supply", "payment_terms", "credit_limit")


def check_billing(data: schemas.AccountIn | schemas.ContactUpdate) -> None:
    """A GSTIN must be a real one (an Indian state code and the right check character) and a
    place of supply a state from the list; the reason is said in words a person can act on."""
    sent = data.model_fields_set
    if "gstin" in sent and data.gstin and data.gstin.strip():
        problem = gst.gstin_problem(data.gstin.strip().upper())
        if problem:
            raise ApiError("invalid_gstin", problem, 422)
    if "placeOfSupply" in sent and data.placeOfSupply and data.placeOfSupply.strip():
        if gst.state_name(data.placeOfSupply) is None:
            raise ApiError(
                "invalid_place_of_supply",
                f"{data.placeOfSupply.strip()} is not a state or union territory. "
                "Choose the place of supply from the list.",
                422,
            )


async def move_billing(
    db: AsyncSession, contact: Contact, before: int | None, after: int | None
) -> None:
    """Keep one billing profile (GSTIN, place of supply, terms, credit limit) per customer when a
    person changes company. An individual joining a company brings their details to it where
    the company has none; a person leaving a company leaves its details behind. Either way the
    person keeps no second copy."""
    if before == after:
        return
    if before is None and after is not None:
        account = await db.get(CrmAccount, after)
        if account is not None:
            for column in BILLING_COLUMNS:
                if getattr(account, column) is None and getattr(contact, column) is not None:
                    setattr(account, column, getattr(contact, column))
    for column in BILLING_COLUMNS:
        setattr(contact, column, None)


async def link_to_company(
    db: AsyncSession, tenant_id: int, contact: Contact, user_id: int | None
) -> None:
    """Put the person in the account their company name points to (or none)."""
    before = contact.account_id
    contact.account_id = await account_for_company(db, tenant_id, contact.company or "", user_id)
    await move_billing(db, contact, before, contact.account_id)


def _visible_contacts(scope: CrmScope) -> Any:
    """People with at least one lead this person may see."""
    return select(Lead.contact_id).where(*scope.leads())


def _aggregates(scope: CrmScope) -> Any:
    """Per account: people, open and won deals, last activity, over what this person may see."""
    open_deal = Deal.stage.not_in(("won", "lost"))
    return (
        select(
            Contact.account_id.label("account_id"),
            func.count(func.distinct(Contact.id)).label("contacts"),
            func.count(func.distinct(Deal.id)).filter(open_deal).label("open_deals"),
            func.coalesce(func.sum(Deal.amount).filter(open_deal), 0).label("open_value"),
            func.coalesce(func.sum(Deal.amount).filter(Deal.stage == "won"), 0).label("won_value"),
            func.max(Lead.last_activity_at).label("last_activity_at"),
        )
        .select_from(Contact)
        .join(Lead, (Lead.contact_id == Contact.id) & (Lead.tenant_id == Contact.tenant_id))
        .outerjoin(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
        .where(*scope.leads(), Contact.account_id.is_not(None))
        .group_by(Contact.account_id)
        .subquery()
    )


async def _names(db: AsyncSession) -> dict[int, str]:
    return {
        int(r.id): str(r.name)
        for r in await db.execute(text("SELECT id, name FROM app_member_names()"))
    }


def _row(account: CrmAccount, agg: Any, names: dict[int, str]) -> dict[str, Any]:
    return dict(
        id=str(account.id),
        name=account.name,
        gstin=account.gstin,
        ownerId=str(account.owner_id) if account.owner_id else None,
        ownerName=names.get(account.owner_id) if account.owner_id else None,
        contacts=int(agg.contacts or 0),
        openDeals=int(agg.open_deals or 0),
        openValue=format(Decimal(agg.open_value or 0), ".2f"),
        wonValue=format(Decimal(agg.won_value or 0), ".2f"),
        lastActivityAt=agg.last_activity_at,
    )


async def list_accounts(
    db: AsyncSession, scope: CrmScope, q: str | None, after_id: int, limit: int
) -> list[schemas.AccountRow]:
    agg = _aggregates(scope)
    keys = [paging.SortKey(CrmAccount.name_key), paging.SortKey(CrmAccount.id)]
    query = (
        select(CrmAccount, agg)
        .join(agg, agg.c.account_id == CrmAccount.id)
        .where(CrmAccount.tenant_id == scope.tenant_id)
    )
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(
            text_like(CrmAccount.name, pattern)
            | (CrmAccount.gstin.ilike(pattern) if searchable("gstin") else false())
        )
    if after_id:
        anchor = (
            await db.execute(
                select(CrmAccount.name_key, CrmAccount.id).where(
                    CrmAccount.tenant_id == scope.tenant_id, CrmAccount.id == after_id
                )
            )
        ).first()
        if anchor is None:
            raise paging.missing_anchor()
        query = query.where(paging.after(keys, list(anchor)))
    rows = (await db.execute(query.order_by(*paging.order_by(keys)).limit(limit))).all()
    names = await _names(db)
    return [schemas.AccountRow(**_row(row[0], row, names)) for row in rows]


async def _visible_account(db: AsyncSession, scope: CrmScope, account_id: int) -> CrmAccount:
    account = await db.scalar(
        select(CrmAccount).where(
            CrmAccount.tenant_id == scope.tenant_id,
            CrmAccount.id == account_id,
            CrmAccount.id.in_(
                select(Contact.account_id).where(Contact.id.in_(_visible_contacts(scope)))
            ),
        )
    )
    if account is None:
        raise ApiError("not_found", "Company not found.", 404)
    return account


async def get_account(db: AsyncSession, scope: CrmScope, account_id: int) -> schemas.AccountOut:
    account = await _visible_account(db, scope, account_id)
    agg = _aggregates(scope)
    totals = (await db.execute(select(agg).where(agg.c.account_id == account.id))).first()
    people = (
        await db.scalars(
            select(Contact)
            .where(
                Contact.tenant_id == scope.tenant_id,
                Contact.account_id == account.id,
                Contact.id.in_(_visible_contacts(scope)),
            )
            .order_by(Contact.name)
        )
    ).all()
    names = await _names(db)
    return schemas.AccountOut(
        **_row(account, totals, names),
        placeOfSupply=account.place_of_supply,
        paymentTerms=account.payment_terms,
        creditLimit=account.credit_limit,
        industry=account.industry,
        website=account.website,
        people=[
            schemas.AccountContact(id=str(c.id), name=c.name, phone=c.phone_e164, email=c.email)
            for c in people
        ],
    )


async def update_account(
    db: AsyncSession, scope: CrmScope, user_id: int, account_id: int, data: schemas.AccountIn
) -> schemas.AccountOut:
    account = await _visible_account(db, scope, account_id)
    check_billing(data)
    sent = data.model_fields_set
    if "name" in sent and data.name:
        # A name sent back as shown keeps the stored one, and so its key.
        name = kept_text("name", " ".join(data.name.split()), account.name, current().hidden)
        key = name_key(name)
        clash = await db.scalar(
            select(CrmAccount.id).where(
                CrmAccount.tenant_id == scope.tenant_id,
                CrmAccount.name_key == key,
                CrmAccount.id != account.id,
            )
        )
        if clash is not None:
            raise ApiError("account_exists", "Another company already has this name.", 409)
        account.name, account.name_key = name, key
        # People's company text follows the account's name.
        for contact in await db.scalars(
            select(Contact).where(
                Contact.tenant_id == scope.tenant_id, Contact.account_id == account.id
            )
        ):
            contact.company = account.name
    for field, column in (
        ("gstin", "gstin"),
        ("placeOfSupply", "place_of_supply"),
        ("paymentTerms", "payment_terms"),
        ("creditLimit", "credit_limit"),
    ):
        if field in sent:
            value = getattr(data, field)
            setattr(account, column, value if value not in ("", None) else None)
    for field in ("industry", "website"):
        if field in sent:
            setattr(account, field, (getattr(data, field) or "").strip())
    if "ownerId" in sent:
        account.owner_id = int(data.ownerId) if data.ownerId else None
    account.updated_at = now()
    await db.flush()
    record(
        db,
        "account.updated",
        user_id=user_id,
        tenant_id=scope.tenant_id,
        details={"account_id": account.id, "fields": sorted(sent)},
    )
    return await get_account(db, scope, account.id)


async def set_contact_account(
    db: AsyncSession, scope: CrmScope, user_id: int, contact_id: int, account_id: int | None
) -> None:
    """Move a person into a company (or make them an individual customer)."""
    contact = await db.scalar(
        select(Contact).where(
            Contact.tenant_id == scope.tenant_id,
            Contact.id == contact_id,
            Contact.id.in_(_visible_contacts(scope)),
        )
    )
    if contact is None:
        raise ApiError("not_found", "Customer not found.", 404)
    before = contact.account_id
    if account_id is None:
        contact.account_id, contact.company = None, ""
    else:
        account = await db.scalar(
            select(CrmAccount).where(
                CrmAccount.tenant_id == scope.tenant_id, CrmAccount.id == account_id
            )
        )
        if account is None:
            raise ApiError("not_found", "Company not found.", 404)
        contact.account_id, contact.company = account.id, account.name
    await move_billing(db, contact, before, contact.account_id)
    await db.flush()
    record(
        db,
        "contact.account_changed",
        user_id=user_id,
        tenant_id=scope.tenant_id,
        details={"contact_id": contact.id, "account_id": account_id},
    )
