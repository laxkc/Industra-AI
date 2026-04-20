"""Phase W (v2 I-3) — single decision function for clarify-vs-proceed.

Before this module, the clarify decision lived in two places:

  * ``orchestrator.run_turn`` — ``if plan.needs_clarification:`` branch
    right after planning.
  * ``orchestrator.run_turn`` — ``if evidence.is_thin():`` branch right
    after retrieval.

Two branches, two conditions, one implicit decision.  A bug in either
branch produced the wrong action; extending the logic (say, to add the
``is_generative_artifact`` signal from W-5) required touching both
places.

This module consolidates the decision into a single pure function
backed by an explicit matrix.  The function is called at the same two
decision points in ``run_turn`` — the orchestrator passes the signals
it has at that point (pre-retrieval: no evidence; post-retrieval:
both) and honors the returned ``ClarifyDecision``.

The matrix is documented in ``docs/api.md §8.9`` (added in this step)
and pinned by ``tests/agents/test_decide_clarify.py``.  Future steps
extend the signals (W-5 adds ``is_generative_artifact``; W-8 adds
``subtype``) by adding rows to the matrix — never by adding a new
branch at a call site.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


Confidence = Literal["high", "medium", "low"]


@dataclass(frozen=True)
class ClarifyInputs:
    """Signals the matrix evaluates.  Pure-data — no live objects.

    Phase W-5 added ``is_generative_artifact`` so diagram / flowchart
    turns suppress clarify on thin evidence (per v2 I-1: the reasoner
    and responder can produce Mermaid / SVG from LLM structural
    understanding alone).

    Phase X-1 added ``plan_source`` to carve out fallback-sourced
    plans from the "low confidence → ask" default.  Pre-X-1 the
    matrix was regressing on every general-fallback turn (see
    ``docs/web-refactor-plan-v4.md §17.7`` Bug 1) — a rule-miss is
    not the same signal as "genuinely ambiguous, needs user input."
    Fallback plans with low confidence now proceed; the general
    skill produces an answer instead of the user being trapped in a
    chip-prompt loop.
    """
    intent_confidence: Confidence
    retrieval_thin: bool
    planner_said_clarify: bool
    is_generative_artifact: bool = False
    plan_source: str = "rule"  # "rule" | "llm" | "fallback"


@dataclass(frozen=True)
class ClarifyDecision:
    """Output of the matrix.  ``reason`` is the short tag emitted into
    the CLARIFICATION event's payload when ``action == "ask"``."""
    action: Literal["ask", "suppress"]
    reason: str


# ── The matrix ──────────────────────────────────────────────────────────────
#
# Rules evaluated top-to-bottom; the first match wins.  Keep the list
# small (≤ 10 rows) and ordered by specificity — the ``default`` catch-
# all must always be last.

_ASK_PLANNER         = ClarifyDecision(action="ask", reason="planner_low_confidence")
_ASK_THIN            = ClarifyDecision(action="ask", reason="evidence_insufficient")
_SUPPRESS_OK         = ClarifyDecision(action="suppress", reason="ok")
_SUPPRESS_GENERATIVE = ClarifyDecision(action="suppress", reason="generative_artifact")
# Phase X-1 — fallback-proceed: a rule-miss that cascaded into a
# ``source="fallback"`` decision isn't a genuine ambiguity signal,
# so the matrix lets the turn proceed with the general skill
# rather than looping on chip prompts.
_SUPPRESS_FALLBACK   = ClarifyDecision(action="suppress", reason="fallback_proceed")


def decide_clarify(inp: ClarifyInputs) -> ClarifyDecision:
    """Return the clarify-vs-proceed decision for one turn.

    Matrix (X-1, 5-signal — W-5's 4-signal baseline with
    ``plan_source`` added so fallback plans stop auto-clarifying):

      | planner_said_clarify | plan_source | intent_conf | retrieval_thin | is_generative | action   | reason                 |
      |----------------------|-------------|-------------|----------------|---------------|----------|------------------------|
      | True                 | any         | any         | any            | any           | ask      | planner_low_confidence |
      | False                | fallback    | any         | any            | any           | suppress | fallback_proceed       |  ← X-1
      | False                | rule/llm    | low         | any            | any           | ask      | planner_low_confidence |
      | False                | any         | high/medium | False          | any           | suppress | ok                     |
      | False                | any         | high/medium | True           | True          | suppress | generative_artifact    |
      | False                | any         | high/medium | True           | False         | ask      | evidence_insufficient  |

    Precedence rationale:
      * Planner's explicit ``needs_clarification`` flag (row 1) is
        always honoured — if the rule-based planner flagged the query
        as ambiguous itself, we trust that even on fallbacks.
      * Fallback rows (row 2) come *before* the low-confidence
        ask-row so a rule-miss can proceed with a general answer.
        The old behavior (pre-X-1) had this as always-ask, which
        trapped users in a chip loop on any unmatched query.
      * Low-confidence on a rule / LLM-sourced plan (row 3) still
        asks — a planner that matched a rule but scored < 0.5 is
        genuinely uncertain, not a rule-miss.

    Pre-retrieval call site: orchestrator passes
    ``retrieval_thin=False`` and the matrix collapses to rows 1–3.
    """
    if inp.planner_said_clarify:
        return _ASK_PLANNER
    # X-1: fallback turns proceed rather than asking; the rule-miss
    # is a planner coverage issue to fix upstream, not a user-
    # interrogation issue.
    if inp.plan_source == "fallback":
        return _SUPPRESS_FALLBACK
    if inp.intent_confidence == "low":
        return _ASK_PLANNER
    if not inp.retrieval_thin:
        return _SUPPRESS_OK
    # retrieval_thin = True from here on.
    if inp.is_generative_artifact:
        return _SUPPRESS_GENERATIVE
    return _ASK_THIN


# ── Helpers for call sites ──────────────────────────────────────────────────

_HIGH_THRESHOLD   = 0.80
_MEDIUM_THRESHOLD = 0.50


def confidence_band(score: float) -> Confidence:
    """Collapse a planner confidence score into the three bands the
    matrix uses.  Single helper so the thresholds live in one place."""
    if score >= _HIGH_THRESHOLD:
        return "high"
    if score >= _MEDIUM_THRESHOLD:
        return "medium"
    return "low"
