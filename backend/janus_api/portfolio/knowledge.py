"""What Janus knows about each company beyond its records, as the Portfolio shows it: a thin
adapter over the company's knowledge (janus_api.knowledge), so the Portfolio and Janus
Intelligence read and write the same store as the Knowledge page.

A fact is one line the owner approved ("Kavita Stores pays on the 20th"). A document is any
other ready source (pasted text, a file, a web page), shown as its passages. Janus may suggest a
fact from a conversation; it waits for the owner and is never used until they approve it.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import KnowledgeChunk, KnowledgeSource
from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.knowledge import retrieve, service
from janus_api.knowledge import schemas as k
from janus_api.knowledge.text import Piece
from janus_api.org import overview as org
from janus_api.portfolio import schemas
from janus_api.portfolio.access import enter_company, readable_companies

FACTS = 30
PASSAGES_PER_COMPANY = 2000


@dataclass
class Known:
    """A fact or a passage, as Janus Intelligence quotes it."""

    title: str
    body: str


def _item(
    source: KnowledgeSource, company: str, body: str, passage: int = 0
) -> schemas.KnowledgeItem:
    fact = source.type == "fact"
    return schemas.KnowledgeItem(
        id=str(source.id),
        companyId=str(source.tenant_id),
        company=company,
        kind="fact" if fact else "document",
        status="suggested" if source.status == "needs_review" else "approved",
        title=source.name,
        body=body,
        document=None if fact else f"k{source.id}",
        passage=passage,
        createdAt=source.created_at.isoformat(),
    )


async def _items(db: AsyncSession, tenant_id: int, company: str) -> list[schemas.KnowledgeItem]:
    out: list[schemas.KnowledgeItem] = []
    facts = await db.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type == "fact",
            KnowledgeSource.status.in_(("ready", "needs_review")),
        )
        .order_by(KnowledgeSource.id.desc())
    )
    out += [_item(row, company, row.content or "") for row in facts]
    rows = await db.execute(
        select(KnowledgeSource, KnowledgeChunk.content, KnowledgeChunk.chunk_index)
        .join(KnowledgeChunk, KnowledgeChunk.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type != "fact",
            KnowledgeSource.status == "ready",
        )
        .order_by(KnowledgeSource.id.desc(), KnowledgeChunk.chunk_index)
        .limit(PASSAGES_PER_COMPANY)
    )
    out += [_item(row, company, body, index or 0) for row, body, index in rows]
    return out


async def list_knowledge(
    db: AsyncSession, user_id: int, current_tenant: int | None
) -> list[schemas.KnowledgeItem]:
    """Every company's facts, suggestions and documents this person may see, newest first."""
    out: list[schemas.KnowledgeItem] = []
    try:
        for tenant_id in await readable_companies(db, user_id):
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            company = await org.company(db, tenant_id)
            out += await _items(db, tenant_id, company.name if company else "")
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return out


async def add(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    data: schemas.KnowledgeAdd,
    ip: str | None,
) -> list[schemas.KnowledgeItem]:
    """The company's Owner adds a fact, or a document that is kept in passages."""
    try:
        tenant_id = await enter_company(db, user_id, data.companyId, "owner")
        company = await org.company(db, tenant_id)
        who = service.Who(tenant_id, user_id)
        if data.kind == "fact":
            row = await service.add_fact(
                db, who, k.FactIn(answer=data.body[:2000]), ip or "", review=False
            )
        else:
            row = await service.add_text(
                db, who, k.TextIn(name=data.title, body=data.body), ip or "", review=False
            )
        record(
            db,
            "portfolio.knowledge_added",
            user_id=user_id,
            tenant_id=tenant_id,
            ip=ip,
            details={"kind": data.kind, "passages": row.chunk_count},
        )
        items = await _items(db, tenant_id, company.name if company else "")
        return [item for item in items if item.id == str(row.id)]
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)


async def suggest(db: AsyncSession, tenant_id: int, text: str) -> None:
    """Janus suggests a fact from a conversation; the caller is already in the company's context.
    It is used only after the owner approves it."""
    row = KnowledgeSource(
        tenant_id=tenant_id,
        type="fact",
        name="Suggested by Janus",
        content=text[:1000],
        status="processing",
        review=True,
    )
    db.add(row)
    await db.flush()
    await service.write_passages(db, row, [Piece(row.content or "")])


async def decide(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    company_id: str,
    item_id: str,
    approve: bool,
    ip: str | None,
) -> None:
    """The Owner approves a suggested fact, or removes any fact or a whole document."""
    if not item_id.isdigit():
        raise ApiError("not_found", "Not found.", 404)
    try:
        tenant_id = await enter_company(db, user_id, company_id, "owner")
        row = await db.get(KnowledgeSource, int(item_id))
        if row is None or row.tenant_id != tenant_id:
            raise ApiError("not_found", "Not found.", 404)
        if approve:
            row.status, row.review = "ready", False
        else:
            await db.delete(row)
        record(
            db,
            "portfolio.knowledge_approved" if approve else "portfolio.knowledge_removed",
            user_id=user_id,
            tenant_id=tenant_id,
            ip=ip,
            details={"id": int(item_id)},
        )
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)


async def relevant(
    db: AsyncSession,
    tenant_id: int,
    question: str,
    limit: int = 4,
    areas: list[str] | None = None,
) -> tuple[list[Known], list[Known]]:
    """For a question, under the company's own context: its approved facts (the newest 30), and
    the passages of its other knowledge that best match the question, from the same search the
    chats use (Hindi and Hinglish included)."""
    facts = await db.scalars(
        select(KnowledgeSource)
        .where(
            KnowledgeSource.tenant_id == tenant_id,
            KnowledgeSource.type == "fact",
            KnowledgeSource.status == "ready",
            *([KnowledgeSource.area.in_(areas)] if areas is not None else []),
        )
        .order_by(KnowledgeSource.id.desc())
        .limit(FACTS)
    )
    found = await retrieve.search(
        db, question, limit=limit, types=("text", "file", "url"), areas=areas
    )
    return (
        [Known(row.name, row.content or "") for row in facts],
        [Known(hit.source_name, hit.text) for hit in found.hits],
    )
