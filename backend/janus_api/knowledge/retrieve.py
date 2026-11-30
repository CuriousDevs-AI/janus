"""The one knowledge search every AI feature uses, and the product catalogue lookup.

Runs under the caller's company context: row-level security keeps every company to its own
sources. Only ready sources are searched. Full-text search first (every word, or a synonym of
it, then any word), title words weigh most; when that finds too little, trigram similarity
catches typos ("warrenty"). No model, no cost.

Search by meaning joins in when the company's AI key gives embeddings (OpenAI, Gemini, Mistral, a
custom server; not Groq, Cerebras or OpenRouter's free tier) and its passages are embedded
(knowledge/embed.py): the question is embedded (one small call, in AI usage as
knowledge_search) and the passages closest in meaning are ranked with the word matches by
reciprocal rank fusion. The same access rule (ACCESS) filters both. With pgvector installed,
Postgres ranks the vectors; otherwise Janus ranks them here, which suits one company's few
thousand passages (VECTOR_CAP). Any failure to embed the question leaves the word search alone.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from operator import mul

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai import service as ai
from janus_api.ai.models import KnowledgeHit
from janus_api.knowledge.text import expanded, terms, tsquery, words

log = logging.getLogger("janus")

FUZZY = 0.45

# Who may see which passage: one rule for words, typos and meaning alike. Ready sources only;
# `everyone` leaves out internal sources (anything quoted to a customer); `areas` keeps to the
# workspaces asked for; `hide` leaves out the internal sources of those areas (HR & People's
# internal knowledge for anyone outside the HR team, knowledge/areas.hidden_internal).
ACCESS = """s.status = 'ready'
   AND (:everyone = false OR s.access_scope = 'everyone')
   AND (cardinality(CAST(:types AS text[])) = 0 OR s.type = ANY(CAST(:types AS text[])))
   AND (CAST(:areas AS text[]) IS NULL OR s.area = ANY(CAST(:areas AS text[])))
   AND NOT (s.access_scope = 'internal' AND s.area = ANY(CAST(:hide AS text[])))"""

FULL_TEXT = f"""
SELECT c.id, c.tenant_id, c.source_id, c.content, c.location, s.name, s.type, s.url,
       s.access_scope, s.area, ts_rank_cd(c.search, r, 1) AS score
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id,
       to_tsquery('simple', :q) AS q, to_tsquery('simple', :rank) AS r
 WHERE {ACCESS} AND c.search @@ q
 ORDER BY score DESC, c.id
 LIMIT :n
"""

TRIGRAM = f"""
SELECT c.id, c.tenant_id, c.source_id, c.content, c.location, s.name, s.type, s.url,
       s.access_scope, s.area, max(word_similarity(t, c.content)) * 0.1 AS score
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id,
       unnest(CAST(:words AS text[])) AS t
 WHERE {ACCESS} AND t <% c.content
 GROUP BY c.id, s.id
 ORDER BY score DESC, c.id
 LIMIT :n
"""

# Passages embedded with the company's current model, within the same access rule.
VECTORS = f"""
SELECT c.id, c.embedding
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id
 WHERE {ACCESS} AND c.embedding_model = :tag AND c.embedding IS NOT NULL
 ORDER BY c.id
 LIMIT :cap
"""

# The same, ranked by Postgres when the pgvector extension is installed (unit vectors: the
# cosine distance is 1 - similarity).
VECTORS_PG = f"""
SELECT c.id, 1 - (CAST(c.embedding AS vector) <=> CAST(:qv AS vector)) AS similarity
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id
 WHERE {ACCESS} AND c.embedding_model = :tag AND c.embedding IS NOT NULL
 ORDER BY CAST(c.embedding AS vector) <=> CAST(:qv AS vector), c.id
 LIMIT :n
"""

BY_ID = f"""
SELECT c.id, c.tenant_id, c.source_id, c.content, c.location, s.name, s.type, s.url,
       s.access_scope, s.area, 0 AS score
  FROM knowledge_chunks c
  JOIN knowledge_sources s ON s.id = c.source_id
 WHERE {ACCESS} AND c.id = ANY(CAST(:ids AS bigint[]))
"""

EMBEDDED = "SELECT EXISTS (SELECT 1 FROM knowledge_chunks WHERE embedding_model = :tag)"

# Python ranking reads at most this many passages; beyond it, install pgvector.
VECTOR_CAP = 5000
# Reciprocal rank fusion's constant: rank 1 counts 1/61, rank 10 1/70.
RRF_K = 60
QUERY_EMBED_SECONDS = 8
_pgvector: bool | None = None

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
    # How it matched: "words" (full text or a typo), "meaning" (embeddings) or "both".
    match: str = "words"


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
    # Whether search by meaning took part.
    semantic: bool = False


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
    semantic: bool = True,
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
    ranked = sorted(hits.values(), key=lambda h: (-h.score, h.chunk_id))
    by_meaning = await _by_meaning(db, query, params, max(limit * 2, 12)) if semantic else None
    if by_meaning is None:
        return Found(ranked[:limit], expanded(found))
    return Found(await _fuse(db, ranked, by_meaning, params, limit), expanded(found), True)


async def _has_pgvector(db: AsyncSession) -> bool:
    global _pgvector
    if _pgvector is None:
        _pgvector = bool(
            await db.scalar(
                text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
            )
        )
    return _pgvector


async def _by_meaning(
    db: AsyncSession, query: str, params: dict[str, object], n: int
) -> list[tuple[int, float]] | None:
    """The passages closest in meaning to the question, best first, as (chunk id, similarity);
    None when the company has no embedding key or nothing is embedded with it yet."""
    choice = await ai.embedding_choice(db)
    if choice is None or not await db.scalar(text(EMBEDDED), {"tag": choice.tag}):
        return None
    try:
        async with asyncio.timeout(QUERY_EMBED_SECONDS):
            [vector] = await ai.embed(choice, [query], feature="knowledge_search")
    except Exception as error:  # A slow or failing provider never breaks the word search.
        log.info('{"event": "knowledge_query_embed_failed", "error": "%s"}', type(error).__name__)
        return None
    scope = {k: v for k, v in params.items() if k != "n"} | {"tag": choice.tag}
    if await _has_pgvector(db):
        rows = await db.execute(
            text(VECTORS_PG), scope | {"qv": "[" + ",".join(map(str, vector)) + "]", "n": n}
        )
        found = [(int(r.id), float(r.similarity)) for r in rows]
    else:
        rows = await db.execute(text(VECTORS), scope | {"cap": VECTOR_CAP})
        found = [
            (int(r.id), sum(map(mul, vector, r.embedding)))
            for r in rows
            if r.embedding and len(r.embedding) == len(vector)
        ]
        found.sort(key=lambda item: (-item[1], item[0]))
    return [item for item in found if item[1] >= choice.min_similarity][:n]


async def _fuse(
    db: AsyncSession,
    by_words: list[Hit],
    by_meaning: list[tuple[int, float]],
    params: dict[str, object],
    limit: int,
) -> list[Hit]:
    """Reciprocal rank fusion: each passage scores 1/(60 + rank) in each list it is in."""
    fused: dict[int, float] = {}
    for rank, hit in enumerate(by_words, start=1):
        fused[hit.chunk_id] = fused.get(hit.chunk_id, 0.0) + 1 / (RRF_K + rank)
    for rank, (chunk_id, _) in enumerate(by_meaning, start=1):
        fused[chunk_id] = fused.get(chunk_id, 0.0) + 1 / (RRF_K + rank)
    best = sorted(fused, key=lambda chunk_id: (-fused[chunk_id], chunk_id))[:limit]
    known = {hit.chunk_id: hit for hit in by_words}
    missing = [chunk_id for chunk_id in best if chunk_id not in known]
    if missing:
        scope = {k: v for k, v in params.items() if k != "n"} | {"ids": missing}
        for row in await db.execute(text(BY_ID), scope):
            hit = _hit(row, 0.0)
            known[hit.chunk_id] = hit
    meaning = {chunk_id for chunk_id, _ in by_meaning}
    words_ = {hit.chunk_id for hit in by_words}
    out = []
    for chunk_id in best:
        if chunk_id not in known:
            continue  # Gone, or no longer visible, since it was ranked.
        hit = known[chunk_id]
        hit.match = (
            "both"
            if chunk_id in meaning and chunk_id in words_
            else ("meaning" if chunk_id in meaning else "words")
        )
        hit.score = round(fused[chunk_id] * RRF_K, 4)
        out.append(hit)
    return out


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
