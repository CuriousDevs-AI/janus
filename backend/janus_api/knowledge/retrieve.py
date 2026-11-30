"""The one knowledge search every AI feature uses, and the product catalogue lookup.

Runs under the caller's company context: row-level security keeps every company to its own
sources. Only ready sources are searched. Full-text search first (every word, or a synonym of
it, then any word), title words weigh most; when that finds too little, trigram similarity
catches typos ("warrenty"). No model, no cost.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import KnowledgeHit
from janus_api.knowledge.text import expanded, terms, tsquery, words

FUZZY = 0.45

FULL_TEXT = """
SELECT c.id, c.tenant_id, c.source_id, c.content, c.location, s.name, s.type, s.url,
       s.access_scope, s.area, ts_rank_cd(c.search, r, 1) AS score
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id,
       to_tsquery('simple', :q) AS q, to_tsquery('simple', :rank) AS r
 WHERE s.status = 'ready' AND c.search @@ q
   AND (:everyone = false OR s.access_scope = 'everyone')
   AND (cardinality(CAST(:types AS text[])) = 0 OR s.type = ANY(CAST(:types AS text[])))
   AND (CAST(:areas AS text[]) IS NULL OR s.area = ANY(CAST(:areas AS text[])))
   AND NOT (s.access_scope = 'internal' AND s.area = ANY(CAST(:hide AS text[])))
 ORDER BY score DESC, c.id
 LIMIT :n
"""

TRIGRAM = """
SELECT c.id, c.tenant_id, c.source_id, c.content, c.location, s.name, s.type, s.url,
       s.access_scope, s.area, max(word_similarity(t, c.content)) * 0.1 AS score
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id,
       unnest(CAST(:words AS text[])) AS t
 WHERE s.status = 'ready' AND t <% c.content
   AND (:everyone = false OR s.access_scope = 'everyone')
   AND (cardinality(CAST(:types AS text[])) = 0 OR s.type = ANY(CAST(:types AS text[])))
   AND (CAST(:areas AS text[]) IS NULL OR s.area = ANY(CAST(:areas AS text[])))
   AND NOT (s.access_scope = 'internal' AND s.area = ANY(CAST(:hide AS text[])))
 GROUP BY c.id, s.id
 ORDER BY score DESC, c.id
 LIMIT :n
"""

PRODUCTS = """
SELECT p.id, p.name, p.sku, p.unit_price, p.unit, p.tax_pct, p.hsn, p.description,
       ts_rank_cd(v, r, 1) AS score
  FROM crm_products p,
       to_tsvector('simple', p.name || ' ' || coalesce(p.sku, '') || ' ' || p.description) AS v,
       to_tsquery('simple', :q) AS q, to_tsquery('simple', :rank) AS r
 WHERE p.active AND v @@ q
 ORDER BY score DESC, p.id
 LIMIT :n
"""


@dataclass
class Hit:
    chunk_id: int
    tenant_id: int
    source_id: int
    source_name: str
    source_type: str
    text: str
    where: str | None
    url: str | None
    internal: bool
    area: str
    score: float


@dataclass
class Product:
    id: int
    name: str
    sku: str | None
    unit_price: Decimal
    unit: str
    tax_pct: Decimal
    hsn: str | None
    description: str


@dataclass
class Found:
    hits: list[Hit]
    # The words searched for, with synonyms, for highlighting.
    words: list[str] = field(default_factory=list)


def _hit(row: object, bonus: float) -> Hit:
    r = row._mapping  # type: ignore[attr-defined]
    return Hit(
        chunk_id=int(r["id"]),
        tenant_id=int(r["tenant_id"]),
        source_id=int(r["source_id"]),
        source_name=str(r["name"]),
        source_type=str(r["type"]),
        text=str(r["content"]),
        where=r["location"] or (r["url"] if r["type"] == "url" else None),
        url=r["url"],
        internal=r["access_scope"] == "internal",
        area=str(r["area"]),
        score=float(r["score"] or 0) + bonus,
    )


def _misspelt(searched: list[str], passage: str) -> bool:
    """Whether the passage holds a close spelling of a searched word ("warrenty" for
    "warranty"): same first letter, nearly the same length, 75% alike. Trigrams alone also match
    words that only rhyme ("parking" and "working")."""
    found = set(words(passage))
    for term in searched:
        for word in found:
            if (
                word[:1] == term[:1]
                and abs(len(word) - len(term)) <= 2
                and SequenceMatcher(None, term, word).ratio() >= 0.75
            ):
                return True
    return False


def _passes(found: list[str]) -> list[tuple[dict[str, str], float]]:
    """Every word (or a synonym of it) first; then any word that is not only a number, ranked
    with the numbers too, so "2 inch" ranks the 2 inch row first without every row that holds
    a 2 matching."""
    every = tsquery(found, every=True)
    out = [({"q": every, "rank": every}, 1.0)]
    words = [w for w in found if not w.isdigit()]
    if words and len(found) > 1:
        out.append(({"q": tsquery(words, every=False), "rank": tsquery(found, every=False)}, 0.0))
    return out


async def search(
    db: AsyncSession,
    query: str,
    *,
    limit: int = 6,
    customer_facing: bool = False,
    types: tuple[str, ...] = (),
    areas: list[str] | None = None,
    hide_internal: list[str] | None = None,
) -> Found:
    """The passages that best answer a question. `customer_facing` leaves out internal-only
    sources (for anything that may be quoted to a customer); `areas` keeps to those workspaces'
    knowledge (None: every workspace, for the owner's company-wide answers); `hide_internal`
    leaves out the internal sources of those areas (areas.hidden_internal: HR & People's internal
    sources for anyone outside the HR team)."""
    found = terms(query)
    if not found:
        return Found([], [])
    params = {
        "everyone": customer_facing,
        "types": list(types),
        "areas": list(areas) if areas is not None else None,
        "hide": list(hide_internal or []),
        "n": limit,
    }
    hits: dict[int, Hit] = {}
    for q, bonus in _passes(found):
        for row in await db.execute(text(FULL_TEXT), {**params, **q}):
            hit = _hit(row, bonus)
            hits.setdefault(hit.chunk_id, hit)
        if len(hits) >= limit:
            break
    fuzzy = [w for w in found if len(w) >= 4 and not w.isdigit()]
    if len(hits) < limit and fuzzy:
        await db.execute(
            text("SELECT set_config('pg_trgm.word_similarity_threshold', :t, true)"),
            {"t": str(FUZZY)},
        )
        for row in await db.execute(text(TRIGRAM), {**params, "words": fuzzy}):
            hit = _hit(row, 0.0)
            if _misspelt(fuzzy, hit.text):
                hits.setdefault(hit.chunk_id, hit)
    ranked = sorted(hits.values(), key=lambda h: (-h.score, h.chunk_id))[:limit]
    return Found(ranked, expanded(found))


async def products(db: AsyncSession, query: str, *, limit: int = 5) -> list[Product]:
    """Active catalogue products whose name, SKU or description match the question: every word
    first, then any word that is not only a number."""
    found = terms(query)
    if not found:
        return []
    out: dict[int, Product] = {}
    for q, _ in _passes(found):
        for row in await db.execute(text(PRODUCTS), {**q, "n": limit}):
            r = row._mapping
            out.setdefault(
                int(r["id"]),
                Product(
                    id=int(r["id"]),
                    name=str(r["name"]),
                    sku=r["sku"],
                    unit_price=Decimal(r["unit_price"]),
                    unit=str(r["unit"]),
                    tax_pct=Decimal(r["tax_pct"]),
                    hsn=r["hsn"],
                    description=str(r["description"] or ""),
                ),
            )
        if len(out) >= limit:
            break
    return list(out.values())[:limit]


def record_hits(db: AsyncSession, hits: list[Hit], feature: str) -> None:
    """Notes which passages an AI answer was given, for "used in N answers"."""
    for hit in hits:
        db.add(
            KnowledgeHit(
                tenant_id=hit.tenant_id,
                source_id=hit.source_id,
                chunk_id=hit.chunk_id,
                feature=feature,
            )
        )
