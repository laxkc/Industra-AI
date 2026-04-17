"""
Orchestrator — wires Plan → Retrieve → Respond and emits SSE events.

Phase 3 implements the core loop (§2.2) minus the Verifier, which lands
in Phase 4.  The public entry point :func:`run_turn` returns a
:class:`TurnResult` carrying:

  * plan          — the :class:`Plan` produced by the Planner
  * evidence      — the :class:`Evidence` gathered by the Retrieval Agent
  * response      — the :class:`Response` produced by the Responder
                    (or ``None`` when the Planner emitted a Clarification)
  * events        — the list of SSE events that would have been streamed
                    to the browser.  Tests assert against this list;
                    production callers drain it into an async iterator.

The Orchestrator is intentionally side-effect-free beyond LLM / retrieval
calls.  It does NOT touch Postgres / SSE directly — the HTTP layer
(``routers/sessions.py``) streams events over the wire and persists the
plan_json / evidence_ids / response_json columns in Phase 4.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.agents import planner as _planner
from app.agents import responder as _responder
from app.agents import retrieval_agent as _retrieval
from app.schemas.agent import (
    Evidence,
    EventType,
    FinalEvent,
    Plan,
    Response,
)

logger = logging.getLogger(__name__)


# ── Result types ────────────────────────────────────────────────────────────

@dataclass
class TurnResult:
    plan: Plan
    evidence: Evidence
    response: Response | None
    events: list[FinalEvent] = field(default_factory=list)
    duration_ms: int = 0

    @property
    def emitted_clarification(self) -> bool:
        return self.response is None and self.plan.needs_clarification


# ── Helpers ─────────────────────────────────────────────────────────────────

def _now_ms() -> int:
    return int(time.monotonic() * 1000)


def _emit(events: list[FinalEvent], type_: EventType, payload: dict) -> None:
    events.append(FinalEvent(type=type_, payload=payload))


def _tool_start_payload(tool_call) -> dict:
    return {"tool": tool_call.tool, "parallel": bool(tool_call.parallel)}


def _clarification_payload(plan: Plan) -> dict:
    return {
        "question": plan.clarification_question or "Could you tell me more about your setup?",
        "intent":   plan.intent.value,
        "skill":    plan.skill,
    }


def _evidence_event_payload(evidence: Evidence) -> dict:
    """Compact summary for the SSE event — the full chunks/data_hits lists
    are large and primarily useful server-side.  The frontend's
    ThinkingTrail widget only needs counts + top-level provenance."""
    pages = sorted({c.page_number for c in evidence.chunks})
    data_pages: list[int] = []
    for h in evidence.data_hits:
        data_pages.extend(h.source_pages)
    return {
        "chunks": len(evidence.chunks),
        "data_hits": len(evidence.data_hits),
        "was_truncated": bool(evidence.was_truncated),
        "pages": pages,
        "data_pages": sorted(set(data_pages)),
        "tool_errors": len(evidence.tool_errors),
    }


def _response_event_payload(response: Response) -> dict:
    return {
        "confidence_band": response.confidence_band,
        "pages_cited":     sorted({c.page for c in response.citations}),
        "unresolved":      list(response.unresolved),
        "has_artifact":    response.artifact_payload is not None,
        "skill_used":      response.skill_used,
    }


def _error_event(msg: str) -> FinalEvent:
    return FinalEvent(type=EventType.ERROR, payload={"message": msg})


# ── Main loop ───────────────────────────────────────────────────────────────

def run_turn(
    question: str,
    *,
    document_id: str,
    top_k: int = 10,
    char_budget: int = 32_000,
    use_llm_planner: bool = False,
) -> TurnResult:
    """
    Execute a single user turn through Plan → Retrieve → Respond.

    Parameters
    ----------
    question
        Raw user question.
    document_id
        UUID of the ingested document used as scope for retrieval.
    top_k
        Max chunks to retain per retrieval tool call.
    char_budget
        Total character budget for all chunk text in Evidence.
    use_llm_planner
        When True, the Planner's LLM fallback is enabled (Phase 4+).
        Defaults to False so Phase 3 shadow mode stays purely rule-based.
    """
    t0 = _now_ms()
    events: list[FinalEvent] = []

    # ── 1. Plan ─────────────────────────────────────────────────────────────
    try:
        plan = _planner.plan_query(question, use_llm_fallback=use_llm_planner)
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("Planner raised")
        events.append(_error_event(f"planner_error: {exc}"))
        from app.schemas.agent import fallback_plan
        plan = fallback_plan(question, reason="planner_exception")

    _emit(events, EventType.PLAN, {
        "intent":                 plan.intent.value,
        "output_type":            plan.output_type.value,
        "skill":                  plan.skill,
        "confidence":             plan.confidence,
        "source":                 plan.source,
        "tool_calls":             [{"tool": tc.tool, "parallel": tc.parallel} for tc in plan.tool_calls],
        "query_expansions":       list(plan.query_expansions),
        "needs_clarification":    plan.needs_clarification,
        "clarification_question": plan.clarification_question,
    })

    # ── 1a. Clarification short-circuit ─────────────────────────────────────
    if plan.needs_clarification:
        _emit(events, EventType.CLARIFICATION, _clarification_payload(plan))
        _emit(events, EventType.DONE, {})
        return TurnResult(
            plan=plan,
            evidence=Evidence(),
            response=None,
            events=events,
            duration_ms=_now_ms() - t0,
        )

    # ── 2. Retrieve (tool calls) ────────────────────────────────────────────
    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_START, _tool_start_payload(tc))

    try:
        evidence = _retrieval.gather_evidence(
            plan, document_id=document_id, top_k=top_k, char_budget=char_budget,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("Retrieval Agent raised")
        events.append(_error_event(f"retrieval_error: {exc}"))
        evidence = Evidence()

    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_END, {"tool": tc.tool, "ok": True})

    _emit(events, EventType.EVIDENCE, _evidence_event_payload(evidence))

    # ── 3. Respond ──────────────────────────────────────────────────────────
    try:
        response = _responder.respond(plan, evidence)
    except Exception as exc:  # pragma: no cover
        logger.exception("Responder raised")
        events.append(_error_event(f"responder_error: {exc}"))
        from app.schemas.agent import fallback_response
        response = fallback_response()

    _emit(events, EventType.ARTIFACT if response.artifact_payload else EventType.TOKEN,
          _response_event_payload(response))
    _emit(events, EventType.DONE, {})

    return TurnResult(
        plan=plan,
        evidence=evidence,
        response=response,
        events=events,
        duration_ms=_now_ms() - t0,
    )
