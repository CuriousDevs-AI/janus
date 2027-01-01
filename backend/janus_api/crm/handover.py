"""What a person still has open, and giving it to somebody else.

For the day somebody leaves: their access ends at once, but their customers still need an answer.
What is finished (won and lost deals, done tasks, closed chats) keeps their name, so past sales
and history stay true.
"""

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from janus_api.crm import notifications
from janus_api.crm.analytics import CLOSED_DEAL_STAGES, OPEN_LEAD_STAGES
from janus_api.crm.deals import owner_changed
from janus_api.crm.models import Activity, Deal, Lead
from janus_api.crm.quote_models import CrmQuote
from janus_api.crm.quotes import OPEN as OPEN_QUOTES
from janus_api.crm.sequences_models import SequenceEnrollment
from janus_api.crm.service import record_assigned
from janus_api.support import overview as support
from janus_api.whatsapp import routing
from janus_api.whatsapp.models import Conversation

# One of each and more than one, in the order they are said.
WORDS = {
    "leads": ("lead", "leads"),
    "deals": ("deal", "deals"),
    "tasks": ("task", "tasks"),
    "quotes": ("quote", "quotes"),
    "chats": ("chat", "chats"),
    "tickets": ("ticket", "tickets"),
}


def in_words(work: dict[str, int]) -> str:
    """ "3 leads, 1 deal and 2 tasks"; nothing for no work."""
    parts = [
        f"{work[key]} {one if work[key] == 1 else many}"
        for key, (one, many) in WORDS.items()
        if work.get(key)
    ]
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _leads(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    """Their leads still being worked: not closed yet, or with a deal still open."""
    return [
        Lead.tenant_id == tenant_id,
        Lead.owner_id == user_id,
        or_(
            Lead.stage.in_(OPEN_LEAD_STAGES),
            Lead.id.in_(
                select(Deal.lead_id).where(
                    Deal.tenant_id == tenant_id, Deal.stage.not_in(CLOSED_DEAL_STAGES)
                )
            ),
        ),
    ]


def _deals(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    return [
        Deal.tenant_id == tenant_id,
        Deal.stage.not_in(CLOSED_DEAL_STAGES),
        Deal.lead_id.in_(
            select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.owner_id == user_id)
        ),
    ]


def _tasks(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    return [
        Activity.tenant_id == tenant_id,
        Activity.assigned_to == user_id,
        Activity.completed_at.is_(None),
        Activity.deleted_at.is_(None),
    ]


def _quotes(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    return [
        CrmQuote.tenant_id == tenant_id,
        CrmQuote.owner_id == user_id,
        CrmQuote.status.in_(OPEN_QUOTES),
    ]


def _chats(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    return [
        Conversation.tenant_id == tenant_id,
        Conversation.assigned_user_id == user_id,
        Conversation.status != "closed",
    ]


async def open_work(db: AsyncSession, tenant_id: int, user_id: int) -> dict[str, int]:
    """How much this person still has open, by kind (the keys of WORDS)."""

    async def count(model: type, where: list[ColumnElement[bool]]) -> int:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    return {
        "leads": await count(Lead, _leads(tenant_id, user_id)),
        "deals": await count(Deal, _deals(tenant_id, user_id)),
        "tasks": await count(Activity, _tasks(tenant_id, user_id)),
        "quotes": await count(CrmQuote, _quotes(tenant_id, user_id)),
        "chats": await count(Conversation, _chats(tenant_id, user_id)),
        "tickets": await support.assigned_count(db, tenant_id, user_id),
    }


async def hand_over(
    db: AsyncSession, tenant_id: int, actor_id: int, leaver: int, taker: int
) -> dict[str, int]:
    """Gives everything `leaver` has open to `taker`, who is told once. Each lead and deal keeps
    its history of who had it, as when it is reassigned by hand."""
    work = await open_work(db, tenant_id, leaver)
    leads = (
        await db.scalars(select(Lead).where(*_leads(tenant_id, leaver)).with_for_update())
    ).all()
    # Before the leads move: a deal is found by its lead's owner.
    deals = (
        await db.scalars(select(Deal).where(*_deals(tenant_id, leaver)).with_for_update())
    ).all()
    for lead in leads:
        lead.owner_id = taker
    for deal in deals:
        deal.owner_id = taker
        await owner_changed(db, deal, actor_id, leaver, taker)
    await record_assigned(db, tenant_id, actor_id, {lead.id: leaver for lead in leads}, taker)
    await db.execute(update(Activity).where(*_tasks(tenant_id, leaver)).values(assigned_to=taker))
    await db.execute(update(CrmQuote).where(*_quotes(tenant_id, leaver)).values(owner_id=taker))
    # Who a running sequence writes as, and who gets its call tasks.
    await db.execute(
        update(SequenceEnrollment)
        .where(
            SequenceEnrollment.tenant_id == tenant_id,
            SequenceEnrollment.owner_id == leaver,
            SequenceEnrollment.status.in_(("active", "paused")),
        )
        .values(owner_id=taker)
    )
    chats = (
        await db.scalars(select(Conversation).where(*_chats(tenant_id, leaver)).with_for_update())
    ).all()
    for thread in chats:
        await routing.assign(db, thread, taker, "manual", actor_id=actor_id, tell=False)
    await support.hand_over(db, tenant_id, leaver, taker)
    await db.flush()
    if said := in_words(work):
        by = await notifications.name_of(db, actor_id) or "Someone"
        await notifications.tell(
            db,
            tenant_id,
            taker,
            "lead_assigned",
            f"{by} handed you {said}",
            _link(work),
            body="From a colleague who no longer works on them.",
            actor_id=actor_id,
        )
    return work


async def left_behind(
    db: AsyncSession, tenant_id: int, leaver: int, told: list[int], actor_id: int | None
) -> None:
    """Somebody's access ended and nobody took over what they had open: says so to those who can
    hand it on."""
    work = await open_work(db, tenant_id, leaver)
    if not (said := in_words(work)):
        return
    who = await notifications.name_of(db, leaver) or "A colleague"
    for user_id in told:
        await notifications.tell(
            db,
            tenant_id,
            user_id,
            "lead_assigned",
            f"{who} can no longer sign in and still has {said}",
            _link(work),
            body="Nobody has taken them over yet.",
            actor_id=actor_id,
        )


def _link(work: dict[str, int]) -> str:
    page = "leads" if work["leads"] or work["deals"] else "activities" if work["tasks"] else ""
    page = page or ("quotes" if work["quotes"] else "inbox" if work["chats"] else "tickets")
    workspace = "customer-support" if page == "tickets" else "crm-sales"
    return f"/{page}?workspace={workspace}"
