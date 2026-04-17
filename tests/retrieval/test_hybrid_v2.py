"""
Unit tests for the V2 hybrid retrieval path (expansion + rerank).

All tests monkeypatch the DB/Weaviate/embedder dependencies so no live
services are required.  The V2 dispatcher is isolated in
``hybrid._v2_hybrid`` — we call that directly to avoid touching the
top-level ``retrieve()`` which pulls in ``_get_version_id``.
"""

from __future__ import annotations

import pytest

from app.services.retrieval import hybrid
from app.services.retrieval.lexical import LexicalHit
from app.services.retrieval.semantic import SemanticHit
from app.services.retrieval.types import RetrievalResult


# ── Helpers ──────────────────────────────────────────────────────────────────

def _mk_sem(chunk_id: str, text: str = "t", score: float = 0.9) -> SemanticHit:
    return SemanticHit(
        chunk_id=chunk_id, chunk_type="text", page_number=1,
        section_heading="S", text=text, image_path=None, cosine_score=score,
    )


def _mk_lex(chunk_id: str, text: str = "t", rank: float = 0.8) -> LexicalHit:
    return LexicalHit(
        chunk_id=chunk_id, chunk_type="text", page_number=1,
        section_heading="S", text=text, image_path=None, bm25_rank=rank,
    )


# ── _merge_dedup ─────────────────────────────────────────────────────────────

def test_merge_dedup_keeps_best_rrf():
    a = RetrievalResult("c1", "text", 1, "S", "t", None, rrf_score=0.01,
                       semantic_rank=1, lexical_rank=None)
    b = RetrievalResult("c1", "text", 1, "S", "t", None, rrf_score=0.05,
                       semantic_rank=None, lexical_rank=1)
    out: dict[str, RetrievalResult] = {}
    hybrid._merge_dedup(out, [a])
    hybrid._merge_dedup(out, [b])
    assert out["c1"].rrf_score == 0.05


def test_merge_dedup_keeps_initial_when_later_is_worse():
    a = RetrievalResult("c1", "text", 1, "S", "t", None, rrf_score=0.10,
                       semantic_rank=1, lexical_rank=None)
    b = RetrievalResult("c1", "text", 1, "S", "t", None, rrf_score=0.02,
                       semantic_rank=None, lexical_rank=1)
    out = {}
    hybrid._merge_dedup(out, [a])
    hybrid._merge_dedup(out, [b])
    assert out["c1"].rrf_score == 0.10


# ── _v2_hybrid, expansion off ────────────────────────────────────────────────

def test_v2_hybrid_no_expansion_single_query(monkeypatch):
    """With expansion disabled, only one hybrid call should run."""
    calls = []

    def _fake_once(query, version_id, sem_k, lex_k):
        calls.append(query)
        return [_mk_sem("c1")], [_mk_lex("c1")]

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)

    out = hybrid._v2_hybrid(
        query="how to weld aluminum",
        version_id="v1", top_k=5,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=False, expansion_max=4,
        rerank_enabled=False, rerank_top_n=20,
    )
    assert len(calls) == 1
    assert calls[0] == "how to weld aluminum"
    assert len(out) == 1
    assert out[0].chunk_id == "c1"


def test_v2_hybrid_with_expansion_fans_out(monkeypatch):
    """Expansion=true should produce multiple hybrid calls (one per variant)."""
    calls = []

    def _fake_once(query, version_id, sem_k, lex_k):
        calls.append(query)
        # Return a unique chunk_id per query so we can see them all in output
        cid = f"c_{len(calls)}"
        return [_mk_sem(cid)], [_mk_lex(cid)]

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)

    out = hybrid._v2_hybrid(
        query="wire not feeding in my mig",
        version_id="v1", top_k=10,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=True, expansion_max=4,
        rerank_enabled=False, rerank_top_n=20,
    )
    # At least 2 variants should have run (original + ≥1 expansion)
    assert len(calls) >= 2
    assert calls[0] == "wire not feeding in my mig"
    assert len(out) == len(calls)  # all unique chunk_ids survive


def test_v2_hybrid_dedups_across_expansions(monkeypatch):
    """Same chunk_id across multiple variants collapses to a single result."""
    def _fake_once(query, version_id, sem_k, lex_k):
        return [_mk_sem("shared")], [_mk_lex("shared")]

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)

    out = hybrid._v2_hybrid(
        query="mig not welding",
        version_id="v1", top_k=10,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=True, expansion_max=4,
        rerank_enabled=False, rerank_top_n=20,
    )
    assert len(out) == 1
    assert out[0].chunk_id == "shared"


def test_v2_hybrid_top_k_cap(monkeypatch):
    """Output length capped by top_k."""
    counter = [0]

    def _fake_once(query, version_id, sem_k, lex_k):
        counter[0] += 1
        # Produce 10 unique hits per call
        start = counter[0] * 100
        sem = [_mk_sem(f"c{start + i}") for i in range(10)]
        lex = [_mk_lex(f"c{start + i}") for i in range(10)]
        return sem, lex

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)

    out = hybrid._v2_hybrid(
        query="weld steel",  # not a heavy-expansion phrase
        version_id="v1", top_k=5,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=False, expansion_max=4,
        rerank_enabled=False, rerank_top_n=20,
    )
    assert len(out) == 5


def test_v2_hybrid_rerank_runs_when_enabled(monkeypatch):
    """Rerank module should be called when rerank_enabled=True."""
    def _fake_once(query, version_id, sem_k, lex_k):
        return [_mk_sem("a"), _mk_sem("b"), _mk_sem("c")], []

    rerank_calls = []

    def _fake_rerank(query, results, top_n=20, alpha=0.7, scorer=None):
        rerank_calls.append((query, [r.chunk_id for r in results]))
        return list(reversed(results))  # sentinel — flip the order

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)
    import app.services.retrieval.rerank as _rerank_mod
    monkeypatch.setattr(_rerank_mod, "rerank", _fake_rerank)

    out = hybrid._v2_hybrid(
        query="steel welding",
        version_id="v1", top_k=3,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=False, expansion_max=4,
        rerank_enabled=True, rerank_top_n=3,
    )
    assert len(rerank_calls) == 1
    # Reranker flipped order → now c,b,a
    assert [r.chunk_id for r in out] == ["c", "b", "a"]


def test_v2_hybrid_no_results_returns_empty(monkeypatch):
    def _fake_once(query, version_id, sem_k, lex_k):
        return [], []

    monkeypatch.setattr(hybrid, "_hybrid_once", _fake_once)
    out = hybrid._v2_hybrid(
        query="zero hits", version_id="v1", top_k=5,
        semantic_top_k=20, lexical_top_k=20,
        expand_enabled=False, expansion_max=4,
        rerank_enabled=True, rerank_top_n=5,
    )
    assert out == []


# ── Feature flag routing at retrieve() level ────────────────────────────────

def test_retrieve_routes_to_v1_when_flag_off(monkeypatch):
    """With RETRIEVAL_V2_ENABLED=False, retrieve() goes through the legacy path."""
    v2_called = [False]
    legacy_called = [False]

    def _fake_v2(*args, **kwargs):
        v2_called[0] = True
        return []

    def _fake_get_model():
        legacy_called[0] = True
        class _M:
            def embed_query(self, q): return [0.0] * 8
        return _M()

    def _fake_search_semantic(qv, vid, k): return []
    def _fake_search_lexical(q, vid, k): return []

    monkeypatch.setattr(hybrid, "_v2_hybrid", _fake_v2)
    monkeypatch.setattr(hybrid, "get_model", _fake_get_model)
    monkeypatch.setattr(hybrid, "search_semantic", _fake_search_semantic)
    monkeypatch.setattr(hybrid, "search_lexical", _fake_search_lexical)
    monkeypatch.setattr(hybrid, "_get_version_id", lambda d: "v1")

    import app.config as _cfg
    monkeypatch.setattr(_cfg, "RETRIEVAL_V2_ENABLED", False)

    hybrid.retrieve("q", "doc1")
    assert v2_called[0] is False
    assert legacy_called[0] is True


def test_retrieve_routes_to_v2_when_flag_on(monkeypatch):
    """With RETRIEVAL_V2_ENABLED=True, retrieve() dispatches to _v2_hybrid."""
    v2_called = [False]

    def _fake_v2(*args, **kwargs):
        v2_called[0] = True
        return []

    monkeypatch.setattr(hybrid, "_v2_hybrid", _fake_v2)
    monkeypatch.setattr(hybrid, "_get_version_id", lambda d: "v1")

    import app.config as _cfg
    monkeypatch.setattr(_cfg, "RETRIEVAL_V2_ENABLED", True)

    hybrid.retrieve("q", "doc1")
    assert v2_called[0] is True


def test_retrieve_use_v2_per_call_overrides_config(monkeypatch):
    """Explicit ``use_v2=True`` forces V2 even if the flag is off."""
    v2_called = [False]

    def _fake_v2(*args, **kwargs):
        v2_called[0] = True
        return []

    monkeypatch.setattr(hybrid, "_v2_hybrid", _fake_v2)
    monkeypatch.setattr(hybrid, "_get_version_id", lambda d: "v1")

    import app.config as _cfg
    monkeypatch.setattr(_cfg, "RETRIEVAL_V2_ENABLED", False)

    hybrid.retrieve("q", "doc1", use_v2=True)
    assert v2_called[0] is True


def test_retrieve_v2_ignored_for_non_hybrid_modes(monkeypatch):
    """semantic / lexical modes never route through V2."""
    v2_called = [False]

    def _fake_v2(*args, **kwargs):
        v2_called[0] = True
        return []

    def _fake_get_model():
        class _M:
            def embed_query(self, q): return [0.0] * 8
        return _M()

    monkeypatch.setattr(hybrid, "_v2_hybrid", _fake_v2)
    monkeypatch.setattr(hybrid, "_get_version_id", lambda d: "v1")
    monkeypatch.setattr(hybrid, "get_model", _fake_get_model)
    monkeypatch.setattr(hybrid, "search_semantic", lambda *a, **k: [])
    monkeypatch.setattr(hybrid, "search_lexical", lambda *a, **k: [])

    import app.config as _cfg
    monkeypatch.setattr(_cfg, "RETRIEVAL_V2_ENABLED", True)

    hybrid.retrieve("q", "doc1", mode="semantic", use_v2=True)
    assert v2_called[0] is False
    hybrid.retrieve("q", "doc1", mode="lexical", use_v2=True)
    assert v2_called[0] is False
