"""Janus Intelligence chats: each person's conversation in each workspace, kept and private.

A person sees only their own chat; the database refuses everyone else (migration 0149), and no
audit entry or report repeats what was asked. They can clear it whenever they like.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import AIConversation, AIMessage
from janus_api.core.security import now

KEEP = 50  # questions shown back


async def _conversation(
    db: AsyncSession, tenant_id: int, user_id: int, workspace: str, *, create: bool
) -> AIConversation | None:
    found = await db.scalar(
        select(AIConversation).where(
            AIConversation.tenant_id == tenant_id,
            AIConversation.user_id == user_id,
            AIConversation.workspace_id == workspace,
            AIConversation.status == "active",
        )
    )
    if found is None and create:
        found = AIConversation(
            tenant_id=tenant_id,
            user_id=user_id,
            workspace_id=workspace,
            title="Janus Intelligence",
            status="active",
            stored=True,
        )
        db.add(found)
        await db.flush()
    return found


async def conversation_id(db: AsyncSession, tenant_id: int, user_id: int, workspace: str) -> int:
    """This person's chat here, started if need be: proposals made in it point to it."""
    chat = await _conversation(db, tenant_id, user_id, workspace, create=True)
    assert chat is not None
    return chat.id


async def save_turn(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    workspace: str,
    question: str,
    answer: str,
    meta: dict[str, Any] | None = None,
) -> None:
    """Keeps one question and its answer in this person's chat for the workspace, with the CRM
    fields their role hides now: a model's answer reads as given only while no other is hidden
    from them (`crm.saved_turn`)."""
    # Here, not at the top: the CRM's field access reads auth, which this module is loaded before.
    from janus_api.crm import overview as crm

    hidden = await crm.hidden_for(db, tenant_id, user_id)
    meta = {**(meta or {}), crm.HIDDEN_WHEN_ANSWERED: sorted(hidden)}
    chat = await _conversation(db, tenant_id, user_id, workspace, create=True)
    assert chat is not None
    db.add(AIMessage(conversation_id=chat.id, tenant_id=tenant_id, role="user", content=question))
    db.add(
        AIMessage(
            conversation_id=chat.id,
            tenant_id=tenant_id,
            role="assistant",
            content=answer,
            metadata_=meta,
        )
    )
    chat.updated_at = now()
    await db.flush()


async def history(
    db: AsyncSession, tenant_id: int, user_id: int, workspace: str
) -> list[dict[str, Any]]:
    """This person's last questions here, oldest first, each with its answer."""
    chat = await _conversation(db, tenant_id, user_id, workspace, create=False)
    if chat is None:
        return []
    rows = (
        await db.scalars(
            select(AIMessage)
            .where(AIMessage.tenant_id == tenant_id, AIMessage.conversation_id == chat.id)
            .order_by(AIMessage.id.desc())
            .limit(KEEP * 2)
        )
    ).all()
    turns: list[dict[str, Any]] = []
    pending: AIMessage | None = None
    for row in reversed(rows):
        if row.role == "user":
            pending = row
        elif pending is not None:
            turns.append(
                {
                    "id": str(row.id),
                    "question": pending.content,
                    "answer": row.content,
                    "meta": row.metadata_ or {},
                    "createdAt": pending.created_at,
                }
            )
            pending = None
    return turns


async def forget(db: AsyncSession, tenant_id: int, user_id: int, workspace: str) -> None:
    """Clears this person's chat here."""
    chat = await _conversation(db, tenant_id, user_id, workspace, create=False)
    if chat is not None:
        await db.execute(delete(AIConversation).where(AIConversation.id == chat.id))
