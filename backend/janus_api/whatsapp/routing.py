"""Who a customer chat belongs to: its lead, its workspace and the one person answering it.

Order for the assignee (docs/plans/customer-chats.md §3.1):
1. the lead's owner, when they are an active member and available;
2. the number's keyword rules;
3. round-robin over the workspace's people who are available and under their open-chat cap
   (the one who got a chat longest ago goes next);
4. nobody: the chat waits in Unassigned and the number's fallback person is told.

Every change writes a system event into the timeline, so the thread says what happened and why.
"""

import asyncio
import logging
import re
from collections.abc import Coroutine
from datetime import datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import User
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.models import CrmMember, CrmWorkspace, Lead
from janus_api.org.models import Membership
from janus_api.org.service import active_member
from janus_api.whatsapp.models import (
    ChatAgentStatus,
    Conversation,
    ConversationMember,
    Message,
    WhatsAppConnection,
)

How = Literal["owner", "rule", "round_robin", "queue", "manual", "replied", "kept"]
OPEN_STATES = ("open", "pending")
CLOSED_STAGES = ("won", "lost")
log = logging.getLogger("janus")
_tasks: set[asyncio.Task[None]] = set()


def system_event(
    db: AsyncSession,
    thread: Conversation,
    body: str,
    event: str,
    actor_id: int | None = None,
    **details: object,
) -> Message:
    """A line in the timeline that only the team sees ("Assigned to Neha by round-robin")."""
    row = Message(
        tenant_id=thread.tenant_id,
        connection_id=thread.connection_id,
        conversation_id=thread.id,
        direction="system",
        kind="system",
        body=body[:12000],
        payload={"event": event, **details},
        sender_id=actor_id,
        status="internal",
    )
    db.add(row)
    return row


async def name_of(db: AsyncSession, user_id: int | None) -> str:
    if user_id is None:
        return "nobody"
    return (await db.scalar(select(User.name).where(User.id == user_id))) or "a teammate"


async def open_chats(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    return int(
        await db.scalar(
            select(func.count(Conversation.id)).where(
                Conversation.tenant_id == tenant_id,
                Conversation.assigned_user_id == user_id,
                Conversation.status.in_(OPEN_STATES),
            )
        )
        or 0
    )


async def available(db: AsyncSession, tenant_id: int, user_id: int) -> bool:
    """Takes new chats now: an active member, not busy or away, and under their cap."""
    if not await active_member(db, tenant_id, user_id):
        return False
    state = await db.scalar(
        select(ChatAgentStatus).where(
            ChatAgentStatus.tenant_id == tenant_id, ChatAgentStatus.user_id == user_id
        )
    )
    if state is None:
        return True
    if state.status != "available":
        return False
    return state.max_open == 0 or await open_chats(db, tenant_id, user_id) < state.max_open


async def workspace_pool(db: AsyncSession, tenant_id: int, crm_id: int | None) -> list[int]:
    """The people chats rotate between: the workspace's round-robin list, else its members."""
    if crm_id is None:
        return []
    ws = await db.scalar(
        select(CrmWorkspace).where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id)
    )
    if ws is None:
        return []
    if ws.assignment_members:
        return [int(u) for u in ws.assignment_members]
    rows = await db.scalars(
        select(Membership.user_id)
        .join(CrmMember, CrmMember.membership_id == Membership.id)
        .where(CrmMember.tenant_id == tenant_id, CrmMember.crm_id == crm_id)
        .order_by(Membership.user_id)
    )
    return list(rows)


def rule_match(rules: list[dict[str, object]], text: str) -> list[tuple[str, int]]:
    """Rules whose keyword is a whole word or phrase in the message, in the order they were set."""
    hits: list[tuple[str, int]] = []
    lowered = text.casefold()
    for rule in rules:
        keyword = str(rule.get("keyword", "")).strip().casefold()
        user = rule.get("userId")
        if not keyword or not str(user).isdigit():
            continue
        if re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", lowered):
            hits.append((keyword, int(str(user))))
    return hits


async def pick(
    db: AsyncSession,
    account: WhatsAppConnection,
    thread: Conversation,
    lead: Lead | None,
    text: str,
    *,
    new_lead: bool = False,
) -> tuple[int | None, How, str]:
    """The person for this chat, how they were chosen, and the rule keyword if one matched.

    A lead that already has an owner keeps them first. A lead this very message created was only
    given an owner by the workspace's default (source owner or rotation), so the number's rules
    come before it, and the lead then follows the chat's person."""
    tenant_id = thread.tenant_id

    async def owner() -> int | None:
        if lead is not None and lead.owner_id and await available(db, tenant_id, lead.owner_id):
            return lead.owner_id
        return None

    if not new_lead and (found := await owner()):
        return found, "owner", ""
    for keyword, user_id in rule_match(account.assign_rules or [], text):
        if await available(db, tenant_id, user_id):
            return user_id, "rule", keyword
    if new_lead and (found := await owner()):
        return found, "owner", ""
    pool = await workspace_pool(db, tenant_id, thread.crm_id)
    if pool:
        last: dict[int | None, datetime | None] = dict(
            (
                await db.execute(
                    select(Conversation.assigned_user_id, func.max(Conversation.assigned_at))
                    .where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.assigned_user_id.in_(pool),
                    )
                    .group_by(Conversation.assigned_user_id)
                )
            )
            .tuples()
            .all()
        )
        # Whoever got a chat longest ago (or never) is next; ties go in list order.
        order = sorted(pool, key=lambda u: (last.get(u) is not None, last.get(u) or now()))
        for user_id in order:
            if await available(db, tenant_id, user_id):
                return user_id, "round_robin", ""
    return None, "queue", ""


async def assign(
    db: AsyncSession,
    thread: Conversation,
    user_id: int | None,
    how: How,
    *,
    actor_id: int | None = None,
    keyword: str = "",
    lead: Lead | None = None,
    new_lead: bool = False,
    tell: bool = True,
) -> None:
    """Gives the chat to someone (or to the queue) and says so in the timeline. `tell` off: the
    caller tells them itself, once for many chats."""
    before = thread.assigned_user_id
    thread.assigned_user_id = user_id
    if user_id is not None:
        thread.assigned_at = now()
    who = await name_of(db, user_id)
    by = await name_of(db, actor_id) if actor_id else ""
    if how == "owner":
        text = f"Assigned to {who}, the lead's owner"
    elif how == "rule":
        text = f"Assigned to {who} by the rule “{keyword}”"
    elif how == "round_robin":
        text = f"Assigned to {who} by round-robin"
    elif how == "replied":
        text = f"Assigned to {who}, who replied first"
    elif how == "queue":
        text = "Nobody is available right now; waiting in Unassigned"
    elif user_id is None:
        text = f"{by} unassigned this chat"
    elif user_id == actor_id:
        text = f"{by} took this chat"
    else:
        text = f"{by} assigned this to {who}"
    if how != "kept":
        system_event(db, thread, text, "assigned", actor_id, how=how, to=user_id, before=before)
    # Every lead has an owner: a chat's person takes a lead nobody owns yet, and a lead this chat
    # just created goes to whoever the chat went to.
    if lead is not None and user_id is not None and (lead.owner_id is None or new_lead):
        lead.owner_id = user_id
    if tell and user_id is not None and user_id != actor_id and user_id != before:
        notify(
            thread.tenant_id,
            [user_id],
            {
                "title": "New chat for you",
                "body": thread.last_message_body or "A customer is waiting",
                "url": f"/inbox?c={thread.id}",
                "tag": f"chat-{thread.id}",
            },
            kind="customer_waiting",
        )


async def add_member(
    db: AsyncSession, thread: Conversation, user_id: int, actor_id: int | None
) -> bool:
    """Adds a collaborator once; False when they already were one (or are the assignee)."""
    if user_id == thread.assigned_user_id:
        return False
    exists = await db.scalar(
        select(ConversationMember.id).where(
            ConversationMember.conversation_id == thread.id,
            ConversationMember.user_id == user_id,
        )
    )
    if exists:
        return False
    db.add(
        ConversationMember(
            tenant_id=thread.tenant_id,
            conversation_id=thread.id,
            user_id=user_id,
            added_by=actor_id,
        )
    )
    return True


def answered(thread: Conversation, at: datetime) -> None:
    """The team answered: the customer is no longer waiting, and the reply timers stop."""
    thread.awaiting_since = None
    thread.sla_due_at = None
    thread.first_replied_at = thread.first_replied_at or at


def notify(
    tenant_id: int, user_ids: list[int], message: dict[str, str], kind: str | None = None
) -> None:
    """Browser notifications, sent after the request on their own connection so a slow push
    service never holds a transaction or delays the reply. With a `kind` (a customer waiting for
    a reply), people who switched browser notifications off for it are skipped. Title and body
    are given whole: each person gets them as their role lets them read them, then cut."""
    from janus_api.push import service as push

    if not user_ids or push._private_key() is None:
        return

    async def send() -> None:
        from janus_api.core.db import session_factory
        from janus_api.crm import notification_prefs

        try:
            async with session_factory()() as db, db.begin():
                for user_id in user_ids:
                    if kind is not None:
                        prefs = await notification_prefs.for_person(db, tenant_id, user_id)
                        if not notification_prefs.wants(prefs, kind, "push"):
                            continue
                    shown = await as_read_by(db, tenant_id, user_id, message)
                    await push.send_to_user(db, user_id, [tenant_id], shown)
        except Exception as error:  # Notifications are best effort; the chat itself is saved.
            log.warning('{"event": "chat_push_failed", "type": "%s"}', type(error).__name__)

    spawn(send())


async def as_read_by(
    db: AsyncSession, tenant_id: int, user_id: int, message: dict[str, str]
) -> dict[str, str]:
    """A push as this person may read it, as the bell shows the same chat: the figures of the
    fields their role hides taken out of its title and body (crm/field_security), cut only after
    that so no part of a number is left."""
    from janus_api.crm import field_security

    await set_context(db, user_id=user_id, tenant_id=tenant_id)
    hidden = await field_security.hidden_for(db, tenant_id, user_id)
    return {
        **message,
        "title": field_security.scrub_text(message["title"], hidden)[:120],
        "body": field_security.scrub_text(message["body"], hidden)[:200],
    }


def spawn(work: Coroutine[object, object, None]) -> None:
    """Runs network work after the request, keeping a reference so it is not dropped."""
    try:
        task = asyncio.get_running_loop().create_task(work)
    except RuntimeError:
        work.close()
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
