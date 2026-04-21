"""Phase Z-3 — planner rule ``diagram.connection``.

Pins:

  * the cue regex fires on canonical connection queries (verb-led,
    noun-led, socket references);
  * queries that should stay on ``polarity.diagram`` /
    ``diagram.structural`` do NOT route here;
  * the rule is fully flag-gated: with
    ``DIAGRAM_CONNECTION_ENABLED=False`` the rule is silently
    skipped and pre-Z routing is bit-identical;
  * ``RuleContract`` carries ``min_spec_confidence=0.7`` +
    ``fallback_skill="diagram_structural.md"`` — the two new Z-2
    fields that the responder ladder consumes (Z-6).
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as oa
from app.schemas.agent import Intent, OutputType


@pytest.fixture
def flag_on(monkeypatch):
    """Turn the skill flag on for the duration of a test."""
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", True)


@pytest.fixture
def flag_off(monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "DIAGRAM_CONNECTION_ENABLED", False)


# ── Positive cases (6) ─────────────────────────────────────────────────────

@pytest.mark.parametrize("question", [
    "How do I connect the MIG torch?",
    "How to hook up the ground clamp to the workpiece?",
    "Connect the gas hose to the regulator",
    "Where does the ground clamp plug in?",
    "Connection diagram for 7018 Stick",
    "Which socket for TIG electrode?",
])
def test_connection_rule_fires_on_positive_queries(flag_on, question: str):
    d = oa.classify(question)
    assert d.matched_rule == "diagram.connection", (
        f"expected diagram.connection, got {d.matched_rule!r} for {question!r}"
    )
    assert d.intent == Intent.SETUP
    assert d.output_type == OutputType.DIAGRAM_STRUCTURAL
    assert d.source == "rule"


# ── Negative cases (must NOT route here) ───────────────────────────────────

def test_polarity_only_query_stays_on_polarity_diagram(flag_on):
    """Pure polarity queries without a connection verb must stay on
    ``polarity.diagram`` — that rule's ``lookup_polarity`` contract
    is already correct for this class of question."""
    d = oa.classify("What polarity for 7018?")
    assert d.matched_rule == "polarity.diagram"


def test_generic_wiring_query_stays_on_diagram_structural(flag_on):
    """Generic topology queries that don't carry a connection verb
    are the generic structural rule's territory — the connection
    rule is tighter."""
    d = oa.classify("Topology of the welding unit please")
    assert d.matched_rule == "diagram.structural"


def test_duty_cycle_question_is_not_hijacked(flag_on):
    """A totally unrelated query must not route to the new rule
    just because 'connect' appears somewhere nearby."""
    d = oa.classify("What's the duty cycle at 200 A?")
    assert d.matched_rule == "duty_cycle.math"


# ── Flag gating ────────────────────────────────────────────────────────────

def test_flag_off_makes_the_rule_invisible(flag_off):
    """With the flag off, "how do I connect the MIG torch?" must
    route to whichever rule would have caught it pre-Z.  The
    existing structural/polarity rules don't match this phrasing,
    so the query falls to either setup.flowchart (onboarding
    paraphrase) or general fallback — not to diagram.connection."""
    d = oa.classify("How do I connect the MIG torch?")
    assert d.matched_rule != "diagram.connection"


def test_flag_off_does_not_touch_other_rules(flag_off):
    """Pre-Z behaviour on a polarity query is bit-identical when
    the flag is off."""
    d = oa.classify("What polarity for 7018?")
    assert d.matched_rule == "polarity.diagram"


# ── Contract ───────────────────────────────────────────────────────────────

def test_contract_carries_z3_fields():
    c = oa.contract_for("diagram.connection")
    assert c.requires_data_tool is True
    assert c.required_tool_names == ["lookup_polarity"]
    assert c.requires_reasoning is False
    assert c.expected_artifact_type == OutputType.DIAGRAM_STRUCTURAL
    assert c.generative_grounding == "hard"
    # Z-3 additions:
    assert c.min_spec_confidence == pytest.approx(0.7)
    assert c.fallback_skill == "diagram_structural.md"


def test_default_contract_has_zero_spec_confidence():
    """Every pre-Z rule must default to min_spec_confidence=0.0 and
    fallback_skill=None so the responder's ladder treats them as
    non-spec-backed (pre-Z behaviour)."""
    c = oa.contract_for("duty_cycle.math")
    assert c.min_spec_confidence == 0.0
    assert c.fallback_skill is None


def test_lookup_rule_resolves_diagram_connection():
    """Phase Y-5's memory_followup path re-uses lookup_rule; the
    new rule must be discoverable by name so follow-ups can inherit
    it."""
    intent_ot = oa.lookup_rule("diagram.connection")
    assert intent_ot == (Intent.SETUP, OutputType.DIAGRAM_STRUCTURAL)
