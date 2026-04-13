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

from dataclasses import dataclass

from app.database import get_db
from app.services.embeddings.embedder import get_model
from app.services.retrieval.lexical import search_lexical, LexicalHit
from app.services.retrieval.semantic import search_semantic, SemanticHit

# Standard RRF constant — do not tune without good reason
_RRF_K = 60

# Retrieval modes
MODE_HYBRID   = "hybrid"
MODE_SEMANTIC = "semantic"
MODE_LEXICAL  = "lexical"
VALID_MODES   = {MODE_HYBRID, MODE_SEMANTIC, MODE_LEXICAL}


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class RetrievalResult:
    chunk_id: str
    chunk_type: str
    page_number: int
    section_heading: str
    text: str
    image_path: str | None
    rrf_score: float
    semantic_rank: int | None   # 1-based position in semantic results; None if absent
    lexical_rank: int | None    # 1-based position in lexical results;  None if absent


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


# ── Top-level retrieve() ──────────────────────────────────────────────────────

def retrieve(
    query: str,
    document_id: str,
    top_k: int = 10,
    mode: str = MODE_HYBRID,
    semantic_top_k: int = 20,
    lexical_top_k: int = 20,
) -> list[RetrievalResult]:
    """
    Main retrieval entry point for Phase 7.

    mode="hybrid"   → RRF(semantic + lexical)  [default]
    mode="semantic" → pure Weaviate cosine search
    mode="lexical"  → pure PostgreSQL FTS

    Returns at most top_k results.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode '{mode}'. Choose from: {VALID_MODES}")

    version_id = _get_version_id(document_id)
    if not version_id:
        raise RuntimeError(f"No document_version found for document {document_id}.")

    # ── Semantic branch ───────────────────────────────────────────────────────
    semantic_hits: list[SemanticHit] = []
    if mode in (MODE_HYBRID, MODE_SEMANTIC):
        model = get_model()
        query_vector = model.embed_query(query)
        semantic_hits = search_semantic(query_vector, version_id, semantic_top_k)

    # ── Lexical branch ────────────────────────────────────────────────────────
    lexical_hits: list[LexicalHit] = []
    if mode in (MODE_HYBRID, MODE_LEXICAL):
        lexical_hits = search_lexical(query, version_id, lexical_top_k)

    # ── Merge ─────────────────────────────────────────────────────────────────
    if mode == MODE_SEMANTIC:
        # Wrap semantic hits directly as RetrievalResult (no RRF needed)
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
