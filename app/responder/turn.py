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

from app import config as _cfg, skills
from app.schemas.response import Response

# Import the parent package so ``retrieve`` and ``_document_is_ready`` resolve
# through ``app.responder`` at call time.  Lets tests use the historical
# ``monkeypatch.setattr(app.responder, "retrieve", fake)`` pattern (the names
# are bound on the package by ``__init__.py``).
from app import responder as _pkg

from .call_pipeline import _call_responder_with_retries
from .clarify import _clarify
from .contract import _apply_strict_artifact_contract
from .diagram_planner import _plan_diagram
from .evidence import _render_evidence
from .events import _ev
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
from .tool_schemas import _DIAGRAM_RESPONDER_TOOL, _RESPONDER_TOOL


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
    """Run one turn end-to-end.

    Emits every event into ``result.events`` in order. The caller (router)
    streams ``result.events`` as SSE frames then persists ``result``.

    History items are ``{"question": str, "answer": str}`` from
    ``session_queries`` — most recent last. Capped at 4 by the caller.
    """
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

    user_message = _build_user_message(
        question, history, pack.block, intent, diagram_plan,
    )

    # Per-call memory tool — instantiated once and reused across primary +
    # retry paths so all attempts see the same memory state.
    responder_tool = _DIAGRAM_RESPONDER_TOOL if intent == "diagram" else _RESPONDER_TOOL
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
