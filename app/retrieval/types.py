"""
Shared retrieval dataclasses.

Kept deliberately free of any DB / model imports so small utility modules
(e.g. rerank, expand) and unit tests can import the dataclass without
pulling in psycopg, Weaviate, or sentence-transformers.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RetrievalResult:
    """A single ranked chunk returned from hybrid retrieval."""

    chunk_id: str
    chunk_type: str
    page_number: int
    section_heading: str
    text: str
    image_path: str | None
    rrf_score: float
    # 1-based position in the semantic / lexical result lists.
    # None means the chunk did not appear in that system's top-k.
    semantic_rank: int | None
    lexical_rank: int | None
