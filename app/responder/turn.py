"""Single-turn responder orchestrator.

One question → detect intent → retrieve → skill call → suggest → done.

The orchestrator is intentionally a top-to-bottom narrative.  Every phase
is a named call; branching stays at this level so the flow is visible
without jumping into helpers.  Helpers themselves live in sibling modules
(``call_pipeline``, ``normaliser_runner``, ``response_parser``,
``contract``, ``prompt``, ``safety_overlay``).

Chat history (last N turns) is injected into the user message as
``PRIOR_TURNS:`` so follow-ups resolve without a memory layer.
"""
from __future__ import annotations

import logging

from app import claude, config as _cfg, skills
from app.config import ANTHROPIC_MODEL
from app.schemas.response import Response

# Import the parent package so ``retrieve`` and ``_document_is_ready`` resolve
# through ``app.responder`` at call time.  Lets tests use the historical
# ``monkeypatch.setattr(app.responder, "retrieve", fake)`` pattern (the names
# are bound on the package by ``__init__.py``).
from app import responder as _pkg

from .budget import enforce_budget
from .call_pipeline import _call_responder_with_retries
from .clarify import _clarify
from .contract import _apply_strict_artifact_contract
from .cost import cache_hit_rate, estimate_cost_usd
from .coverage import assess_coverage
from .diagram_planner import _plan_diagram
from .evidence import _render_evidence
from .events import _ev
from .grounding import verify_grounding
from .guards import TurnResult, _no_evidence_response
from .intent import (
    _INTENT_TO_OUTPUT_TYPE,
    _INTENT_TO_SKILL,
    _detect_intent,
    _evidence_reroute_intent,
)
from .normaliser_runner import _run_mermaid_normaliser, _run_svg_normaliser
from .prompt import _build_memory_system_prompt, _build_user_message
from .response_parser import _parse_response
from .safety_overlay import _apply_safety_overlay
from .suggestions import SuggestionContext, _suggest_next
from .tool_schemas import (
    _DIAGRAM_RESPONDER_TOOL,
    _RESPONDER_TOOL,
    _STEPPER_RESPONDER_TOOL,
)


logger = logging.getLogger(__name__)


# ── Early-return helpers ────────────────────────────────────────────────────


def _emit_clarification_and_return(result: TurnResult, question: str) -> TurnResult:
    """Unclear intent: ask 1–2 clarifying questions and end the turn."""
    questions = _clarify(question)
    result.events.append(_ev("clarification", questions=questions))
    result.events.append(_ev("done", budget={}))
    return result


def _emit_no_document_error(
    result:      TurnResult,
    *,
    reason:      str,
    message:     str,
    retryable:   bool,
) -> TurnResult:
    """Both no-document failure modes share this terminus.  ``reason``
    distinguishes ``no_document_id`` (frontend forgot to select one) from
    ``document_not_embedded`` (still ingesting) for telemetry."""
    result.error = "no_document"
    result.events.append(_ev(
        "error",
        code="no_document",
        reason=reason,
        message=message,
        retryable=retryable,
    ))
    result.events.append(_ev("done", budget={}))
    return result


def _emit_retrieve_error_and_return(result: TurnResult, exc: Exception) -> TurnResult:
    """Retrieval crashed — surface the exception as a structured error event."""
    logger.exception("retrieve raised: %s", exc)
    result.error = f"retrieve_failed: {exc}"
    result.events.append(_ev(
        "error",
        code="retrieve_failed",
        reason="retrieve_exception",
        message=str(exc),
        retryable=True,
    ))
    result.events.append(_ev("done", budget={}))
    return result


def _emit_no_evidence_and_return(
    result:      TurnResult,
    question:    str,
    document_id: str,
    intent:      str,
) -> TurnResult:
    """Zero retrieval hits — emit a templated low-confidence answer rather
    than a Claude call that would have to hallucinate.  The clarification
    branch is already handled above; this fires for well-formed queries
    whose subject simply isn't in retrieval's corpus."""
    result.response = _no_evidence_response(question, document_id)
    result.events.append(_ev(
        "token",
        answer_text=result.response.answer_text,
        confidence_band="low",
        pages_cited=[],
        citations=[],
        unresolved=[],
        has_artifact=False,
        skill_used=result.skill_used,
        intent=intent,
    ))
    result.events.append(_ev("done", budget={}))
    return result


def _emit_answer_event(result: TurnResult, parsed, intent: str) -> None:
    """Emit ``artifact`` or ``token`` event with the final response payload."""
    payload = {
        "answer_text":     parsed.answer_text,
        "confidence_band": parsed.confidence_band,
        "pages_cited":     sorted({c.page for c in parsed.citations}),
        "citations": [
            {"page": c.page, "section": c.section, "document_id": c.document_id}
            for c in parsed.citations
        ],
        "unresolved":   [],
        "has_artifact": parsed.artifact_obj is not None,
        "skill_used":   result.skill_used,
        "intent":       intent,
        "safety_notes": list(parsed.safety_notes),
    }
    if parsed.artifact_obj is not None:
        payload["artifact"] = parsed.artifact_obj.to_event_payload()
        result.events.append(_ev("artifact", **payload))
    else:
        result.events.append(_ev("token", **payload))


# Confidence band ordering (high > medium > low) used by Phase J's min-band
# combine.  Keep low-rank-first so larger numbers = stronger confidence.
_CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}
_RANK_TO_BAND   = {0: "low", 1: "medium", 2: "high"}


def _normalise_band(band: str) -> str:
    """Coerce odd model output (capitalised, trimmed, etc.) to one of
    {low, medium, high}.  Defaults to ``medium`` for unknown values so
    a typo doesn't accidentally cap to low or escalate to high."""
    b = (band or "").strip().lower()
    if b not in _CONFIDENCE_RANK:
        return "medium"
    return b


def _compute_final_confidence(
    *,
    claimed:   str,
    coverage,
    grounding,
) -> tuple[str, str]:
    """Combine the three confidence signals deterministically.

    final = MIN(claimed, coverage_cap, grounding_cap).  Returns
    ``(final_band, downgrade_reason)`` where ``downgrade_reason`` names
    the signal that forced the cap (or ``"model"`` when claimed was
    already the lowest).  When calibration is OFF, returns the claimed
    band unchanged with reason=``"calibration_off"``."""
    if not _cfg.CONFIDENCE_CALIBRATION_ENABLED:
        return _normalise_band(claimed), "calibration_off"

    claimed_band = _normalise_band(claimed)
    coverage_cap = _normalise_band(getattr(coverage, "confidence_cap", "high"))

    # Grounding only caps when the verifier was enforced; otherwise treat
    # as no-op (high cap).  Lets shadow mode compute + log without
    # affecting user-visible confidence.
    if grounding is not None and _cfg.GROUNDING_VERIFIER_ENFORCE:
        grounding_cap = _normalise_band(getattr(grounding, "confidence_cap", "high"))
    else:
        grounding_cap = "high"

    bands = {
        "model":     claimed_band,
        "coverage":  coverage_cap,
        "grounding": grounding_cap,
    }
    # Pick the source with the lowest rank.  Tie-break on dict order
    # (model > coverage > grounding) — model wins when it ALREADY claimed
    # the minimum, which is the honest case.
    winner = min(bands.items(), key=lambda kv: _CONFIDENCE_RANK[kv[1]])
    return winner[1], winner[0]


def _build_confidence_metrics(
    *,
    claimed:          str,
    coverage,
    grounding,
    downgrade_reason: str,
) -> dict:
    """Shape persisted to ``session_queries.confidence_metrics`` JSONB.
    Flat enough for SQL filtering; carries every input + the chosen
    final + which signal won."""
    return {
        "claimed":            _normalise_band(claimed),
        "coverage_cap":       _normalise_band(
            getattr(coverage, "confidence_cap", "high")
        ),
        "grounding_cap":      _normalise_band(
            getattr(grounding, "confidence_cap", "high")
        ) if grounding is not None else "high",
        "final":              _normalise_band(claimed),
        "downgrade_reason":   downgrade_reason,
        "calibration_active": bool(_cfg.CONFIDENCE_CALIBRATION_ENABLED),
        "grounding_enforced": bool(_cfg.GROUNDING_VERIFIER_ENFORCE),
    }


def _build_metrics_payload(result: TurnResult) -> dict:
    """Combine the four per-turn telemetry slices into one flat payload
    for the optional ``metrics`` SSE event.  Same fields that get
    persisted to ``session_queries`` JSONB columns; emitted on the wire
    only when ``EMIT_METRICS_EVENT`` is on so dev panels can read them
    without a DB round-trip."""
    payload: dict = {
        "cost":       dict(result.cost_metrics) if result.cost_metrics else {},
        "confidence": dict(result.confidence_metrics) if result.confidence_metrics else {},
    }
    if result.coverage is not None:
        cov = result.coverage
        payload["coverage"] = {
            "strength":       getattr(cov, "strength", None),
            "top_score":      getattr(cov, "top_score", None),
            "score_spread":   getattr(cov, "score_spread", None),
            "lexical_signal": getattr(cov, "lexical_signal", None),
            "reason":         getattr(cov, "reason", None),
        }
    if result.grounding is not None:
        gr = result.grounding
        payload["grounding"] = {
            "grounded":                gr.grounded,
            "uncited_claim_count":     gr.uncited_claim_count,
            "invalid_citation_count":  gr.invalid_citation_count,
            "unanchored_number_count": gr.unanchored_number_count,
            "reason":                  gr.reason,
        }
    return payload


def _insert_metrics_event_before_done(result: TurnResult) -> None:
    """Splice a ``metrics`` event into ``result.events`` immediately before
    the LAST ``done`` (the terminator).  Keeps SSE order: ... → metrics
    → done.  No-op when no done event is present (defensive — early-return
    paths still emit done, so this should always find one)."""
    payload = _build_metrics_payload(result)
    metrics_event = _ev("metrics", **payload)
    for i in range(len(result.events) - 1, -1, -1):
        if result.events[i].get("type") == "done":
            result.events.insert(i, metrics_event)
            return
    # No done found — append at end as a fallback.  Won't happen in
    # practice but keeps the contract that metrics always lands.
    result.events.append(metrics_event)


def _emit_suggestions_event(
    result:    TurnResult,
    question:  str,
    parsed,
    intent:    str,
    hits:      list,
) -> None:
    """Run the suggestion skill and emit a ``suggestions`` event when it
    produces any.  Top section comes from the highest-RRF hit so
    ``top_section`` reflects the answer's anchor."""
    suggestion_ctx = SuggestionContext(
        question=question,
        answer_text=parsed.answer_text,
        intent=intent,
        artifact_type=parsed.artifact_type if parsed.artifact_obj is not None else "text",
        pages_cited=sorted({c.page for c in parsed.citations}),
        top_section=(hits[0].section_heading or "").strip() if hits else "",
    )
    suggestions = _suggest_next(suggestion_ctx)
    if suggestions:
        result.events.append(_ev("suggestions", items=suggestions))


# ── Public entry point ──────────────────────────────────────────────────────


def answer_turn(
    question: str,
    *,
    session_id: str | None,
    document_id: str | None,
    history: list[dict[str, str]] | None = None,
    top_k: int = 10,
) -> TurnResult:
    """Run one turn end-to-end with per-turn cost telemetry.

    Wraps :func:`_run_turn` in a context-var usage sink so every Claude
    call inside the turn (intent detection + clarify + diagram planner +
    main responder + retries + memory-loop iterations + suggestions +
    normaliser-hint retries) lands in a single aggregated counter.  After
    the turn finishes, the totals + cost estimate are written to
    ``result.cost_metrics`` and persisted to ``session_queries`` by the
    router."""
    usage_total: dict[str, int] = {
        "input_tokens": 0, "output_tokens": 0,
        "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
    }
    call_count = [0]

    def _sink(counters: dict[str, int]) -> None:
        for k, v in counters.items():
            usage_total[k] = usage_total.get(k, 0) + int(v)
        call_count[0] += 1

    with claude.turn_usage_sink(_sink):
        result = _run_turn(
            question,
            session_id=session_id,
            document_id=document_id,
            history=history,
            top_k=top_k,
        )

    result.cost_metrics = {
        **usage_total,
        "claude_call_count": call_count[0],
        "cache_hit_rate":    cache_hit_rate(usage_total),
        "cost_estimate_usd": estimate_cost_usd(usage_total, ANTHROPIC_MODEL),
        "model":             ANTHROPIC_MODEL,
    }

    # Optional dev-mode `metrics` SSE event — fires only when the env
    # flag is on so production traffic stays lean.  Carries the same
    # payload that gets persisted to session_queries JSONB columns.
    if _cfg.EMIT_METRICS_EVENT:
        _insert_metrics_event_before_done(result)

    return result


def _run_turn(
    question: str,
    *,
    session_id: str | None,
    document_id: str | None,
    history: list[dict[str, str]] | None = None,
    top_k: int = 10,
) -> TurnResult:
    """Actual orchestrator body — kept separate from :func:`answer_turn`
    so the public entry point stays focused on the cost-telemetry wrap.

    Emits every event into ``result.events`` in order.  History items are
    ``{"question": str, "answer": str}`` from ``session_queries`` — most
    recent last.  Capped at 4 by the caller."""
    intent = _detect_intent(question, history)
    skill_filename = _INTENT_TO_SKILL.get(intent, "generate_answer.md")

    result = TurnResult(
        question=question,
        session_id=session_id,
        document_id=document_id,
        intent=intent,
        skill_used=skill_filename if intent != "unclear" else "clarify_request.md",
    )
    result.events.append(_ev(
        "plan",
        intent=intent,
        output_type=_INTENT_TO_OUTPUT_TYPE.get(intent, "text"),
        skill=result.skill_used,
        confidence=1.0,
        source="responder",
        tool_calls=[],
        query_expansions=[],
        cautious_mode=False,
    ))

    if intent == "unclear":
        return _emit_clarification_and_return(result, question)

    if not document_id:
        return _emit_no_document_error(
            result,
            reason="no_document_id",
            message="No document selected for this session.",
            retryable=False,
        )
    if not _pkg._document_is_ready(document_id):
        return _emit_no_document_error(
            result,
            reason="document_not_embedded",
            message=(
                "The selected document isn't finished processing yet. "
                "Wait for ingestion to complete, then try again."
            ),
            retryable=True,
        )

    try:
        hits = _pkg.retrieve(question, document_id, top_k=top_k)
    except Exception as exc:
        return _emit_retrieve_error_and_return(result, exc)

    result.evidence = hits
    pack = _render_evidence(hits)
    result.was_truncated = pack.truncated

    # Phase H — coverage assessment.  Heuristic, no Claude call.  Always
    # computed (so telemetry observes the distribution); only acted on
    # when COVERAGE_GATE_ENABLED is true (Phase J reads ``confidence_cap``).
    coverage = assess_coverage(hits, intent)
    result.coverage = coverage

    result.events.append(_ev(
        "evidence",
        chunks=len(hits),
        data_hits=0,
        pages=sorted({h.page_number for h in hits}),
        data_pages=[],
        tool_errors=0,
        was_truncated=pack.truncated,
        included_count=pack.included_count,
        total_count=pack.total_count,
        dropped_pages=pack.dropped_pages,
        coverage=coverage.as_event_payload(),
    ))

    # Phase C — evidence-aware intent reroute.  Avoids a guaranteed R-5
    # failure when an artifact intent's required chunk types are missing.
    declared_intent = intent
    intent, reroute_reason = _evidence_reroute_intent(intent, hits)
    if reroute_reason:
        logger.info(
            "evidence-reroute: intent %s → %s (reason=%s)",
            declared_intent, intent, reroute_reason,
        )
        skill_filename = _INTENT_TO_SKILL.get(intent, "generate_answer.md")
        result.intent = intent
        result.skill_used = skill_filename

    if not hits:
        return _emit_no_evidence_and_return(result, question, document_id, intent)

    skill = skills.get_skill(skill_filename) or skills.default_skill()
    system_prompt = skills.render_system_prompt(skill)

    # Optional diagram planner — extra Claude call before generate_diagram.
    diagram_plan: dict | None = None
    if _cfg.DIAGRAM_PLANNER_ENABLED and intent == "diagram":
        diagram_plan = _plan_diagram(question, pack.block)

    # Phase D — pre-call token budget enforcement.  Trim history and
    # then evidence (lowest-score chunks) until total estimated input
    # tokens fit under PER_TURN_INPUT_TOKEN_CAP.  No-op when the turn is
    # already comfortably within the cap (the common case).
    # Pick the artifact-locked tool schema for intents whose only
    # acceptable output is a typed widget.  Without this lockdown,
    # Claude's training-distribution prior can override the skill's
    # "MUST emit X" directive (observed: ~60% of setup turns falling
    # back to markdown).  Diagram + setup share the same fix; future
    # safety/troubleshooting locks will live here too.
    if intent == "diagram":
        responder_tool = _DIAGRAM_RESPONDER_TOOL
    elif intent == "setup":
        responder_tool = _STEPPER_RESPONDER_TOOL
    else:
        responder_tool = _RESPONDER_TOOL
    budget = enforce_budget(
        system_prompt=system_prompt,
        tool_schema=responder_tool,
        evidence_block=pack.block,
        history=history,
        question=question,
    )
    effective_history = budget.history_after_trim
    effective_evidence_block = budget.evidence_after_trim

    user_message = _build_user_message(
        question, effective_history, effective_evidence_block, intent, diagram_plan,
    )

    # Per-call memory tool — instantiated once and reused across primary +
    # retry paths so all attempts see the same memory state.
    memory_tool = None
    system_prompt_for_memory = system_prompt
    if _cfg.MEMORY_TOOL_ENABLED and _cfg.SESSION_MEMORY_READ_ENABLED:
        from app.claude.memory_tool import SessionMemoryTool
        memory_tool = SessionMemoryTool(
            session_id, _cfg.MEMORIES_DIR,
            writes_enabled=_cfg.SESSION_MEMORY_WRITE_ENABLED,
        )
        system_prompt_for_memory = _build_memory_system_prompt(system_prompt)

    call = _call_responder_with_retries(
        intent=intent,
        system_prompt=system_prompt,
        system_prompt_for_memory=system_prompt_for_memory,
        user_message=user_message,
        responder_tool=responder_tool,
        memory_tool=memory_tool,
        skill_token_cap=skill.token_cap,
    )
    tool_input = call.tool_input
    layer_used = call.layer_used

    tool_input, svg_unrecoverable = _run_svg_normaliser(
        intent=intent,
        tool_input=tool_input,
        system_prompt=system_prompt,
        user_message=user_message,
        responder_tool=responder_tool,
        skill_token_cap=skill.token_cap,
    )
    tool_input, mermaid_unrecoverable = _run_mermaid_normaliser(
        intent=intent,
        tool_input=tool_input,
        system_prompt=system_prompt,
        user_message=user_message,
        question=question,
        responder_tool=responder_tool,
        skill_token_cap=skill.token_cap,
    )

    # Layer 3 — every Claude path returned None.  Synthesise a deterministic
    # templated answer so the user always sees a response.
    if not tool_input:
        from app.responder_templates import build_template
        logger.warning(
            "Layer 3: both with-memory and no-memory calls failed; "
            "serving templated fallback (intent=%s)", intent,
        )
        tool_input = build_template(intent, question, hits)
        layer_used = "template"

    parsed = _parse_response(tool_input, document_id)

    # When a normaliser flagged the payload as unrecoverable, force the
    # artifact closed so the strict-contract guard emits a precise reason
    # instead of shipping un-parseable bytes that would tombstone on the
    # frontend.
    if svg_unrecoverable or mermaid_unrecoverable:
        parsed.artifact_obj = None

    parsed, layer_used = _apply_strict_artifact_contract(
        parsed=parsed,
        intent=intent,
        layer_used=layer_used,
        svg_unrecoverable=svg_unrecoverable,
        mermaid_unrecoverable=mermaid_unrecoverable,
        hits=hits,
        question=question,
        document_id=document_id,
    )
    parsed.safety_notes = _apply_safety_overlay(intent, hits, parsed.safety_notes)

    # Phase I — grounding verifier.  Heuristic checks; result lives on
    # result.grounding for Phase J + telemetry.  Skipped on the
    # template-fallback path (the template is grounded by construction
    # so verification adds noise without signal).
    grounding = None
    if _cfg.GROUNDING_VERIFIER_ENABLED and layer_used != "template":
        grounding = verify_grounding(
            answer_text=parsed.answer_text,
            citations=parsed.citations,
            included_chunks=pack.included_chunks,
        )
        result.grounding = grounding

    # Phase J — confidence calibration: final = min(claimed, coverage_cap,
    # grounding_cap).  Emitted via the answer event.
    final_confidence, downgrade_reason = _compute_final_confidence(
        claimed=parsed.confidence_band,
        coverage=result.coverage,
        grounding=grounding,
    )
    if final_confidence != parsed.confidence_band:
        logger.info(
            "confidence_calibrated: claimed=%s → final=%s (downgrade_reason=%s)",
            parsed.confidence_band, final_confidence, downgrade_reason,
        )
        parsed.confidence_band = final_confidence
    result.confidence_metrics = _build_confidence_metrics(
        claimed=parsed.confidence_band,   # final value (after cap)
        coverage=result.coverage,
        grounding=grounding,
        downgrade_reason=downgrade_reason,
    )

    result.response = Response(
        answer_text=parsed.answer_text,
        citations=parsed.citations,
        artifact_payload=parsed.artifact_obj.to_event_payload()
            if parsed.artifact_obj is not None else None,
        safety_notes=parsed.safety_notes,
        confidence_band=parsed.confidence_band,
        skill_used=result.skill_used,
        intent=intent,
    )
    result.layer_used = layer_used

    _emit_answer_event(result, parsed, intent)
    _emit_suggestions_event(result, question, parsed, intent, hits)
    result.events.append(_ev("done", budget={}))
    return result
