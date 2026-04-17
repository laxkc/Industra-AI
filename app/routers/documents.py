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
    mode: str = Query(
        default="hybrid",
        description="Retrieval mode: 'hybrid' (RRF), 'semantic' (Weaviate only), 'lexical' (FTS only)",
    ),
) -> list[dict]:
    """
    Phase 7 hybrid retrieval — Reciprocal Rank Fusion of:
      - Semantic search (BGE-M3 embeddings via Weaviate)
      - Lexical search  (PostgreSQL FTS, ts_rank_cd)

    mode='hybrid'   — RRF merge (default, best results)
    mode='semantic' — pure cosine similarity only
    mode='lexical'  — pure full-text search only
    """
    from app.services.retrieval.hybrid import retrieve, VALID_MODES  # noqa: PLC0415

    if mode not in VALID_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid mode '{mode}'. Valid options: {sorted(VALID_MODES)}",
        )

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

    results = retrieve(
        query=q,
        document_id=document_id,
        top_k=top_k,
        mode=mode,
    )

    return [
        {
            "rank": i + 1,
            "rrf_score": r.rrf_score,
            "chunk_id": r.chunk_id,
            "chunk_type": r.chunk_type,
            "page_number": r.page_number,
            "section_heading": r.section_heading,
            "text_preview": r.text[:200] + "…" if len(r.text) > 200 else r.text,
            "has_image": bool(r.image_path),
            "semantic_rank": r.semantic_rank,
            "lexical_rank": r.lexical_rank,
        }
        for i, r in enumerate(results)
    ]


# ── POST /documents/{document_id}/link-sections ───────────────────────────────

@router.post("/{document_id}/link-sections", status_code=200)
def link_sections(document_id: str) -> dict:
    """
    Phase 6 backfill — resolves section_id FK on chunks and assets
    using page-range containment. Idempotent (only updates NULL rows).
    """
    from app.services.storage_layer import (  # noqa: PLC0415
        link_chunks_to_sections,
        link_assets_to_sections,
        _get_version_id,
    )

    with get_db() as conn:
        row = conn.execute(
            "SELECT id, latest_version_id, status FROM documents WHERE id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")

    version_id = _get_version_id(document_id)
    if not version_id:
        raise HTTPException(status_code=404, detail="No document version found.")

    chunks_linked = link_chunks_to_sections(document_id, version_id)
    assets_linked = link_assets_to_sections(document_id, version_id)

    return {
        "document_id": document_id,
        "version_id": version_id,
        "chunks_linked": chunks_linked,
        "assets_linked": assets_linked,
    }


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


# ── GET /documents/{document_id}/integrity ────────────────────────────────────

@router.get("/{document_id}/integrity")
def document_integrity(document_id: str) -> dict:
    """
    Phase 6 integrity check — verifies all chunks and assets have a
    section_id, and all image files exist on disk.
    Returns 200 + ok=true when clean, 409 when orphans detected.
    """
    from app.services.storage_layer import check_integrity, _get_version_id  # noqa: PLC0415

    version_id = _get_version_id(document_id)
    if not version_id:
        raise HTTPException(status_code=404, detail="No document version found.")

    report = check_integrity(document_id, version_id)

    if not report.ok:
        raise HTTPException(status_code=409, detail=report.as_dict())

    return report.as_dict()


# ── GET /documents/{document_id}/hierarchy ────────────────────────────────────

@router.get("/{document_id}/hierarchy")
def document_hierarchy(document_id: str) -> dict:
    """
    Phase 6 — return the full nested document tree:
    document → sections → (chunks + assets).
    """
    from app.services.storage_layer import get_document_hierarchy  # noqa: PLC0415

    hierarchy = get_document_hierarchy(document_id)
    if not hierarchy:
        raise HTTPException(status_code=404, detail="Document not found.")
    return hierarchy


# ── GET /documents/{document_id}/context ─────────────────────────────────────

@router.get("/{document_id}/context")
def document_context(
    document_id: str,
    q: str = Query(..., description="Question to build context for"),
    top_k: int = Query(default=15, ge=1, le=40),
    mode: str = Query(default="hybrid"),
) -> dict:
    """
    Phase 8 debug endpoint — runs hybrid retrieval then context building.

    Returns the assembled context string plus metadata so you can inspect
    exactly what Claude will receive before Phase 9 wires it up.
    """
    from app.services.retrieval.hybrid import retrieve, VALID_MODES  # noqa: PLC0415
    from app.services.context_builder import build_context            # noqa: PLC0415

    if mode not in VALID_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid mode '{mode}'. Valid options: {sorted(VALID_MODES)}",
        )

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

    results = retrieve(query=q, document_id=document_id, top_k=top_k, mode=mode)
    ctx = build_context(results)

    return {
        "question": q,
        "retrieval_mode": mode,
        "chunks_retrieved": len(results),
        "chunks_in_context": len(ctx.chunks_used),
        "token_estimate": ctx.token_estimate,
        "was_truncated": ctx.was_truncated,
        "pages_referenced": ctx.pages_referenced,
        "section_headings": ctx.section_headings,
        "image_count": len(ctx.image_paths),
        "context": ctx.text,
    }
