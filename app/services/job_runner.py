"""
Job runner — wraps the ingestion orchestrator with DB progress tracking.

Responsibilities:
  - Update job status/progress/message in PostgreSQL at each stage
  - Update document status on success or failure
  - Guarantee no document or job is left in an intermediate state on error
  - Run synchronously inside a FastAPI BackgroundTask (no Celery yet)
"""

from pathlib import Path

from app.database import get_db
from app.services.ingestion.orchestrator import run_ingestion
from app.services.ingestion.structuring_orchestrator import run_structuring
from app.services.ingestion.reconstruction_orchestrator import run_reconstruction
from app.services.ingestion.chunking_orchestrator import run_chunking
from app.services.ingestion.embedding_orchestrator import run_embedding


def _update_job(job_id: str, status: str, progress: int, message: str, error: str | None = None) -> None:
    with get_db() as conn:
        conn.execute(
            """
            UPDATE jobs
            SET status = %s, progress = %s, message = %s, error = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (status, progress, message, error, job_id),
        )


def _update_document_status(document_id: str, status: str, error: str | None = None) -> None:
    with get_db() as conn:
        conn.execute(
            """
            UPDATE documents
            SET status = %s, last_error = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (status, error, document_id),
        )


def run_ingestion_job(job_id: str, document_id: str, file_path: str | None) -> None:
    """
    Entry point called by FastAPI BackgroundTasks.

    Runs the full Phase 1 ingestion pipeline and keeps job + document
    records in sync throughout.
    """
    if not file_path:
        _update_job(job_id, "failed", 0, "No file path on document record", "Missing file_path")
        _update_document_status(document_id, "failed", "No file path stored on document")
        return

    pdf_path = Path(file_path)
    if not pdf_path.exists():
        msg = f"PDF not found on disk: {file_path}"
        _update_job(job_id, "failed", 0, msg, msg)
        _update_document_status(document_id, "failed", msg)
        return

    # ── Start ─────────────────────────────────────────────────────────────────
    _update_job(job_id, "running", 5, "Starting ingestion")
    _update_document_status(document_id, "parsing")

    def progress_callback(percent: int, message: str) -> None:
        _update_job(job_id, "running", percent, message)

    # ── Run orchestrator ──────────────────────────────────────────────────────
    try:
        result = run_ingestion(
            document_id=document_id,
            pdf_path=pdf_path,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        error_msg = f"Ingestion failed: {exc}"
        _update_job(job_id, "failed", 0, "Ingestion failed", error_msg)
        _update_document_status(document_id, "failed", error_msg)
        return

    # ── Success ───────────────────────────────────────────────────────────────
    summary = (
        f"Done — {result.total_pages} pages, "
        f"{result.pages_with_text} with text, "
        f"{result.total_images} images, "
        f"{result.total_screenshots} screenshots"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "ready")


def run_structuring_job(job_id: str, document_id: str) -> None:
    """
    Entry point called by FastAPI BackgroundTasks for Phase 2.

    Runs the full page structuring pipeline (Claude per-page extraction)
    and keeps job + document records in sync throughout.
    """
    _update_job(job_id, "running", 5, "Starting page structuring…")
    _update_document_status(document_id, "structuring")

    def progress_callback(percent: int, message: str) -> None:
        _update_job(job_id, "running", percent, message)

    try:
        result = run_structuring(
            document_id=document_id,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        error_msg = f"Structuring failed: {exc}"
        _update_job(job_id, "failed", 0, "Structuring failed", error_msg)
        _update_document_status(document_id, "failed", error_msg)
        return

    summary = (
        f"Done — {result.total_pages} pages, "
        f"{result.structured_ok} structured, "
        f"{result.parse_failed} failed, "
        f"{result.new_sections_found} sections found"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "structured")


def run_reconstruction_job(job_id: str, document_id: str) -> None:
    """
    Entry point called by FastAPI BackgroundTasks for Phase 3.

    Runs the section reconstruction pipeline and keeps job + document
    records in sync throughout.
    """
    _update_job(job_id, "running", 5, "Starting section reconstruction…")
    _update_document_status(document_id, "reconstructing")

    def progress_callback(percent: int, message: str) -> None:
        _update_job(job_id, "running", percent, message)

    try:
        result = run_reconstruction(
            document_id=document_id,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        error_msg = f"Reconstruction failed: {exc}"
        _update_job(job_id, "failed", 0, "Reconstruction failed", error_msg)
        _update_document_status(document_id, "failed", error_msg)
        return

    summary = (
        f"Done — {result.total_pages} pages merged into "
        f"{result.total_sections} sections "
        f"(avg {result.avg_pages_per_section} pages/section)"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "reconstructed")


def run_chunking_job(job_id: str, document_id: str) -> None:
    """
    Entry point called by FastAPI BackgroundTasks for Phase 4.

    Runs the chunking pipeline and keeps job + document records in sync.
    """
    _update_job(job_id, "running", 5, "Starting chunking…")
    _update_document_status(document_id, "chunking")

    def progress_callback(percent: int, message: str) -> None:
        _update_job(job_id, "running", percent, message)

    try:
        result = run_chunking(
            document_id=document_id,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        error_msg = f"Chunking failed: {exc}"
        _update_job(job_id, "failed", 0, "Chunking failed", error_msg)
        _update_document_status(document_id, "failed", error_msg)
        return

    summary = (
        f"Done — {result.total_chunks} chunks "
        f"({result.text_chunks} text, {result.steps_chunks} steps, "
        f"{result.figure_chunks} figures, {result.table_chunks} tables), "
        f"{result.assets_registered} assets"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "chunked")


def run_embedding_job(job_id: str, document_id: str) -> None:
    """
    Entry point called by FastAPI BackgroundTasks for Phase 5.

    Generates BGE-M3 embeddings for all chunks and indexes them into Weaviate.
    Note: model loading takes ~30s on first run (download + init).
    """
    _update_job(job_id, "running", 3, "Starting embedding (loading BGE-M3 model)…")
    _update_document_status(document_id, "embedding")

    def progress_callback(percent: int, message: str) -> None:
        _update_job(job_id, "running", percent, message)

    try:
        result = run_embedding(
            document_id=document_id,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        error_msg = f"Embedding failed: {exc}"
        _update_job(job_id, "failed", 0, "Embedding failed", error_msg)
        _update_document_status(document_id, "failed", error_msg)
        return

    summary = (
        f"Done — {result.embedded_chunks}/{result.total_chunks} chunks indexed "
        f"in Weaviate (dim={result.embedding_dim})"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "embedded")
