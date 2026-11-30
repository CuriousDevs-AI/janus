"""The worker's knowledge lane, second job: embeds passages for search by meaning.

A source is pending when its passages change (service.write_passages) or the company's AI keys
change (ai.service.embeddings_changed). The worker claims one pending source at a time, and
embeds only its passages not yet embedded with the company's current embedding model, in batches
(BATCH_PER_RUN passages a run, EMBED_BATCH a call), so a retry or a second run never pays twice.
Each call is in AI usage as knowledge_embed. A company whose keys give no embeddings (Groq,
Cerebras, OpenRouter's free tier) is "skipped": its search stays keyword and typo only. A provider
that fails is tried again after the claim expires (5 minutes), MAX_ATTEMPTS times in all.
"""

import json
import logging

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.ai import service as ai
from janus_api.ai.models import KnowledgeChunk, KnowledgeSource
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context

log = logging.getLogger("janus")
MAX_ATTEMPTS = 5
BATCH_PER_RUN = 256


def _event(**fields: object) -> None:
    log.info(json.dumps({"event": "knowledge_embedded", **fields}))


async def embed_source(db: AsyncSession, row: KnowledgeSource) -> None:
    """Embeds the next batch of this source's passages and sets its state."""
    choice = await ai.embedding_choice(db)
    if choice is None:
        row.embed_state, row.embedding_model, row.embed_error = "skipped", None, None
        row.embed_claimed_at = None
        _event(source=row.id, state="skipped")
        return
    tag = choice.tag
    todo = (
        await db.execute(
            select(KnowledgeChunk.id, KnowledgeChunk.title, KnowledgeChunk.content)
            .where(
                KnowledgeChunk.source_id == row.id,
                KnowledgeChunk.embedding_model.is_distinct_from(tag),
            )
            .order_by(KnowledgeChunk.id)
            .limit(BATCH_PER_RUN + 1)
        )
    ).all()
    batch = todo[:BATCH_PER_RUN]
    if batch:
        # The title helps a short passage ("4500 + GST") carry what it is about.
        vectors = await ai.embed(
            choice, [f"{c.title}\n{c.content}" for c in batch], feature="knowledge_embed"
        )
        await db.execute(
            update(KnowledgeChunk),
            [
                {"id": c.id, "embedding": vector, "embedding_model": tag}
                for c, vector in zip(batch, vectors, strict=True)
            ],
        )
    if len(todo) > BATCH_PER_RUN:
        # More to do: claimable again at once, and a fresh count of attempts.
        row.embed_claimed_at, row.embed_attempts = None, 0
    else:
        row.embed_state, row.embedding_model, row.embed_error = "done", tag, None
        row.embed_claimed_at, row.embed_attempts = None, 0
    _event(source=row.id, state=row.embed_state, passages=len(batch))


async def embed_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_knowledge_embedding()"))).first()
    if claim is None:
        return False
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=claim.tenant_id)
        row = await db.scalar(
            select(KnowledgeSource).where(KnowledgeSource.id == claim.id).with_for_update()
        )
        if row is None or row.embed_state != "pending":
            return True
        try:
            await embed_source(db, row)
        except ApiError as error:
            # Rate limits and provider failures: left pending, tried again after the claim
            # expires, until MAX_ATTEMPTS; the reason is kept for Knowledge settings.
            row.embed_error = error.message[:300]
            if claim.attempts >= MAX_ATTEMPTS:
                row.embed_state, row.embed_claimed_at = "failed", None
            _event(source=row.id, state=row.embed_state, error=error.code)
    return True
