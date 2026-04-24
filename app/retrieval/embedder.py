"""
BGE-M3 embedding wrapper.

Provides a lazy singleton that loads BAAI/bge-m3 once and caches it in memory.
All embeddings are L2-normalised so cosine similarity == dot product.

Public API:
  get_model()                    → EmbeddingModel (singleton)
  model.embed_texts(texts)       → list[list[float]]   (batch, for indexing)
  model.embed_query(query)       → list[float]          (single, for retrieval)
  model.dimension                → 1024
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

# ── Constants ─────────────────────────────────────────────────────────────────

MODEL_NAME = "BAAI/bge-m3"
BATCH_SIZE = 32        # safe for CPU; increase to 64+ if GPU available
EMBEDDING_DIM = 1024

# ── Singleton ─────────────────────────────────────────────────────────────────

_lock = threading.Lock()
_instance: "EmbeddingModel | None" = None


class EmbeddingModel:
    """Thin wrapper around SentenceTransformer for BGE-M3."""

    def __init__(self) -> None:
        from sentence_transformers import SentenceTransformer
        self._model: SentenceTransformer = SentenceTransformer(
            MODEL_NAME,
            device="cpu",
        )

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIM

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """
        Embed a list of document texts.
        Returns one 1024-dim normalised vector per text, in the same order.
        """
        if not texts:
            return []
        vectors = self._model.encode(
            texts,
            batch_size=BATCH_SIZE,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        # numpy array → plain Python list[list[float]] for JSON-serialisability
        return [v.tolist() for v in vectors]

    def embed_query(self, query: str) -> list[float]:
        """
        Embed a single query string.
        BGE-M3 does not require an instruction prefix for dense retrieval.
        """
        vector = self._model.encode(
            query,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return vector.tolist()


def get_model() -> EmbeddingModel:
    """Return the global EmbeddingModel, loading it on first call."""
    global _instance
    if _instance is None:
        with _lock:
            if _instance is None:
                _instance = EmbeddingModel()
    return _instance
