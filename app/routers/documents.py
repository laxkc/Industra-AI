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


# ── GET /documents/{document_id}/sections ────────────────────────────────────

@router.get("/{document_id}/sections")
def get_document_sections(document_id: str) -> list[dict]:
    """Return all reconstructed sections for a document (from DB)."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, latest_version_id FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")

        version_id = row["latest_version_id"]
        if not version_id:
            raise HTTPException(
                status_code=404,
                detail="No document version found. Run ingestion first.",
            )

        sections = conn.execute(
            """
            SELECT id, page_number, heading, order_index, content, created_at
            FROM sections
            WHERE document_version_id = %s
            ORDER BY order_index
            """,
            (str(version_id),),
        ).fetchall()

    if not sections:
        raise HTTPException(
            status_code=404,
            detail="No sections found. Run reconstruction first.",
        )

    return [
        {
            "section_id": str(s["id"]),
            "heading": s["heading"],
            "start_page": s["page_number"],
            "order_index": s["order_index"],
            "content_preview": s["content"][:200] + "…" if len(s["content"]) > 200 else s["content"],
        }
        for s in sections
    ]


# ── POST /documents/{document_id}/chunk ──────────────────────────────────────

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


# ── GET /documents/{document_id}/chunks ──────────────────────────────────────

@router.get("/{document_id}/chunks")
def get_document_chunks(document_id: str) -> list[dict]:
    """Return a summary of all chunks for a document (from DB)."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, latest_version_id FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")

        version_id = row["latest_version_id"]
        if not version_id:
            raise HTTPException(
                status_code=404,
                detail="No document version found. Run ingestion first.",
            )

        chunks = conn.execute(
            """
            SELECT id, page_number, chunk_index, chunk_type, section_heading,
                   text, image_path, metadata
            FROM chunks
            WHERE document_version_id = %s
            ORDER BY chunk_index
            """,
            (str(version_id),),
        ).fetchall()

    if not chunks:
        raise HTTPException(
            status_code=404,
            detail="No chunks found. Run chunking first.",
        )

    return [
        {
            "chunk_id": str(c["id"]),
            "chunk_index": c["chunk_index"],
            "chunk_type": c["chunk_type"],
            "page_number": c["page_number"],
            "section_heading": c["section_heading"],
            "text_preview": c["text"][:150] + "…" if len(c["text"]) > 150 else c["text"],
            "has_image": c["image_path"] is not None,
        }
        for c in chunks
    ]


# ── GET /documents/{document_id}/pages ───────────────────────────────────────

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


# ── GET /documents/{document_id}/search ──────────────────────────────────────

@router.get("/{document_id}/search")
def search_document(
    document_id: str,
    q: str = Query(..., description="Natural language search query"),
    top_k: int = Query(default=10, ge=1, le=50),
    chunk_type: str | None = Query(default=None, description="Filter by chunk type: text, steps, figure, table"),
) -> list[dict]:
    """
    Semantic search over a document's chunks using BGE-M3 embeddings.
    Returns top_k results ranked by cosine similarity.
    """
    from app.services.embeddings.embedder import get_model      # noqa: PLC0415
    from app.services.embeddings.weaviate_store import search   # noqa: PLC0415

    with get_db() as conn:
        row = conn.execute(
            "SELECT status FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        if row["status"] != "embedded":
            raise HTTPException(
                status_code=409,
                detail=f"Document status is '{row['status']}'. Run Phase 5 (embed) first.",
            )

    model = get_model()
    query_vector = model.embed_query(q)

    hits = search(
        query_vector=query_vector,
        top_k=top_k,
        document_id=document_id,
        chunk_type=chunk_type,
    )

    return [
        {
            "rank": i + 1,
            "score": hit.score,
            "chunk_id": hit.chunk_id,
            "chunk_type": hit.chunk_type,
            "page_number": hit.page_number,
            "section_heading": hit.section_heading,
            "text_preview": hit.text[:200] + "…" if len(hit.text) > 200 else hit.text,
            "has_image": bool(hit.image_path),
        }
        for i, hit in enumerate(hits)
    ]
