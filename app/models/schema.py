"""
SQL schema — all phases.

Tables managed here:
  Phase 1 : sessions, documents, jobs
  Phase 6 : ALTER chunks/assets to add section_id FK (idempotent)

The pre-existing tables (document_versions, pages, sections, chunks,
assets, links, tables_data, session_queries) were created by the
project scaffold and are not re-created here.  Phase 6 only adds the
two missing FK columns via ALTER TABLE … ADD COLUMN IF NOT EXISTS.
"""

CREATE_SESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS sessions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    display_name TEXT        NOT NULL,
    status       TEXT        NOT NULL DEFAULT 'active',
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

CREATE_DOCUMENTS_TABLE = """
CREATE TABLE IF NOT EXISTS documents (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id        UUID REFERENCES sessions(id) ON DELETE SET NULL,
    original_filename TEXT        NOT NULL,
    mime_type         TEXT        NOT NULL DEFAULT 'application/pdf',
    status            TEXT        NOT NULL DEFAULT 'uploaded',
    storage_path      TEXT,
    latest_version_id UUID,
    last_error        TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

CREATE_JOBS_TABLE = """
CREATE TABLE IF NOT EXISTS jobs (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    job_type    TEXT        NOT NULL DEFAULT 'ingestion',
    status      TEXT        NOT NULL DEFAULT 'queued',
    progress    INTEGER     NOT NULL DEFAULT 0,
    message     TEXT        NOT NULL DEFAULT '',
    error       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# ── Phase 6: add section_id FK to chunks and assets ──────────────────────────
# ALTER TABLE … ADD COLUMN IF NOT EXISTS is idempotent — safe on every startup.

ADD_SECTION_ID_TO_CHUNKS = """
ALTER TABLE chunks
    ADD COLUMN IF NOT EXISTS section_id UUID
    REFERENCES sections(id) ON DELETE SET NULL;
"""

ADD_SECTION_ID_TO_ASSETS = """
ALTER TABLE assets
    ADD COLUMN IF NOT EXISTS section_id UUID
    REFERENCES sections(id) ON DELETE SET NULL;
"""

# ── Phase 7: Full-Text Search on chunks ──────────────────────────────────────
# Generated stored tsvector column — kept in sync by Postgres automatically.
# ts_rank_cd (cover density) rewards close-together term matches in short chunks.

ADD_FTS_COLUMN_TO_CHUNKS = """
ALTER TABLE chunks
    ADD COLUMN IF NOT EXISTS text_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
"""

CREATE_FTS_INDEX_ON_CHUNKS = """
CREATE INDEX IF NOT EXISTS idx_chunks_text_tsv
    ON chunks USING GIN(text_tsv);
"""

ALL_TABLES = [
    CREATE_SESSIONS_TABLE,
    CREATE_DOCUMENTS_TABLE,
    CREATE_JOBS_TABLE,
]

# DDL that alters existing tables — run separately after table creation.
# ── Rich fields on session_queries (idempotent) ───────────────────────────────

ADD_CONFIDENCE_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS confidence TEXT NOT NULL DEFAULT 'low';
"""

ADD_PAGES_CITED_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS pages_cited JSONB NOT NULL DEFAULT '[]';
"""

ADD_SECTIONS_CITED_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS sections_cited JSONB NOT NULL DEFAULT '[]';
"""

ADD_HAS_DIAGRAMS_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS has_diagrams BOOLEAN NOT NULL DEFAULT FALSE;
"""

ADD_IMAGE_PATHS_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS image_paths JSONB NOT NULL DEFAULT '[]';
"""

ADD_CONTEXT_TRUNCATED_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS context_truncated BOOLEAN NOT NULL DEFAULT FALSE;
"""

ADD_ARTIFACT_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS artifact JSONB DEFAULT NULL;
"""

ADD_MATCHES_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS matches JSONB NOT NULL DEFAULT '[]';
"""

ALTER_STATEMENTS = [
    ADD_SECTION_ID_TO_CHUNKS,
    ADD_SECTION_ID_TO_ASSETS,
    ADD_FTS_COLUMN_TO_CHUNKS,
    CREATE_FTS_INDEX_ON_CHUNKS,
    ADD_CONFIDENCE_TO_QUERIES,
    ADD_PAGES_CITED_TO_QUERIES,
    ADD_SECTIONS_CITED_TO_QUERIES,
    ADD_HAS_DIAGRAMS_TO_QUERIES,
    ADD_IMAGE_PATHS_TO_QUERIES,
    ADD_CONTEXT_TRUNCATED_TO_QUERIES,
    ADD_ARTIFACT_TO_QUERIES,
    ADD_MATCHES_TO_QUERIES,
]


def run_migrations(conn) -> None:
    """
    Apply all schema migrations.

    - CREATE TABLE IF NOT EXISTS for owned tables
    - ALTER TABLE … ADD COLUMN IF NOT EXISTS for FK additions
    All statements are idempotent and safe to re-run on every startup.
    """
    for statement in ALL_TABLES:
        conn.execute(statement)
    for statement in ALTER_STATEMENTS:
        conn.execute(statement)
    conn.commit()
