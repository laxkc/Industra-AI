import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from app.database import get_db
from app.schemas.document import DocumentResponse
from app.schemas.session import SessionDocumentsResponse, SessionResponse

_qlog = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _build_display_name() -> str:
    now = datetime.now(timezone.utc)
    return f"Session · {now.strftime('%b %d, %H:%M')}"


def _row_to_session(row: dict, conn, include_documents: bool = False) -> SessionResponse:
    """Enrich a sessions row with live document counts (and optionally documents)."""
    sid = str(row["id"])

    counts = conn.execute(
        """
        SELECT
            COUNT(*)                                          AS total,
            COUNT(*) FILTER (WHERE status = 'embedded')      AS ready,
            COUNT(*) FILTER (WHERE status = 'failed')        AS failed
        FROM documents
        WHERE session_id = %s
        """,
        (sid,),
    ).fetchone()

    documents = []
    if include_documents:
        doc_rows = conn.execute(
            "SELECT * FROM documents WHERE session_id = %s ORDER BY created_at ASC",
            (sid,),
        ).fetchall()
        documents = [_row_to_document(r) for r in doc_rows]

    return SessionResponse(
        session_id=sid,
        display_name=row["display_name"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=row.get("last_error"),
        document_count=counts["total"],
        ready_document_count=counts["ready"],
        failed_document_count=counts["failed"],
        documents=documents,
    )


def _row_to_document(row: dict) -> DocumentResponse:
    return DocumentResponse(
        document_id=str(row["id"]),
        session_id=str(row["session_id"]) if row["session_id"] else None,
        original_filename=row["original_filename"],
        mime_type=row["mime_type"],
        status=row["status"],
        latest_version_id=str(row["latest_version_id"]) if row["latest_version_id"] else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=row["last_error"],
    )


# ── POST /sessions ────────────────────────────────────────────────────────────

class CreateSessionBody(BaseModel):
    display_name: Optional[str] = None


@router.post("", response_model=SessionResponse, status_code=201)
def create_session(
    body: CreateSessionBody = Body(default_factory=CreateSessionBody),
) -> SessionResponse:
    name = (body.display_name or "").strip() or _build_display_name()
    with get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO sessions (id, display_name, status)
            VALUES (gen_random_uuid(), %s, 'active')
            RETURNING *
            """,
            (name,),
        ).fetchone()
        return _row_to_session(row, conn)


# ── GET /sessions ────────────────────────────────────────────────────────────

@router.get("", response_model=list[SessionResponse])
def list_sessions(limit: int = 20) -> list[SessionResponse]:
    """Return all sessions ordered by most-recently-updated."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT %s",
            (limit,),
        ).fetchall()
        return [_row_to_session(row, conn) for row in rows]


# ── GET /sessions/latest ─────────────────────────────────────────────────────

@router.get("/latest", response_model=SessionResponse | None)
def get_latest_session() -> SessionResponse | None:
    """Return the most-recently-updated session that has at least one document, or None."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT s.*
            FROM sessions s
            WHERE EXISTS (
                SELECT 1 FROM documents d WHERE d.session_id = s.id
            )
            ORDER BY s.updated_at DESC
            LIMIT 1
            """
        ).fetchone()
        if not row:
            return None
        return _row_to_session(row, conn)


# ── GET /sessions/{session_id} ────────────────────────────────────────────────

@router.get("/{session_id}", response_model=SessionResponse)
def get_session(session_id: str) -> SessionResponse:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        return _row_to_session(row, conn, include_documents=True)


# ── DELETE /sessions/{session_id} ────────────────────────────────────────────

@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: str) -> None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s", (session_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")

        # Explicit cascade: jobs → documents → session_queries → session.
        # Defensive against DB engines that don't enforce FK cascades.
        conn.execute(
            "DELETE FROM jobs WHERE document_id IN (SELECT id FROM documents WHERE session_id = %s)",
            (session_id,),
        )
        conn.execute("DELETE FROM documents WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM session_queries WHERE session_id = %s", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))

    # Memory tool storage lives outside Postgres — clean up the
    # per-session directory so file leftovers don't accumulate.
    from app.config import MEMORIES_DIR
    from app.memory_tool import cleanup_session_memory
    cleanup_session_memory(session_id, MEMORIES_DIR)


# ── GET /sessions/{session_id}/documents ─────────────────────────────────────

@router.get("/{session_id}/documents", response_model=SessionDocumentsResponse)
def list_session_documents(session_id: str) -> SessionDocumentsResponse:
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

        rows = conn.execute(
            "SELECT * FROM documents WHERE session_id = %s ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()

        return SessionDocumentsResponse(
            session_id=session_id,
            documents=[_row_to_document(r) for r in rows],
        )


# ── GET /sessions/{session_id}/starter-questions ─────────────────────────────

from app.schemas.starter import StarterQuestionsResponse  # noqa: E402
from app.starter import generate_starter_questions  # noqa: E402


@router.get(
    "/{session_id}/starter-questions",
    response_model=StarterQuestionsResponse,
)
def list_starter_questions(session_id: str) -> StarterQuestionsResponse:
    """Four starter prompts tailored to the session's embedded docs.

    Forge v6 Ready-summary fuel — surfaced by the client's
    `useStarterQuestions(sessionId)` hook.  Returns 422 when the session
    has no embedded docs yet (client falls back to curated prompts).
    Tier-a heuristic only; LLM rewrite is S-3.
    """
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

        embedded_count_row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM documents
            WHERE session_id = %s AND status = 'embedded'
            """,
            (session_id,),
        ).fetchone()
    if not embedded_count_row or embedded_count_row["n"] == 0:
        raise HTTPException(
            status_code=422,
            detail="No embedded documents yet — retry once indexing completes.",
        )

    items = generate_starter_questions(session_id)
    return StarterQuestionsResponse(items=items)


# ── POST /sessions/{session_id}/documents (file upload) ──────────────────────

import uuid  # noqa: E402

from fastapi import UploadFile, File  # noqa: E402

from app.storage import create_document_dirs, save_uploaded_pdf  # noqa: E402


@router.post("/{session_id}/documents", response_model=DocumentResponse, status_code=201)
async def upload_session_document(
    session_id: str,
    file: UploadFile = File(...),
) -> DocumentResponse:
    with get_db() as conn:
        session_row = conn.execute(
            "SELECT id FROM sessions WHERE id = %s",
            (session_id,),
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Session not found")

    allowed = {"application/pdf", "text/plain", "text/markdown"}
    content_type = file.content_type or ""
    filename = file.filename or "upload"
    if content_type not in allowed and not filename.endswith((".pdf", ".txt", ".md")):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {content_type}. Upload a PDF, TXT, or MD file.",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    # Generate document_id in Python so we can save the file before INSERT
    document_id = str(uuid.uuid4())
    create_document_dirs(document_id)
    saved_path = save_uploaded_pdf(document_id, file_bytes)

    with get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO documents (id, session_id, original_filename, mime_type, status, storage_path)
            VALUES (%s, %s, %s, %s, 'uploaded', %s)
            RETURNING *
            """,
            (document_id, session_id, filename, content_type or "application/pdf", str(saved_path)),
        ).fetchone()

        # Auto-rename session on first upload — strip extension, max 60 chars
        doc_count = conn.execute(
            "SELECT COUNT(*) AS n FROM documents WHERE session_id = %s",
            (session_id,),
        ).fetchone()["n"]
        if doc_count == 1:
            import os as _os
            base_name = _os.path.splitext(filename)[0][:60]
            conn.execute(
                "UPDATE sessions SET display_name = %s, updated_at = now() WHERE id = %s",
                (base_name, session_id),
            )

    return DocumentResponse(
        document_id=document_id,
        session_id=session_id,
        original_filename=row["original_filename"],
        mime_type=row["mime_type"],
        status=row["status"],
        latest_version_id=None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_error=None,
    )


# Per-turn streaming (``POST /sessions/{id}/query_stream``) lives in
# ``app/routers/query.py``. Query history (``GET /sessions/{id}/queries``)
# lives in ``app/routers/history.py``. Both mount under the same prefix.
