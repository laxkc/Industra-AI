"""Hybrid retrieval — semantic + lexical, RRF-merged.

Callers use ``from app.retrieval import retrieve, RetrievalResult``.
Lower-level branches (``semantic``, ``lexical``, ``embedder``,
``weaviate_store``) are available as submodules if needed directly.
"""

from app.retrieval.hybrid import retrieve
from app.retrieval.types import RetrievalResult

__all__ = ["retrieve", "RetrievalResult"]
