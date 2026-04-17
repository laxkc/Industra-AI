"""
Planner — Prompt A.

Responsibility (refactor plan §3.1 + §7.1): for each user turn produce a
:class:`Plan` with

  * intent + output_type   (from :mod:`output_agent`)
  * skill                  (derived from intent)
  * tool_calls             (retrieval + data-layer tools to run)
  * query_expansions       (synonym fan-out from Phase 1)
  * needs_clarification    (when confidence is low or rule match was weak)
  * confidence             (0..1)

Two modes, chosen by :func:`plan_query`:

  * **rule**   — deterministic rule-first planning.  Zero LLM calls.
    Always safe to run; used in shadow mode and as the default.
  * **llm**    — when the rule path returns confidence < threshold, an
    LLM call may refine the intent / output_type.  Stubbed out here
    (returns the rule plan unchanged) so Phase 3 ships without
    touching the Claude API.  Wire up :func:`_llm_refine` in Phase 4.

Every Plan carries ``source`` so telemetry can tell which path produced it.

Tool-call scheduling
--------------------

The Planner assembles a minimal, intent-driven tool list:

  intent             → tool_calls
  ─────────────────  ────────────────────────────────────────────
  troubleshooting    retrieve_chunks  +  lookup_troubleshooting
  setup              retrieve_chunks  +  run_configurator / lookup_polarity
  duty_cycle         retrieve_chunks  +  run_calculator
  safety             retrieve_chunks  +  lookup_safety
  image_explain      retrieve_images
  specs              retrieve_chunks  +  run_configurator(ranges)
  general            retrieve_chunks

Retrieval is marked ``parallel=True`` so the Orchestrator can dispatch
retrieval + data-layer tools concurrently in Phase 4.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agents import output_agent as _oa
from app.schemas.agent import (
    Intent,
    OutputType,
    Plan,
    ToolCall,
    fallback_plan,
)
from app.services.retrieval.expand import expand_query

logger = logging.getLogger(__name__)


# ── Skill filename mapping ──────────────────────────────────────────────────

_INTENT_TO_SKILL: dict[Intent, str] = {
    Intent.TROUBLESHOOTING: "troubleshooting.md",
    Intent.SETUP:           "setup.md",
    Intent.SPECS:           "general.md",         # no specs-specific skill yet
    Intent.DUTY_CYCLE:      "duty_cycle.md",
    Intent.SAFETY:          "safety.md",
    Intent.IMAGE_EXPLAIN:   "image_explainer.md",
    Intent.GENERAL:         "general.md",
}


# ── Tool-call schedulers per intent ─────────────────────────────────────────

def _schedule_retrieval(args: dict[str, Any] | None = None) -> ToolCall:
    return ToolCall(tool="retrieve_chunks", args=args or {}, parallel=True)


def _schedule_tools_for(intent: Intent, question: str) -> list[ToolCall]:
    """
    Build the list of ToolCall entries for a given intent.  Args are
    intentionally coarse — the tools themselves extract parameters from
    the raw ``question`` inside :mod:`services.data_layer_router`.  Passing
    the question verbatim keeps the Planner simple and lets each tool own
    its own extractor logic.
    """
    q_arg = {"question": question}
    if intent == Intent.TROUBLESHOOTING:
        return [
            _schedule_retrieval(q_arg),
            ToolCall(tool="lookup_troubleshooting", args=q_arg, parallel=True),
        ]
    if intent == Intent.SETUP:
        return [
            _schedule_retrieval(q_arg),
            ToolCall(tool="run_configurator", args=q_arg, parallel=True),
            ToolCall(tool="lookup_polarity",  args=q_arg, parallel=True),
        ]
    if intent == Intent.DUTY_CYCLE:
        return [
            _schedule_retrieval(q_arg),
            ToolCall(tool="run_calculator", args=q_arg, parallel=True),
        ]
    if intent == Intent.SAFETY:
        return [
            _schedule_retrieval(q_arg),
            ToolCall(tool="lookup_safety", args=q_arg, parallel=True),
        ]
    if intent == Intent.IMAGE_EXPLAIN:
        return [
            ToolCall(tool="retrieve_images", args=q_arg, parallel=True),
            _schedule_retrieval(q_arg),
        ]
    if intent == Intent.SPECS:
        return [
            _schedule_retrieval(q_arg),
            ToolCall(tool="run_configurator", args=q_arg, parallel=True),
        ]
    # GENERAL (and any unknown)
    return [_schedule_retrieval(q_arg)]


# ── Clarification heuristics ────────────────────────────────────────────────

# Very short queries ("settings?", "polarity") are often ambiguous.
_MIN_TOKENS_FOR_NO_CLARIFY = 3


def _needs_clarification(
    question: str,
    decision: _oa.OutputDecision,
) -> tuple[bool, str | None]:
    """
    Decide if the Planner should emit a ClarificationCard instead of
    running the tool_calls.  Simple rules for Phase 3 — Phase 4 adds the
    Verifier-driven clarification path.
    """
    tokens = [t for t in question.split() if t.strip()]
    if len(tokens) < _MIN_TOKENS_FOR_NO_CLARIFY:
        return True, (
            "Could you tell me more? For example: which process (MIG / TIG / Stick / Flux-Cored), "
            "and what material or thickness are you working with?"
        )
    # Rule fallback confidence too low → ask for specifics.
    if decision.source == "fallback" and decision.confidence < 0.5:
        return False, None  # For Phase 3 we don't force a clarification on every fallback
    return False, None


# ── Public API ──────────────────────────────────────────────────────────────

def plan_query(
    question: str,
    *,
    use_llm_fallback: bool = False,
    expansion_max: int = 4,
) -> Plan:
    """
    Build a :class:`Plan` from a user question.

    Parameters
    ----------
    question
        The raw user question.
    use_llm_fallback
        When True AND the rule path returns ``source == "fallback"``, call
        :func:`_llm_refine` to try to sharpen the intent.  Phase 3 keeps
        this False by default so the agent layer doesn't burn tokens in
        shadow mode.
    expansion_max
        Cap on how many query variants to emit in ``query_expansions``.
    """
    q = (question or "").strip()
    if not q:
        return fallback_plan("", reason="empty_question")

    try:
        decision = _oa.classify(q)
    except Exception:  # pragma: no cover
        logger.exception("output_agent.classify raised")
        return fallback_plan(q, reason="output_agent_error")

    if use_llm_fallback and decision.source == "fallback":
        refined = _llm_refine(q, decision)
        if refined is not None:
            decision = refined

    tool_calls = _schedule_tools_for(decision.intent, q)
    needs_clar, clar_q = _needs_clarification(q, decision)

    try:
        expansions = expand_query(q, max_expansions=expansion_max)
    except Exception:  # pragma: no cover
        logger.exception("expand_query raised — falling back to [question]")
        expansions = [q]

    skill = _INTENT_TO_SKILL.get(decision.intent, "general.md")

    return Plan(
        intent=decision.intent,
        output_type=decision.output_type,
        skill=skill,
        confidence=decision.confidence,
        tool_calls=tool_calls,
        query_expansions=expansions,
        needs_clarification=needs_clar,
        clarification_question=clar_q,
        source=decision.source,
        raw_question=q,
    )


# ── LLM fallback refiner (stub for Phase 3) ─────────────────────────────────

def _llm_refine(
    question: str,
    rule_decision: _oa.OutputDecision,
) -> _oa.OutputDecision | None:
    """
    Phase 3 leaves this as a stub that returns None (i.e. keep the rule
    decision).  Phase 4 will replace the body with an LLM tool_use call
    returning {intent, output_type, confidence}.  Kept here so the
    Planner's public signature is stable across phases.
    """
    return None
