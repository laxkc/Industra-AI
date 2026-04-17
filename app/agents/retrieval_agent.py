"""
Retrieval Agent.

Executes every :class:`ToolCall` in a :class:`Plan` and assembles a
single :class:`Evidence` object the Responder will consume.

Responsibilities
----------------
1. Dispatch retrieval tools (``retrieve_chunks``, ``retrieve_images``)
   against Phase 1's hybrid retrieval, using the Plan's
   ``query_expansions`` when the caller opts in.
2. Dispatch data-layer tools (``run_calculator``, ``run_configurator``,
   ``lookup_polarity``, ``lookup_safety``, ``lookup_troubleshooting``)
   via the Phase 2 :mod:`data_layer_router`.  That router already owns
   the input extractors, so we pass the raw question string through.
3. Merge everything into an :class:`Evidence` dataclass with chunks and
   data_hits annotated with ``source_tool`` so the Responder + Verifier
   can weight them correctly.

Tool errors never raise — they land in ``Evidence.tool_errors`` so the
Orchestrator's fallback matrix (§8.1) can decide what to do.

The Retrieval Agent is fully synchronous in Phase 3.  Phase 4 upgrades
the parallel-flagged tools to run concurrently inside an executor.
"""

from __future__ import annotations

import logging
from typing import Any

from app.schemas.agent import (
    Evidence,
    EvidenceChunk,
    EvidenceDataHit,
    Plan,
    ToolCall,
)

logger = logging.getLogger(__name__)


# Top-N chunks to return to the Responder.  The Phase-1 retrieval layer
# already applies cross-encoder reranking when enabled, so this is a
# simple top slice.
DEFAULT_TOP_K = 10


# ── Known tool names ────────────────────────────────────────────────────────

_RETRIEVAL_TOOLS = {"retrieve_chunks", "retrieve_images"}
_DATA_TOOLS = {
    "run_calculator",
    "run_configurator",
    "lookup_polarity",
    "lookup_safety",
    "lookup_troubleshooting",
}


# ── Helpers ─────────────────────────────────────────────────────────────────

def _retrieval_results_to_chunks(results, source_tool: str) -> list[EvidenceChunk]:
    """Convert a list of :class:`RetrievalResult` into :class:`EvidenceChunk`."""
    out: list[EvidenceChunk] = []
    for r in results:
        out.append(EvidenceChunk(
            chunk_id=r.chunk_id,
            chunk_type=r.chunk_type,
            page_number=r.page_number,
            section_heading=r.section_heading,
            text=r.text,
            rrf_score=float(r.rrf_score or 0.0),
            image_path=r.image_path,
            source_tool=source_tool,
        ))
    return out


def _tool_result_to_data_hit(tr) -> EvidenceDataHit | None:
    """Convert a :class:`ToolResult` (Phase 2) into :class:`EvidenceDataHit`.

    Returns ``None`` when the tool result isn't a HIT — non-hit results
    are recorded separately under ``Evidence.tool_errors``.
    """
    if tr is None or not getattr(tr, "is_hit", lambda: False)():
        return None
    prov = tr.provenance
    return EvidenceDataHit(
        tool=tr.tool_name,
        payload=dict(tr.payload or {}),
        source_pages=list(prov.source_pages) if prov else [],
        source_sections=list(prov.source_sections) if prov else [],
        data_file=prov.data_file if prov else "",
        data_version=prov.data_version if prov else 0,
    )


def _record_tool_error(evidence: Evidence, tr, tool_name: str) -> None:
    """Capture MISS / OUT_OF_RANGE / raised exceptions for observability."""
    if tr is None:
        evidence.tool_errors.append({"tool": tool_name, "status": "exception"})
        return
    if getattr(tr, "is_hit", lambda: True)():
        return
    err = getattr(tr, "error", None)
    evidence.tool_errors.append({
        "tool": tool_name,
        "status": getattr(tr.status, "value", str(tr.status)),
        "code": getattr(err, "code", "unknown") if err else "unknown",
        "message": getattr(err, "message", "") if err else "",
    })


# ── Dispatchers ─────────────────────────────────────────────────────────────

def _run_retrieval(
    tool_call: ToolCall,
    *,
    document_id: str,
    top_k: int,
) -> list[EvidenceChunk]:
    """Dispatch ``retrieve_chunks`` / ``retrieve_images``."""
    # Local import so this module loads without psycopg.
    try:
        from app.services.retrieval.hybrid import retrieve
    except Exception:  # pragma: no cover — runtime dep missing
        logger.exception("retrieval.hybrid import failed")
        return []

    question = (tool_call.args or {}).get("question", "")
    if not question:
        return []

    try:
        results = retrieve(query=question, document_id=document_id, top_k=top_k)
    except Exception:
        logger.exception("hybrid.retrieve raised for tool=%s", tool_call.tool)
        return []

    if tool_call.tool == "retrieve_images":
        # For the image tool, keep only figure-type chunks.
        results = [r for r in results if r.chunk_type == "figure"]
    return _retrieval_results_to_chunks(results, source_tool=tool_call.tool)


def _run_data_tool(tool_call: ToolCall, evidence: Evidence) -> None:
    """Dispatch a Phase-2 data-layer tool via the rule-first router.

    We delegate to :func:`services.data_layer_router.route` rather than
    calling each tool directly because the router owns the input
    extractors (process / voltage / amperage / consumable) that would
    otherwise be duplicated here.  ``route`` returns ``None`` if its
    detector didn't match — that's fine, we log a MISS and move on.
    """
    question = (tool_call.args or {}).get("question", "")
    if not question:
        return

    try:
        from app.services.data_layer_router import route
    except Exception:  # pragma: no cover
        logger.exception("data_layer_router import failed")
        return

    try:
        block = route(question)
    except Exception:
        logger.exception("data_layer_router.route raised")
        _record_tool_error(evidence, None, tool_call.tool)
        return

    if block is None:
        evidence.tool_errors.append({
            "tool": tool_call.tool, "status": "miss",
            "code": "no_intent_match",
            "message": f"Router detected no rule for {tool_call.tool!r} given the question.",
        })
        return

    for tr in block.tool_results:
        hit = _tool_result_to_data_hit(tr)
        if hit is not None:
            evidence.data_hits.append(hit)
        else:
            _record_tool_error(evidence, tr, getattr(tr, "tool_name", tool_call.tool))


# ── Public entry point ──────────────────────────────────────────────────────

def gather_evidence(
    plan: Plan,
    *,
    document_id: str,
    top_k: int = DEFAULT_TOP_K,
    char_budget: int = 32_000,
) -> Evidence:
    """
    Execute ``plan.tool_calls`` and return :class:`Evidence`.

    ``char_budget`` caps the total characters across chunk texts so we
    don't blow past Claude's context.  When truncation happens,
    ``evidence.was_truncated`` is True and ``evidence.budget_remaining``
    records the (negative) overshoot for logging.
    """
    evidence = Evidence(budget_remaining=int(char_budget))
    seen_chunk_ids: set[str] = set()

    for call in plan.tool_calls:
        name = call.tool
        if name in _RETRIEVAL_TOOLS:
            chunks = _run_retrieval(call, document_id=document_id, top_k=top_k)
            for c in chunks:
                if c.chunk_id in seen_chunk_ids:
                    continue
                seen_chunk_ids.add(c.chunk_id)
                evidence.chunks.append(c)
        elif name in _DATA_TOOLS:
            _run_data_tool(call, evidence)
        else:
            evidence.tool_errors.append({
                "tool": name, "status": "error",
                "code": "unknown_tool",
                "message": f"Retrieval Agent has no dispatcher for tool {name!r}.",
            })

    # Sort chunks by RRF score desc (keep image chunks grouped by page next to
    # text, but prefer higher scores first — the Responder trims as needed).
    evidence.chunks.sort(key=lambda c: c.rrf_score, reverse=True)

    # Apply character budget across chunks.
    running = 0
    kept: list[EvidenceChunk] = []
    for c in evidence.chunks:
        cost = len(c.text)
        if running + cost > char_budget:
            evidence.was_truncated = True
            break
        running += cost
        kept.append(c)
    evidence.chunks = kept
    evidence.budget_remaining = int(char_budget - running)
    return evidence
