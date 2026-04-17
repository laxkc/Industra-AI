"""
Cross-encoder re-ranking on top of hybrid retrieval results.

After RRF merge (semantic + lexical), the top-N candidates are re-scored by a
cross-encoder — BGE-reranker-v2-m3 by default — which directly models
``(query, chunk_text)`` as a pair.  Cross-encoders are substantially more
accurate than bi-encoder cosine similarity but too slow to score the whole
corpus, which is why we only rerank the top-N after fusion.

Design rules
------------
* Lazy, thread-safe singleton — the model loads on first use, not at import.
  Loading is expensive (≥200 MB download + ~1s init on CPU) so tests and
  offline tools never touch it unless they actually call ``rerank``.
* Score fusion — the cross-encoder score is combined with the RRF score so a
  cross-encoder miss doesn't tank a chunk that was retrieved by both systems.
  Formula:  ``final = α * rerank + (1-α) * rrf_normalised``   (α = 0.7).
* Degradation — if the model fails to load (e.g. sandboxed tests, offline
  CI), ``rerank`` returns the input list unchanged and logs a warning.  The
  retrieval path is never blocked by a reranker failure.
* Pluggable scorer — tests can pass ``scorer=my_mock`` to bypass the model.

Public API
----------
    rerank(query, results, top_n=20, alpha=0.7, scorer=None) -> list[RetrievalResult]
    load_reranker() -> CrossEncoder-like
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Protocol, Sequence

from app.services.retrieval.types import RetrievalResult

logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

# BGE-reranker-v2-m3: multilingual, ~568MB, strong on technical text.
MODEL_NAME = "BAAI/bge-reranker-v2-m3"

# Default top-N to rerank.  Larger → better recall, linear cost increase.
DEFAULT_TOP_N = 20

# Default α mixing weight on cross-encoder score.  0.7 keeps cross-encoder
# dominant while preserving some signal from hybrid fusion.
DEFAULT_ALPHA = 0.7


# ── Scorer protocol (lets tests inject fakes) ─────────────────────────────────

class _ScorerLike(Protocol):
    def predict(self, pairs: list[tuple[str, str]]) -> list[float]: ...


# ── Lazy singleton ────────────────────────────────────────────────────────────

_model: _ScorerLike | None = None
_model_lock = threading.Lock()
_load_failed = False


def load_reranker() -> _ScorerLike | None:
    """
    Return the shared CrossEncoder instance, loading it once on first call.

    Returns ``None`` if loading fails — callers must treat a ``None`` return as
    "reranking unavailable" and keep going with the unmodified candidate list.
    """
    global _model, _load_failed
    if _model is not None:
        return _model
    if _load_failed:
        return None

    with _model_lock:
        if _model is not None:
            return _model
        if _load_failed:
            return None
        try:
            # Import inside the function so module import never pulls in torch.
            from sentence_transformers import CrossEncoder  # type: ignore

            _model = CrossEncoder(MODEL_NAME, device="cpu")
            logger.info("Loaded reranker %s", MODEL_NAME)
        except Exception as exc:  # pragma: no cover — runtime dependent
            _load_failed = True
            logger.warning(
                "Reranker load failed (%s); retrieval will skip rerank. %s",
                MODEL_NAME, exc,
            )
            return None
    return _model


def _reset_for_tests() -> None:  # pragma: no cover — test helper
    """Clear cached singleton state.  Tests call this in fixtures."""
    global _model, _load_failed
    with _model_lock:
        _model = None
        _load_failed = False


# ── Score normalisation ───────────────────────────────────────────────────────

def _normalise(scores: Sequence[float]) -> list[float]:
    """Min-max scale scores to [0, 1].  All-equal input → all zeros."""
    if not scores:
        return []
    lo = min(scores)
    hi = max(scores)
    if hi - lo < 1e-9:
        return [0.0 for _ in scores]
    return [(s - lo) / (hi - lo) for s in scores]


# ── Main rerank() ─────────────────────────────────────────────────────────────

def rerank(
    query: str,
    results: list[RetrievalResult],
    top_n: int = DEFAULT_TOP_N,
    alpha: float = DEFAULT_ALPHA,
    scorer: _ScorerLike | None = None,
) -> list[RetrievalResult]:
    """
    Re-rank the top-N ``results`` using a cross-encoder and return a new list
    sorted by the fused score, with ``rrf_score`` overwritten by the fused
    score so downstream filters keep working.

    ``scorer`` is an optional injection point for tests.  When not provided,
    the module-level lazy singleton is used.

    Latency
    -------
    ~80–150 ms for top_n=20 on CPU (BGE-reranker-v2-m3).  If you're at 2 s
    end-to-end budget, that's well within the allocation.
    """
    if not results or not query.strip():
        return results
    top_n = max(1, min(int(top_n), len(results)))

    head = results[:top_n]
    tail = results[top_n:]

    model = scorer if scorer is not None else load_reranker()
    if model is None:
        # Reranking unavailable — return input unchanged.
        return results

    pairs = [(query, r.text) for r in head]
    try:
        raw_scores = model.predict(pairs)
    except Exception as exc:  # pragma: no cover — runtime dependent
        logger.warning("Reranker.predict() raised: %s — skipping rerank.", exc)
        return results

    ce_scores = list(raw_scores)
    ce_norm = _normalise(ce_scores)
    rrf_norm = _normalise([r.rrf_score for r in head])

    fused: list[tuple[float, RetrievalResult]] = []
    for r, ce, rrf in zip(head, ce_norm, rrf_norm):
        final = alpha * ce + (1.0 - alpha) * rrf
        new = RetrievalResult(
            chunk_id=r.chunk_id,
            chunk_type=r.chunk_type,
            page_number=r.page_number,
            section_heading=r.section_heading,
            text=r.text,
            image_path=r.image_path,
            rrf_score=round(final, 6),  # overwritten with fused score
            semantic_rank=r.semantic_rank,
            lexical_rank=r.lexical_rank,
        )
        fused.append((final, new))

    fused.sort(key=lambda x: x[0], reverse=True)
    reordered_head = [r for _, r in fused]

    # Tail keeps original order; it's below the cutoff anyway.
    return reordered_head + tail


# Convenience for callers that want to build a reranker from an arbitrary model
def make_scorer(predict_fn: Callable[[list[tuple[str, str]]], list[float]]) -> _ScorerLike:
    """Wrap a plain ``predict_fn`` into the ``_ScorerLike`` protocol."""
    class _Fn:
        def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
            return predict_fn(pairs)
    return _Fn()
