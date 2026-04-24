"""Chunk phase — split structured pages into retrieval chunks + assets."""

import uuid
from dataclasses import dataclass
from typing import Callable

from app.database import get_db, latest_document_version_id
from app.storage import list_page_jsons
from app.ingestion.chunker import Chunk, chunks_for_page


# ── DB helpers ────────────────────────────────────────────────────────────────

def _upsert_chunks(
    document_id: str,
    version_id: str,
    chunks: list[Chunk],
) -> None:
    """
    Delete all existing chunks for this document version then insert fresh ones.
    Idempotent — safe to re-run.
    """
    import json as _json

    with get_db() as conn:
        conn.execute(
            "DELETE FROM chunks WHERE document_version_id = %s",
            (version_id,),
        )
        for idx, chunk in enumerate(chunks):
            conn.execute(
                """
                INSERT INTO chunks
                    (id, document_id, document_version_id, page_number,
                     chunk_index, chunk_type, section_heading, text,
                     image_path, metadata)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid.uuid4()),
                    document_id,
                    version_id,
                    chunk.page_number,
                    idx,
                    chunk.chunk_type,
                    chunk.section_heading,
                    chunk.text,
                    chunk.image_path,
                    _json.dumps(chunk.metadata),
                ),
            )


def _upsert_assets(version_id: str, chunks: list[Chunk]) -> int:
    """
    Register figure chunks in the assets table.
    Returns the number of assets inserted.
    """
    with get_db() as conn:
        conn.execute(
            "DELETE FROM assets WHERE document_version_id = %s",
            (version_id,),
        )
        count = 0
        for chunk in chunks:
            if chunk.chunk_type != "figure" or not chunk.image_path:
                continue
            figure_id = chunk.metadata.get("figure_id", "")
            conn.execute(
                """
                INSERT INTO assets
                    (id, document_version_id, page_number, asset_type, label, image_path)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid.uuid4()),
                    version_id,
                    chunk.page_number,
                    "figure",
                    figure_id or f"page_{chunk.page_number}",
                    chunk.image_path,
                ),
            )
            count += 1
    return count


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class ChunkingResult:
    document_id: str
    version_id: str
    total_pages: int
    total_chunks: int
    text_chunks: int
    steps_chunks: int
    figure_chunks: int
    table_chunks: int
    assets_registered: int


# ── Main orchestrator ─────────────────────────────────────────────────────────

def run_chunk(
    document_id: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> ChunkingResult:
    """Chunk every structured page. Requires structured pages on disk."""

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(5, "Resolving document version…")

    version_id = latest_document_version_id(document_id)
    if not version_id:
        raise RuntimeError(
            f"No document_version found for document {document_id}. "
            "Document must be parsed and structured first."
        )

    _progress(8, "Loading page data…")
    pages = list_page_jsons(document_id)
    if not pages:
        raise RuntimeError(f"No page JSONs found for document {document_id}.")

    unstructured = [p["page_number"] for p in pages if "structured" not in p]
    if unstructured:
        raise RuntimeError(
            f"{len(unstructured)} pages lack structured data. "
            "Document must be structured first."
        )

    total_pages = len(pages)
    _progress(12, f"Chunking {total_pages} pages…")

    # ── Step 3: produce chunks for every page ─────────────────────────────────
    all_chunks: list[Chunk] = []
    for i, page_data in enumerate(pages, start=1):
        pct = 12 + int((i / total_pages) * 60)  # 12% → 72%
        _progress(pct, f"Chunking page {i}/{total_pages}")
        page_chunks = chunks_for_page(page_data)
        all_chunks.extend(page_chunks)

    total = len(all_chunks)
    text_c  = sum(1 for c in all_chunks if c.chunk_type == "text")
    steps_c = sum(1 for c in all_chunks if c.chunk_type == "steps")
    fig_c   = sum(1 for c in all_chunks if c.chunk_type == "figure")
    table_c = sum(1 for c in all_chunks if c.chunk_type == "table")

    _progress(75, f"{total} chunks produced — persisting to DB…")

    # ── Step 4: persist chunks ────────────────────────────────────────────────
    _upsert_chunks(document_id, version_id, all_chunks)

    _progress(88, "Registering figure assets…")

    # ── Step 5: register figure assets ───────────────────────────────────────
    assets_n = _upsert_assets(version_id, all_chunks)

    _progress(93, "Updating document status…")

    # ── Step 6: update document status ───────────────────────────────────────
    with get_db() as conn:
        conn.execute(
            "UPDATE documents SET status = 'chunked', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    _progress(97, "Done")

    return ChunkingResult(
        document_id=document_id,
        version_id=version_id,
        total_pages=total_pages,
        total_chunks=total,
        text_chunks=text_c,
        steps_chunks=steps_c,
        figure_chunks=fig_c,
        table_chunks=table_c,
        assets_registered=assets_n,
    )
