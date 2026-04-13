from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.database import get_db
from app.schemas.document import DocumentResponse
from app.schemas.session import SessionDocumentsResponse, SessionResponse

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _build_display_name() -> str:
    now = datetime.now(timezone.utc)
    return f"Session {now.strftime('%b %d, %Y %H:%M')} UTC"


def _row_to_session(row: dict, conn) -> SessionResponse:
    """Enrich a sessions row with live document counts."""
    sid = str(row["id"])

    counts = conn.execute(
        """
        SELECT
            COUNT(*)                                          AS total,
            COUNT(*) FILTER (WHERE status = 'ready')         AS ready,
            COUNT(*) FILTER (WHERE status = 'failed')        AS failed
        FROM documents
        WHERE session_id = %s
        """,
        (sid,),
    ).fetchone()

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

@router.post("", response_model=SessionResponse, status_code=201)
def create_session() -> SessionResponse:
    with get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO sessions (id, display_name, status)
            VALUES (gen_random_uuid(), %s, 'active')
            RETURNING *
            """,
            (_build_display_name(),),
        ).fetchone()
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
        return _row_to_session(row, conn)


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


# ── POST /sessions/{session_id}/documents (file upload) ──────────────────────

import uuid  # noqa: E402

from fastapi import UploadFile, File  # noqa: E402

from app.services.storage import create_document_dirs, save_uploaded_pdf  # noqa: E402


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


# ── GET /sessions/{session_id}/queries ───────────────────────────────────────

from app.schemas.query import SessionQueryHistoryResponse  # noqa: E402


@router.get("/{session_id}/queries", response_model=SessionQueryHistoryResponse)
def list_session_queries(session_id: str) -> SessionQueryHistoryResponse:
    """Stub — returns empty history until Phase 9 implements querying."""
    return SessionQueryHistoryResponse(session_id=session_id, queries=[])


# ── POST /sessions/{session_id}/query ────────────────────────────────────────

from app.schemas.query import SessionQueryRequest, SessionQueryResponse  # noqa: E402


@router.post("/{session_id}/query", response_model=SessionQueryResponse)
def query_session(session_id: str, body: SessionQueryRequest) -> SessionQueryResponse:
    """Stub — returns a placeholder until Phase 9 implements Claude answering."""
    return SessionQueryResponse(
        session_id=session_id,
        question=body.question,
        answer=(
            "The query pipeline is not yet implemented. "
            "Complete Phases 2–9 to enable answering."
        ),
        queried_document_ids=body.document_ids,
        matches=[],
    )
