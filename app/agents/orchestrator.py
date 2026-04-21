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
from app.agents import reasoner as _reasoner
from app.agents import responder as _responder
from app.agents import retrieval_agent as _retrieval
from app.agents import verifier_agent as _verifier
from app.agents import _budget, _cache, _circuit_breaker, _clarify, _memory, _reproducibility, _trace
from app.schemas.agent import (
    Citation,
    Evidence,
    EventType,
    FinalEvent,
    OutputType,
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
    reasoning: _reasoner.ReasoningTrace | None = None
    # Phase W-13 — empty on the happy path; one entry per downgrade
    # rung the orchestrator had to fall back through.  Entries have
    # ``{rung, from, to, reason}``.
    downgrade_ladder: list[dict] = field(default_factory=list)
    # Phase Y-3 — snapshot of session memory loaded at turn start.
    # Empty when the read flag is off or ``session_id`` is None.
    memory: _memory.MemorySnapshot | None = None
    # Phase Y-7 — result of the post-verifier automatic write.
    # ``None`` when the write path never ran (e.g. pre-verifier
    # exit).  Otherwise a dict with ``{succeeded, skipped_reason?,
    # namespace?, version?, elapsed_ms?, source}``.
    memory_write: dict | None = None
    # Phase Y-8 — where the ``document_id`` used for retrieval came
    # from: ``"call"`` (caller-supplied), ``"memory"`` (backfilled
    # from the previous turn's document_context), or ``"none"``
    # (no document_id established).  Surfaced in trace so ops can
    # audit the backfill rate.
    document_id_source: str = "call"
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

    ``answer_text`` is always included so clients can render the prose
    without round-tripping through the history endpoint. Before this
    field landed the frontend's ``done`` reducer had nothing to promote
    into a text part on the single-summary-emission path and the UI
    stayed blank until reload. See docs/api.md §8.2.
    """
    out: dict = {
        "answer_text":     response.answer_text,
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
        # Phase T — pass every artifact through the canonical
        # normaliser so the SSE event's ``content`` is exactly the
        # shape documented in docs/api.md §6.6 (str for
        # flowchart/diagram/text, dict for calculator/configurator/
        # card).  Pre-Phase-T the raw responder payload flowed through
        # verbatim, which meant a Mermaid turn emitted
        # ``content={"mermaid":"flowchart TD..."}`` and the frontend's
        # Mermaid renderer saw a dict where it expected a string.
        from app.schemas.artifact_normalise import normalise_artifact  # noqa: PLC0415
        canonical = normalise_artifact(plan.output_type, response.artifact_payload)
        if canonical is not None:
            artifact_block: dict = {
                "artifact_type": plan.output_type.value,
                "title":         f"{plan.intent.value.title()} — {plan.output_type.value}",
                "content":       canonical,
            }
            # Phase Z-12/13 — when the responder built a DiagramSpec
            # the artifact rides with two extra fields the frontend's
            # render ladder consumes:
            #   * ``degraded`` — the spec confidence landed in the
            #     [0.4, 0.7) band.
            #   * ``spec_summary`` — ``{title, items[]}`` used as the
            #     rung-2 caption fallback when the normal renderer
            #     can't parse the Mermaid/SVG source.
            if getattr(response, "degraded", False):
                artifact_block["degraded"] = True
            if getattr(response, "diagram_spec", None) is not None:
                artifact_block["spec_summary"] = _spec_summary_for_artifact(
                    response.diagram_spec,
                )
            out["artifact"] = artifact_block
    return out


def _spec_summary_for_artifact(spec) -> dict:
    """Build the frontend's ``spec_summary = {title, items[]}`` from
    a DiagramSpec.  Kind-dispatched so each shape exposes its most
    useful surface as bullet items (components for connection, step
    labels for setup, numeric + direction + motion for technique).

    Keep items ≤ 12 — the frontend's CaptionFallback caps the render
    there anyway, and longer lists don't help the user diagnose.
    """
    from app.schemas.diagram_spec import (  # noqa: PLC0415
        ConnectionSpec, SetupSpec, TechniqueSpec,
    )
    items: list[str] = []
    if isinstance(spec, ConnectionSpec):
        for c in spec.components:
            items.append(c.label)
        for conn in spec.connections:
            label = conn.label
            if conn.polarity:
                label = f"{label} ({conn.polarity})"
            items.append(label)
    elif isinstance(spec, SetupSpec):
        for step in spec.steps:
            items.append(f"{step.step_no}. {step.label}")
    elif isinstance(spec, TechniqueSpec):
        for n in spec.numerics:
            items.append(f"{n.quantity.replace('_', ' ')}: {n.value} {n.unit}")
        if spec.direction is not None:
            items.append(f"direction: {spec.direction.kind}")
        if spec.motion is not None:
            items.append(f"motion: {spec.motion.kind}")
    return {
        "title": spec.title,
        "items": items[:12],
    }


def _verdict_event_payload(v: Verification, *, budget: _budget.BudgetReport) -> dict:
    d = v.to_dict()
    d["degraded_stages"] = budget.degraded_stages()
    d["total_elapsed_ms"] = budget.total_elapsed_ms
    return d


def _error_event(msg: str) -> FinalEvent:
    return FinalEvent(type=EventType.ERROR, payload={"message": msg})


# ── Phase W-13 — downgrade-ladder helpers ──────────────────────────────────

_DIAGRAM_QUALITY_REASON_PREFIXES = (
    "flowchart_too_sparse",
    "flowchart_too_dense",
    "flowchart_orphan_node",
    "flowchart_dead_end",
    "flowchart_label_too_long",
    "flowchart_invalid_source",
    "structural_too_sparse",
    "structural_too_dense",
    "structural_orphan_node",
    "structural_edge_unlabeled",
    "structural_invalid_source",
    "spatial_invalid_svg",
    "spatial_unbounded_viewbox",
    "spatial_primitives_too_few",
    "spatial_label_count_zero",
    "component_not_grounded",
    "geometric_value_not_grounded",
)
# Note: ``artifact_shape_mismatch`` and ``artifact_missing`` are
# intentionally EXCLUDED from the downgrade trigger.  A shape miss
# usually means the responder emitted the wrong TYPE (e.g. prose when
# the plan expected a flowchart); the right fix is retry-with-hint,
# not falling back to text.  If retries exhaust on shape, we accept
# low-confidence prose rather than loop forever.


def _is_diagram_quality_reason(reason: str | None) -> bool:
    """Return True when ``reason`` is one of the W-11 / W-12 /
    shape-check failure codes that the downgrade ladder handles."""
    if not reason:
        return False
    return any(p in reason for p in _DIAGRAM_QUALITY_REASON_PREFIXES)


def _try_text_fallback(
    plan: Plan, evidence: Evidence, verdict: Verification,
) -> Response | None:
    """Rung 4 — re-run the responder with ``OutputType.TEXT`` so the
    user gets a bulleted explanation of what the diagram *would* have
    shown.  Mutates a copy of the plan; the caller preserves the
    original for trace purposes.

    Returns the new Response on success; ``None`` when the fallback
    responder call itself falls back — at which point the caller
    keeps the original ACCEPT-low-confidence response rather than
    amplifying failure.
    """
    from dataclasses import replace as _replace  # noqa: PLC0415
    text_plan = _replace(
        plan,
        output_type=OutputType.TEXT,
        expected_artifact_type=None,  # shape check permits any
        requires_reasoning=False,     # no extra reasoning round
        generative_grounding="n/a",   # soft — prose, not artifact
    )
    hint = (
        "DOWNGRADE: the previous diagram attempt failed structural "
        f"validation ({verdict.reason}). Emit an ordered-list "
        "prose explanation of what the diagram would have shown. "
        "Lead with a one-sentence banner: 'I couldn't render this "
        "as a diagram, so here's a step-by-step explanation.' Use "
        "bullets; cite pages for every claim."
    )
    try:
        if _responder_supports_hint():
            return _responder.respond(text_plan, evidence, hint=hint)
        return _responder.respond(text_plan, evidence)
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("text fallback responder raised: %s", exc)
        return None


# ── Phase Y-7 — automatic memory write ─────────────────────────────────────

def _maybe_write_memory(
    *,
    plan: Plan,
    verdict: Verification | None,
    response: Response | None,
    evidence: Evidence,
    downgrade_ladder: list[dict],
    memory: _memory.MemorySnapshot | None,
    session_id: str | None,
    document_id: str | None = None,
) -> dict:
    """Write ``session_state`` after verifier ACCEPT.  Always returns
    a ``{succeeded, skipped_reason?, ...}`` dict so the trace block
    has a consistent shape.

    Skip conditions (``succeeded=False`` with a specific
    ``skipped_reason`` so ops can audit the rate of each):
      * ``flag_off``         — ``SESSION_MEMORY_WRITE_ENABLED`` is False.
      * ``no_session_id``    — orchestrator got ``session_id=None``.
      * ``non_accept``       — verdict action is not ACCEPT.
      * ``idempotent_followup`` — ``plan.source == "memory_followup"``
        and the summariser would produce the same
        ``last_intent`` / ``last_matched_rule`` already in memory.
        Prevents the memory-hint → memory-followup feedback loop.
      * ``summarise_error``  — summariser raised (defensive).
      * ``validation:…``     — pydantic / size-cap rejection.
      * ``db_error``         — backend raised (never fails the turn).

    Budget: ``SESSION_MEMORY_WRITE_BUDGET_MS`` is a soft cap — exceed
    logs a warning but still returns succeeded=True.  Turn latency
    is measured by the backend; exceedance is an observability signal,
    not a failure.
    """
    from app import config as _cfg  # noqa: PLC0415
    from app.schemas.agent import VerdictAction  # noqa: PLC0415
    import time as _time  # noqa: PLC0415

    if not _cfg.SESSION_MEMORY_WRITE_ENABLED:
        return {"succeeded": False, "skipped_reason": "flag_off"}
    if not session_id:
        return {"succeeded": False, "skipped_reason": "no_session_id"}
    if verdict is None or verdict.action != VerdictAction.ACCEPT:
        return {"succeeded": False, "skipped_reason": "non_accept"}

    # W-13 downgrade — write but flag the accept as degraded.
    accepted_override: bool | None = None
    if downgrade_ladder:
        accepted_override = False

    try:
        summary = _memory.summarise_turn(
            plan=plan, verdict=verdict, response=response,
            evidence=evidence,
            existing_state=(memory.session_state if memory else None),
            accepted_override=accepted_override,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("memory summariser raised: %s", exc)
        return {"succeeded": False, "skipped_reason": "summarise_error"}

    # Idempotency guard — prevents memory_hint-promoted turns from
    # feeding the same intent back into memory.
    if (
        plan.source == "memory_followup"
        and memory is not None
        and memory.session_state
        and memory.session_state.get("last_intent") == summary.get("last_intent")
        and memory.session_state.get("last_matched_rule") == summary.get("last_matched_rule")
    ):
        return {"succeeded": False, "skipped_reason": "idempotent_followup"}

    t0 = _time.monotonic()
    try:
        entry = _memory.insert(session_id, "session_state", summary)
    except _memory.MemoryWriteError as exc:
        logger.warning("memory write rejected session=%s err=%s", session_id, exc)
        return {"succeeded": False, "skipped_reason": f"validation:{exc}"}
    except Exception as exc:  # pragma: no cover — defensive
        logger.exception("memory write raised: %s", exc)
        return {"succeeded": False, "skipped_reason": "db_error"}

    elapsed_ms = int((_time.monotonic() - t0) * 1000)
    budget = _cfg.SESSION_MEMORY_WRITE_BUDGET_MS
    if elapsed_ms > budget:
        logger.warning(
            "memory write exceeded budget session=%s elapsed_ms=%d budget_ms=%d",
            session_id, elapsed_ms, budget,
        )

    # Phase Y-8 — also patch document_context when this turn had a
    # real document_id.  Best-effort (never fails the main write).
    doc_ctx_patched: bool = False
    if document_id:
        try:
            from datetime import datetime as _dt, timezone as _tz  # noqa: PLC0415
            chunk_count = len(evidence.chunks) if evidence else 0
            _memory.patch(session_id, "document_context", {
                "current_document_id":  document_id,
                "last_used":             _dt.now(_tz.utc).isoformat(timespec="milliseconds"),
                "chunk_count_at_scope":  chunk_count,
            })
            doc_ctx_patched = True
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning(
                "document_context patch failed session=%s err=%s",
                session_id, exc,
            )

    # Phase Y-10 — detect + patch user_context preferences.  Flag-
    # gated (default off).  Uses the just-written session_state so
    # the detector has fresh data.  Never changes routing.
    preferences_patched: bool = False
    if _cfg.SESSION_MEMORY_PREFERENCES_ENABLED:
        pref = _memory.detect_preference(summary)
        if pref:
            try:
                _memory.patch(session_id, "user_context", pref)
                preferences_patched = True
            except Exception as exc:  # pragma: no cover — defensive
                logger.warning(
                    "user_context patch failed session=%s err=%s",
                    session_id, exc,
                )

    return {
        "succeeded":          True,
        "namespace":          "session_state",
        "version":             entry.version,
        "elapsed_ms":         elapsed_ms,
        "source":             "automatic",
        "document_context_patched": doc_ctx_patched,
        "preferences_patched":      preferences_patched,
    }


def _emit_trace(result: "TurnResult", *, question: str, session_id: str | None) -> "TurnResult":
    """Build + write the Phase-W turn.trace line and return ``result``.

    Called on every run_turn exit path (clarify, thin-evidence,
    responder-error, block, accept).  Best-effort — failures in
    :mod:`_trace` never break the turn.  See app/agents/_trace.py
    for the schema.
    """
    try:
        trace = _trace.build_turn_trace(result, question=question, session_id=session_id)
        _trace.emit_turn_trace(trace)
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("turn.trace build/emit failed: %s", exc)
    return result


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
    document_id: str | None = None,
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
        Phase Y-8 — when the caller omits this (``None`` or empty),
        the orchestrator backfills from ``memory.document_context``
        if a prior turn on this session established one.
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

    # ── 0. Session memory (Phase Y-3) ──────────────────────────────────────
    # Load every namespace for this session before the planner runs so the
    # planner can consult it (Y-5).  Flag-gated off by default; when off we
    # still allocate an empty snapshot so downstream trace code has a
    # consistent shape.  Deadline-bounded — a slow backend degrades to an
    # empty snapshot with a warning log, never blocking the turn.
    if _cfg.SESSION_MEMORY_READ_ENABLED and session_id:
        memory = _memory.view(
            session_id, deadline_ms=_cfg.SESSION_MEMORY_READ_BUDGET_MS,
        )
    else:
        memory = _memory.MemorySnapshot(session_id=session_id, namespaces={})

    # Phase Y-8 — document_id backfill.  When the caller omits
    # document_id, look up memory.document_context.current_document_id
    # from the last turn on this session.  The caller always wins when
    # it supplies an explicit value (that's how doc-switches happen —
    # the new document_id propagates into memory via the Y-7 write).
    document_id_source = "call" if document_id else "none"
    if not document_id and memory is not None:
        dctx = memory.document_context or {}
        backfill = dctx.get("current_document_id")
        if backfill:
            document_id = backfill
            document_id_source = "memory"

    # ── 1. Plan ─────────────────────────────────────────────────────────────
    with _budget.stage(report, "planner"):
        try:
            plan = _plan_with_cache(question, use_llm_planner, memory=memory)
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

    # Pre-retrieval clarify decision.  X-1 passes ``plan.source`` so
    # fallback-sourced plans proceed with the general skill instead
    # of looping on chip prompts.
    pre_decision = _clarify.decide_clarify(_clarify.ClarifyInputs(
        intent_confidence=_clarify.confidence_band(plan.confidence),
        retrieval_thin=False,
        planner_said_clarify=bool(plan.needs_clarification),
        is_generative_artifact=plan.is_generative_artifact,
        plan_source=str(plan.source or "rule"),
    ))
    if pre_decision.action == "ask":
        _emit(events, EventType.CLARIFICATION, _clarification_payload(plan, pre_decision.reason))
        _emit(events, EventType.DONE, {"budget": report.to_dict()})
        return _emit_trace(
            TurnResult(plan=plan, evidence=Evidence(), response=None,
                       memory=memory, document_id_source=document_id_source,
                       events=events, duration_ms=_now_ms() - t0,
                       budget=report.to_dict(),
                       reproducibility=_reproducibility.snapshot(memory)),
            question=question, session_id=session_id,
        )

    # ── 2. Retrieve ─────────────────────────────────────────────────────────
    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_START, _tool_start_payload(tc))

    with _budget.stage(report, "retrieval"):
        evidence = _retrieve_with_cache(plan, document_id, top_k, char_budget)

    for tc in plan.tool_calls:
        _emit(events, EventType.TOOL_END, {"tool": tc.tool, "ok": True})

    _emit(events, EventType.EVIDENCE, _evidence_event_payload(evidence))

    # Post-retrieval clarify decision (X-1: 5-signal matrix — the
    # fallback-proceed row was added so rule-miss turns emit an
    # answer via the general skill instead of looping chip prompts).
    post_decision = _clarify.decide_clarify(_clarify.ClarifyInputs(
        intent_confidence=_clarify.confidence_band(plan.confidence),
        retrieval_thin=bool(evidence.is_thin()),
        planner_said_clarify=bool(plan.needs_clarification),
        is_generative_artifact=plan.is_generative_artifact,
        plan_source=str(plan.source or "rule"),
    ))
    if post_decision.action == "ask":
        _emit(events, EventType.CLARIFICATION,
              _clarification_payload(plan, post_decision.reason))
        _emit(events, EventType.DONE, {"budget": report.to_dict()})
        return _emit_trace(
            TurnResult(plan=plan, evidence=evidence, response=None,
                       memory=memory, document_id_source=document_id_source,
                       events=events, duration_ms=_now_ms() - t0,
                       budget=report.to_dict(),
                       reproducibility=_reproducibility.snapshot(memory)),
            question=question, session_id=session_id,
        )

    # ── 3. Reasoning (opt-in, contract-driven) ──────────────────────────────
    # The Phase V execution contract sets ``plan.requires_reasoning`` only on
    # turns that benefit from a thinking step (comparison, multi-cause
    # troubleshooting, ordered setup).  Other turns skip the stage so we
    # don't pay the LLM round-trip when it can't help.
    reasoning_trace: _reasoner.ReasoningTrace | None = None
    if plan.requires_reasoning:
        with _budget.stage(report, "reasoning"):
            try:
                reasoning_trace = _reasoner.reason(
                    plan, evidence, question=question, session_id=session_id,
                )
            except Exception as exc:  # pragma: no cover — defensive
                logger.exception("Reasoner raised — emitting skipped-reason token")
                reasoning_trace = _reasoner.ReasoningTrace(
                    source="rule", skipped_reason="orchestrator_exception",
                )

        # Phase W-4 (v2 I-2): always emit the TOKEN event when
        # ``plan.requires_reasoning`` is True.  The presence of the
        # event proves the stage executed; payload carries
        # ``skipped_reason`` when the trace is empty so empty-reason
        # rates can be tracked separately from "stage never ran".
        _emit(events, EventType.TOKEN, {
            "stage":           "reasoning",
            "summary":         reasoning_trace.summary,
            "key_points":      list(reasoning_trace.key_points),
            "source":          reasoning_trace.source,
            "elapsed_ms":      reasoning_trace.elapsed_ms,
            "skipped_reason":  reasoning_trace.skipped_reason,
            "scaffold":        reasoning_trace.scaffold,
            "scaffold_schema": reasoning_trace.scaffold_schema,
        })

    # ── 4. Respond + 5. Verify (loop once on REDO) ──────────────────────────
    verdict: Verification | None = None
    response: Response | None = None
    redo_attempt = 0
    max_redos = _cfg.VERIFIER_MAX_REDOS
    # The reasoning trace becomes the responder's initial hint so the
    # final answer reflects it.  On REDO we *append* the verifier hint
    # rather than replace, keeping the reasoning context intact across
    # the retry.
    base_hint = reasoning_trace.to_hint() if reasoning_trace else ""
    hint: str | None = base_hint or None

    while True:
        with _budget.stage(report, "responder_full"):
            response = _responder.respond(plan, evidence, hint=hint) \
                if _responder_supports_hint() else _responder.respond(plan, evidence)

        # Phase R-3: the responder returns ``fallback_response`` when
        # the LLM path fails twice (after R-2's widen-retry already
        # fired).  Instead of letting the canned paragraph flow into
        # the verifier → accept → TOKEN path, surface it as a real
        # EventType.ERROR so the UI renders ErrorBlock + Retry.  No
        # verifier call, no TOKEN emission, no VERDICT emission.
        if response.skill_used == "fallback":
            reason = response.unresolved[0] if response.unresolved else "responder_unavailable"
            logger.warning(
                "Responder fell back; emitting error event reason=%s session_id=%s",
                reason, session_id,
            )
            _emit(events, EventType.ERROR, {
                "message": f"llm_unavailable:{reason}",
                "retryable": True,
                "code": "llm_unavailable",
                "reason": reason,
            })
            _emit(events, EventType.DONE, {"budget": report.to_dict()})
            return _emit_trace(
                TurnResult(
                    plan=plan, evidence=evidence, response=None,
                    verification=None, memory=memory,
                    document_id_source=document_id_source, events=events,
                    duration_ms=_now_ms() - t0,
                    budget=report.to_dict(),
                    reproducibility=_reproducibility.snapshot(memory),
                ),
                question=question, session_id=session_id,
            )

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
            return _emit_trace(
                TurnResult(plan=plan, evidence=evidence, response=None,
                           verification=verdict, memory=memory,
                           document_id_source=document_id_source,
                           events=events, duration_ms=_now_ms() - t0,
                           budget=report.to_dict(),
                           reproducibility=_reproducibility.snapshot(memory)),
                question=question, session_id=session_id,
            )

        # REDO — retry responder with a hint, bump attempt counter.
        if verdict.action == VerdictAction.REDO and redo_attempt < max_redos:
            _emit(events, EventType.REDO, {
                "reason": verdict.reason,
                "ungrounded_spans": list(verdict.ungrounded_spans),
                "attempt": redo_attempt + 1,
            })
            redo_hint = _verifier.build_redo_hint(verdict)
            hint = f"{base_hint}\n\n{redo_hint}".strip() if base_hint else redo_hint
            # Phase Z-13 — ``diagram.retry`` logger.  One INFO line per
            # REDO with the reason code that drove it so ops can
            # measure targeted-retry recovery rates per code.  The
            # ``succeeded`` field is ``null`` at emit time; the final
            # verdict's event sequence tells the downstream consumer
            # whether the retry converted the verdict to ACCEPT.
            if (verdict.reason or "").split(":", 1)[0] in (
                "spec_grounded", "invalid_polarity", "edge_unbalanced",
                "step_order_inverted", "missing_technique_label",
            ):
                logging.getLogger("diagram.retry").info(
                    "reason=%s skill=%s attempt=%d",
                    verdict.reason, plan.skill, redo_attempt + 1,
                )
            redo_attempt += 1
            continue

        # REDO exhausted — accept with low confidence.
        response.confidence_band = _cfg.VERIFIER_UNAVAILABLE_CONFIDENCE
        break

    # ── 4.5 Downgrade ladder (Phase W-13) ───────────────────────────────────
    # When the main loop exits with an ACCEPT whose reason contains
    # ``after_max_redos`` for a diagram-quality failure, attempt rung 4
    # (text-with-bullets) so the user sees *something* useful instead
    # of a low-confidence broken diagram.  Rungs 1–2 are covered by
    # the existing REDO loop; rung 3 (adjacent subtype) is intentionally
    # deferred to a follow-up — the text fallback is the high-ROI
    # rung because it always converges.
    downgrade_ladder: list[dict] = []
    effective_artifact_type = plan.expected_artifact_type
    if response is not None and verdict is not None:
        if (
            verdict.action == VerdictAction.ACCEPT
            and "after_max_redos" in (verdict.reason or "")
            and _is_diagram_quality_reason(verdict.reason)
        ):
            text_response = _try_text_fallback(plan, evidence, verdict)
            if text_response is not None:
                downgrade_ladder.append({
                    "rung": 4,
                    "from": plan.expected_artifact_type.value if plan.expected_artifact_type else None,
                    "to":   "text",
                    "reason": verdict.reason,
                })
                _emit(events, EventType.DOWNGRADE, {
                    "rung": 4,
                    "from": plan.expected_artifact_type.value if plan.expected_artifact_type else None,
                    "to":   "text",
                    "reason": verdict.reason,
                    "note":  "Couldn't render as requested — showing a bulleted explanation instead.",
                })
                response = text_response
                effective_artifact_type = OutputType.TEXT
                # Confidence drops; low is already the floor.
                response.confidence_band = _cfg.VERIFIER_UNAVAILABLE_CONFIDENCE
    plan.effective_artifact_type = effective_artifact_type

    # Cautious mode: if the breaker trips during *this* turn, we already
    # recorded the block above; subsequent turns will pre-check and run
    # the verifier before emitting the response.

    # ── 5. Memory write (Phase Y-7 / Y-8) ──────────────────────────────────
    # Gate on ACCEPT only.  Downgrade-ladder rung-4 accepts still write
    # but flag ``last_artifact_accepted=False`` so the next turn's
    # follow-up detector knows the last turn was degraded.
    # Y-8 also patches ``document_context`` when the turn had a real
    # document_id so future turns can backfill from memory.
    memory_write_result = _maybe_write_memory(
        plan=plan, verdict=verdict, response=response,
        evidence=evidence, downgrade_ladder=downgrade_ladder,
        memory=memory, session_id=session_id,
        document_id=document_id,
    )

    # ── 6. Emit verdict + final payload ─────────────────────────────────────
    if verdict is not None:
        _emit(events, EventType.VERDICT, _verdict_event_payload(verdict, budget=report))

    assert response is not None  # satisfy type checker — the loop always sets it
    _emit(events, EventType.ARTIFACT if response.artifact_payload else EventType.TOKEN,
          _response_event_payload(response, plan=plan, document_id=document_id))
    _emit(events, EventType.DONE, {"budget": report.to_dict()})

    return _emit_trace(
        TurnResult(
            plan=plan,
            evidence=evidence,
            response=response,
            verification=verdict,
            reasoning=reasoning_trace,
            downgrade_ladder=downgrade_ladder,
            memory=memory,
            memory_write=memory_write_result,
            document_id_source=document_id_source,
            events=events,
            duration_ms=_now_ms() - t0,
            budget=report.to_dict(),
            reproducibility=_reproducibility.snapshot(memory),
        ),
        question=question, session_id=session_id,
    )


# ── Cache helpers ───────────────────────────────────────────────────────────

def _plan_with_cache(
    question: str,
    use_llm_planner: bool,
    memory: _memory.MemorySnapshot | None = None,
) -> Plan:
    """Consult intent_cache before running the Planner.

    Phase Y-5 — the memory-driven paths (memory_followup /
    memory_hint / clarification pre-fill) skip the cache entirely:
    memory is per-session so caching across sessions would leak
    context.  When ``memory`` is non-empty we bypass both read + write.
    """
    from app import config as _cfg

    memory_in_play = memory is not None and not memory.is_empty

    if _cfg.AGENT_CACHE_ENABLED and not memory_in_play:
        cached = _cache.get_intent(question.lower().strip())
        if cached:
            try:
                return _plan_from_dict(cached)
            except Exception:
                logger.debug("intent_cache entry malformed — recomputing")

    plan = _planner.plan_query(
        question, use_llm_fallback=use_llm_planner, memory=memory,
    )
    if _cfg.AGENT_CACHE_ENABLED and not memory_in_play:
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
