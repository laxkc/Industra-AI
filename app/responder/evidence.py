"""Priority-aware evidence packer — turns retrieval hits into the
budgeted text block the responder injects into the user prompt."""
from __future__ import annotations

from dataclasses import dataclass

from app.retrieval import RetrievalResult


_EVIDENCE_BUDGET_CHARS = 32_000

# Top-ranked hits that MUST land in the packed block even when the
# evidence budget is tight.  Set low enough that a single oversized
# chunk can't starve the top signal, high enough that queries whose
# answer spans 3–4 sections still get their core chunks.
_EVIDENCE_TOP_N = 4


@dataclass
class EvidencePack:
    """Output of :func:`_render_evidence` — the rendered block plus
    observability fields that the ``evidence`` SSE event surfaces.

    ``dropped_pages`` is the sorted set of source pages whose chunks
    didn't fit in the budget (so the UI's thinking trail can show
    "pages 18, 22 omitted — retrieval exceeded 32 KB").  ``included_count``
    / ``total_count`` diff out how many hits made it vs. how many the
    retriever handed us.
    """
    block:          str
    truncated:      bool
    included_count: int
    total_count:    int
    dropped_pages:  list[int]


def _format_hit(h: RetrievalResult) -> str:
    """Deterministic per-hit formatter.  Pulled out of
    :func:`_render_evidence` so the packer can weigh blocks against
    the budget without rebuilding the string."""
    prefix = f"[page={h.page_number} section={h.section_heading!r}]"
    return f"{prefix}\n{h.text.strip()}\n"


def _render_evidence(hits: list[RetrievalResult]) -> EvidencePack:
    """Priority-aware evidence packer.

    Pass 1 — always include the top ``_EVIDENCE_TOP_N`` hits by
    RRF score, even if that overshoots the budget a little.  These
    are the retriever's highest-confidence signals.

    Pass 2 — walk the remaining hits in RRF order, greedy-packing
    whichever still fit.  Ones that don't fit land on ``dropped_pages``
    so the UI can surface the omission.
    """
    if not hits:
        return EvidencePack(
            block="", truncated=False,
            included_count=0, total_count=0, dropped_pages=[],
        )

    # Retrieval already ranks by RRF descending, but sort defensively
    # so the packer's correctness doesn't depend on retrieval's
    # contract.  Stable sort preserves the retriever's chunk order
    # on ties (important for citation consistency across turns).
    ranked = sorted(hits, key=lambda h: -float(h.rrf_score))

    parts: list[str] = []
    used = 0
    included: set[str] = set()           # chunk_ids that made it in
    dropped_hits: list[RetrievalResult] = []

    # Pass 1 — top-N always.
    for h in ranked[:_EVIDENCE_TOP_N]:
        block = _format_hit(h)
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)

    # Pass 2 — greedy pack the rest.
    for h in ranked[_EVIDENCE_TOP_N:]:
        block = _format_hit(h)
        if used + len(block) > _EVIDENCE_BUDGET_CHARS:
            dropped_hits.append(h)
            continue
        parts.append(block)
        used += len(block)
        included.add(h.chunk_id)

    truncated = bool(dropped_hits)
    dropped_pages = sorted({h.page_number for h in dropped_hits})

    return EvidencePack(
        block="\n".join(parts),
        truncated=truncated,
        included_count=len(included),
        total_count=len(hits),
        dropped_pages=dropped_pages,
    )
