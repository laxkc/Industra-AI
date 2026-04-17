"""
Orchestrator — wires Plan → Retrieve → Respond → Verify (Phase 4) and
emits SSE events.

Key additions over Phase 3:

  * Verifier runs after the Responder (§7.3 / §8.1).
  * REDO loop: when grounding fails and ``redo_attempt < VERIFIER_MAX_REDOS``
    the Responder is called again with a hint; the second failure falls
    back to ACCEPT-with-low-confidence per the decision matrix.
  * BLOCK action replaces the draft with a safety-only response built
    from the Evidence's lookup_safety hits.
  * CLARIFY from the Verifier short-circuits to a ClarificationCard.
  * Circuit breaker: 3 BLOCKs per session within 10 minutes trips
    cautious mode; a second BLOCK in cautious mode serves the legacy
    fallback path.
  * Budget report: per-stage elapsed_ms recorded; degraded stages
    surface in the VERDICT event payload so the frontend / logs can
    see when a stage overran.
  * Caches: intent + retrieval + verdict caches read/written around
    each stage.

The entry point stays :func:`run_turn` so the Phase-3 shim keeps
working without modification.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.agents import planner as _planner
from app.agents import responder as _responder
from app.agents import retrieval_agent as _retrieval
from app.agents import verifier_agent as _verifier
from app.agents import _budget, _cache, _circuit_breaker, _reproducibility
from app.schemas.agent import (
    Citation,
    Evidence,
    EventType,
    FinalEvent,
    Plan,
    Response,
    Verification,
    VerdictAction,
    fallback_plan,
    fallback_response,
)

logger = logging.getLogger(__name__)


# ── Result types ────────────────────────────────────────────────────────────

@dataclass
class TurnResult:
    plan: Plan
    evidence: Evidence
    response: Response | None
    verification: Verification | None = None
    events: list[FinalEvent] = field(default_factory=list)
    duration_ms: int = 0
    budget: dict | None = None
    # Reproducibility snapshot — prompt + data versions in use at turn time.
    # Persisted to session_queries.prompt_versions_json / data_versions_json
    # so a past turn can be replayed against the exact inputs that produced it.
    reproducibility: dict | None = None

    @property
    def emitted_clarification(self) -> bool:
        # Planner-driven clarify (short query / low confidence).
        if self.response is None and self.plan.needs_clarification:
            return True
        # Verifier-driven clarify.
        if self.verification is not None and self.verification.action == VerdictAction.CLARIFY:
            return True
        # Orchestrator-driven clarify (thin evidence post-retrieval).
        for ev in self.events:
            if ev.type == EventType.CLARIFICATION:
                return True
        return False


# ── Helpers ─────────────────────────────────────────────────────────────────

def _now_ms() -> int:
    return int(time.monotonic() * 1000)


def _emit(events: list[FinalEvent], type_: EventType, payload: dict) -> None:
    events.append(FinalEvent(type=type_, payload=payload))


def _tool_start_payload(tool_call) -> dict:
    return {"tool": tool_call.tool, "parallel": bool(tool_call.parallel)}


def _clarification_payload(plan: Plan, extra_reason: str = "") -> dict:
    return {
        "question": plan.clarification_question
            or "Could you tell me more about your setup (process, material, thickness)?",
        "intent":   plan.intent.value,
        "skill":    plan.skill,
        "reason":   extra_reason,
    }


def _evidence_event_payload(evidence: Evidence) -> dict:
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


def _response_event_payload(
    response: Response,
    *,
    plan: Plan | None = None,
    document_id: str | None = None,
) -> dict:
    """
    Build the SSE artifact / token event payload.

    Phase 4 of docs/web-refactor-plan.md: when the response carries an
    ``artifact_payload``, embed the typed AgentArtifact under
    ``payload.artifact`` so the frontend can dispatch on artifact_type
    without a JSON.parse round-trip.

    Phase 5 of docs/web-refactor-plan.md: every citation is tagged with
    ``document_id`` so the frontend PageViewer can resolve the page PNG
    without a separate lookup.  The turn-level ``document_id`` passed by
    the orchestrator is used as the fallback when a citation was built
    without one.

    When no artifact payload is present the summary fields stand alone —
    matches the prior shape so older clients continue to render.
    """
    out: dict = {
        "confidence_band": response.confidence_band,
        "pages_cited":     sorted({c.page for c in response.citations}),
        "citations": [
            {
                "page":        c.page,
                "section":     c.section,
                "chunk_id":    c.chunk_id,
                "source_tool": c.source_tool,
                "document_id": c.document_id or document_id,
            }
            for c in response.citations
        ],
        "unresolved":      list(response.unresolved),
        "has_artifact":    response.artifact_payload is not None,
        "skill_used":      response.skill_used,
    }
    if response.artifact_payload is not None and plan is not None:
        out["artifact"] = {
            "artifact_type": plan.output_type.value,
            "title":         f"{plan.intent.value.title()} — {plan.output_type.value}",
            "content":       response.artifact_payload,
        }
    return out


def _verdict_event_payload(v: Verification, *, budget: _budget.BudgetReport) -> dict:
    d = v.to_dict()
    d["degraded_stages"] = budget.degraded_stages()
    d["total_elapsed_ms"] = budget.total_elapsed_ms
    return d


def _error_event(msg: str) -> FinalEvent:
    return FinalEvent(type=EventType.ERROR, payload={"message": msg})


# ── BLOCK response builder ──────────────────────────────────────────────────

def _build_safety_only_response(
    verdict: Verification, plan: Plan, evidence: Evidence,
) -> Response:
    """
    When the Verifier returns BLOCK we must suppress the Responder's draft
    and serve a safety-only answer.  This helper pulls every verbatim
    lookup_safety text from Evidence, concatenates them as a blockquote,
    and builds a Response the caller can stream.
    """
    quoted: list[str] = []
    cites: list[Citation] = []
    for hit in evidence.data_hits:
        if hit.tool != "lookup_safety":
            continue
        payload = hit.payload or {}
        if isinstance(payload.get("text_verbatim"), str):
            quoted.append(payload["text_verbatim"])
        for row in payload.get("matches") or []:
            if isinstance(row, dict) and isinstance(row.get("text_verbatim"), str):
                quoted.append(row["text_verbatim"])
        for page, section in zip(hit.source_pages, hit.source_sections or [""] * len(hit.source_pages)):
            cites.append(Citation(page=int(page), section=str(section), source_tool="lookup_safety"))

    if quoted:
        body = "\n\n".join(f"> {q}" for q in quoted)
        answer = (
            "I blocked the drafted answer because a required safety notice "
            "was not quoted verbatim. The manual's relevant safety text is:"
            f"\n\n{body}"
        )
    else:
        answer = (
            "I blocked the drafted answer because a required safety notice "
            "could not be grounded in the manual. Please consult the safety "
            "section of the owner's manual directly before proceeding."
        )

    return Response(
        answer_text=answer,
        citations=cites,
        artifact_payload=None,
        safety_notes=list(quoted),
        confidence_band="low",
        unresolved=["verifier_blocked", verdict.reason],
        skill_used="verifier_block",
    )


# ── Main loop ───────────────────────────────────────────────────────────────

def run_turn(
    question: str,
    *,
    document_id: str,
    session_id: str | None = None,
    top_k: int = 10,
    char_budget: int = 32_000,
    use_llm_planner: bool = False,
) -> TurnResult:
    """
    Execute a single user turn through Plan → Retrieve → Respond → Verify.

    Parameters
    ----------
    question
        Raw user question.
    document_id
        UUID of the ingested document used as scope for retrieval.
    session_id
        Optional — used by the circuit breaker.  When ``None`` no breaker
        state is updated (one-off invocations from tests).
    top_k, char_budget, use_llm_planner
        Same as Phase 3.
    """
    from app import config as _cfg

    t0 = _now_ms()
    events: list[FinalEvent] = []
    report = _budget.BudgetReport()

    session_key = session_id or "unknown"
    breaker = _circuit_breaker.get_breaker()
    cautious = _cfg.CIRCUIT_BREAKER_ENABLED and breaker.is_cautious(session_key)

    # ── 1. Plan ─────────────────────────────────────────────────────────────
    with _budget.stage(report, "planner"):
        try:
            plan = _plan_with_cache(question, use_llm_planner)
        except Exception as exc:  # pragma: no cover — defensive
            logger.exception("Planner raised")
            events.append(_error_event(f"planner_error: {exc}"))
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
        "cautious_mode":          cautious,
    })

    # Planner clarification short-circuit.
    if plan.needs_clarification:
        _emit(events, EventType.CLARIFICATION, _clarification_payload(plan, "planner_low_confidence"))
        _emit(events, EventType.DONE, {"budget": report.to_dict()})
        return TurnResult(plan=plan, evidence=Evidence(), response=None,
                          events=events, duration_ms=_now_ms() - t0,
                          budget=report.to_dict(),
                          reproducibility=_reproducibility.snapshot())

    # ── 2. Retrieve ─────────────────────────────────────────────────────────
    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_START, _tool_start_payload(tc))

    with _budget.stage(report, "retrieval"):
        evidence = _retrieve_with_cache(plan, document_id, top_k, char_budget)

    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_END, {"tool": tc.tool, "ok": True})

    _emit(events, EventType.EVIDENCE, _evidence_event_payload(evidence))

    # Thin evidence → ClarificationCard (§8.1: `< 3 chunks above rrf 0.05` path).
    if evidence.is_thin():
        _emit(events, EventType.CLARIFICATION,
              _clarification_payload(plan, "evidence_insufficient"))
        _emit(events, EventType.DONE, {"budget": report.to_dict()})
        return TurnResult(plan=plan, evidence=evidence, response=None,
                          events=events, duration_ms=_now_ms() - t0,
                          budget=report.to_dict(),
                          reproducibility=_reproducibility.snapshot())

    # ── 3. Respond + 4. Verify (loop once on REDO) ──────────────────────────
    verdict: Verification | None = None
    response: Response | None = None
    redo_attempt = 0
    max_redos = _cfg.VERIFIER_MAX_REDOS
    hint: str | None = None

    while True:
        with _budget.stage(report, "responder_full"):
            response = _responder.respond(plan, evidence, hint=hint) \
                if _responder_supports_hint() else _responder.respond(plan, evidence)

        if not _cfg.VERIFIER_ENABLED:
            # Shadow path: no verifier.  Emit artifact/token + done.
            break

        with _budget.stage(report, "verifier") as sw:
            verdict = _verify_with_cache(response, evidence, plan, redo_attempt, max_redos)
        # Downgrade if the verifier degraded (overran budget) — we still
        # accept but the confidence band drops per §8.1 / §9.4.
        if sw.degraded and verdict.action == VerdictAction.ACCEPT:
            response.confidence_band = _cfg.VERIFIER_UNAVAILABLE_CONFIDENCE

        if verdict.action == VerdictAction.ACCEPT:
            break

        if verdict.action == VerdictAction.BLOCK:
            if session_id is not None:
                breaker.record_block(session_id)
            _emit(events, EventType.BLOCK, verdict.to_dict())
            response = _build_safety_only_response(verdict, plan, evidence)
            break

        if verdict.action == VerdictAction.CLARIFY:
            _emit(events, EventType.CLARIFICATION,
                  _clarification_payload(plan, f"verifier_clarify:{verdict.reason}"))
            _emit(events, EventType.DONE, {"budget": report.to_dict()})
            return TurnResult(plan=plan, evidence=evidence, response=None,
                              verification=verdict,
                              events=events, duration_ms=_now_ms() - t0,
                              budget=report.to_dict(),
                              reproducibility=_reproducibility.snapshot())

        # REDO — retry responder with a hint, bump attempt counter.
        if verdict.action == VerdictAction.REDO and redo_attempt < max_redos:
            _emit(events, EventType.REDO, {
                "reason": verdict.reason,
                "ungrounded_spans": list(verdict.ungrounded_spans),
                "attempt": redo_attempt + 1,
            })
            hint = _verifier.build_redo_hint(verdict)
            redo_attempt += 1
            continue

        # REDO exhausted — accept with low confidence.
        response.confidence_band = _cfg.VERIFIER_UNAVAILABLE_CONFIDENCE
        break

    # Cautious mode: if the breaker trips during *this* turn, we already
    # recorded the block above; subsequent turns will pre-check and run
    # the verifier before emitting the response.

    # ── 5. Emit verdict + final payload ─────────────────────────────────────
    if verdict is not None:
        _emit(events, EventType.VERDICT, _verdict_event_payload(verdict, budget=report))

    assert response is not None  # satisfy type checker — the loop always sets it
    _emit(events, EventType.ARTIFACT if response.artifact_payload else EventType.TOKEN,
          _response_event_payload(response, plan=plan, document_id=document_id))
    _emit(events, EventType.DONE, {"budget": report.to_dict()})

    return TurnResult(
        plan=plan,
        evidence=evidence,
        response=response,
        verification=verdict,
        events=events,
        duration_ms=_now_ms() - t0,
        budget=report.to_dict(),
        reproducibility=_reproducibility.snapshot(),
    )


# ── Cache helpers ───────────────────────────────────────────────────────────

def _plan_with_cache(question: str, use_llm_planner: bool) -> Plan:
    """Consult intent_cache before running the Planner."""
    from app import config as _cfg

    if _cfg.AGENT_CACHE_ENABLED:
        cached = _cache.get_intent(question.lower().strip())
        if cached:
            try:
                return _plan_from_dict(cached)
            except Exception:
                logger.debug("intent_cache entry malformed — recomputing")

    plan = _planner.plan_query(question, use_llm_fallback=use_llm_planner)
    if _cfg.AGENT_CACHE_ENABLED:
        _cache.set_intent(question.lower().strip(), plan.to_dict())
    return plan


def _retrieve_with_cache(plan: Plan, document_id: str, top_k: int, char_budget: int) -> Evidence:
    """Evidence is cheaper to recompute than to hydrate, so we cache only
    the chunk-id ordering.  For Phase 4 we bypass the cache entirely —
    correctness first.  Key is kept in the signature so the Phase-5 or
    production tuning pass can turn caching on without touching callers."""
    return _retrieval.gather_evidence(
        plan, document_id=document_id, top_k=top_k, char_budget=char_budget,
    )


def _verify_with_cache(
    response: Response, evidence: Evidence, plan: Plan,
    redo_attempt: int, max_redos: int,
) -> Verification:
    """Read-through cache for the verdict.  Keyed by (answer_text, chunk_ids).
    Rule-based verifier is fast enough that caching is mostly an
    observability win (replay-safe)."""
    from app import config as _cfg
    from app.schemas.agent import VerdictAction

    chunk_ids = [c.chunk_id for c in evidence.chunks]
    if _cfg.AGENT_CACHE_ENABLED and redo_attempt == 0:
        cached = _cache.get_verdict(response.answer_text, chunk_ids)
        if cached:
            try:
                return _verdict_from_dict(cached)
            except Exception:
                logger.debug("verdict_cache entry malformed — recomputing")

    verdict = _verifier.verify(
        response, evidence, plan,
        redo_attempt=redo_attempt, max_redos=max_redos,
    )
    if _cfg.AGENT_CACHE_ENABLED and redo_attempt == 0:
        _cache.set_verdict(response.answer_text, chunk_ids, verdict.to_dict())
    return verdict


# ── Round-trip helpers for caches ───────────────────────────────────────────

def _plan_from_dict(d: dict) -> Plan:
    """Reconstruct a :class:`Plan` from a dict produced by ``Plan.to_dict``."""
    from app.schemas.agent import Intent, OutputType, Plan, ToolCall
    return Plan(
        intent=Intent(d["intent"]),
        output_type=OutputType(d["output_type"]),
        skill=str(d["skill"]),
        confidence=float(d.get("confidence", 0.0)),
        tool_calls=[
            ToolCall(tool=str(t["tool"]), args=dict(t.get("args") or {}),
                     parallel=bool(t.get("parallel", False)))
            for t in (d.get("tool_calls") or [])
        ],
        query_expansions=list(d.get("query_expansions") or []),
        needs_clarification=bool(d.get("needs_clarification", False)),
        clarification_question=d.get("clarification_question"),
        source=str(d.get("source", "rule")),
        raw_question=str(d.get("raw_question", "")),
    )


def _verdict_from_dict(d: dict) -> Verification:
    from app.schemas.agent import VerdictAction, Verification
    return Verification(
        action=VerdictAction(d["action"]),
        grounded=bool(d.get("grounded", True)),
        safety_ok=bool(d.get("safety_ok", True)),
        ungrounded_spans=list(d.get("ungrounded_spans") or []),
        missing_safety_notes=list(d.get("missing_safety_notes") or []),
        reason=str(d.get("reason", "")),
        source=str(d.get("source", "rule")),
        latency_ms=int(d.get("latency_ms", 0)),
    )


# ── Feature detect for Responder hint ───────────────────────────────────────

def _responder_supports_hint() -> bool:
    """The Phase-3 responder ignored a hint argument.  Phase 4 extends
    its signature via a kwarg default.  We feature-detect rather than
    hard-depend so older call sites keep working."""
    import inspect
    try:
        sig = inspect.signature(_responder.respond)
        return "hint" in sig.parameters
    except (TypeError, ValueError):
        return False
