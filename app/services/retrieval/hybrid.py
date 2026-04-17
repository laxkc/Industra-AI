"""
Hybrid retrieval — Reciprocal Rank Fusion of semantic + lexical results.

RRF formula (Cormack et al. 2009):
    rrf_score(d) = Σ_s  1 / (k + rank_s(d))
    where k = 60  (standard constant that dampens top-rank dominance)

A chunk that appears at rank 1 in both systems gets:
    1/(60+1) + 1/(60+1) ≈ 0.0328

A chunk only at rank 1 in one system gets:
    1/(60+1) ≈ 0.0164

RRF is score-scale agnostic — cosine similarity (0–1) and ts_rank_cd
(0–1 but different distribution) don't need normalisation before merging.

Public API
----------
  retrieve(query, document_id, top_k, mode, semantic_top_k, lexical_top_k)
      → list[RetrievalResult]
"""

from __future__ import annotations

from app.database import get_db
from app.services.embeddings.embedder import get_model
from app.services.retrieval.lexical import search_lexical, LexicalHit
from app.services.retrieval.semantic import search_semantic, SemanticHit
from app.services.retrieval.types import RetrievalResult

# Standard RRF constant — do not tune without good reason
_RRF_K = 60

# Retrieval modes
MODE_HYBRID   = "hybrid"
MODE_SEMANTIC = "semantic"
MODE_LEXICAL  = "lexical"
VALID_MODES   = {MODE_HYBRID, MODE_SEMANTIC, MODE_LEXICAL}


# ── Result dataclass (re-exported for backward compat) ────────────────────────
# The dataclass itself now lives in ``app.services.retrieval.types`` so utility
# modules (rerank, expand, tests) can import it without pulling in psycopg
# or sentence-transformers.
__all__ = [
    "RetrievalResult",
    "rrf_merge",
    "retrieve",
    "MODE_HYBRID",
    "MODE_SEMANTIC",
    "MODE_LEXICAL",
    "VALID_MODES",
]


# ── DB helper ─────────────────────────────────────────────────────────────────

def _get_version_id(document_id: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM document_versions WHERE document_id = %s ORDER BY version_number DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    return str(row["id"]) if row else None


# ── RRF merge ─────────────────────────────────────────────────────────────────

def rrf_merge(
    semantic_hits: list[SemanticHit],
    lexical_hits: list[LexicalHit],
) -> list[RetrievalResult]:
    """
    Merge two ranked lists into a single RRF-ranked list.

    Each unique chunk_id gets an RRF score that is the sum of
    1/(k + rank) contributions from every system in which it appears.
    """
    # Map chunk_id → metadata (first seen wins for tie-breaking)
    meta: dict[str, dict] = {}
    # Map chunk_id → {semantic_rank, lexical_rank, rrf_score}
    scores: dict[str, dict] = {}

    def _ensure(chunk_id: str) -> None:
        if chunk_id not in scores:
            scores[chunk_id] = {"semantic_rank": None, "lexical_rank": None, "rrf_score": 0.0}

    # Accumulate semantic contributions
    for rank, hit in enumerate(semantic_hits, start=1):
        _ensure(hit.chunk_id)
        scores[hit.chunk_id]["semantic_rank"] = rank
        scores[hit.chunk_id]["rrf_score"] += 1.0 / (_RRF_K + rank)
        if hit.chunk_id not in meta:
            meta[hit.chunk_id] = {
                "chunk_type": hit.chunk_type,
                "page_number": hit.page_number,
                "section_heading": hit.section_heading,
                "text": hit.text,
                "image_path": hit.image_path,
            }

    # Accumulate lexical contributions
    for rank, hit in enumerate(lexical_hits, start=1):
        _ensure(hit.chunk_id)
        scores[hit.chunk_id]["lexical_rank"] = rank
        scores[hit.chunk_id]["rrf_score"] += 1.0 / (_RRF_K + rank)
        if hit.chunk_id not in meta:
            meta[hit.chunk_id] = {
                "chunk_type": hit.chunk_type,
                "page_number": hit.page_number,
                "section_heading": hit.section_heading,
                "text": hit.text,
                "image_path": hit.image_path,
            }

    # Build final sorted list
    results: list[RetrievalResult] = []
    for chunk_id, sc in scores.items():
        m = meta[chunk_id]
        results.append(RetrievalResult(
            chunk_id=chunk_id,
            chunk_type=m["chunk_type"],
            page_number=m["page_number"],
            section_heading=m["section_heading"],
            text=m["text"],
            image_path=m["image_path"],
            rrf_score=round(sc["rrf_score"], 6),
            semantic_rank=sc["semantic_rank"],
            lexical_rank=sc["lexical_rank"],
        ))

    results.sort(key=lambda r: r.rrf_score, reverse=True)
    return results


# ── V2 helpers (query expansion + cross-encoder rerank) ──────────────────────
#
# The V2 retrieval path is activated per-call by passing ``use_v2=True`` *or*
# by setting ``RETRIEVAL_V2_ENABLED`` in the environment.  The flag defaults
# to False so existing deployments and tests see no behavior change until
# someone explicitly opts in.


def _hybrid_once(
    query: str,
    version_id: str,
    semantic_top_k: int,
    lexical_top_k: int,
) -> tuple[list[SemanticHit], list[LexicalHit]]:
    """Run one semantic + lexical pair for the given query string."""
    model = get_model()
    query_vector = model.embed_query(query)
    semantic_hits = search_semantic(query_vector, version_id, semantic_top_k)
    lexical_hits = search_lexical(query, version_id, lexical_top_k)
    return semantic_hits, lexical_hits


def _merge_dedup(
    by_chunk: dict[str, RetrievalResult],
    new_results: list[RetrievalResult],
) -> None:
    """
    Merge ``new_results`` into an in-place ``by_chunk`` dict, keeping the
    highest RRF score seen across expansions.  The rank fields of the
    winning entry are preserved so downstream filters (e.g. "chunk appears
    in both systems") still work per-expansion.
    """
    for r in new_results:
        existing = by_chunk.get(r.chunk_id)
        if existing is None or r.rrf_score > existing.rrf_score:
            by_chunk[r.chunk_id] = r


def _v2_hybrid(
    query: str,
    version_id: str,
    top_k: int,
    semantic_top_k: int,
    lexical_top_k: int,
    *,
    expand_enabled: bool,
    expansion_max: int,
    rerank_enabled: bool,
    rerank_top_n: int,
) -> list[RetrievalResult]:
    """
    V2 hybrid retrieval:
      1. Expand the query (if enabled) into up to ``expansion_max`` variants.
      2. Run hybrid(semantic+lexical) for each variant in turn.
      3. RRF-merge each variant's results.
      4. Dedup across variants, keeping the best RRF score per chunk_id.
      5. Cross-encoder rerank (if enabled) the top ``rerank_top_n``.
      6. Return ``top_k``.

    Imports for ``expand`` and ``rerank`` are deferred so the legacy path
    never loads the synonyms file or the CrossEncoder model.
    """
    # Step 1 — expansions
    if expand_enabled:
        from app.services.retrieval.expand import expand_query
        variants = expand_query(query, max_expansions=expansion_max)
    else:
        variants = [query]

    # Steps 2 + 3 + 4 — run hybrid per variant and dedup
    by_chunk: dict[str, RetrievalResult] = {}
    for variant in variants:
        semantic_hits, lexical_hits = _hybrid_once(
            variant, version_id, semantic_top_k, lexical_top_k,
        )
        merged = rrf_merge(semantic_hits, lexical_hits)
        _merge_dedup(by_chunk, merged)

    # Sort by RRF score, keep a generous head for rerank
    candidates = sorted(by_chunk.values(), key=lambda r: r.rrf_score, reverse=True)

    # Step 5 — rerank (lazy import — skips the model load unless enabled)
    if rerank_enabled and candidates:
        from app.services.retrieval.rerank import rerank as _rerank
        # Rerank a head larger than top_k so the reordering actually changes
        # the top-k.  Respect rerank_top_n as the hard cap.
        head_size = max(top_k, min(rerank_top_n, len(candidates)))
        candidates = _rerank(query, candidates[:head_size], top_n=head_size) + \
                     candidates[head_size:]

    # Step 6 — trim to top_k
    return candidates[:top_k]


# ── Top-level retrieve() ──────────────────────────────────────────────────────

def retrieve(
    query: str,
    document_id: str,
    top_k: int = 10,
    mode: str = MODE_HYBRID,
    semantic_top_k: int = 20,
    lexical_top_k: int = 20,
    *,
    use_v2: bool | None = None,
    expansion_max: int | None = None,
    rerank_top_n: int | None = None,
) -> list[RetrievalResult]:
    """
    Main retrieval entry point.

    Parameters
    ----------
    mode
        "hybrid"   → RRF(semantic + lexical)  [default]
        "semantic" → pure Weaviate cosine search
        "lexical"  → pure PostgreSQL FTS
    use_v2
        Opt-in switch for the V2 hybrid path (query expansion + cross-encoder
        rerank).  When ``None`` (default), reads ``RETRIEVAL_V2_ENABLED`` from
        env via :mod:`app.config`.  Ignored unless ``mode=="hybrid"``.
    expansion_max, rerank_top_n
        Per-call overrides for the corresponding config values.

    Returns at most ``top_k`` results.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode '{mode}'. Choose from: {VALID_MODES}")

    version_id = _get_version_id(document_id)
    if not version_id:
        raise RuntimeError(f"No document_version found for document {document_id}.")

    # ── V2 path (opt-in) ──────────────────────────────────────────────────────
    if mode == MODE_HYBRID:
        from app import config as _cfg  # local import — avoids cycles on cold boot
        enabled = use_v2 if use_v2 is not None else _cfg.RETRIEVAL_V2_ENABLED
        if enabled:
            return _v2_hybrid(
                query=query,
                version_id=version_id,
                top_k=top_k,
                semantic_top_k=semantic_top_k,
                lexical_top_k=lexical_top_k,
                expand_enabled=_cfg.EXPANSION_ENABLED,
                expansion_max=expansion_max or _cfg.EXPANSION_MAX,
                rerank_enabled=_cfg.RERANK_ENABLED,
                rerank_top_n=rerank_top_n or _cfg.RERANK_TOP_N,
            )

    # ── V1 / legacy path ──────────────────────────────────────────────────────
    # Semantic branch
    semantic_hits: list[SemanticHit] = []
    if mode in (MODE_HYBRID, MODE_SEMANTIC):
        model = get_model()
        query_vector = model.embed_query(query)
        semantic_hits = search_semantic(query_vector, version_id, semantic_top_k)

    # Lexical branch
    lexical_hits: list[LexicalHit] = []
    if mode in (MODE_HYBRID, MODE_LEXICAL):
        lexical_hits = search_lexical(query, version_id, lexical_top_k)

    # Merge
    if mode == MODE_SEMANTIC:
        results = [
            RetrievalResult(
                chunk_id=h.chunk_id,
                chunk_type=h.chunk_type,
                page_number=h.page_number,
                section_heading=h.section_heading,
                text=h.text,
                image_path=h.image_path,
                rrf_score=h.cosine_score,
                semantic_rank=i + 1,
                lexical_rank=None,
            )
            for i, h in enumerate(semantic_hits)
        ]
    elif mode == MODE_LEXICAL:
        results = [
            RetrievalResult(
                chunk_id=h.chunk_id,
                chunk_type=h.chunk_type,
                page_number=h.page_number,
                section_heading=h.section_heading,
                text=h.text,
                image_path=h.image_path,
                rrf_score=h.bm25_rank,
                semantic_rank=None,
                lexical_rank=i + 1,
            )
            for i, h in enumerate(lexical_hits)
        ]
    else:
        results = rrf_merge(semantic_hits, lexical_hits)

    return results[:top_k]
