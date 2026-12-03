"""What the company's knowledge tells other modules, such as the Portfolio and Janus Intelligence.

Other modules read knowledge through these functions, never its tables. Each runs under the
company's own context (the caller sets it), so row-level security applies.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import KnowledgeChunk, KnowledgeSource
from janus_api.knowledge import retrieve
from janus_api.knowledge.areas import COMPANY, TOPIC_AREA
from janus_api.knowledge.schemas import FactIn, TextIn

__all__ = [
    "COMPANY",
    "TOPIC_AREA",
    "Entry",
    "FactIn",
    "Passage",
    "TextIn",
    "entries",
    "facts",
    "passages",
]


@dataclass(frozen=True)
class Entry:
    """An approved or suggested fact, or one passage of another ready source."""

    id: int
    tenant_id: int
    fact: bool
    suggested: bool
    title: str
    body: str
    passage: int
    created_at: datetime


@dataclass(frozen=True)
class Passage:
    title: str
    body: str


def _entry(source: KnowledgeSource, body: str, passage: int = 0) -> Entry:
    return Entry(
        id=source.id,
        tenant_id=source.tenant_id,
        fact=source.type == "fact",
        suggested=source.status == "needs_review",
        title=source.name,
        body=body,
        passage=passage,
        created_at=source.created_at,
    )


async def entries(db: AsyncSession, tenant_id: int, most_passages: int) -> list[Entry]:
    """The company's facts (approved and suggested), newest first, then up to `most_passages`
    passages of its other ready sources, newest source first."""
    out: list[Entry] = []
    found = await db.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type == "fact",
            KnowledgeSource.status.in_(("ready", "needs_review")),
        )
        .order_by(KnowledgeSource.id.desc())
    )
    out += [_entry(row, row.content or "") for row in found]
    rows = await db.execute(
        select(KnowledgeSource, KnowledgeChunk.content, KnowledgeChunk.chunk_index)
        .join(KnowledgeChunk, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type != "fact",
            KnowledgeSource.status == "ready",
        )
        .order_by(KnowledgeSource.id.desc(), KnowledgeChunk.chunk_index)
        .limit(most_passages)
    )
    out += [_entry(row, body, index or 0) for row, body, index in rows]
    return out


async def facts(
    db: AsyncSession, tenant_id: int, most: int, areas: list[str] | None = None
) -> list[Passage]:
    """The newest approved facts, in these workspaces only when `areas` is given."""
    rows = await db.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type == "fact",
            KnowledgeSource.status == "ready",
            *([KnowledgeSource.area.in_(areas)] if areas is not None else []),
        )
        .order_by(KnowledgeSource.id.desc())
        .limit(most)
    )
    return [Passage(row.name, row.content or "") for row in rows]


async def passages(
    db: AsyncSession, question: str, limit: int, areas: list[str] | None = None
) -> list[Passage]:
    """The passages of pasted text, files and web pages that best answer a question, from the
    same search the chats use (Hindi and Hinglish included)."""
    found = await retrieve.search(
        db, question, limit=limit, types=("text", "file", "url"), areas=areas
    )
    return [Passage(hit.source_name, hit.text) for hit in found.hits]
