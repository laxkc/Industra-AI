"""Idempotent DDL. Run on every startup by ``app.main.lifespan``.

All statements use ``IF NOT EXISTS`` / ``ADD COLUMN IF NOT EXISTS`` so
they're safe to re-run. Pre-existing tables (``document_versions``,
``pages``, ``sections``, ``chunks``, ``assets``, ``links``,
``tables_data``, ``session_queries``) were seeded by the original
scaffold and are only ALTERed here.
"""


_CREATE_TABLES: tuple[str, ...] = (
    # sessions
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        display_name TEXT        NOT NULL,
        status       TEXT        NOT NULL DEFAULT 'active',
        last_error   TEXT,
        created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    """,
    # documents
    """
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
    """,
    # jobs
    """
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
    """,
    # failure_reports — 👎 feedback flow
    """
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
    """,
)


_ALTER_STATEMENTS: tuple[str, ...] = (
    # chunks + assets: section FK
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS section_id UUID REFERENCES sections(id) ON DELETE SET NULL;",
    "ALTER TABLE assets ADD COLUMN IF NOT EXISTS section_id UUID REFERENCES sections(id) ON DELETE SET NULL;",

    # chunks: generated tsvector column + GIN index (full-text search)
    """
    ALTER TABLE chunks
        ADD COLUMN IF NOT EXISTS text_tsv tsvector
        GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
    """,
    "CREATE INDEX IF NOT EXISTS idx_chunks_text_tsv ON chunks USING GIN(text_tsv);",

    # session_queries: rich answer fields (citations, artifact, retrieval summary)
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS confidence TEXT NOT NULL DEFAULT 'low';",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS pages_cited JSONB NOT NULL DEFAULT '[]';",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS sections_cited JSONB NOT NULL DEFAULT '[]';",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS has_diagrams BOOLEAN NOT NULL DEFAULT FALSE;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS image_paths JSONB NOT NULL DEFAULT '[]';",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS context_truncated BOOLEAN NOT NULL DEFAULT FALSE;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS artifact JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS matches JSONB NOT NULL DEFAULT '[]';",

    # session_queries: thinking-trail columns (null on current rows)
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS plan_json JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS verdict_json JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS prompt_versions_json JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS data_versions_json JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS agent_source TEXT DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS tool_calls JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS evidence JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS skill_used TEXT DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS event_log JSONB DEFAULT NULL;",
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS intent TEXT DEFAULT NULL;",
    # Structured error / fallback-source code for ops dashboards.
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS error_code TEXT DEFAULT NULL;",

    # Phase E — per-turn cost telemetry.  Aggregated token counts +
    # cache hit rate + USD estimate across every Claude call in the turn
    # (intent + clarify + planner + main + retries + memory-loop + suggest).
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS cost_metrics JSONB DEFAULT NULL;",

    # Phase H — coverage-gate snapshot (strength, top_score, lexical_signal,
    # has_required_chunk_types, reason).
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS coverage_metrics JSONB DEFAULT NULL;",

    # Phase I — grounding-verifier snapshot (counts of uncited / invalid
    # / unanchored claims + the reason string).  Persisted even when the
    # verifier runs in shadow mode so we can A/B before promoting.
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS grounding_metrics JSONB DEFAULT NULL;",

    # Phase J — confidence calibration breakdown (claimed / coverage_cap /
    # grounding_cap / final / downgrade_reason).
    "ALTER TABLE session_queries ADD COLUMN IF NOT EXISTS confidence_metrics JSONB DEFAULT NULL;",

    # failure_reports index
    "CREATE INDEX IF NOT EXISTS idx_failure_reports_status_created ON failure_reports (status, created_at DESC);",
)


def run_migrations(conn) -> None:
    """Apply every DDL statement in order. Idempotent."""
    for statement in _CREATE_TABLES:
        conn.execute(statement)
    for statement in _ALTER_STATEMENTS:
        conn.execute(statement)
    conn.commit()
