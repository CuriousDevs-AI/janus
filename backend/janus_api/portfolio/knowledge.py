"""What Janus knows about each company beyond its records, as the Portfolio shows it: a thin
adapter over the company's knowledge (janus_api.knowledge), so the Portfolio and Janus
Intelligence read and write the same store as the Knowledge page.

A fact is one line the owner approved ("Kavita Stores pays on the 20th"). A document is any
other ready source (pasted text, a file, a web page), shown as its passages. Janus may suggest a
fact from a conversation; it waits for the owner and is never used until they approve it.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.crm import overview as crm
from janus_api.knowledge import overview as k
from janus_api.knowledge import service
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


def _item(entry: k.Entry, company: str) -> schemas.KnowledgeItem:
    return schemas.KnowledgeItem(
        id=str(entry.id),
        companyId=str(entry.tenant_id),
        company=company,
        kind="fact" if entry.fact else "document",
        status="suggested" if entry.suggested else "approved",
        title=entry.title,
        body=entry.body,
        document=None if entry.fact else f"k{entry.id}",
        passage=entry.passage,
        createdAt=entry.created_at.isoformat(),
    )


async def _items(
    db: AsyncSession, tenant_id: int, company: str, hidden: frozenset[str] = frozenset()
) -> list[schemas.KnowledgeItem]:
    return [
        _fact_as_read(_item(entry, company), hidden)
        for entry in await k.entries(db, tenant_id, PASSAGES_PER_COMPANY)
    ]


def _fact_as_read(item: schemas.KnowledgeItem, hidden: frozenset[str]) -> schemas.KnowledgeItem:
    """A fact as this person may read it: one can quote CRM figures (an Advisor plan keeps the
    won-but-not-invoiced value it was made on), so a deal's rupees and a phone their CRM role
    hides read as hidden. The stored fact is not changed; documents are their own sources."""
    if item.kind != "fact" or not hidden:
        return item
    return item.model_copy(
        update={
            "title": crm.read_outside_crm(item.title, hidden),
            "body": crm.read_outside_crm(item.body, hidden),
        }
    )


async def list_knowledge(
    db: AsyncSession, user_id: int, current_tenant: int | None
) -> list[schemas.KnowledgeItem]:
    """Every company's facts, suggestions and documents this person may see, newest first."""
    out: list[schemas.KnowledgeItem] = []
    try:
        for tenant_id in await readable_companies(db, user_id):
            await set_context(db, user_id=user_id, tenant_id=tenant_id)
            company = await org.company(db, tenant_id)
            hidden = await crm.hidden_for(db, tenant_id, user_id)
            out += await _items(db, tenant_id, company.name if company else "", hidden)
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
                db, who, k.FactIn(answer=data.body[:2000]), ip or "", review=False, title=data.title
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
    await service.suggest_fact(db, tenant_id, text)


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
        if not await service.approve_or_remove(db, tenant_id, int(item_id), approve):
            raise ApiError("not_found", "Not found.", 404)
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
    *,
    hidden: frozenset[str],
) -> tuple[list[Known], list[Known]]:
    """For a question, under the company's own context: its approved facts (the newest 30), read
    as the asker may (`hidden`: the CRM fields their role hides there), and the passages of its
    other knowledge that best match the question, from the same search the chats use (Hindi and
    Hinglish included)."""
    return (
        [
            Known(crm.read_outside_crm(fact.title, hidden), crm.read_outside_crm(fact.body, hidden))
            for fact in await k.facts(db, tenant_id, FACTS, areas)
        ],
        [Known(hit.title, hit.body) for hit in await k.passages(db, question, limit, areas)],
    )
