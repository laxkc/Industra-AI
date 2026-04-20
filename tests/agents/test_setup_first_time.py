"""Phase X-2 — ``setup.first_time`` rule covers onboarding queries.

Pre-X-2 the cluster of "first time / brand new / just got / unboxed"
queries all fell into the general-fallback path (no rule matched),
which cascaded into the X-1 fallback-proceed bypass as a *partial*
fix.  X-2 closes the gap properly: these queries deserve a
FLOWCHART artifact, not a prose fallback.

Pinned behaviour:
  * Onboarding cues route to ``setup.first_time`` → FLOWCHART.
  * Rule is ordered above ``setup.flowchart`` (which would swallow
    "first time setup guide" via the ``guide`` keyword if placed
    first) but AFTER ``setup.for_material`` (so a query with a
    concrete material still gets CONFIGURATOR).
  * Rule contract is ``generative_grounding="soft"`` — onboarding
    flowcharts assemble from LLM prior, retrieval is reference-only.
  * Cross-rule regression guards: troubleshooting / safety / polarity
    / duty_cycle queries unaffected.
"""

from __future__ import annotations

import pytest

from app.agents import output_agent as _oa
from app.agents import planner as pl
from app.schemas.agent import Intent, OutputType


# ── Routing: onboarding cues hit setup.first_time ──────────────────────────

@pytest.mark.parametrize("query", [
    "How do I set up the welder for the first time?",
    "first time setup instructions",
    "initial setup for my new welder",
    "I just got the welder, how do I start?",
    "brand new welder — where do I begin?",
    "out of the box setup",
    "unbox and set up the welder",
    "unboxing guide",
])
def test_onboarding_queries_route_to_setup_first_time(query: str):
    plan = pl.plan_query(query)
    assert plan.matched_rule == "setup.first_time", (
        f"expected setup.first_time for {query!r}, got {plan.matched_rule!r}"
    )
    assert plan.intent == Intent.SETUP
    assert plan.output_type == OutputType.FLOWCHART
    assert plan.expected_artifact_type == OutputType.FLOWCHART
    assert plan.requires_reasoning is True


def test_contract_marks_first_time_as_soft_grounded():
    c = _oa.contract_for("setup.first_time")
    assert c.expected_artifact_type == OutputType.FLOWCHART
    assert c.requires_reasoning is True
    assert c.generative_grounding == "soft"


# ── Precedence: onboarding cue wins even with parameters ──────────────────

def test_parameterised_first_time_query_still_routes_to_first_time():
    """``setup.first_time`` runs ABOVE ``setup.for_material`` in
    ``_RULES`` so onboarding cues win — "first time setup on 1/4
    inch steel" is a first-time query with parameters the FLOWCHART
    can reference, not a configurator lookup.  X-4 upgrades the
    first_time contract to schedule ``run_configurator`` conditionally
    so parameterised first-time turns still get per-process defaults
    surfaced as a data_hit the flowchart can reference."""
    plan = pl.plan_query(
        "Settings for first time setup on 1/4 inch steel in MIG"
    )
    assert plan.matched_rule == "setup.first_time"
    assert plan.output_type == OutputType.FLOWCHART


def test_parameterised_setup_without_onboarding_cue_still_routes_to_for_material():
    """Regression guard: a vanilla parameterised setup query with NO
    onboarding cue still hits setup.for_material → CONFIGURATOR.
    We didn't accidentally starve the configurator path."""
    plan = pl.plan_query("Voltage for 1/4 inch steel MIG.")
    assert plan.matched_rule == "setup.for_material"
    assert plan.output_type == OutputType.CONFIGURATOR


# ── Cross-rule regression guards ───────────────────────────────────────────

def test_troubleshooting_unaffected():
    plan = pl.plan_query("My wire is not feeding.")
    assert plan.matched_rule == "troubleshooting.symptom"


def test_safety_unaffected():
    plan = pl.plan_query("What PPE do I need?")
    assert plan.intent == Intent.SAFETY


def test_polarity_unaffected():
    plan = pl.plan_query("Which socket does the ground clamp go into?")
    assert plan.matched_rule == "polarity.diagram"


def test_duty_cycle_unaffected():
    plan = pl.plan_query("What is the MIG duty cycle at 200 A on 240 VAC?")
    assert plan.matched_rule == "duty_cycle.math"


def test_comparison_unaffected():
    plan = pl.plan_query("Compare MIG, TIG, and Stick welding specifications.")
    assert plan.matched_rule == "specs.comparison"


# ── Trace signature: matched_rule is now non-null on the repro query ───────

def test_user_repro_query_is_no_longer_fallback():
    """Before X-2 the exact user-repro query landed on
    source='fallback' / matched_rule=None.  After X-2 it matches
    setup.first_time and the trace shows source='rule'."""
    plan = pl.plan_query("How do I set up the welder for the first time?")
    assert plan.source == "rule"
    assert plan.matched_rule == "setup.first_time"
