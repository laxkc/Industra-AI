"""
Legacy-endpoint shim for the Phase-3 orchestrator.

The existing ``routers/sessions.py`` query endpoint was written in Phase 9
and runs retrieve → build_context → answer_question → classify → artifact.
We don't want to rewrite it just yet — Phase 4 will add SSE streaming and
Verifier integration, which is when the endpoint itself is rebuilt.

For Phase 3 we want to:

  * Always run the orchestrator when ``AGENT_ORCHESTRATOR_ENABLED`` is set
    so we can log its Plan + Response for observability.
  * When mode == "shadow", return the legacy answer unchanged — zero
    user-visible change.
  * When mode == "enforce", replace the legacy answer with the
    orchestrator's answer/citations/artifact **only** when the Planner's
    confidence is >= ``AGENT_ENFORCE_MIN_CONFIDENCE`` and the Responder
    did not hit its safe-fallback path.

This module owns that decision logic.  ``sessions.py`` calls one function:

    agent_answer = maybe_override(question, doc_id, legacy_answer)

Returns an ``AgentShimResult`` with (a) the final answer fields to use,
(b) the raw orchestrator result for logging, and (c) a small
``source`` tag for telemetry ("legacy" or "orchestrator").
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.schemas.agent import Response as AgentResponse
from app.schemas.agent import Plan

logger = logging.getLogger(__name__)


@dataclass
class AgentShimResult:
    """What the shim hands back to ``sessions.py``."""
    answer_text: str
    pages_cited: list[int]
    sections_cited: list[str]
    confidence: str                     # "high" | "medium" | "low"
    artifact: dict[str, Any] | None     # passthrough to Artifact schema
    orchestrator_plan: dict | None      # for logging / session_queries.plan_json
    orchestrator_response: dict | None  # for logging / session_queries.response_json
    orchestrator_verdict: dict | None = None  # Phase 4 — verifier output
    source: str = "legacy"              # "legacy" | "orchestrator" | "verifier_block"


def _legacy_shim(
    legacy_answer_obj,
    legacy_artifact: dict | None,
    orchestrator_plan: dict | None,
    orchestrator_response: dict | None,
    source: str,
    orchestrator_verdict: dict | None = None,
) -> AgentShimResult:
    return AgentShimResult(
        answer_text=legacy_answer_obj.answer,
        pages_cited=list(legacy_answer_obj.pages_cited or []),
        sections_cited=list(legacy_answer_obj.sections_cited or []),
        confidence=str(legacy_answer_obj.confidence or "low"),
        artifact=legacy_artifact,
        orchestrator_plan=orchestrator_plan,
        orchestrator_response=orchestrator_response,
        orchestrator_verdict=orchestrator_verdict,
        source=source,
    )


def _orchestrator_shim(
    response: AgentResponse,
    plan: Plan,
    legacy_artifact: dict | None,
) -> AgentShimResult:
    return _orchestrator_shim_with_verdict(response, plan, legacy_artifact, None)


def _orchestrator_shim_with_verdict(
    response: AgentResponse,
    plan: Plan,
    legacy_artifact: dict | None,
    verdict_dict: dict | None,
) -> AgentShimResult:
    # Build artifact dict compatible with the existing Artifact schema.
    # Artifact renderer wiring lives in Phase 5 frontend; for Phase 3/4 we
    # pass the orchestrator's artifact_payload as JSON content.
    artifact_dict: dict | None = legacy_artifact
    if response.artifact_payload is not None:
        artifact_dict = {
            "artifact_type": plan.output_type.value,
            "content":       _serialise_artifact_payload(response.artifact_payload),
            "title":         f"{plan.intent.value.title()} — {plan.output_type.value}",
        }

    return AgentShimResult(
        answer_text=response.answer_text,
        pages_cited=sorted({c.page for c in response.citations}),
        sections_cited=sorted({c.section for c in response.citations if c.section}),
        confidence=response.confidence_band,
        artifact=artifact_dict,
        orchestrator_plan=plan.to_dict(),
        orchestrator_response=response.to_dict(),
        orchestrator_verdict=verdict_dict,
        source="orchestrator",
    )


def _serialise_artifact_payload(payload: dict) -> str:
    import json
    try:
        return json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):  # pragma: no cover — defensive
        return ""


def maybe_override(
    question: str,
    document_id: str,
    legacy_answer_obj,
    legacy_artifact: dict | None = None,
) -> AgentShimResult:
    """
    Optionally run the orchestrator and decide whether to override the
    legacy answer.  Controlled by :data:`app.config.AGENT_ORCHESTRATOR_ENABLED`
    and :data:`app.config.AGENT_ORCHESTRATOR_MODE`.

    Never raises — any exception falls back to the legacy answer.
    """
    from app import config as cfg

    if not cfg.AGENT_ORCHESTRATOR_ENABLED:
        return _legacy_shim(legacy_answer_obj, legacy_artifact, None, None, "legacy")

    # Lazy imports so the orchestrator module is only loaded when the flag is on.
    try:
        from app.agents import orchestrator as _orch
    except Exception:  # pragma: no cover
        logger.exception("Failed to import orchestrator; falling back to legacy.")
        return _legacy_shim(legacy_answer_obj, legacy_artifact, None, None, "legacy")

    try:
        result = _orch.run_turn(question, document_id=document_id)
    except Exception:  # pragma: no cover
        logger.exception("Orchestrator raised; falling back to legacy.")
        return _legacy_shim(legacy_answer_obj, legacy_artifact, None, None, "legacy")

    plan_dict = result.plan.to_dict()
    resp_dict = result.response.to_dict() if result.response is not None else None
    verdict_dict = result.verification.to_dict() if result.verification is not None else None

    mode = cfg.AGENT_ORCHESTRATOR_MODE or "shadow"

    # Phase 4: Verifier BLOCK always overrides the legacy answer — safety
    # takes precedence over mode configuration.  The safety-only response
    # built by the orchestrator contains only verbatim callouts, so it is
    # safe to serve even when enforce mode is off.
    if result.response is not None and result.response.skill_used == "verifier_block":
        return AgentShimResult(
            answer_text=result.response.answer_text,
            pages_cited=sorted({c.page for c in result.response.citations}),
            sections_cited=sorted({c.section for c in result.response.citations if c.section}),
            confidence=result.response.confidence_band,
            artifact=None,  # BLOCK never carries a custom artifact
            orchestrator_plan=plan_dict,
            orchestrator_response=resp_dict,
            orchestrator_verdict=verdict_dict,
            source="verifier_block",
        )

    if mode == "shadow" or result.response is None:
        # Shadow: orchestrator ran, its Plan + Response + Verdict are logged
        # below, but the legacy pipeline still serves the user-visible answer.
        # Clarifications are also treated as shadow in Phase 3/4 — the UI
        # component renders them as first-class when the frontend lands.
        return _legacy_shim(
            legacy_answer_obj, legacy_artifact, plan_dict, resp_dict,
            "legacy", orchestrator_verdict=verdict_dict,
        )

    # Enforce
    if result.plan.confidence < cfg.AGENT_ENFORCE_MIN_CONFIDENCE:
        logger.info(
            "Orchestrator plan confidence %.2f below threshold %.2f — keeping legacy.",
            result.plan.confidence, cfg.AGENT_ENFORCE_MIN_CONFIDENCE,
        )
        return _legacy_shim(
            legacy_answer_obj, legacy_artifact, plan_dict, resp_dict,
            "legacy", orchestrator_verdict=verdict_dict,
        )

    if result.response.skill_used == "fallback":
        logger.info("Orchestrator hit its safe fallback — keeping legacy answer.")
        return _legacy_shim(
            legacy_answer_obj, legacy_artifact, plan_dict, resp_dict,
            "legacy", orchestrator_verdict=verdict_dict,
        )

    return _orchestrator_shim_with_verdict(
        result.response, result.plan, legacy_artifact, verdict_dict,
    )
