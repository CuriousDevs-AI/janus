"""Knowledge passages keep an embedding, for search by meaning beside search by words.

- knowledge_chunks.embedding (real[]) and embedding_model ("provider:model:size"): the vector of
  each passage, from the company's own embedding-capable AI key. A plain float array works on any
  Postgres; when the pgvector extension is installed (created here if the server offers it) the
  search casts it to `vector` and lets Postgres rank, otherwise Janus ranks in Python, which is
  fine for one company's few thousand passages.
- knowledge_sources.embed_state ('pending', 'done', 'skipped', 'failed') with attempts, claim
  time and reason: the worker's knowledge lane embeds what is pending, in batches, and only the
  passages not yet embedded with the company's current model.
- claim_knowledge_embedding() lets the worker take the next source to embed (SECURITY DEFINER,
  like claim_knowledge_source). The worker may update only the two embedding columns.

Existing tables keep their grants and row-level security.

Revision ID: 0320
Revises: 0300
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0320"
down_revision: str = "0300"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # pgvector only where the server offers it and the migration role may create it.
    op.execute(
        """DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
            CREATE EXTENSION IF NOT EXISTS vector;
          END IF;
        EXCEPTION WHEN insufficient_privilege THEN
          RAISE NOTICE 'pgvector not created: knowledge search ranks embeddings in Python';
        END $$"""
    )
    op.execute(
        """ALTER TABLE knowledge_chunks
          ADD COLUMN embedding real[],
          ADD COLUMN embedding_model varchar(120)"""
    )
    op.execute("ALTER TABLE knowledge_sources ALTER COLUMN embedding_model TYPE varchar(120)")
    op.execute(
        """ALTER TABLE knowledge_sources
          ADD COLUMN embed_state varchar(20) NOT NULL DEFAULT 'pending',
          ADD COLUMN embed_attempts smallint NOT NULL DEFAULT 0,
          ADD COLUMN embed_claimed_at timestamptz,
          ADD COLUMN embed_error varchar(300),
          ADD CONSTRAINT knowledge_sources_embed_state_check
            CHECK (embed_state IN ('pending', 'done', 'skipped', 'failed'))"""
    )
    op.execute(
        "CREATE INDEX ix_knowledge_sources_embed_pending ON knowledge_sources (id)"
        " WHERE embed_state = 'pending'"
    )
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding_model"
        " ON knowledge_chunks (tenant_id, embedding_model)"
    )
    op.execute(
        """CREATE FUNCTION public.claim_knowledge_embedding()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.knowledge_sources s
         SET embed_attempts = s.embed_attempts + 1, embed_claimed_at = now()
       WHERE s.id = (
         SELECT k.id FROM public.knowledge_sources k
          WHERE k.embed_state = 'pending'
            AND k.status IN ('ready', 'needs_review')
            AND (k.embed_claimed_at IS NULL OR k.embed_claimed_at < now() - interval '5 minutes')
          ORDER BY k.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING s.id, s.tenant_id, s.embed_attempts
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_knowledge_embedding() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_knowledge_embedding() TO janus_worker")
    op.execute("GRANT UPDATE (embedding, embedding_model) ON knowledge_chunks TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (embedding, embedding_model) ON knowledge_chunks FROM janus_worker")
    op.execute("DROP FUNCTION IF EXISTS public.claim_knowledge_embedding()")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_embedding_model")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_sources_embed_pending")
    op.execute(
        """ALTER TABLE knowledge_sources
          DROP CONSTRAINT IF EXISTS knowledge_sources_embed_state_check,
          DROP COLUMN embed_error,
          DROP COLUMN embed_claimed_at,
          DROP COLUMN embed_attempts,
          DROP COLUMN embed_state"""
    )
    op.execute(
        "ALTER TABLE knowledge_sources ALTER COLUMN embedding_model TYPE varchar(60)"
        " USING left(embedding_model, 60)"
    )
    op.execute(
        """ALTER TABLE knowledge_chunks
          DROP COLUMN embedding_model,
          DROP COLUMN embedding"""
    )
    # The vector extension is left in place: other objects in the database may use it by now.
