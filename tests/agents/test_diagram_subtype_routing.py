"""Phase W-8 — diagram-subtype routing + ambiguous-cue disambiguation.

Pins three behaviours:

1. Spatial cues ("how should I hold the gun", "torch angle", "body
   position") route to ``DIAGRAM_SPATIAL`` with the new rule
   ``diagram.spatial`` and its execution contract.

2. Structural cues ("how is the wire feeder wired", "components of the
   welder") route to ``DIAGRAM_STRUCTURAL`` with ``diagram.structural``.
   ``polarity.diagram`` — polarity is wiring topology — also retargets
   from legacy ``DIAGRAM`` to ``DIAGRAM_STRUCTURAL`` in this step.

3. Queries that match both cue families (spatial AND structural) emit
   a planner-clarify with the two-option disambiguation question
   rather than picking a subtype by rule order.

Plus a regression guard: specificity — the new diagram cues run above
``setup.for_material`` so "how should I hold the gun" doesn't get
captured by the configurator path via the ``gun`` equipment noun.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as _oa
from app.agents import planner as pl
from app.schemas.agent import Intent, OutputType


# ── Spatial routing ────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "How should I hold the gun?",
    "What angle do I use for the torch?",
    "Push angle for MIG?",
    "body position for overhead welding",
    "how far should the stickout be?",
    "distance from the workpiece?",
    "torch angle?",
])
def test_spatial_cues_route_to_diagram_spatial(query: str):
    plan = pl.plan_query(query)
    assert plan.output_type == OutputType.DIAGRAM_SPATIAL
    assert plan.matched_rule == "diagram.spatial"
    assert plan.expected_artifact_type == OutputType.DIAGRAM_SPATIAL
    assert plan.requires_reasoning is True
    assert plan.is_generative_artifact is True


# ── Structural routing ─────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "How is the wire feeder connected to the power source?",
    "wiring diagram layout",
    "components of the welder",
    "parts of the torch",
    "cable routing for the ground lead",
    "block diagram of the machine",
])
def test_structural_cues_route_to_diagram_structural(query: str):
    plan = pl.plan_query(query)
    assert plan.output_type == OutputType.DIAGRAM_STRUCTURAL
    assert plan.matched_rule == "diagram.structural"
    assert plan.expected_artifact_type == OutputType.DIAGRAM_STRUCTURAL
    assert plan.requires_reasoning is True
    assert plan.is_generative_artifact is True


def test_polarity_still_routes_to_diagram_structural():
    """Phase W-8 retargets polarity from legacy DIAGRAM to
    DIAGRAM_STRUCTURAL (polarity is wiring topology).  The tool
    contract is unchanged — still requires ``lookup_polarity``."""
    plan = pl.plan_query("Which socket do I plug the ground clamp into?")
    assert plan.matched_rule == "polarity.diagram"
    assert plan.output_type == OutputType.DIAGRAM_STRUCTURAL
    assert plan.expected_artifact_type == OutputType.DIAGRAM_STRUCTURAL
    assert "lookup_polarity" in plan.required_tool_names


# ── Ambiguous-cue disambiguation ───────────────────────────────────────────

def test_ambiguous_query_emits_planner_clarify():
    """A query that triggers both spatial AND structural cues must
    ask the user to pick — we don't want to guess subtype silently.

    Example: "show me how the torch is connected and how to hold it"
    mentions both "connected" (structural) and "hold it" (spatial)."""
    plan = pl.plan_query(
        "How is the torch connected, and how do I hold it for overhead welding?",
    )
    assert plan.needs_clarification is True
    assert plan.clarification_question is not None
    # The question must surface both options so the user can choose.
    q = plan.clarification_question.lower()
    assert "connect" in q or "wiring" in q or "component" in q
    assert "hold" in q or "position" in q or "angle" in q


def test_ambiguity_detector_is_pure_and_symmetric():
    """The detector is a pure function — test both cue presences
    independently and together."""
    assert _oa.detect_subtype_ambiguity("how should I hold the gun") is False
    assert _oa.detect_subtype_ambiguity("how is the wire feeder connected") is False
    assert _oa.detect_subtype_ambiguity(
        "how is the torch connected, and how do I hold it"
    ) is True


def test_unambiguous_spatial_query_does_not_clarify():
    plan = pl.plan_query("How should I hold the gun for a vertical up weld?")
    assert plan.needs_clarification is False
    assert plan.output_type == OutputType.DIAGRAM_SPATIAL


def test_unambiguous_structural_query_does_not_clarify():
    plan = pl.plan_query("Show the components of the wire feeder.")
    assert plan.needs_clarification is False
    assert plan.output_type == OutputType.DIAGRAM_STRUCTURAL


# ── Regression guards ─────────────────────────────────────────────────────

def test_hold_the_gun_does_not_route_to_configurator():
    """Without W-8's rule ordering, "how should I hold the gun" would
    match ``setup.for_material`` via the ``gun`` equipment noun +
    ``settings``-style verb broadening — falsely returning a
    CONFIGURATOR artifact.  Pin the new ordering."""
    plan = pl.plan_query("how should I hold the gun")
    assert plan.output_type == OutputType.DIAGRAM_SPATIAL
    assert plan.matched_rule == "diagram.spatial"


def test_duty_cycle_unaffected_by_new_rules():
    """Regression guard: W-8 didn't displace non-diagram intents."""
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.output_type == OutputType.CALCULATOR
    assert plan.matched_rule == "duty_cycle.math"


def test_comparison_unaffected_by_new_rules():
    """Regression guard: Phase U comparison routing still wins."""
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.output_type == OutputType.TABLE
    assert plan.matched_rule == "specs.comparison"


def test_image_explain_still_fires_on_figure_references():
    """Regression guard: 'show me the diagram on page 7' is still
    image-explain, not diagram generation."""
    plan = pl.plan_query("Explain the diagram on page 7.")
    assert plan.intent == Intent.IMAGE_EXPLAIN


# ── contract_for coverage ──────────────────────────────────────────────────

def test_contract_for_new_rules_has_expected_shape():
    sc = _oa.contract_for("diagram.structural")
    assert sc.expected_artifact_type == OutputType.DIAGRAM_STRUCTURAL
    assert sc.requires_reasoning is True
    assert sc.requires_data_tool is False

    sp = _oa.contract_for("diagram.spatial")
    assert sp.expected_artifact_type == OutputType.DIAGRAM_SPATIAL
    assert sp.requires_reasoning is True
    assert sp.requires_data_tool is False
