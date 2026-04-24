"""Background jobs — run each ingestion phase, keep ``jobs`` + ``documents`` in sync.

One entry point per phase, called from FastAPI BackgroundTasks. Each
updates the job row (progress, message, status) and the document's
overall status, and swallows exceptions to guarantee no job is left
in a running state.
"""

from pathlib import Path

from app.database import get_db
from app.ingestion.parse import run_parse as run_ingestion
from app.ingestion.structure import run_structure as run_structuring
from app.ingestion.reconstruct import run_reconstruct as run_reconstruction
from app.ingestion.chunk import run_chunk as run_chunking
from app.ingestion.embed import run_embed as run_embedding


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
    """Run the parse phase for one document."""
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


    summary = (
        f"Done — {result.total_pages} pages, "
        f"{result.pages_with_text} with text, "
        f"{result.total_images} images, "
        f"{result.total_screenshots} screenshots"
    )
    _update_job(job_id, "completed", 100, summary)
    _update_document_status(document_id, "ready")


def run_structuring_job(job_id: str, document_id: str) -> None:
    """Run the structure phase for one document."""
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
    """Run the reconstruct phase for one document."""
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
    """Run the chunk phase for one document."""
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
    """Run the embed phase for one document. BGE-M3 model loads ~30s on first run."""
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
