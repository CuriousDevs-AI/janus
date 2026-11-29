"""Knowledge: one store for the company's own facts, used by every AI answer.

- knowledge_sources (until now unused) becomes the one store: a file (PDF, Word, Excel, CSV,
  text), a web page, pasted text, or a one-line fact. It gains a plain-words error, a content
  hash, refresh time, version, internal-only flag (access_scope 'internal'), and the worker's
  claim fields.
- knowledge_chunks gains the source title and a "where" (p. 3, rows 21-40), and a generated
  search vector ('simple' config, so Hindi in Devanagari and Hinglish are kept as written; the
  title is weighted A). pg_trgm indexes catch typos.
- knowledge_files keeps the uploaded file in Postgres, like company documents.
- knowledge_hits records which passages an AI answer used ("used in N answers").
- claim_knowledge_source() lets the worker take the next source to index.
- portfolio_knowledge rows move in: facts become fact sources, documents text sources with
  their passages. /v1/portfolio/knowledge now reads and writes this store.

Revision ID: 0141
Revises: 0137
"""

from alembic import op

revision: str = "0141"
down_revision: str = "0137"
branch_labels = None
depends_on = None

NEW_TABLES = ("knowledge_files", "knowledge_hits")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.execute("ALTER TABLE knowledge_sources DROP CONSTRAINT knowledge_sources_type_check")
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_sources_type_check "
        "CHECK (type IN ('file', 'url', 'text', 'fact'))"
    )
    op.execute(
        """ALTER TABLE knowledge_sources
          ADD COLUMN format varchar(10),
          ADD COLUMN error varchar(500),
          ADD COLUMN content_hash varchar(64),
          ADD COLUMN refreshed_at timestamptz,
          ADD COLUMN version integer NOT NULL DEFAULT 1,
          ADD COLUMN language varchar(10),
          ADD COLUMN updated_by bigint,
          ADD COLUMN review boolean NOT NULL DEFAULT false,
          ADD COLUMN attempts smallint NOT NULL DEFAULT 0,
          ADD COLUMN claimed_at timestamptz"""
    )
    op.execute("UPDATE knowledge_sources SET access_scope = 'everyone' WHERE access_scope IS NULL")
    op.execute("ALTER TABLE knowledge_sources ALTER COLUMN access_scope SET NOT NULL")
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_sources_scope_check "
        "CHECK (access_scope IN ('everyone', 'internal'))"
    )
    op.execute(
        "CREATE INDEX ix_knowledge_sources_processing ON knowledge_sources (id) "
        "WHERE status = 'processing'"
    )

    op.execute(
        """ALTER TABLE knowledge_chunks
          ADD COLUMN title varchar(300) NOT NULL DEFAULT '',
          ADD COLUMN location varchar(120)"""
    )
    op.execute(
        """ALTER TABLE knowledge_chunks ADD COLUMN search tsvector GENERATED ALWAYS AS (
          setweight(to_tsvector('simple', coalesce(title, '')), 'A')
          || setweight(to_tsvector('simple', content), 'D')) STORED"""
    )
    op.execute("CREATE INDEX ix_knowledge_chunks_search ON knowledge_chunks USING gin (search)")
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_trgm ON knowledge_chunks USING gin (content gin_trgm_ops)"
    )

    op.execute(
        """CREATE TABLE knowledge_files (
          id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          tenant_id bigint NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
          source_id bigint NOT NULL UNIQUE REFERENCES knowledge_sources(id) ON DELETE CASCADE,
          filename varchar(200) NOT NULL,
          content_type varchar(120) NOT NULL,
          size_bytes integer NOT NULL CHECK (size_bytes >= 0),
          sha256 varchar(64) NOT NULL,
          data bytea NOT NULL,
          uploaded_by bigint,
          uploaded_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute("CREATE INDEX ix_knowledge_files_tenant_id ON knowledge_files (tenant_id)")
    op.execute(
        """CREATE TABLE knowledge_hits (
          id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          tenant_id bigint NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
          source_id bigint NOT NULL REFERENCES knowledge_sources(id) ON DELETE CASCADE,
          chunk_id bigint REFERENCES knowledge_chunks(id) ON DELETE SET NULL,
          feature varchar(40) NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX ix_knowledge_hits_source ON knowledge_hits (tenant_id, source_id, created_at)"
    )
    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_access ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")

    # The worker reads the file (or fetches the page), writes passages and sets the status.
    op.execute("GRANT SELECT, UPDATE ON knowledge_sources TO janus_worker")
    op.execute("GRANT SELECT, INSERT, DELETE ON knowledge_chunks TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE knowledge_chunks_id_seq TO janus_worker")
    op.execute("GRANT SELECT ON knowledge_files TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.claim_knowledge_source()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.knowledge_sources s
         SET attempts = s.attempts + 1, claimed_at = now()
       WHERE s.id = (
         SELECT k.id FROM public.knowledge_sources k
          WHERE k.status = 'processing'
            AND (k.claimed_at IS NULL OR k.claimed_at < now() - interval '5 minutes')
          ORDER BY k.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING s.id, s.tenant_id, s.attempts
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_knowledge_source() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_knowledge_source() TO janus_worker")

    # Move the Portfolio's facts and documents into the one store.
    op.execute(
        """DO $$ DECLARE r record; sid bigint; BEGIN
          FOR r IN SELECT * FROM portfolio_knowledge WHERE kind = 'fact' ORDER BY id LOOP
            INSERT INTO knowledge_sources (tenant_id, type, name, content, status, access_scope,
                chunk_count, created_by, created_at, updated_at, refreshed_at)
            VALUES (r.tenant_id, 'fact', r.title, r.body,
                CASE WHEN r.status = 'approved' THEN 'ready' ELSE 'needs_review' END,
                'everyone', 1, r.created_by, r.created_at, r.created_at, r.created_at)
            RETURNING id INTO sid;
            INSERT INTO knowledge_chunks (source_id, tenant_id, chunk_index, content,
                token_count, title)
            VALUES (sid, r.tenant_id, 0, r.body, greatest(1, length(r.body) / 4), r.title);
          END LOOP;
          FOR r IN SELECT tenant_id, document, min(title) AS title, min(created_by) AS created_by,
                min(created_at) AS created_at, count(*) AS parts,
                string_agg(body, E'\n\n' ORDER BY passage) AS body
              FROM portfolio_knowledge WHERE kind = 'document'
              GROUP BY tenant_id, document LOOP
            INSERT INTO knowledge_sources (tenant_id, type, name, content, status, access_scope,
                chunk_count, created_by, created_at, updated_at, refreshed_at, format)
            VALUES (r.tenant_id, 'text', r.title, r.body, 'ready', 'everyone', r.parts,
                r.created_by, r.created_at, r.created_at, r.created_at, 'txt')
            RETURNING id INTO sid;
            INSERT INTO knowledge_chunks (source_id, tenant_id, chunk_index, content,
                token_count, title)
            SELECT sid, p.tenant_id, p.passage, p.body, greatest(1, length(p.body) / 4), p.title
              FROM portfolio_knowledge p
             WHERE p.kind = 'document' AND p.tenant_id = r.tenant_id
               AND p.document IS NOT DISTINCT FROM r.document;
          END LOOP;
        END $$"""
    )
    op.execute("DELETE FROM portfolio_knowledge")


def downgrade() -> None:
    # Facts and pasted text go back to the Portfolio's table; files and web pages cannot.
    op.execute(
        """INSERT INTO portfolio_knowledge (tenant_id, kind, status, title, body, document,
              passage, created_by, created_at)
          SELECT s.tenant_id, 'fact',
                 CASE WHEN s.status = 'needs_review' THEN 'suggested' ELSE 'approved' END,
                 left(s.name, 200), left(coalesce(s.content, ''), 4000), NULL, 0, u.id,
                 s.created_at
            FROM knowledge_sources s LEFT JOIN users u ON u.id = s.created_by
           WHERE s.type = 'fact'"""
    )
    op.execute(
        """INSERT INTO portfolio_knowledge (tenant_id, kind, status, title, body, document,
              passage, created_by, created_at)
          SELECT c.tenant_id, 'document', 'approved', left(s.name, 200), left(c.content, 4000),
                 'k' || s.id, coalesce(c.chunk_index, 0), u.id, s.created_at
            FROM knowledge_chunks c JOIN knowledge_sources s ON s.id = c.source_id
            LEFT JOIN users u ON u.id = s.created_by
           WHERE s.type = 'text' AND s.status = 'ready'"""
    )
    op.execute("DROP FUNCTION public.claim_knowledge_source()")
    op.execute("REVOKE SELECT, UPDATE ON knowledge_sources FROM janus_worker")
    op.execute("REVOKE SELECT, INSERT, DELETE ON knowledge_chunks FROM janus_worker")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE knowledge_chunks_id_seq FROM janus_worker")
    op.execute("DROP TABLE knowledge_hits")
    op.execute("DROP TABLE knowledge_files")
    op.execute("DELETE FROM knowledge_sources")
    op.execute("DROP INDEX ix_knowledge_chunks_trgm")
    op.execute("DROP INDEX ix_knowledge_chunks_search")
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN search")
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN location, DROP COLUMN title")
    op.execute("DROP INDEX ix_knowledge_sources_processing")
    op.execute("ALTER TABLE knowledge_sources DROP CONSTRAINT knowledge_sources_scope_check")
    op.execute("ALTER TABLE knowledge_sources ALTER COLUMN access_scope DROP NOT NULL")
    op.execute(
        """ALTER TABLE knowledge_sources
          DROP COLUMN format, DROP COLUMN error, DROP COLUMN content_hash,
          DROP COLUMN refreshed_at, DROP COLUMN version, DROP COLUMN language,
          DROP COLUMN updated_by, DROP COLUMN review, DROP COLUMN attempts,
          DROP COLUMN claimed_at"""
    )
    op.execute("ALTER TABLE knowledge_sources DROP CONSTRAINT knowledge_sources_type_check")
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_sources_type_check "
        "CHECK (type IN ('document', 'page', 'website', 'qa', 'app'))"
    )
