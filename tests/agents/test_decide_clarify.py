"""Phase W-3 (v2 I-3) — decide_clarify() matrix tests.

Each matrix row is pinned by its own test so a rule-change surfaces
as one failing test, not an untested branch.  The function is pure,
so every test is a direct call — no fixtures, no IO.
"""

from __future__ import annotations

import pytest

from app.agents._clarify import (
    ClarifyDecision,
    ClarifyInputs,
    confidence_band,
    decide_clarify,
)


# ── The 6 matrix rows ──────────────────────────────────────────────────────

def test_planner_said_clarify_wins_over_all_other_signals():
    """Row 1 — explicit planner clarify is always honored, even when
    other signals would suggest proceeding."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=False,
        planner_said_clarify=True,
    ))
    assert d.action == "ask"
    assert d.reason == "planner_low_confidence"


def test_low_confidence_asks_even_when_planner_did_not_flag():
    """Row 2 — belt-and-suspenders: low confidence → clarify regardless
    of whether the planner itself set needs_clarification."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=False,
        planner_said_clarify=False,
    ))
    assert d == ClarifyDecision(action="ask", reason="planner_low_confidence")


def test_high_confidence_and_not_thin_proceeds():
    """Row 3 — the happy path."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=False,
        planner_said_clarify=False,
    ))
    assert d.action == "suppress"
    assert d.reason == "ok"


def test_high_confidence_but_thin_asks_for_clarification():
    """Row 4 — high confidence with thin evidence means the query is
    well-understood but the manual doesn't cover it.  Ask the user."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=True,
        planner_said_clarify=False,
    ))
    assert d == ClarifyDecision(action="ask", reason="evidence_insufficient")


def test_medium_confidence_and_not_thin_proceeds():
    """Row 5 — medium confidence + good evidence still proceeds; the
    confidence band on the Response will reflect the uncertainty."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="medium",
        retrieval_thin=False,
        planner_said_clarify=False,
    ))
    assert d.action == "suppress"


def test_medium_confidence_and_thin_asks_for_clarification():
    """Row 6 — medium confidence + thin evidence: the ambiguity
    compounds, ask."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="medium",
        retrieval_thin=True,
        planner_said_clarify=False,
    ))
    assert d == ClarifyDecision(action="ask", reason="evidence_insufficient")


# ── Specific precedence invariants ─────────────────────────────────────────

def test_planner_clarify_precedence_over_thin_evidence():
    """When both planner and retrieval would ask, planner's reason
    wins — upstream signal is more specific."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="medium",
        retrieval_thin=True,
        planner_said_clarify=True,
    ))
    assert d.reason == "planner_low_confidence"


def test_low_confidence_precedence_over_thin_evidence():
    """Confidence-based clarify beats thin-based when both apply."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=True,
        planner_said_clarify=False,
    ))
    assert d.reason == "planner_low_confidence"


# ── Phase W-5: generative-artifact bypass (v2 I-1) ─────────────────────────

def test_generative_artifact_suppresses_clarify_on_thin_evidence():
    """Phase W-5 — a flowchart / diagram turn on thin evidence must
    NOT clarify: the reasoner + responder can generate the artifact
    from LLM structural understanding.  The bypass reason is
    explicit so the trace distinguishes it from vanilla ``ok``."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=True,
        planner_said_clarify=False,
        is_generative_artifact=True,
    ))
    assert d.action == "suppress"
    assert d.reason == "generative_artifact"


def test_generative_bypass_does_not_apply_when_evidence_is_strong():
    """Strong evidence + generative artifact → normal ``ok`` row, not
    the bypass.  The bypass is specifically about recovering from
    retrieval gaps, not disabling clarify for all diagram turns."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=False,
        planner_said_clarify=False,
        is_generative_artifact=True,
    ))
    assert d.reason == "ok"


def test_planner_clarify_still_wins_over_generative_bypass():
    """When the planner explicitly asked to clarify, we clarify —
    even on a generative turn."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=True,
        planner_said_clarify=True,
        is_generative_artifact=True,
    ))
    assert d.action == "ask"
    assert d.reason == "planner_low_confidence"


def test_low_confidence_still_wins_over_generative_bypass():
    """Low confidence beats the bypass: an ambiguous question for a
    diagram still needs clarification, not a hallucinated diagram."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=True,
        planner_said_clarify=False,
        is_generative_artifact=True,
    ))
    assert d.reason == "planner_low_confidence"


def test_non_generative_thin_still_asks():
    """Regression guard: non-generative turns still clarify on thin
    evidence exactly as in W-3."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=True,
        planner_said_clarify=False,
        is_generative_artifact=False,
    ))
    assert d.reason == "evidence_insufficient"


# ── Phase X-1: fallback-proceed carve-out (Bug 1) ──────────────────────────

def test_fallback_source_suppresses_clarify_even_on_low_confidence():
    """Phase X-1 — the canonical loop-breaker.  A fallback-sourced
    plan with low confidence (the general-skill rule-miss case) used
    to trigger ``planner_low_confidence`` ask; now it proceeds with
    ``fallback_proceed`` so the user gets *an* answer instead of a
    chip-prompt loop."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=False,
        planner_said_clarify=False,
        plan_source="fallback",
    ))
    assert d.action == "suppress"
    assert d.reason == "fallback_proceed"


def test_rule_source_low_confidence_still_asks():
    """Precedence invariant: rule-matched plans with low confidence
    still clarify — the planner matched a rule but its confidence
    was low, which is a genuine ambiguity signal, distinct from
    fallback's "no rule matched at all"."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=False,
        planner_said_clarify=False,
        plan_source="rule",
    ))
    assert d.action == "ask"
    assert d.reason == "planner_low_confidence"


def test_planner_flag_wins_over_fallback_proceed():
    """If the planner explicitly flagged the query as needing
    clarification (e.g. subtype disambiguation from W-8, or an
    ambiguous short query), that wins even on fallback sources."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=False,
        planner_said_clarify=True,
        plan_source="fallback",
    ))
    assert d.action == "ask"
    assert d.reason == "planner_low_confidence"


def test_fallback_proceed_applies_even_on_thin_evidence():
    """Thin evidence on a fallback turn is still a fallback turn —
    proceed with the general skill.  A rule-matched turn on thin
    evidence would still clarify (row 6 of the matrix); only
    fallbacks get the bypass."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=True,
        planner_said_clarify=False,
        plan_source="fallback",
    ))
    assert d.action == "suppress"
    assert d.reason == "fallback_proceed"


def test_llm_source_low_confidence_still_asks():
    """LLM-refined plans at low confidence are treated like rule
    plans — they actually came out of a classifier, not a rule-miss,
    so low confidence is a real uncertainty signal worth asking."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="low",
        retrieval_thin=False,
        planner_said_clarify=False,
        plan_source="llm",
    ))
    assert d.action == "ask"


# ── confidence_band helper ─────────────────────────────────────────────────

def test_confidence_band_boundaries():
    """Pin the threshold constants so a stealth tune surfaces in tests."""
    assert confidence_band(0.00) == "low"
    assert confidence_band(0.49) == "low"
    assert confidence_band(0.50) == "medium"
    assert confidence_band(0.79) == "medium"
    assert confidence_band(0.80) == "high"
    assert confidence_band(0.99) == "high"
    assert confidence_band(1.00) == "high"


# ── Pre-retrieval call-site contract ───────────────────────────────────────

def test_pre_retrieval_call_with_thin_false_passes_when_confidence_high():
    """The orchestrator calls decide_clarify *before* retrieval with
    retrieval_thin=False.  A high-confidence plan must not clarify at
    this point — retrieval is allowed to run."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=False,  # as-if pre-retrieval
        planner_said_clarify=False,
    ))
    assert d.action == "suppress"


def test_pre_retrieval_call_still_asks_on_planner_flag():
    """Pre-retrieval planner-clarify short-circuits correctly — the
    orchestrator must not proceed to retrieval when planner says to
    ask."""
    d = decide_clarify(ClarifyInputs(
        intent_confidence="high",
        retrieval_thin=False,
        planner_said_clarify=True,
    ))
    assert d.action == "ask"
