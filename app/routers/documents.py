from fastapi import APIRouter, BackgroundTasks, HTTPException, Query

from app.database import get_db
from app.schemas.document import DocumentResponse, ProcessResponse

router = APIRouter(prefix="/documents", tags=["documents"])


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


# ── GET /documents/{document_id} ─────────────────────────────────────────────

@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(document_id: str) -> DocumentResponse:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        return _row_to_document(row)


# ── POST /documents/{document_id}/process ────────────────────────────────────

@router.post("/{document_id}/process", response_model=ProcessResponse, status_code=202)
def process_document(
    document_id: str,
    background_tasks: BackgroundTasks,
) -> ProcessResponse:
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise HTTPException(status_code=404, detail="Document not found")

        if doc_row["status"] != "uploaded":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Document is already in state '{doc_row['status']}'. "
                    "Only 'uploaded' documents can be processed."
                ),
            )

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, 'ingestion', 'queued', 0, 'Queued for processing')
            RETURNING *
            """,
            (document_id,),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = 'parsing', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    job_id = str(job_row["id"])
    file_path = doc_row["storage_path"]

    from app.services.job_runner import run_ingestion_job  # noqa: PLC0415
    background_tasks.add_task(run_ingestion_job, job_id, document_id, file_path)

    return ProcessResponse(
        document_id=document_id,
        job_id=job_id,
        status="queued",
        queue="ingestion",
    )


# ── POST /documents/{document_id}/structure ──────────────────────────────────

@router.post("/{document_id}/structure", response_model=ProcessResponse, status_code=202)
def structure_document(
    document_id: str,
    background_tasks: BackgroundTasks,
) -> ProcessResponse:
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise HTTPException(status_code=404, detail="Document not found")

        if doc_row["status"] not in ("ready", "structured"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Document is in state '{doc_row['status']}'. "
                    "Phase 1 (ingestion) must be complete before structuring."
                ),
            )

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, 'structuring', 'queued', 0, 'Queued for structuring')
            RETURNING *
            """,
            (document_id,),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = 'structuring', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    job_id = str(job_row["id"])

    from app.services.job_runner import run_structuring_job  # noqa: PLC0415
    background_tasks.add_task(run_structuring_job, job_id, document_id)

    return ProcessResponse(
        document_id=document_id,
        job_id=job_id,
        status="queued",
        queue="structuring",
    )


# ── POST /documents/{document_id}/reconstruct ────────────────────────────────

@router.post("/{document_id}/reconstruct", response_model=ProcessResponse, status_code=202)
def reconstruct_document(
    document_id: str,
    background_tasks: BackgroundTasks,
) -> ProcessResponse:
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise HTTPException(status_code=404, detail="Document not found")

        if doc_row["status"] not in ("structured", "reconstructed"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Document is in state '{doc_row['status']}'. "
                    "Phase 2 (structuring) must be complete before reconstruction."
                ),
            )

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, 'reconstruction', 'queued', 0, 'Queued for reconstruction')
            RETURNING *
            """,
            (document_id,),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = 'reconstructing', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    job_id = str(job_row["id"])

    from app.services.job_runner import run_reconstruction_job  # noqa: PLC0415
    background_tasks.add_task(run_reconstruction_job, job_id, document_id)

    return ProcessResponse(
        document_id=document_id,
        job_id=job_id,
        status="queued",
        queue="reconstruction",
    )
@router.post("/{document_id}/chunk", response_model=ProcessResponse, status_code=202)
def chunk_document(
    document_id: str,
    background_tasks: BackgroundTasks,
) -> ProcessResponse:
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise HTTPException(status_code=404, detail="Document not found")

        allowed = ("structured", "reconstructed", "chunked")
        if doc_row["status"] not in allowed:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Document is in state '{doc_row['status']}'. "
                    "Phase 2 (structuring) must be complete before chunking."
                ),
            )

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, 'chunking', 'queued', 0, 'Queued for chunking')
            RETURNING *
            """,
            (document_id,),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = 'chunking', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    job_id = str(job_row["id"])

    from app.services.job_runner import run_chunking_job  # noqa: PLC0415
    background_tasks.add_task(run_chunking_job, job_id, document_id)

    return ProcessResponse(
        document_id=document_id,
        job_id=job_id,
        status="queued",
        queue="chunking",
    )
@router.get("/{document_id}/pages")
def get_document_pages(document_id: str) -> list[dict]:
    """Return all structured page objects for a document (from disk)."""
    from app.services.storage import list_page_jsons  # noqa: PLC0415

    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")

    pages = list_page_jsons(document_id)
    if not pages:
        raise HTTPException(status_code=404, detail="No pages found. Run ingestion first.")
    return pages


# ── POST /documents/{document_id}/embed ──────────────────────────────────────

@router.post("/{document_id}/embed", response_model=ProcessResponse, status_code=202)
def embed_document(
    document_id: str,
    background_tasks: BackgroundTasks,
) -> ProcessResponse:
    with get_db() as conn:
        doc_row = conn.execute(
            "SELECT * FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not doc_row:
            raise HTTPException(status_code=404, detail="Document not found")

        allowed = ("chunked", "embedded")
        if doc_row["status"] not in allowed:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Document is in state '{doc_row['status']}'. "
                    "Phase 4 (chunking) must be complete before embedding."
                ),
            )

        job_row = conn.execute(
            """
            INSERT INTO jobs (id, document_id, job_type, status, progress, message)
            VALUES (gen_random_uuid(), %s, 'embedding', 'queued', 0, 'Queued for embedding')
            RETURNING *
            """,
            (document_id,),
        ).fetchone()

        conn.execute(
            "UPDATE documents SET status = 'embedding', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    job_id = str(job_row["id"])

    from app.services.job_runner import run_embedding_job  # noqa: PLC0415
    background_tasks.add_task(run_embedding_job, job_id, document_id)

    return ProcessResponse(
        document_id=document_id,
        job_id=job_id,
        status="queued",
        queue="embedding",
    )


# ── POST /documents/{document_id}/reset ──────────────────────────────────────

@router.post("/{document_id}/reset", response_model=DocumentResponse)
def reset_document(document_id: str) -> DocumentResponse:
    """
    Reset a document back to 'ready' so the pipeline can re-run from the
    structure phase (phases 2–5: structure → reconstruct → chunk → embed).

    Use this when structuring produced all parse_failed=True results (e.g.
    due to API rate limiting) or when the document is stuck in a terminal
    state. Not allowed while the document is actively processing.

    Allowed from: embedded, failed, structured, reconstructed, chunked.
    """
    RESETTABLE = {"embedded", "failed", "structured", "reconstructed", "chunked"}
    BLOCKED = {"parsing", "structuring", "reconstructing", "chunking", "embedding"}

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE id = %s", (document_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")

        if row["status"] in BLOCKED:
            raise HTTPException(
                status_code=409,
                detail=f"Document is actively processing (status='{row['status']}'). Wait for it to finish before resetting.",
            )
        if row["status"] not in RESETTABLE:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot reset document in status '{row['status']}'. Must be one of: {sorted(RESETTABLE)}.",
            )

        conn.execute(
            "UPDATE documents SET status = 'ready', last_error = NULL, updated_at = NOW() WHERE id = %s",
            (document_id,),
        )
        updated = conn.execute(
            "SELECT * FROM documents WHERE id = %s", (document_id,)
        ).fetchone()

    return _row_to_document(updated)