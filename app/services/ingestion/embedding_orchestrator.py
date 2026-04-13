"""
Phase 5 orchestrator — generates BGE-M3 embeddings and indexes into Weaviate.

Responsibilities:
  1. Load all chunks for the document from PostgreSQL
  2. Embed every chunk's text with BAAI/bge-m3 (batch, normalised)
  3. Delete existing Weaviate vectors for the document (idempotent re-runs)
  4. Batch-insert chunks + vectors into the Weaviate "Chunks" collection
  5. Update document status to 'embedded'
  6. Report progress via callback
"""

from dataclasses import dataclass
from typing import Callable

from app.database import get_db
from app.services.embeddings.embedder import get_model
from app.services.embeddings.weaviate_store import (
    ChunkObject,
    ensure_collection,
    delete_document_chunks,
    upsert_chunks,
)


# ── DB helpers ────────────────────────────────────────────────────────────────

def _get_version_id(document_id: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM document_versions WHERE document_id = %s ORDER BY version_number DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return str(row["id"]) if row else None


def _load_chunks(document_id: str, version_id: str) -> list[dict]:
    """Return all chunk rows for this document version as plain dicts."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, document_id, page_number, chunk_type,
                   section_heading, text, image_path
            FROM chunks
            WHERE document_version_id = %s
            ORDER BY chunk_index
            """,
            (version_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class EmbeddingResult:
    document_id: str
    version_id: str
    total_chunks: int
    embedded_chunks: int
    embedding_dim: int


# ── Main orchestrator ─────────────────────────────────────────────────────────

def run_embedding(
    document_id: str,
    progress_callback: Callable[[int, str], None] | None = None,
) -> EmbeddingResult:
    """
    Full Phase 5 embedding pipeline for one document.

    Requires Phase 4 (chunking) to have been completed first.
    """

    def _progress(pct: int, msg: str) -> None:
        if progress_callback:
            progress_callback(pct, msg)

    _progress(3, "Resolving document version…")

    # ── Step 1: resolve document version ─────────────────────────────────────
    version_id = _get_version_id(document_id)
    if not version_id:
        raise RuntimeError(
            f"No document_version found for document {document_id}. "
            "Run Phase 1 + Phase 2 first."
        )

    # ── Step 2: load chunks from DB ───────────────────────────────────────────
    _progress(6, "Loading chunks from database…")
    chunks = _load_chunks(document_id, version_id)
    if not chunks:
        raise RuntimeError(
            f"No chunks found for document {document_id}. "
            "Run Phase 4 (chunking) first."
        )

    total = len(chunks)
    _progress(10, f"Loaded {total} chunks — loading embedding model…")

    # ── Step 3: load BGE-M3 model (lazy singleton) ───────────────────────────
    model = get_model()
    _progress(20, f"Model ready (dim={model.dimension}) — generating embeddings…")

    # ── Step 4: embed all chunk texts ─────────────────────────────────────────
    texts = [c["text"] for c in chunks]
    vectors = model.embed_texts(texts)
    # vectors is list[list[float]], same order as chunks

    _progress(70, f"Embeddings done — ensuring Weaviate collection…")

    # ── Step 5: ensure Weaviate collection exists ─────────────────────────────
    ensure_collection()

    _progress(73, "Removing existing vectors for this document…")

    # ── Step 6: delete old vectors (idempotent) ───────────────────────────────
    delete_document_chunks(document_id)

    _progress(76, f"Indexing {total} chunks into Weaviate…")

    # ── Step 7: build ChunkObjects and batch-upsert ───────────────────────────
    objects = [
        ChunkObject(
            chunk_id=str(c["id"]),
            document_id=str(c["document_id"]),
            chunk_type=c["chunk_type"],
            section_heading=c["section_heading"],
            page_number=c["page_number"],
            text=c["text"],
            image_path=c.get("image_path"),
            vector=vectors[i],
        )
        for i, c in enumerate(chunks)
    ]

    inserted = upsert_chunks(objects, batch_size=100)

    _progress(90, "Updating document status…")

    # ── Step 8: update document status ───────────────────────────────────────
    with get_db() as conn:
        conn.execute(
            "UPDATE documents SET status = 'embedded', updated_at = NOW() WHERE id = %s",
            (document_id,),
        )

    _progress(97, "Done")

    return EmbeddingResult(
        document_id=document_id,
        version_id=version_id,
        total_chunks=total,
        embedded_chunks=inserted,
        embedding_dim=model.dimension,
    )
