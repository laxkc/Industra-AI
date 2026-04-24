"""Reconstruct phase — group structured pages into sections."""

from typing import Callable

from app.database import get_db, latest_document_version_id
from app.storage import list_page_jsons
from app.ingestion.section_reconstructor import (
    reconstruct_sections,
    upsert_sections,
    ReconstructionResult,
)


def run_reconstruct(
    document_id: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> ReconstructionResult:
    """Group structured pages into sections. Requires structured pages on disk."""

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(5, "Loading page data…")

    version_id = latest_document_version_id(document_id)
    if not version_id:
        raise RuntimeError(
            f"No document_version found for document {document_id}. "
            "Document must be parsed and structured first."
        )

    pages = list_page_jsons(document_id)
    if not pages:
        raise RuntimeError(
            f"No page JSONs found for document {document_id}. "
            "Document must be parsed first."
        )

    unstructured = [p["page_number"] for p in pages if "structured" not in p]
    if unstructured:
        raise RuntimeError(
            f"{len(unstructured)} pages lack structured data "
            f"(e.g. page {unstructured[0]}). Document must be structured first."
        )

    total_pages = len(pages)
    _progress(15, f"Reconstructing sections from {total_pages} pages…")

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
