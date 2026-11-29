"""Duplicate customers: finding them and merging them into one."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.models import Contact, DuplicateGroup, Lead


def _out(
    g: DuplicateGroup,
    entities: list[schemas.DuplicateEntity] | None = None,
) -> schemas.DuplicateGroupOut:
    return schemas.DuplicateGroupOut(
        id=str(g.id),
        entityType=g.entity_type,
        matchField=g.match_field,
        matchValue=g.match_value,
        entityIds=[str(eid) for eid in (g.entity_ids or [])],
        entities=entities or [],
        status=g.status,
        mergedIntoId=str(g.merged_into_id) if g.merged_into_id else None,
        createdAt=g.created_at,
        resolvedAt=g.resolved_at,
    )


async def _enrich_groups(
    db: AsyncSession,
    tenant_id: int,
    groups: list[DuplicateGroup],
) -> list[schemas.DuplicateGroupOut]:
    all_ids: set[int] = set()
    for g in groups:
        all_ids.update(int(eid) for eid in (g.entity_ids or []))
    if not all_ids:
        return [_out(g) for g in groups]

    contacts = {
        c.id: c
        for c in (
            await db.execute(
                select(Contact).where(
                    Contact.tenant_id == tenant_id,
                    Contact.id.in_(all_ids),
                )
            )
        )
        .scalars()
        .all()
    }

    lead_counts: dict[int, int] = {}
    if contacts:
        rows = (
            await db.execute(
                select(Lead.contact_id, func.count(Lead.id))
                .where(Lead.tenant_id == tenant_id, Lead.contact_id.in_(all_ids))
                .group_by(Lead.contact_id)
            )
        ).all()
        lead_counts = {int(cid): int(cnt) for cid, cnt in rows}

    result = []
    for g in groups:
        entities = []
        for eid in g.entity_ids or []:
            c = contacts.get(int(eid))
            if c:
                entities.append(
                    schemas.DuplicateEntity(
                        id=str(c.id),
                        name=c.name or c.phone_e164 or c.email or f"Contact #{c.id}",
                        phone=c.phone_e164,
                        email=c.email,
                        company=c.company,
                        leadCount=lead_counts.get(int(eid), 0),
                    )
                )
            else:
                entities.append(schemas.DuplicateEntity(id=str(eid), name=f"#{eid}"))
        result.append(_out(g, entities))
    return result


async def find_duplicates(
    db: AsyncSession,
    tenant_id: int,
    entity_type: str,
) -> list[schemas.DuplicateGroupOut]:
    """Customers who are likely one person, found afresh each time: the same email in another
    case, or the same name at the same company. (Phone and email are already one per customer,
    so an exact match can never repeat.) A group someone dismissed is not raised again."""
    if entity_type != "contact":
        return []
    live = Contact.archived_at.is_(None)
    email_key = func.lower(func.trim(Contact.email))
    name_key = func.lower(func.regexp_replace(func.trim(Contact.name), r"\s+", " ", "g"))
    company_key = func.lower(func.regexp_replace(func.trim(Contact.company), r"\s+", " ", "g"))
    found: list[tuple[str, str, list[int]]] = []
    for value, ids in (
        await db.execute(
            select(email_key, func.array_agg(Contact.id))
            .where(
                Contact.tenant_id == tenant_id,
                live,
                Contact.email.is_not(None),
                Contact.email != "",
            )
            .group_by(email_key)
            .having(func.count(Contact.id) > 1)
        )
    ).all():
        found.append(("email", str(value), sorted(int(i) for i in ids)))
    for name, company, ids in (
        await db.execute(
            select(name_key, company_key, func.array_agg(Contact.id))
            .where(
                Contact.tenant_id == tenant_id,
                live,
                func.coalesce(func.trim(Contact.name), "") != "",
                func.coalesce(func.trim(Contact.company), "") != "",
            )
            .group_by(name_key, company_key)
            .having(func.count(Contact.id) > 1)
        )
    ).all():
        found.append(("name_company", f"{name} · {company}", sorted(int(i) for i in ids)))

    known = {
        tuple(sorted(int(i) for i in (g.entity_ids or [])))
        for g in (
            await db.scalars(
                select(DuplicateGroup).where(
                    DuplicateGroup.tenant_id == tenant_id,
                    DuplicateGroup.entity_type == "contact",
                    DuplicateGroup.status.in_(("pending", "dismissed")),
                )
            )
        ).all()
    }
    for field, value, ids in found:
        if tuple(ids) in known:
            continue
        known.add(tuple(ids))
        db.add(
            DuplicateGroup(
                tenant_id=tenant_id,
                entity_type="contact",
                match_field=field,
                match_value=value[:500],
                entity_ids=ids,
            )
        )
    await db.flush()
    pending = (
        await db.scalars(
            select(DuplicateGroup)
            .where(
                DuplicateGroup.tenant_id == tenant_id,
                DuplicateGroup.entity_type == "contact",
                DuplicateGroup.status == "pending",
            )
            .order_by(DuplicateGroup.id)
        )
    ).all()
    # A group whose customers were merged or archived since is no longer a duplicate.
    alive = set(
        (
            await db.scalars(
                select(Contact.id).where(
                    Contact.tenant_id == tenant_id,
                    live,
                    Contact.id.in_({int(i) for g in pending for i in (g.entity_ids or [])}),
                )
            )
        ).all()
    )
    still = [g for g in pending if sum(int(i) in alive for i in (g.entity_ids or [])) > 1]
    return await _enrich_groups(db, tenant_id, still)


# Everything that belongs to a customer moves to the one kept. Tags and live sequences the kept
# customer already has, and a chat on a number they already chat on, cannot be moved twice.
_MOVE = (
    "leads",
    "crm_activities",
    "customer_notes",
    "customer_calls",
    "contact_entries",
    "finance_invoices",
    "messages_outbound",
)


async def _move_everything(db: AsyncSession, tenant_id: int, loser: int, winner: int) -> None:
    from sqlalchemy import text

    args = {"t": tenant_id, "l": loser, "w": winner}
    for table in _MOVE:
        await db.execute(
            text(f"UPDATE {table} SET contact_id = :w WHERE tenant_id = :t AND contact_id = :l"),
            args,
        )
    await db.execute(
        text(
            "DELETE FROM crm_contact_tags l WHERE l.tenant_id = :t AND l.contact_id = :l AND"
            " EXISTS (SELECT 1 FROM crm_contact_tags w WHERE w.tenant_id = :t"
            " AND w.contact_id = :w AND w.tag_id = l.tag_id)"
        ),
        args,
    )
    await db.execute(
        text(
            "UPDATE crm_contact_tags SET contact_id = :w WHERE tenant_id = :t AND contact_id = :l"
        ),
        args,
    )
    await db.execute(
        text(
            "UPDATE crm_sequence_enrollments l SET status = 'stopped', stopped_at = now(),"
            " stop_reason = 'merged' WHERE l.tenant_id = :t AND l.contact_id = :l"
            " AND l.status IN ('active', 'paused') AND EXISTS (SELECT 1 FROM"
            " crm_sequence_enrollments w WHERE w.tenant_id = :t AND w.contact_id = :w"
            " AND w.sequence_id = l.sequence_id AND w.status IN ('active', 'paused'))"
        ),
        args,
    )
    await db.execute(
        text(
            "UPDATE crm_sequence_enrollments SET contact_id = :w WHERE tenant_id = :t"
            " AND contact_id = :l"
        ),
        args,
    )
    await db.execute(
        text(
            "UPDATE whatsapp_conversations l SET contact_id = :w WHERE l.tenant_id = :t"
            " AND l.contact_id = :l AND NOT EXISTS (SELECT 1 FROM whatsapp_conversations w"
            " WHERE w.tenant_id = :t AND w.contact_id = :w AND w.connection_id = l.connection_id)"
        ),
        args,
    )


async def merge_contacts(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    group_id: int,
    winner_id: int,
) -> schemas.MergeResult:
    g = await db.scalar(
        select(DuplicateGroup).where(
            DuplicateGroup.tenant_id == tenant_id,
            DuplicateGroup.id == group_id,
            DuplicateGroup.status == "pending",
        )
    )
    if not g:
        raise ApiError("group_not_found", "Duplicate group not found or already resolved", 404)

    entity_ids = [int(eid) for eid in (g.entity_ids or [])]
    if winner_id not in entity_ids:
        raise ApiError("invalid_winner", "Winner must be one of the duplicate entities", 422)

    loser_ids = [eid for eid in entity_ids if eid != winner_id]
    merged = 0

    winner = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == winner_id)
    )
    if winner is None:
        raise ApiError("invalid_winner", "That customer no longer exists.", 422)
    ts = now()
    for loser_id in loser_ids:
        loser = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == loser_id)
        )
        if loser is None or loser.archived_at is not None:
            continue
        merged += int(
            await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.tenant_id == tenant_id, Lead.contact_id == loser_id
                )
            )
            or 0
        )
        await _move_everything(db, tenant_id, loser_id, winner_id)
        # The kept customer takes what it lacks: a phone, an email, a company. Each is one per
        # customer, so the other record lets go first.
        phone, email = loser.phone_e164, loser.email
        loser.phone_e164, loser.email = None, None
        loser.archived_at, loser.archived_by = ts, user_id
        await db.flush()
        winner.phone_e164 = winner.phone_e164 or phone
        winner.email = winner.email or email
        winner.company = winner.company or loser.company
        await db.flush()

    g.status = "merged"
    g.merged_into_id = winner_id
    g.resolved_at = now()
    await db.flush()

    record(
        db,
        "crm.duplicates.merged",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "group_id": str(group_id),
            "winner_id": str(winner_id),
            "loser_ids": ",".join(str(lid) for lid in loser_ids),
            "leads_moved": merged,
        },
    )

    return schemas.MergeResult(merged=merged, winnerId=str(winner_id))


async def dismiss_duplicate(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    group_id: int,
) -> None:
    g = await db.scalar(
        select(DuplicateGroup).where(
            DuplicateGroup.tenant_id == tenant_id,
            DuplicateGroup.id == group_id,
            DuplicateGroup.status == "pending",
        )
    )
    if not g:
        raise ApiError("group_not_found", "Duplicate group not found or already resolved", 404)

    g.status = "dismissed"
    g.resolved_at = now()
    await db.flush()
