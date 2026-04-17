"""
Unit tests for services.retrieval.rerank — all tests use a fake scorer so the
real BGE-reranker model never loads.
"""

from __future__ import annotations

import pytest

from app.services.retrieval import rerank
from app.services.retrieval.types import RetrievalResult


# ── Helpers ──────────────────────────────────────────────────────────────────

def _mk(chunk_id: str, text: str, rrf: float, rank: int = 1) -> RetrievalResult:
    return RetrievalResult(
        chunk_id=chunk_id,
        chunk_type="text",
        page_number=1,
        section_heading="Section",
        text=text,
        image_path=None,
        rrf_score=rrf,
        semantic_rank=rank,
        lexical_rank=None,
    )


class _FixedScorer:
    """Returns pre-computed scores in the order of the input pairs."""
    def __init__(self, scores: list[float]):
        self._scores = scores
        self.calls: list[list[tuple[str, str]]] = []

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        self.calls.append(list(pairs))
        return list(self._scores[: len(pairs)])


# ── _normalise helper ────────────────────────────────────────────────────────

def test_normalise_maps_to_zero_one():
    assert rerank._normalise([1.0, 2.0, 3.0]) == [0.0, 0.5, 1.0]


def test_normalise_all_equal_returns_zeros():
    assert rerank._normalise([5.0, 5.0, 5.0]) == [0.0, 0.0, 0.0]


def test_normalise_empty_returns_empty():
    assert rerank._normalise([]) == []


# ── rerank() ─────────────────────────────────────────────────────────────────

def test_rerank_empty_results_returns_empty():
    assert rerank.rerank("q", [], scorer=_FixedScorer([])) == []


def test_rerank_empty_query_returns_unchanged():
    results = [_mk("a", "x", 0.1), _mk("b", "y", 0.2)]
    assert rerank.rerank("   ", results, scorer=_FixedScorer([9.0, 1.0])) == results


def test_rerank_no_scorer_and_no_model_returns_input_unchanged(monkeypatch):
    # Force load_reranker() to return None (model unavailable)
    monkeypatch.setattr(rerank, "load_reranker", lambda: None)
    results = [_mk("a", "x", 0.1), _mk("b", "y", 0.2)]
    assert rerank.rerank("query", results) == results


def test_rerank_reorders_by_cross_encoder():
    # Two candidates; the lower-rrf one gets a higher cross-encoder score.
    r1 = _mk("low-rrf",  "relevant text",        0.10)
    r2 = _mk("high-rrf", "less relevant text",   0.50)
    scorer = _FixedScorer([9.0, 1.0])  # r1 scores much higher
    out = rerank.rerank("query", [r1, r2], alpha=1.0, scorer=scorer)
    assert out[0].chunk_id == "low-rrf", "higher CE score should float to top"
    assert out[1].chunk_id == "high-rrf"


def test_rerank_alpha_zero_preserves_rrf_order():
    # α=0 means only RRF score matters — original order preserved.
    r1 = _mk("a", "x", 0.5)
    r2 = _mk("b", "y", 0.1)
    scorer = _FixedScorer([1.0, 9.0])  # CE prefers r2, but α=0 should ignore
    out = rerank.rerank("q", [r1, r2], alpha=0.0, scorer=scorer)
    assert out[0].chunk_id == "a"


def test_rerank_replaces_rrf_score_with_fused_score():
    r1 = _mk("a", "x", 0.50)
    r2 = _mk("b", "y", 0.10)
    scorer = _FixedScorer([10.0, 0.0])
    out = rerank.rerank("q", [r1, r2], alpha=0.7, scorer=scorer)
    # Fused scores are in [0, 1] after normalisation
    for r in out:
        assert 0.0 <= r.rrf_score <= 1.0


def test_rerank_only_processes_top_n_head():
    results = [_mk(f"r{i}", f"t{i}", 0.5 - i * 0.01) for i in range(25)]
    scorer = _FixedScorer([0.0] * 5)  # Only 5 pairs should arrive
    rerank.rerank("q", results, top_n=5, scorer=scorer)
    assert len(scorer.calls) == 1
    assert len(scorer.calls[0]) == 5, "only top_n=5 pairs should be scored"


def test_rerank_tail_preserves_original_order():
    r_head = [_mk("h1", "x", 0.5), _mk("h2", "y", 0.4)]
    r_tail = [_mk("t1", "z", 0.3), _mk("t2", "w", 0.2)]
    scorer = _FixedScorer([9.0, 1.0])
    out = rerank.rerank("q", r_head + r_tail, top_n=2, scorer=scorer)
    assert [r.chunk_id for r in out[-2:]] == ["t1", "t2"]


def test_rerank_top_n_larger_than_results_is_clamped():
    r1 = _mk("a", "x", 0.5)
    scorer = _FixedScorer([1.0])
    out = rerank.rerank("q", [r1], top_n=100, scorer=scorer)
    assert len(out) == 1
    assert out[0].chunk_id == "a"


def test_rerank_exception_in_scorer_falls_back_to_input(caplog):
    class _Exploding:
        def predict(self, pairs):
            raise RuntimeError("kaboom")

    r1 = _mk("a", "x", 0.5)
    r2 = _mk("b", "y", 0.1)
    out = rerank.rerank("q", [r1, r2], scorer=_Exploding())
    assert [r.chunk_id for r in out] == ["a", "b"]


# ── load_reranker singleton behaviour (mocked) ──────────────────────────────

def test_load_reranker_returns_none_on_import_failure(monkeypatch, reset_reranker):
    # Simulate sentence_transformers missing
    def _fail_import(*args, **kwargs):
        raise ImportError("no sentence_transformers in test env")

    import builtins as _builtins
    real_import = _builtins.__import__

    def _wrapped(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ImportError("simulated")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(_builtins, "__import__", _wrapped)
    assert rerank.load_reranker() is None
    # Second call should also return None (cached failure)
    assert rerank.load_reranker() is None


def test_make_scorer_wraps_callable():
    calls = []
    def _fn(pairs):
        calls.append(pairs)
        return [1.0 for _ in pairs]

    scorer = rerank.make_scorer(_fn)
    result = scorer.predict([("a", "b"), ("c", "d")])
    assert result == [1.0, 1.0]
    assert calls == [[("a", "b"), ("c", "d")]]
