"""
Semantic retrieval — thin retrieval-layer wrapper over Weaviate.

Resolves document_id from version_id so hybrid.py can call a clean
interface without touching Weaviate or config directly.

Public API
----------
  search_semantic(query_vector, version_id, top_k) → list[SemanticHit]
"""

from __future__ import annotations

from dataclasses import dataclass

from app.database import get_db
from app.services.embeddings.weaviate_store import search as weaviate_search


@dataclass
class SemanticHit:
    chunk_id: str
    chunk_type: str
    page_number: int
    section_heading: str
    text: str
    image_path: str | None
    cosine_score: float   # 1.0 = identical, 0.0 = orthogonal


def _document_id_for_version(version_id: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT document_id FROM document_versions WHERE id = %s",
            (version_id,),
        ).fetchone()
    return str(row["document_id"]) if row else None


def search_semantic(
    query_vector: list[float],
    version_id: str,
    top_k: int = 20,
) -> list[SemanticHit]:
    """
    Run a cosine-similarity nearest-neighbour search in Weaviate for all
    chunks belonging to the given document version.

    Returns up to top_k hits sorted by descending cosine similarity.
    """
    document_id = _document_id_for_version(version_id)
    if not document_id:
        return []

    hits = weaviate_search(
        query_vector=query_vector,
        top_k=top_k,
        document_id=document_id,
    )

    return [
        SemanticHit(
            chunk_id=h.chunk_id,
            chunk_type=h.chunk_type,
            page_number=h.page_number,
            section_heading=h.section_heading,
            text=h.text,
            image_path=h.image_path or None,
            cosine_score=h.score,
        )
        for h in hits
    ]
