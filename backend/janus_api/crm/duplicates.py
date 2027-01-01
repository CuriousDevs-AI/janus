"""Duplicate customers: finding them and merging them into one."""

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    cast,
    distinct,
    func,
    select,
    text,
    true,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.person import ERASED
from janus_api.core.security import now
from janus_api.crm import schemas
from janus_api.crm.custom_objects import repoint_targets
from janus_api.crm.models import Contact, DuplicateGroup, Lead
from janus_api.privacy import consent as consent_log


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


# Big free mailboxes say nothing about who someone works for, so they never join two names.
FREE_MAIL = (
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.in",
    "yahoo.in",
    "hotmail.com",
    "outlook.com",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "rediffmail.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "zoho.com",
    "zohomail.in",
    "ymail.com",
)
# pg_trgm similarity of two names at one company. 0.65 joins "Ravi Shah" and "Ravi Shaw" (0.67) or
# "Rajesh Kumar" and "Rajesh Kumaar" (0.8), and keeps apart "Rakesh Sharma" and "Mukesh Sharma"
# (0.56) or "Priya Singh" and "Priya Sinha" (0.6), who are often two people.
NAME_SIMILARITY = 0.65

_FOUND = text(
    r"""
    WITH live AS (
      SELECT id, lower(trim(email)) AS email_key,
             lower(regexp_replace(trim(name), '\s+', ' ', 'g')) AS name_key,
             lower(regexp_replace(trim(company), '\s+', ' ', 'g')) AS company_key,
             right(regexp_replace(coalesce(phone_e164, ''), '\D', '', 'g'), 10) AS phone_key,
             lower(split_part(trim(email), '@', 2)) AS domain_key
        FROM contacts
       WHERE tenant_id = :t AND archived_at IS NULL
    )
    SELECT 'email', email_key, array_agg(id ORDER BY id) FROM live
     WHERE coalesce(email_key, '') <> '' GROUP BY email_key HAVING count(*) > 1
    UNION ALL
    SELECT 'phone', phone_key, array_agg(id ORDER BY id) FROM live
     WHERE length(phone_key) = 10 GROUP BY phone_key HAVING count(*) > 1
    UNION ALL
    SELECT 'name_company', name_key || ' · ' || company_key, array_agg(id ORDER BY id) FROM live
     WHERE coalesce(name_key, '') <> '' AND coalesce(company_key, '') <> ''
     GROUP BY name_key, company_key HAVING count(*) > 1
    UNION ALL
    SELECT 'similar_name', a.name_key || ' ~ ' || b.name_key || ' · '
             || CASE WHEN a.company_key = b.company_key THEN a.company_key
                     ELSE '@' || a.domain_key END,
           ARRAY[a.id, b.id]
      FROM live a JOIN live b ON a.id < b.id
       AND ((a.company_key <> '' AND a.company_key = b.company_key)
            OR (a.domain_key <> '' AND a.domain_key = b.domain_key
                AND a.domain_key <> ALL(CAST(:free AS text[]))))
     WHERE coalesce(a.name_key, '') <> '' AND coalesce(b.name_key, '') <> ''
       AND a.name_key <> b.name_key
       AND similarity(a.name_key, b.name_key) >= CAST(:sim AS real)
    """
)


async def scan(db: AsyncSession, tenant_id: int) -> int:
    """Looks for customers who are likely one person and keeps the list of groups up to date;
    run by the worker (crm/background.py), never while someone opens the page. Matches: the same
    email in another case; the same phone written another way (+91, 0 or spaces: the last ten
    digits); the same name at the same company; or a very similar name at the same company or
    the same work email domain. A group someone dismissed is not raised again, and a waiting group
    that no longer matches is dropped. Returns how many new groups were found."""
    last_id = int(
        await db.scalar(
            select(func.coalesce(func.max(Contact.id), 0)).where(Contact.tenant_id == tenant_id)
        )
        or 0
    )
    rows = (
        await db.execute(_FOUND, {"t": tenant_id, "free": list(FREE_MAIL), "sim": NAME_SIMILARITY})
    ).all()
    found: dict[tuple[int, ...], tuple[str, str]] = {}
    for field, value, ids in rows:
        key = tuple(sorted(int(i) for i in ids))
        # The first, plainest reason wins when two rules find the same customers.
        found.setdefault(key, (str(field), str(value)))
    # A similar-name pair already inside a group found another way adds nothing.
    plain = [set(k) for k, (f, _) in found.items() if f != "similar_name"]
    found = {
        k: v
        for k, v in found.items()
        if v[0] != "similar_name" or not any(set(k) <= g for g in plain)
    }

    groups = (
        await db.scalars(
            select(DuplicateGroup).where(
                DuplicateGroup.tenant_id == tenant_id,
                DuplicateGroup.entity_type == "contact",
                DuplicateGroup.status.in_(("pending", "dismissed")),
            )
        )
    ).all()
    known = {tuple(sorted(int(i) for i in (g.entity_ids or []))): g for g in groups}
    for key, g in known.items():
        # What WhatsApp told us is not something the scan can find again.
        if g.status == "pending" and key not in found and g.match_field != "whatsapp_account":
            await db.delete(g)
    added = 0
    for key, (field, value) in found.items():
        if key in known:
            continue
        added += 1
        db.add(
            DuplicateGroup(
                tenant_id=tenant_id,
                entity_type="contact",
                match_field=field,
                match_value=value[:500],
                entity_ids=list(key),
            )
        )
    await db.execute(
        text(
            "INSERT INTO crm_duplicate_scans (tenant_id, scanned_at, last_contact_id)"
            " VALUES (:t, now(), :last) ON CONFLICT (tenant_id) DO UPDATE"
            " SET scanned_at = now(), last_contact_id = :last"
        ),
        {"t": tenant_id, "last": last_id},
    )
    await db.flush()
    return added


async def erase_matches(db: AsyncSession, tenant_id: int, contact_ids: frozenset[int]) -> None:
    """Takes out what these customers matched others on (a name, an email, a phone), in every
    group they are or were in; which customers those are and what was decided stay."""
    member = func.json_array_elements_text(DuplicateGroup.entity_ids).column_valued("member")
    await db.execute(
        update(DuplicateGroup)
        .where(
            DuplicateGroup.tenant_id == tenant_id,
            DuplicateGroup.entity_type == "contact",
            select(member)
            .where(cast(member, BigInteger).in_(contact_ids))
            .correlate(DuplicateGroup)
            .exists(),
        )
        .values(match_value=ERASED)
        .execution_options(synchronize_session=False)
    )


def _waiting(tenant_id: int) -> tuple[ColumnElement[bool], ...]:
    """Groups still to merge or dismiss. One whose customers were merged or archived since, so
    that fewer than two are left, is no longer a duplicate."""
    # One join over every group's customers, grouped once: a count per group in the WHERE made
    # Postgres scan the company's customers again for each group.
    g = aliased(DuplicateGroup)
    member = func.json_array_elements_text(g.entity_ids).table_valued("value").lateral()
    live = (
        select(g.id)
        .join(member, true())
        .join(Contact, Contact.id == cast(member.c.value, BigInteger))
        .where(
            g.tenant_id == tenant_id,
            g.entity_type == "contact",
            g.status == "pending",
            Contact.tenant_id == tenant_id,
            Contact.archived_at.is_(None),
        )
        .group_by(g.id)
        .having(func.count(distinct(Contact.id)) > 1)
    )
    return (DuplicateGroup.tenant_id == tenant_id, DuplicateGroup.id.in_(live))


async def find_duplicates(
    db: AsyncSession, tenant_id: int, entity_type: str, after_id: int, limit: int
) -> tuple[list[schemas.DuplicateGroupOut], int, int]:
    """A page of the groups of customers waiting for someone to merge or dismiss them, how many
    wait in all and how many of those come before this page (groups handled since on earlier
    pages move the page up). Only reads: the worker finds them (scan above)."""
    if entity_type != "contact":
        return [], 0, 0
    waiting = _waiting(tenant_id)
    groups = (
        await db.scalars(
            select(DuplicateGroup)
            .where(*waiting, DuplicateGroup.id > after_id)
            .order_by(DuplicateGroup.id)
            .limit(limit)
        )
    ).all()
    total, before = (
        await db.execute(
            select(
                func.count(DuplicateGroup.id),
                func.count(DuplicateGroup.id).filter(DuplicateGroup.id <= after_id),
            ).where(*waiting)
        )
    ).one()
    return await _enrich_groups(db, tenant_id, list(groups)), int(total), int(before)


# Everything that belongs to a customer moves to the one kept, so the person's data export and
# erasure find it there. Tags, custom field values, a price book and live sequences the kept
# customer already has cannot be moved twice; two chats on one number become one (_join_chats).
_MOVE = (
    "leads",
    "crm_activities",
    "customer_notes",
    "customer_calls",
    "contact_entries",
    "finance_invoices",
    "messages_outbound",
    "crm_consent_events",
    "call_recordings",
    "crm_email_tracking",
    "bookings",
    "privacy_requests",
    "suppression_list",
    "raw_events",
    "support_tickets",
)
# Rows that name the customer by kind and id, one per customer and `unique` column (a price book
# link, one per customer): the kept customer's own row wins.
_ONE_EACH = (
    ("crm_custom_field_vals", "entity_type", "entity_id", "field_def_id"),
    ("crm_price_book_links", "record_kind", "record_id", "tenant_id"),
)


async def _move_everything(db: AsyncSession, tenant_id: int, loser: int, winner: int) -> None:
    args = {"t": tenant_id, "l": loser, "w": winner}
    for table in _MOVE:
        await db.execute(
            text(f"UPDATE {table} SET contact_id = :w WHERE tenant_id = :t AND contact_id = :l"),
            args,
        )
    await db.execute(
        text(
            "UPDATE crm_attachments SET entity_id = :w WHERE tenant_id = :t"
            " AND entity_type IN ('contact', 'customer') AND entity_id = :l"
        ),
        args,
    )
    for table, kind, ref, unique in _ONE_EACH:
        mine = f"{kind} = 'contact' AND {ref}"
        await db.execute(
            text(
                f"DELETE FROM {table} l WHERE l.tenant_id = :t AND l.{mine} = :l AND EXISTS"
                f" (SELECT 1 FROM {table} w WHERE w.tenant_id = :t AND w.{mine} = :w"
                f" AND w.{unique} = l.{unique})"
            ),
            args,
        )
        await db.execute(
            text(f"UPDATE {table} SET {ref} = :w WHERE tenant_id = :t AND {mine} = :l"), args
        )
    # The summary written about the other record is out of date; the kept one's is rewritten.
    await db.execute(
        text(
            "DELETE FROM crm_record_briefs WHERE tenant_id = :t"
            " AND record_kind IN ('contact', 'customer') AND record_id IN (:l, :w)"
        ),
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


async def _join_chats(db: AsyncSession, tenant_id: int, loser: int, winner: int) -> None:
    """Both customers have a chat on the same number: its messages go to the kept customer's chat
    and the other, now empty, is closed. What the two chats say about the customer is joined: the
    opt-out of either, the longest wait, the WhatsApp id."""
    pairs = (
        await db.execute(
            text(
                "SELECT l.id AS l, w.id AS w FROM whatsapp_conversations l"
                " JOIN whatsapp_conversations w ON w.tenant_id = l.tenant_id"
                " AND w.connection_id = l.connection_id AND w.contact_id = :w"
                " WHERE l.tenant_id = :t AND l.contact_id = :l ORDER BY l.id FOR UPDATE"
            ),
            {"t": tenant_id, "l": loser, "w": winner},
        )
    ).all()
    for pair in pairs:
        ids = {"t": tenant_id, "l": pair.l, "w": pair.w}
        for table in ("chat_media", "whatsapp_messages"):
            await db.execute(
                text(
                    f"UPDATE {table} SET conversation_id = :w"
                    " WHERE tenant_id = :t AND conversation_id = :l"
                ),
                ids,
            )
        await db.execute(
            text(
                "UPDATE crm_quotes SET sent_conversation_id = :w"
                " WHERE tenant_id = :t AND sent_conversation_id = :l"
            ),
            ids,
        )
        old = (
            await db.execute(
                text("SELECT * FROM whatsapp_conversations WHERE tenant_id = :t AND id = :l"), ids
            )
        ).one()
        await db.execute(
            text(
                "UPDATE whatsapp_conversations SET external_id = NULL, username = NULL,"
                " unread_count = 0, awaiting_since = NULL, sla_due_at = NULL, snoozed_until = NULL,"
                " last_message_body = NULL, status = 'closed', closed_reason = 'duplicate',"
                " closed_at = now() WHERE tenant_id = :t AND id = :l"
            ),
            ids,
        )
        await db.execute(
            text(
                "UPDATE whatsapp_conversations SET"
                " external_id = coalesce(CAST(:external_id AS varchar), external_id),"
                " username = coalesce(CAST(:username AS varchar), username),"
                " number_hidden = CASE WHEN CAST(:inbound AS timestamptz) >"
                " coalesce(last_inbound_at, '-infinity') THEN :hidden ELSE number_hidden END,"
                " unread_count = unread_count + :unread,"
                " status = CASE WHEN :status = 'open' THEN 'open' ELSE status END,"
                " snoozed_until = CASE WHEN :status = 'open' THEN NULL ELSE snoozed_until END,"
                " closed_reason = CASE WHEN :status = 'open' THEN NULL ELSE closed_reason END,"
                " closed_at = CASE WHEN :status = 'open' THEN NULL ELSE closed_at END,"
                " assigned_user_id = coalesce(assigned_user_id, :assigned),"
                " lead_id = coalesce(lead_id, :lead), crm_id = coalesce(crm_id, :crm),"
                " opted_out_at = coalesce(opted_out_at, CAST(:opted_out AS timestamptz)),"
                " awaiting_since = least(awaiting_since, CAST(:awaiting AS timestamptz)),"
                " sla_due_at = least(sla_due_at, CAST(:sla AS timestamptz)),"
                " last_inbound_at = greatest(last_inbound_at, CAST(:inbound AS timestamptz)),"
                " last_message_body = CASE WHEN :last > last_message_at THEN"
                " CAST(:body AS varchar) ELSE last_message_body END,"
                " last_message_at = greatest(last_message_at, :last)"
                " WHERE tenant_id = :t AND id = :w"
            ),
            {
                "t": tenant_id,
                "w": pair.w,
                "external_id": old.external_id,
                "username": old.username,
                "hidden": old.number_hidden,
                "unread": old.unread_count,
                "status": old.status,
                "assigned": old.assigned_user_id,
                "lead": old.lead_id,
                "crm": old.crm_id,
                "opted_out": old.opted_out_at,
                "awaiting": old.awaiting_since,
                "sla": old.sla_due_at,
                "inbound": old.last_inbound_at,
                "last": old.last_message_at,
                "body": old.last_message_body,
            },
        )


def _same(mine: str | None, theirs: str | None) -> bool:
    """Whether the kept customer ends up with the other's address: it had none, or the same."""
    return bool(theirs) and (not mine or mine.casefold() == (theirs or "").casefold())


async def _withdrawn_by_either(
    db: AsyncSession, tenant_id: int, winner_id: int, loser_id: int
) -> list[str]:
    """The purposes either record's consent log last withdrew. Read before the other's log moves:
    once the two logs are one, whichever record spoke last would decide, and a grant on one
    record must not undo a withdrawal on the other."""
    said = [
        *(await consent_log.state(db, tenant_id, winner_id)).items(),
        *(await consent_log.state(db, tenant_id, loser_id)).items(),
    ]
    return list(dict.fromkeys(p for p, last in said if last["action"] == "withdrawn"))


async def _keep_the_stricter_consent(
    db: AsyncSession, winner: Contact, loser: Contact, withdrawn: list[str], user_id: int
) -> None:
    """Both records are one person: the kept one is as hard to reach as the stricter of the two.
    Do not contact and email tracking opt-out carry over, and every purpose either record's
    consent log last withdrew (`withdrawn`) stays withdrawn; an opt-out flag of email or WhatsApp
    carries over with the address the kept customer takes on. The withdrawal is logged."""
    withdraw: list[str] = list(withdrawn)
    if loser.do_not_contact and not winner.do_not_contact:
        winner.do_not_contact = True
        withdraw = list(consent_log.PURPOSES)
    if winner.email_opt_in and not loser.email_opt_in and _same(winner.email, loser.email):
        withdraw.append("marketing_email")
    if (
        winner.whatsapp_opt_in
        and not loser.whatsapp_opt_in
        and _same(winner.phone_e164, loser.phone_e164)
    ):
        withdraw.append("whatsapp")
    winner.email_tracking_opt_out = winner.email_tracking_opt_out or loser.email_tracking_opt_out
    if not withdraw:
        return
    await consent_log.record_many(
        db,
        winner,
        list(dict.fromkeys(withdraw)),
        "withdrawn",
        "manual",
        user_id=user_id,
        note=f"Merged with customer #{loser.id}; an opt-out on either record stands",
    )
    # The log may already end in the other record's withdrawal; the flags follow it either way.
    if "marketing_email" in withdraw:
        winner.email_opt_in = False
    if "whatsapp" in withdraw:
        winner.whatsapp_opt_in = False


async def merge_contacts(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    group_id: int,
    winner_id: int,
) -> schemas.MergeResult:
    # One merge of a group at a time: a second waits, then finds it merged.
    g = await db.scalar(
        select(DuplicateGroup)
        .where(DuplicateGroup.tenant_id == tenant_id, DuplicateGroup.id == group_id)
        .with_for_update()
    )
    if not g:
        raise ApiError("group_not_found", "Duplicate group not found or already resolved", 404)
    if g.status != "pending":
        raise ApiError(
            "group_resolved",
            "These customers were already merged or dismissed. Refresh the list.",
            409,
        )

    entity_ids = [int(eid) for eid in (g.entity_ids or [])]
    if winner_id not in entity_ids:
        raise ApiError("invalid_winner", "Winner must be one of the duplicate entities", 422)

    loser_ids = [eid for eid in entity_ids if eid != winner_id]
    merged = 0

    # The customers are locked in one order, so merges of groups that share one never deadlock.
    await db.execute(
        select(Contact.id)
        .where(Contact.tenant_id == tenant_id, Contact.id.in_(entity_ids))
        .order_by(Contact.id)
        .with_for_update()
    )
    winner = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == winner_id)
    )
    if winner is None:
        raise ApiError("invalid_winner", "That customer no longer exists.", 422)
    if winner.archived_at is not None:
        raise ApiError(
            "winner_archived",
            f"{winner.name or 'That customer'} is archived. Restore the customer first, or keep"
            " the other one.",
            409,
        )
    ts = now()
    for loser_id in loser_ids:
        loser = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == loser_id)
        )
        if loser is None or loser.archived_at is not None:
            continue
        withdrawn = await _withdrawn_by_either(db, tenant_id, winner_id, loser_id)
        merged += int(
            await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.tenant_id == tenant_id, Lead.contact_id == loser_id
                )
            )
            or 0
        )
        await _move_everything(db, tenant_id, loser_id, winner_id)
        await _join_chats(db, tenant_id, loser_id, winner_id)
        await repoint_targets(db, tenant_id, "customer", [loser_id], winner_id)
        # The kept customer takes what it lacks: a phone, an email, a company. Each is one per
        # customer, so the other record lets go first.
        phone, email = loser.phone_e164, loser.email
        await _keep_the_stricter_consent(db, winner, loser, withdrawn, user_id)
        winner.company = winner.company or loser.company
        winner.gstin = winner.gstin or loser.gstin
        winner.place_of_supply = winner.place_of_supply or loser.place_of_supply
        winner.merged_from = [
            *(winner.merged_from or []),
            *(loser.merged_from or []),
            {"id": loser.id, "name": loser.name, "email": email, "phone": phone},
        ]
        loser.merged_from = None
        # The archived record keeps nothing that names the person: it all lives on the kept one,
        # and where its consent came from is in the consent log that moved there.
        loser.phone_e164, loser.email = None, None
        loser.name, loser.company = f"Merged into customer #{winner_id}", ""
        loser.gstin = loser.place_of_supply = loser.consent_source = None
        loser.archived_at, loser.archived_by = ts, user_id
        await db.flush()
        winner.phone_e164 = winner.phone_e164 or phone
        winner.email = winner.email or email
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
