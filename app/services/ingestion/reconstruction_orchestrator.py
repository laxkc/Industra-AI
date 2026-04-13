"""
Phase 3 orchestrator — drives section reconstruction for an entire document.

Responsibilities:
  1. Load all Phase 2 page JSONs from disk (must include 'structured' key)
  2. Run the section merge algorithm
  3. Persist sections to PostgreSQL sections table
  4. Update document status to 'reconstructed'
  5. Report progress via callback
"""

from typing import Callable

from app.database import get_db
from app.services.storage import list_page_jsons
from app.services.ingestion.section_reconstructor import (
    reconstruct_sections,
    upsert_sections,
    ReconstructionResult,
)


def _get_version_id(document_id: str) -> str | None:
    """Return latest document_version id for this document."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM document_versions WHERE document_id = %s ORDER BY version_number DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return str(row["id"]) if row else None


def run_reconstruction(
    document_id: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> ReconstructionResult:
    """
    Full Phase 3 reconstruction pipeline for one document.

    Requires Phase 2 (structuring) to have been completed first —
    every page JSON must have a 'structured' key.
    """

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(5, "Loading page data…")

    # ── Step 1: resolve document version ─────────────────────────────────────
    version_id = _get_version_id(document_id)
    if not version_id:
        raise RuntimeError(
            f"No document_version found for document {document_id}. "
            "Run Phase 1 (ingestion) + Phase 2 (structuring) first."
        )

    # ── Step 2: load all Phase 2 page JSONs ──────────────────────────────────
    pages = list_page_jsons(document_id)
    if not pages:
        raise RuntimeError(
            f"No page JSONs found for document {document_id}. "
            "Run Phase 1 (ingestion) first."
        )

    # Validate Phase 2 was run
    unstructured = [p["page_number"] for p in pages if "structured" not in p]
    if unstructured:
        raise RuntimeError(
            f"{len(unstructured)} pages lack 'structured' data "
            f"(e.g. page {unstructured[0]}). Run Phase 2 (structuring) first."
        )

    total_pages = len(pages)
    _progress(15, f"Reconstructing sections from {total_pages} pages…")

    # ── Step 3: run section merge algorithm ───────────────────────────────────
    sections = reconstruct_sections(pages)
    total_sections = len(sections)

    _progress(50, f"Found {total_sections} sections — persisting to DB…")

    # ── Step 4: persist to sections table ────────────────────────────────────
    upsert_sections(version_id, sections)

    _progress(85, "Updating document status…")

    # ── Step 5: update document status ───────────────────────────────────────
    with get_db() as conn:
        conn.execute(
            "UPDATE documents SET status = 'reconstructed', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    avg_pages = round(total_pages / total_sections, 1) if total_sections else 0.0

    _progress(95, "Done")

    return ReconstructionResult(
        document_id=document_id,
        version_id=version_id,
        total_pages=total_pages,
        total_sections=total_sections,
        avg_pages_per_section=avg_pages,
    )
