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
from app.retrieval.embedder import get_model
from app.retrieval.lexical import search_lexical, LexicalHit
from app.retrieval.semantic import search_semantic, SemanticHit
from app.retrieval.types import RetrievalResult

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
        quality = _chunk_quality_multiplier(
            chunk_type=m["chunk_type"],
            text=m["text"],
        )
        adjusted = sc["rrf_score"] * quality
        results.append(RetrievalResult(
            chunk_id=chunk_id,
            chunk_type=m["chunk_type"],
            page_number=m["page_number"],
            section_heading=m["section_heading"],
            text=m["text"],
            image_path=m["image_path"],
            rrf_score=round(adjusted, 6),
            semantic_rank=sc["semantic_rank"],
            lexical_rank=sc["lexical_rank"],
        ))

    results.sort(key=lambda r: r.rrf_score, reverse=True)
    return results


# ── Phase D — chunk quality multiplier ─────────────────────────────────────

# Conservative multipliers applied during RRF merge.  Values chosen to
# nudge ordering on near-ties without dominating relevance — a clearly
# more-relevant polluted chunk still wins over a loosely-relevant clean
# chunk.  Tune if observations show over-demotion.
_CHUNK_TYPE_MULT: dict[str, float] = {
    # Structured / procedural chunks — full weight.
    "steps":                 1.0,
    "table":                 1.0,
    "table_specs":           1.0,
    "table_settings":        1.0,
    "table_troubleshooting": 1.0,
    "warning":               1.0,
    "figure":                1.0,
    # Raw text chunks — mild penalty because they frequently carry
    # mixed content and pollution (footer + sidebar + prose).
    "text":                  0.90,
}

# Any text chunk whose first 120 chars contain a reversed-sidebar
# token after Phase E ran is probably still polluted (e.g. a chunk
# ingested before the scrub landed and not yet re-ingested).  Penalise
# harder to keep those out of the top-K for degraded-text answers.
_POLLUTION_TOKENS = (
    "yteFaS", "SlORtnOc", "eRiW", "kcitS", "gnidleW", "ecnanetniaM",
    "Item 57812 For technical questions",
)


def _chunk_quality_multiplier(*, chunk_type: str, text: str) -> float:
    """Return a float in (0, 1] that scales a chunk's RRF contribution
    based on chunk_type cleanliness and first-chars pollution heuristic."""
    base = _CHUNK_TYPE_MULT.get(chunk_type, 1.0)
    head = (text or "")[:120]
    if any(tok in head for tok in _POLLUTION_TOKENS):
        # Hardest penalty — pollution in the visible prefix is the
        # signal most likely to render as a bullet in the UI.
        return base * 0.60
    return base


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


# ── Top-level retrieve() ──────────────────────────────────────────────────────

def retrieve(
    query: str,
    document_id: str,
    top_k: int = 10,
    mode: str = MODE_HYBRID,
    semantic_top_k: int = 20,
    lexical_top_k: int = 20,
) -> list[RetrievalResult]:
    """Run hybrid retrieval for one document.

    ``mode`` picks between ``hybrid`` (RRF of semantic + lexical — default),
    ``semantic`` (Weaviate cosine only), or ``lexical`` (Postgres FTS only).
    Returns at most ``top_k`` results.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode '{mode}'. Choose from: {VALID_MODES}")

    version_id = _get_version_id(document_id)
    if not version_id:
        raise RuntimeError(f"No document_version found for document {document_id}.")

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
