"""Priority-aware evidence packer — turns retrieval hits into the
budgeted text block the responder injects into the user prompt.

Two packers live here:

  - **V1 (legacy)**: top-N always (N=4) + greedy fill within 32K chars.
    Includes everything that fits.  Behaviour the system shipped with;
    stays the default until V2 is A/B-validated.
  - **V2 (Phase C)**: top-3 always + relevance-gated fill (only chunks
    whose ``rrf_score >= EVIDENCE_RELATIVE_THRESHOLD * top_score``) +
    hard cap at ``EVIDENCE_MAX_CHUNKS``.  Cuts per-turn evidence size
    30-50% on the typical query without dropping the answer-bearing
    chunks.  Selected when ``EVIDENCE_PACKER_V2`` is on.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app import config as _cfg
from app.retrieval import RetrievalResult


logger = logging.getLogger(__name__)


_EVIDENCE_BUDGET_CHARS = 32_000

# Top-ranked hits that MUST land in the packed block even when the
# evidence budget is tight.  Set low enough that a single oversized
# chunk can't starve the top signal, high enough that queries whose
# answer spans 3-4 sections still get their core chunks.
_EVIDENCE_TOP_N = 4

# V2-only top-N — drops one chunk vs V1 to keep the prefix tighter.
_EVIDENCE_TOP_N_V2 = 3


@dataclass
class EvidencePack:
    """Output of :func:`_render_evidence` — the rendered block plus
    observability fields that the ``evidence`` SSE event surfaces.

    ``dropped_pages`` is the sorted set of source pages whose chunks
    didn't fit in the budget (so the UI's thinking trail can show
    "pages 18, 22 omitted — retrieval exceeded 32 KB").  ``included_count``
    / ``total_count`` diff out how many hits made it vs. how many the
    retriever handed us.

    Phase C extensions (V2 packer only):
      ``dropped_below_threshold``  hits dropped because their score fell
                                   below ``score_threshold_applied``
      ``top_score``                rrf_score of the top hit (telemetry)
      ``score_threshold_applied``  the absolute cutoff used in pass 2
    """
    block:                    str
    truncated:                bool
    included_count:           int
    total_count:              int
    dropped_pages:            list[int]
    dropped_below_threshold:  int   = 0
    top_score:                float = 0.0
    score_threshold_applied:  float = 0.0
    included_chunks: list[RetrievalResult] = field(default_factory=list)


def _format_hit(h: RetrievalResult) -> str:
    """Deterministic per-hit formatter.  Pulled out of
    :func:`_render_evidence` so the packer can weigh blocks against
    the budget without rebuilding the string."""
    prefix = f"[page={h.page_number} section={h.section_heading!r}]"
    return f"{prefix}\n{h.text.strip()}\n"


def _render_evidence(hits: list[RetrievalResult]) -> EvidencePack:
    """Dispatch to V1 or V2 packer based on ``EVIDENCE_PACKER_V2``."""
    if _cfg.EVIDENCE_PACKER_V2:
        return _render_evidence_v2(hits)
    return _render_evidence_v1(hits)


def _render_evidence_v1(hits: list[RetrievalResult]) -> EvidencePack:
    """Legacy packer.

    Pass 1 — always include the top ``_EVIDENCE_TOP_N`` hits by RRF
    score, even if that overshoots the budget a little.  These are the
    retriever's highest-confidence signals.

    Pass 2 — walk the remaining hits in RRF order, greedy-packing
    whichever still fit.  Ones that don't fit land on ``dropped_pages``
    so the UI can surface the omission.
    """
    if not hits:
        return EvidencePack(
            block="", truncated=False,
            included_count=0, total_count=0, dropped_pages=[],
            included_chunks=[],
        )

    # Retrieval already ranks by RRF descending, but sort defensively
    # so the packer's correctness doesn't depend on retrieval's
    # contract.  Stable sort preserves the retriever's chunk order
    # on ties (important for citation consistency across turns).
    ranked = sorted(hits, key=lambda h: -float(h.rrf_score))

    parts: list[str] = []
    used = 0
    included: set[str] = set()
    included_list: list[RetrievalResult] = []
    dropped_hits: list[RetrievalResult] = []

    for h in ranked[:_EVIDENCE_TOP_N]:
        block = _format_hit(h)
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)
        included_list.append(h)

    for h in ranked[_EVIDENCE_TOP_N:]:
        block = _format_hit(h)
        if used + len(block) > _EVIDENCE_BUDGET_CHARS:
            dropped_hits.append(h)
            continue
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)
        included_list.append(h)

    truncated = bool(dropped_hits)
    dropped_pages = sorted({h.page_number for h in dropped_hits})

    return EvidencePack(
        block="\n".join(parts),
        truncated=truncated,
        included_count=len(included),
        total_count=len(hits),
        dropped_pages=dropped_pages,
        top_score=float(ranked[0].rrf_score),
        included_chunks=included_list,
    )


def _render_evidence_v2(hits: list[RetrievalResult]) -> EvidencePack:
    """Phase-C packer — relevance-gated + chunk-capped.

    Pass 1: always include top-3 (drops one vs V1 to keep the cached
    prefix tighter).

    Pass 2: walk remaining hits in RRF order, include only when:
      - ``rrf_score >= EVIDENCE_RELATIVE_THRESHOLD * top_score``, AND
      - total included chunks < ``EVIDENCE_MAX_CHUNKS``, AND
      - char budget still has room.

    Hits dropped for relevance vs budget are tracked separately so ops
    can distinguish "too noisy" from "too long."
    """
    if not hits:
        return EvidencePack(
            block="", truncated=False,
            included_count=0, total_count=0, dropped_pages=[],
            included_chunks=[],
        )

    ranked = sorted(hits, key=lambda h: -float(h.rrf_score))
    top_score = float(ranked[0].rrf_score)
    threshold = top_score * float(_cfg.EVIDENCE_RELATIVE_THRESHOLD)
    max_chunks = int(_cfg.EVIDENCE_MAX_CHUNKS)

    parts: list[str] = []
    used = 0
    included: set[str] = set()
    included_list: list[RetrievalResult] = []
    dropped_for_budget: list[RetrievalResult] = []
    dropped_below_threshold = 0

    # Pass 1 — top-3 always, regardless of threshold (these are the
    # retriever's strongest signals; never drop them).
    for h in ranked[:_EVIDENCE_TOP_N_V2]:
        block = _format_hit(h)
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)
        included_list.append(h)

    # Pass 2 — relevance-gated + chunk-capped.
    for h in ranked[_EVIDENCE_TOP_N_V2:]:
        if len(included_list) >= max_chunks:
            break
        if float(h.rrf_score) < threshold:
            dropped_below_threshold += 1
            continue
        block = _format_hit(h)
        if used + len(block) > _EVIDENCE_BUDGET_CHARS:
            dropped_for_budget.append(h)
            continue
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)
        included_list.append(h)

    truncated = bool(dropped_for_budget) or dropped_below_threshold > 0
    dropped_pages = sorted({h.page_number for h in dropped_for_budget})

    if dropped_below_threshold > 0:
        logger.info(
            "evidence_packer_v2: dropped %d chunks below relevance "
            "threshold %.4f (top_score=%.4f, kept=%d)",
            dropped_below_threshold, threshold, top_score, len(included_list),
        )

    return EvidencePack(
        block="\n".join(parts),
        truncated=truncated,
        included_count=len(included),
        total_count=len(hits),
        dropped_pages=dropped_pages,
        dropped_below_threshold=dropped_below_threshold,
        top_score=top_score,
        score_threshold_applied=threshold,
        included_chunks=included_list,
    )
