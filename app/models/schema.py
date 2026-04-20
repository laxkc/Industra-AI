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

# ── Phase Y-1: session-scoped memory layer ─────────────────────────────────
# Per-session typed state the planner reads before classification and the
# orchestrator writes after verifier-ACCEPT.  One row per (session_id,
# namespace); content is typed JSONB validated by the pydantic models in
# ``app/schemas/session_memory.py``.  Size-capped at 4 KB at write time.
#
# Cascades with the session: ON DELETE CASCADE drops all namespaces when
# a session is deleted (privacy + replay isolation per Phase Y-12).
CREATE_SESSION_MEMORY_TABLE = """
CREATE TABLE IF NOT EXISTS session_memory (
    session_id     UUID        NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    namespace      TEXT        NOT NULL,
    content        JSONB       NOT NULL DEFAULT '{}'::jsonb,
    schema_version INTEGER     NOT NULL DEFAULT 1,
    version        INTEGER     NOT NULL DEFAULT 1,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (session_id, namespace)
);
"""

CREATE_SESSION_MEMORY_UPDATED_INDEX = """
CREATE INDEX IF NOT EXISTS idx_session_memory_updated_at
    ON session_memory (updated_at DESC);
"""

ALL_TABLES.append(CREATE_SESSION_MEMORY_TABLE)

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

# ── Phase 5: agent-orchestrator persistence columns (reproducibility) ────────

ADD_PLAN_JSON_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS plan_json JSONB DEFAULT NULL;
"""

ADD_VERDICT_JSON_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS verdict_json JSONB DEFAULT NULL;
"""

ADD_PROMPT_VERSIONS_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS prompt_versions_json JSONB DEFAULT NULL;
"""

ADD_DATA_VERSIONS_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS data_versions_json JSONB DEFAULT NULL;
"""

ADD_AGENT_SOURCE_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS agent_source TEXT DEFAULT NULL;
"""

# ── Phase Q: conversation-history fidelity (trail parity on reload) ──────────
# Columns are additive and nullable so pre-Phase-Q rows continue to render.

ADD_TOOL_CALLS_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS tool_calls JSONB DEFAULT NULL;
"""

ADD_EVIDENCE_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS evidence JSONB DEFAULT NULL;
"""

ADD_SKILL_USED_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS skill_used TEXT DEFAULT NULL;
"""

ADD_EVENT_LOG_TO_QUERIES = """
ALTER TABLE session_queries
    ADD COLUMN IF NOT EXISTS event_log JSONB DEFAULT NULL;
"""

# ── Phase 5: failure_reports table (for 👎 feedback flow) ───────────────────

CREATE_FAILURE_REPORTS_TABLE = """
CREATE TABLE IF NOT EXISTS failure_reports (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id     UUID NOT NULL,
    query_id       UUID,
    question       TEXT NOT NULL,
    answer         TEXT NOT NULL,
    user_comment   TEXT,
    suggested_page INTEGER,
    reason_code    TEXT,
    status         TEXT NOT NULL DEFAULT 'open',
    triage_notes   TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

CREATE_FAILURE_REPORTS_STATUS_INDEX = """
CREATE INDEX IF NOT EXISTS idx_failure_reports_status_created
    ON failure_reports (status, created_at DESC);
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
    # Phase 5 reproducibility + persistence
    ADD_PLAN_JSON_TO_QUERIES,
    ADD_VERDICT_JSON_TO_QUERIES,
    ADD_PROMPT_VERSIONS_TO_QUERIES,
    ADD_DATA_VERSIONS_TO_QUERIES,
    ADD_AGENT_SOURCE_TO_QUERIES,
    # Phase Q conversation-history fidelity
    ADD_TOOL_CALLS_TO_QUERIES,
    ADD_EVIDENCE_TO_QUERIES,
    ADD_SKILL_USED_TO_QUERIES,
    ADD_EVENT_LOG_TO_QUERIES,
]

# New tables added in Phase 5.
ALL_TABLES.append(CREATE_FAILURE_REPORTS_TABLE)
ALTER_STATEMENTS.append(CREATE_FAILURE_REPORTS_STATUS_INDEX)

# Phase Y-1 — session_memory index (created via ALTER list because
# ``session_memory`` is created above; the index creation is idempotent
# and runs in the ALTER pass).
ALTER_STATEMENTS.append(CREATE_SESSION_MEMORY_UPDATED_INDEX)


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
