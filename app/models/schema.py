"""
SQL schema for Phase 1.

Tables created here:
  - sessions   : groups documents under one user interaction context
  - documents  : uploaded PDF files and their processing state
  - jobs       : background processing tasks with progress tracking

Later phases will add: sections, chunks, images.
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

ALL_TABLES = [
    CREATE_SESSIONS_TABLE,
    CREATE_DOCUMENTS_TABLE,
    CREATE_JOBS_TABLE,
]


def run_migrations(conn) -> None:
    """Create all tables if they do not already exist."""
    for statement in ALL_TABLES:
        conn.execute(statement)
    conn.commit()
